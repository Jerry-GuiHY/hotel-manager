"""P5 历史时点与状态恢复接口。"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request

from ..domain import history
from .deps import audit, body, ctx

router = APIRouter(prefix="/api", tags=["history"])


@router.get("/conferences/{conference_id}/history/at")
def history_at(conference_id: str, at: str = "", seq: int | None = None, c=Depends(ctx)):
    return history.view(c["conn"], conference_id, at=at or None, seq=seq)


@router.get("/conferences/{conference_id}/history/diff")
def history_diff(conference_id: str, at: str = "", seq: int | None = None, c=Depends(ctx)):
    return history.diff(c["conn"], conference_id, at=at or None, seq=seq)


@router.post("/conferences/{conference_id}/history/restore/preview")
async def restore_preview(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return history.preview_restore(c["conn"], conference_id, at=payload.get("at") or None,
                                   seq=int(payload["seq"]) if payload.get("seq") else None,
                                   operator=c["operator"])


@router.post("/history/restore/{restore_id}/confirm")
async def restore_confirm(restore_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return history.confirm_restore(c["conn"], c["paths"], restore_id,
                                   reason=str(payload.get("reason") or "").strip(),
                                   source_type=str(payload.get("source_type") or "").strip(),
                                   source_ref=payload.get("source_ref"),
                                   confirmed=bool(payload.get("confirmed")),
                                   device_id=c["device_id"], operator=c["operator"],
                                   audit=audit(payload))


@router.get("/conferences/{conference_id}/history/restores")
def restore_list(conference_id: str, c=Depends(ctx)):
    rows = c["conn"].execute(
        """SELECT * FROM history_restore WHERE conference_id=? ORDER BY created_at DESC LIMIT 50""",
        (conference_id,)).fetchall()
    return {"items": [{**dict(r), "diff": json.loads(r["diff_json"] or "null"),
                       "conflicts": json.loads(r["conflict_json"] or "[]")} for r in rows]}