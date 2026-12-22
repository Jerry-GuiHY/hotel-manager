"""会议人员接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import participants as svc
from .deps import audit, body, ctx

router = APIRouter(tags=["participant"])


@router.get("/api/conferences/{conference_id}/participants")
def list_participants(conference_id: str, c=Depends(ctx)):
    return {"items": svc.list_for_conference(c["conn"], conference_id)}


@router.post("/api/conferences/{conference_id}/participants")
async def add_participant(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    if payload.get("manual"):
        return svc.create_manual(c["conn"], conference_id, payload.get("data") or payload,
                                 device_id=c["device_id"], operator=c["operator"],
                                 expert_mode=payload.get("expert_mode") or "none")
    expert_id = payload.get("expert_id")
    if not expert_id:
        raise ValueError("请选择专家")
    return svc.create_from_expert(c["conn"], conference_id, expert_id, payload.get("overrides") or {},
                                  device_id=c["device_id"], operator=c["operator"])


@router.get("/api/participants/overview")
def overview(request: Request, group_by: str = "province", sort: str = "province", order: str = "asc",
             c=Depends(ctx)):
    keys = ("conference_id", "q", "province", "org_id", "dept_id", "title", "level", "gender",
            "attendance_status", "lodging_status", "needs_verification", "has_note")
    filters = {k: request.query_params.get(k) for k in keys}
    return svc.overview(c["conn"], {k: v for k, v in filters.items() if v}, group_by, sort, order)


@router.post("/api/participants/batch-preview")
async def batch_preview(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.batch_preview(c["conn"], payload.get("ids") or [], payload.get("changes") or {})


@router.post("/api/participants/batch-update")
async def batch_update(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.batch_update(c["conn"], payload.get("ids") or [], payload.get("changes") or {},
                            audit=audit(payload), device_id=c["device_id"], operator=c["operator"],
                            sync_to_expert=bool(payload.get("sync_to_expert")), paths=c["paths"])


@router.get("/api/participants/{participant_id}")
def participant_detail(participant_id: str, c=Depends(ctx)):
    return svc.detail(c["conn"], participant_id)


@router.patch("/api/participants/{participant_id}")
async def update_participant(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    sync = bool(payload.pop("sync_to_expert", False))
    changes = payload.get("changes") if isinstance(payload.get("changes"), dict) else payload
    return svc.update(c["conn"], participant_id, changes, sync_to_expert=sync, device_id=c["device_id"],
                      operator=c["operator"], audit=audit(payload))


@router.post("/api/participants/{participant_id}/void")
async def void_participant(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.void(c["conn"], participant_id, device_id=c["device_id"], operator=c["operator"],
                    audit=audit(payload))
