"""会议管理接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import conferences as svc
from .deps import audit, body, ctx

router = APIRouter(prefix="/api/conferences", tags=["conference"])


@router.get("")
def list_conferences(c=Depends(ctx)):
    return {"items": svc.list_all(c["conn"])}


@router.post("")
async def create_conference(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.create(c["conn"], payload, device_id=c["device_id"], operator=c["operator"])


@router.get("/{conference_id}")
def conference_detail(conference_id: str, c=Depends(ctx)):
    return svc.detail(c["conn"], conference_id)


@router.patch("/{conference_id}")
async def update_conference(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.update(c["conn"], conference_id, payload, device_id=c["device_id"], operator=c["operator"],
                      audit=audit(payload))


@router.post("/{conference_id}/archive")
async def archive_conference(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.archive(c["conn"], conference_id, device_id=c["device_id"], operator=c["operator"],
                       audit=audit(payload))


@router.post("/{conference_id}/copy-fields")
async def copy_fields(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    source_id = payload.get("source_conference_id")
    if not source_id:
        raise ValueError("请选择要复制的来源会议")
    return svc.copy_fields(c["conn"], conference_id, source_id, device_id=c["device_id"],
                           operator=c["operator"], audit=audit(payload))
