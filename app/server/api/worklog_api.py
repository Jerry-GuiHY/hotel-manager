"""P5 工作汇报接口与备份管理接口。"""

from __future__ import annotations

import json
import shutil

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from ..core import backups as backup_svc
from ..core import settings as app_settings
from ..domain import worklog
from .deps import audit, body, ctx

router = APIRouter(prefix="/api", tags=["worklog"])


@router.get("/conferences/{conference_id}/worklog")
def worklog_view(conference_id: str, from_at: str = "", to_at: str = "", c=Depends(ctx)):
    return worklog.build(c["conn"], conference_id, from_at=from_at, to_at=to_at)


@router.post("/conferences/{conference_id}/worklog/export")
async def worklog_export(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return worklog.export(c["conn"], c["paths"], conference_id,
                          from_at=payload.get("from_at") or "", to_at=payload.get("to_at") or "",
                          operator=c["operator"], fmt=payload.get("format") or "xlsx",
                          title=payload.get("title") or "工作汇报")


backup_router = APIRouter(prefix="/api", tags=["backup"])


@backup_router.get("/backups")
def backup_list(c=Depends(ctx)):
    items = backup_svc.list_backups(c["conn"], c["paths"])
    settings = app_settings.get(c["conn"], "backup") or {}
    return {"items": items, "keep_auto": settings.get("keep_auto", 30),
            "auto_count": sum(1 for i in items if i["kind"] == "auto")}


@backup_router.post("/backups")
async def backup_create(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    reason = str(payload.get("reason") or "手动完整备份").strip()
    result = backup_svc.create_backup(c["conn"], c["paths"], kind="manual", reason=reason,
                                      operator=c["operator"], note=payload.get("note"))
    return result


@backup_router.post("/backups/scan")
def backup_scan(c=Depends(ctx)):
    return backup_svc.scan_legacy_backups(c["conn"], c["paths"], operator=c["operator"])


@backup_router.post("/backups/{backup_id}/verify")
def backup_verify(backup_id: str, c=Depends(ctx)):
    return backup_svc.verify_backup(c["conn"], c["paths"], backup_id)


@backup_router.get("/backups/{backup_id}/compatibility")
def backup_compatibility(backup_id: str, c=Depends(ctx)):
    return backup_svc.compatibility_report(c["conn"], c["paths"], backup_id)


@backup_router.post("/backups/{backup_id}/restore")
async def backup_restore(backup_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    if not bool(payload.get("confirmed")):
        raise ValueError("灾难恢复必须明确确认")
    result = backup_svc.restore_backup(c["conn"], c["paths"], backup_id, operator=c["operator"],
                                       reason=str(payload.get("reason") or "").strip(),
                                       allow_data_loss=bool(payload.get("allow_data_loss")))
    return result


@backup_router.put("/backups/settings")
async def backup_settings(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    keep = int(payload.get("keep_auto") or 30)
    if keep < 1 or keep > 365:
        raise ValueError("自动备份保留数量应在 1–365 之间")
    app_settings.set_value(c["conn"], "backup", {"keep_auto": keep},
                           device_id=c["device_id"], operator=c["operator"],
                           description=f"修改自动备份保留数量为 {keep}")
    return {"ok": True, "keep_auto": keep}


@backup_router.get("/backups/{backup_id}/download")
def backup_download(backup_id: str, c=Depends(ctx)):
    row = c["conn"].execute("SELECT * FROM backup_record WHERE backup_id=?", (backup_id,)).fetchone()
    if not row:
        raise LookupError("备份不存在")
    folder = c["paths"].data / row["path_rel"]
    if not folder.exists():
        raise LookupError("备份文件已不存在")
    target = c["paths"].data / "exports" / ("backup_" + backup_id)
    target.mkdir(parents=True, exist_ok=True)
    archive = shutil.make_archive(str(target), "zip", root_dir=str(folder))
    return FileResponse(archive, filename=backup_id + ".zip", media_type="application/zip")