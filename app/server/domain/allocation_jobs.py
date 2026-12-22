"""P5 全局智能分房后台作业：网页保持响应、真实进度、安全取消。

取消只丢弃本次计算结果，不写正式住宿数据；正式写入仍由 apply_run 显式确认。
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from ..core.ids import uuid7
from ..db import connect
from . import lodging_allocation

_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def start(paths, conference_id: str, payload: dict, *, operator: str, device_id: str) -> dict:
    job_id = uuid7()
    job = {
        "job_id": job_id, "conference_id": conference_id, "status": "queued",
        "created_at": _now(), "started_at": None, "finished_at": None,
        "stages": [], "percent": 0, "result": None, "run_id": None, "error": None,
        "cancel_requested": False, "operator": operator, "scope": payload.get("scope") or "all",
        "params": payload.get("params") or {}, "selected": payload.get("selected") or [],
        "layer_time_limit": (payload.get("params") or {}).get("layer_time_limit")
                            or (payload.get("params") or {}).get("time_limit"),
        "cancel_note": None, "cancel_requested_at": None,
    }
    with _LOCK:
        _JOBS[job_id] = job
    thread = threading.Thread(target=_run, args=(job_id, paths, conference_id, payload, operator, device_id),
                              daemon=True, name="allocation-" + job_id[:8])
    thread.start()
    return snapshot(job_id)


def snapshot(job_id: str) -> dict:
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise LookupError("分房计算任务不存在")
        copy = {**job, "stages": list(job["stages"]), "result": job["result"]}
    if copy.get("started_at"):
        end = copy.get("finished_at") or _now()
        try:
            elapsed = (datetime.fromisoformat(end.replace("Z", "+00:00"))
                       - datetime.fromisoformat(copy["started_at"].replace("Z", "+00:00"))).total_seconds()
        except Exception:  # noqa: BLE001
            elapsed = 0
        copy["elapsed_seconds"] = round(elapsed, 1)
    return copy


def cancel(job_id: str) -> dict:
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise LookupError("分房计算任务不存在")
        if job["status"] in ("done", "error", "cancelled"):
            return {**job, "changed": False}
        job["cancel_requested"] = True
        job["cancel_requested_at"] = _now()
        job["status"] = "cancelling"
        job["cancel_note"] = ("正在取消：求解器会在下一条可行解或当前求解层超时后停止；"
                              "已算出的结果全部丢弃，不写入任何正式住宿数据")
        job["stages"].append({"at": _now(), "stage": job["cancel_note"],
                              "percent": job.get("percent", 0)})
    return {**snapshot(job_id), "changed": True}


def _run(job_id: str, paths, conference_id: str, payload: dict, operator: str, device_id: str) -> None:
    with _LOCK:
        job = _JOBS[job_id]
        job["status"] = "running"
        job["started_at"] = _now()
    conn = connect(paths.db)

    def progress(stage: dict) -> None:
        with _LOCK:
            job = _JOBS.get(job_id)
            if not job:
                return
            job["percent"] = max(job.get("percent", 0), int(stage.get("percent") or 0))
            job["stages"].append({"at": _now(), **stage})
            if len(job["stages"]) > 80:
                job["stages"] = job["stages"][-80:]

    def cancelled() -> bool:
        with _LOCK:
            job = _JOBS.get(job_id)
            return bool(job and job.get("cancel_requested"))

    try:
        result = lodging_allocation.preview(
            conn, paths, conference_id, scope=payload.get("scope") or "all",
            selected=payload.get("selected") or [], params=payload.get("params") or {},
            device_id=device_id, operator=operator, progress=progress, cancel_check=cancelled)
        with _LOCK:
            job = _JOBS[job_id]
            if job.get("cancel_requested"):
                job["status"] = "cancelled"
                job["finished_at"] = _now()
                job["percent"] = job.get("percent", 0)
                job["stages"].append({"at": _now(), "stage": "已取消：结果已丢弃，未写入任何正式住宿数据",
                                      "percent": job.get("percent", 0)})
                return
            job["status"] = "done"
            job["finished_at"] = _now()
            job["percent"] = 100
            job["result"] = result
            job["run_id"] = result.get("run_id")
            job["stages"].append({"at": _now(), "stage": "计算完成，等待人工确认后写入", "percent": 100})
    except lodging_allocation.AllocationCancelled:
        with _LOCK:
            job = _JOBS.get(job_id)
            job["status"] = "cancelled"
            job["finished_at"] = _now()
            job["stages"].append({"at": _now(), "stage": "已取消：结果已丢弃，未写入任何正式住宿数据",
                                  "percent": job.get("percent", 0)})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            job = _JOBS.get(job_id)
            job["status"] = "error"
            job["finished_at"] = _now()
            job["error"] = str(exc)
            job["stages"].append({"at": _now(), "stage": "计算失败：" + str(exc), "percent": job.get("percent", 0)})
    finally:
        conn.close()