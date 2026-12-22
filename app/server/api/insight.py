"""P7 会议总览：按省份/单位分组统计、统计下钻与人员快速定位。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import participants as svc
from .deps import ctx

router = APIRouter(prefix="/api", tags=["insight"])


@router.get("/conferences/{conference_id}/insight/overview")
def overview(conference_id: str, c=Depends(ctx)):
    return svc.insight_overview(c["conn"], conference_id)


@router.get("/conferences/{conference_id}/insight/drill")
def drill(conference_id: str, metric: str, province: str = "", org: str = "", c=Depends(ctx)):
    return svc.insight_drill(c["conn"], conference_id, metric=metric, province=province, org=org)
