"""自定义字段接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import fields as svc
from .deps import audit, body, ctx

router = APIRouter(prefix="/api/fields", tags=["field"])


@router.get("")
def list_fields(scope: str = "expert", conference_id: str | None = None, include_inactive: bool = False,
                conference_only: bool = False, c=Depends(ctx)):
    return {"items": svc.list_fields(c["conn"], scope, conference_id, include_inactive, conference_only)}


@router.post("")
async def create_field(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.create(c["conn"], payload, device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


@router.patch("/{field_id}")
async def update_field(field_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.update(c["conn"], field_id, payload, device_id=c["device_id"], operator=c["operator"],
                      audit=audit(payload))


@router.post("/{field_id}/deactivate")
async def deactivate_field(field_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.deactivate(c["conn"], field_id, device_id=c["device_id"], operator=c["operator"],
                          audit=audit(payload))
