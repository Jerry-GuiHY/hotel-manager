"""永久单位数据库接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import orgs as svc
from .deps import audit, body, ctx

router = APIRouter(prefix="/api/orgs", tags=["org"])
dept_router = APIRouter(prefix="/api/depts", tags=["org"])


@router.get("")
def list_orgs(province: str = "", q: str = "", c=Depends(ctx)):
    return {"items": svc.list_all(c["conn"], province, q), "provinces": svc.provinces(c["conn"])}


@router.get("/provinces")
def provinces(c=Depends(ctx)):
    return {"items": svc.provinces(c["conn"])}


@router.post("")
async def create_org(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.create(c["conn"], payload, device_id=c["device_id"], operator=c["operator"])


@router.get("/{org_id}")
def org_detail(org_id: str, c=Depends(ctx)):
    return svc.detail(c["conn"], org_id)


@router.patch("/{org_id}")
async def update_org(org_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.update(c["conn"], org_id, payload, device_id=c["device_id"], operator=c["operator"],
                      audit=audit(payload))


@router.post("/{org_id}/aliases")
async def add_alias(org_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.add_alias(c["conn"], org_id, payload.get("alias"), source=payload.get("source"),
                         confirm=bool(payload.get("confirm")), device_id=c["device_id"],
                         operator=c["operator"], audit=audit(payload))


@router.post("/{org_id}/depts")
async def create_dept(org_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.create_dept(c["conn"], org_id, payload.get("name"), payload.get("aliases") or [],
                           device_id=c["device_id"], operator=c["operator"])


@dept_router.patch("/{dept_id}")
async def update_dept(dept_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return svc.update_dept(c["conn"], dept_id, payload, device_id=c["device_id"], operator=c["operator"],
                           audit=audit(payload))
