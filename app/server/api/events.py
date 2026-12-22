"""全局动态事件中心接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import events as svc
from .deps import ctx

router = APIRouter(prefix="/api/events", tags=["event"])


@router.get("")
def list_events(request: Request, page: int = 1, page_size: int = 30, c=Depends(ctx)):
    filters = {key: request.query_params.get(key) for key in
               ("conference_id", "event_type", "category", "reason_type", "source_type", "operator",
                "from", "to", "q", "object_type", "object_id", "field_key")}
    return svc.list_events(c["conn"], {k: v for k, v in filters.items() if v}, page, page_size)


@router.get("/types")
def event_types(c=Depends(ctx)):
    return {"items": svc.event_types(c["conn"])}


@router.get("/{event_id}")
def event_detail(event_id: str, c=Depends(ctx)):
    return svc.event_detail(c["conn"], event_id)
