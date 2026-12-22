"""专家合并 / 拆分接口（P2）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import merges as svc
from .deps import audit, body, ctx

router = APIRouter(prefix="/api/experts", tags=["expert"])


@router.get("/merges/list")
def list_merges(active_only: bool = True, c=Depends(ctx)):
    return {"items": svc.list_merges(c["conn"], active_only)}


@router.get("/merge-preview")
def merge_preview(source_id: str, target_id: str, c=Depends(ctx)):
    return svc.preview(c["conn"], source_id, target_id)


@router.post("/merge")
async def merge(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.merge(c["conn"], c["paths"], payload.get("source_id"), payload.get("target_id"),
                     device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


@router.post("/merges/{merge_id}/split")
async def split(merge_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.split(c["conn"], c["paths"], merge_id, device_id=c["device_id"],
                     operator=c["operator"], audit=audit(payload))
