"""系统扩展接口：身份、完整性自检、总览统计。"""

from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, Request

from ..core import attachments as attachment_svc
from ..core.identity import identity_info, resolve, rotate_for_copy
from ..core.invariants import InvariantError, run_validators
from ..db import current_version, get_meta
from .deps import body, ctx

router = APIRouter(prefix="/api/system", tags=["system"])
stats_router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("/identity")
def get_identity(c=Depends(ctx)):
    return identity_info(c["conn"])


@router.post("/identity/resolve")
async def resolve_identity(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    mode = payload.get("mode")
    return resolve(c["conn"], mode, device_id=c["device_id"], operator=c["operator"],
                   label=payload.get("label") or "", paths=c["paths"])


@router.post("/identity/rotate")
async def rotate_identity(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return rotate_for_copy(c["conn"], device_id=c["device_id"], operator=c["operator"],
                           label=payload.get("label") or "", paths=c["paths"])


@router.get("/integrity")
def integrity(deep: bool = False, c=Depends(ctx)):
    conn = c["conn"]
    problems: list[str] = []
    try:
        run_validators(conn)
    except InvariantError as exc:
        problems = str(exc).split("：", 1)[-1].split("；")
    attachments = attachment_svc.verify(conn, c["paths"], deep)
    return {
        "ok": not problems and attachments["ok"],
        "problems": problems,
        "attachments": attachments,
        "schema_version": current_version(conn),
        "device_id": get_meta(conn, "device_id"),
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


@stats_router.get("/overview")
def overview(c=Depends(ctx)):
    conn = c["conn"]
    one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    return {
        "conferences": one("SELECT COUNT(*) FROM conference WHERE status='active'"),
        "experts": one("SELECT COUNT(*) FROM expert WHERE is_active=1"),
        "orgs": one("SELECT COUNT(*) FROM org"),
        "participants": one("SELECT COUNT(*) FROM participant WHERE is_void=0"),
        "attachments": one("SELECT COUNT(*) FROM attachment"),
        "events": one("SELECT COUNT(*) FROM change_event"),
        "events_today": conn.execute(
            "SELECT COUNT(*) FROM change_event WHERE substr(recorded_at,1,10)=?", (date.today().isoformat(),)
        ).fetchone()[0],
        "last_event_at": one("SELECT COALESCE(MAX(recorded_at),'') FROM change_event"),
        "identity": identity_info(conn),
    }
