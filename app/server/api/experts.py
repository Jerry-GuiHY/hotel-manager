"""永久专家数据库接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import experts as svc
from .deps import audit, body, ctx

router = APIRouter(prefix="/api/experts", tags=["expert"])


@router.get("")
def list_experts(q: str = "", province: str = "", org_id: str = "", include_inactive: bool = False,
                 c=Depends(ctx)):
    return {"items": svc.list_all(c["conn"], q, province, org_id, include_inactive)}


@router.post("")
async def create_expert(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.create(c["conn"], payload, device_id=c["device_id"], operator=c["operator"])


@router.get("/duplicates")
def duplicates(c=Depends(ctx)):
    return {"groups": svc.duplicate_groups(c["conn"])}


@router.post("/identity-pair")
async def decide_pair(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.decide_pair(c["conn"], payload.get("a_expert_id"), payload.get("b_expert_id"),
                           payload.get("decision"), device_id=c["device_id"], operator=c["operator"],
                           audit=audit(payload))


@router.get("/{expert_id}")
def expert_detail(expert_id: str, c=Depends(ctx)):
    return svc.detail(c["conn"], expert_id)


@router.patch("/{expert_id}")
async def update_expert(expert_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.update(c["conn"], expert_id, payload, device_id=c["device_id"], operator=c["operator"],
                      audit=audit(payload))


@router.post("/{expert_id}/deactivate")
async def deactivate_expert(expert_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.deactivate(c["conn"], expert_id, device_id=c["device_id"], operator=c["operator"],
                          audit=audit(payload))
