"""P5 智能分房异步作业接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..domain import allocation_jobs
from .deps import body, ctx

router = APIRouter(prefix="/api", tags=["allocation-jobs"])


@router.post("/conferences/{conference_id}/lodging/allocation/jobs")
async def start_job(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return allocation_jobs.start(c["paths"], conference_id, payload, operator=c["operator"],
                                 device_id=c["device_id"])


@router.get("/allocation/jobs/{job_id}")
def job_status(job_id: str):
    return allocation_jobs.snapshot(job_id)


@router.post("/allocation/jobs/{job_id}/cancel")
def job_cancel(job_id: str):
    return allocation_jobs.cancel(job_id)