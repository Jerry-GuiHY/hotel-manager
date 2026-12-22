"""P6 数据包交换、导入预览、冲突处理中心与交换记录接口。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from ..core.labels import dictionary
from ..db import now_iso
from ..domain import sync_commit, sync_conflicts, sync_export, sync_import, sync_meta
from .deps import body, ctx

router = APIRouter(prefix="/api", tags=["packages"])

TYPE_LABELS = {"full": "完整备份包", "meeting": "单次会议包", "incremental": "增量变更包"}


@router.get("/system/labels")
def labels():
    return dictionary()


@router.get("/packages/instance")
def package_instance(c=Depends(ctx)):
    info = sync_meta.instance_info(c["conn"])
    return {**info, "peers": sync_meta.peers(c["conn"])}


@router.put("/packages/instance/label")
async def set_instance_label(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    label = str(payload.get("label") or "").strip()
    if not label:
        raise ValueError("实例名称不能为空")
    sync_meta.set_label(c["conn"], label)
    return {"ok": True, "instance": sync_meta.instance_info(c["conn"])}


@router.post("/packages/scope-preview")
async def scope_preview(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return sync_export.scope_preview(
        c["conn"], c["paths"], package_type=payload.get("package_type") or "meeting",
        conference_ids=payload.get("conference_ids") or [],
        allow_contact=bool(payload.get("allow_contact", False)),
        include_raw=bool(payload.get("include_raw", False)),
        include_attachments=bool(payload.get("include_attachments", False)),
        include_history=bool(payload.get("include_history", True)),
        include_templates=bool(payload.get("include_templates", False)),
        selected_attachment_ids=payload.get("selected_attachment_ids") or [])


@router.post("/packages/export")
async def export_package(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    package_type = payload.get("package_type") or "meeting"
    password = str(payload.get("password") or "")
    if not password:
        raise ValueError("数据包必须设置密码（默认加密）")
    result = sync_export.export_package(
        c["conn"], c["paths"], package_type=package_type,
        conference_ids=payload.get("conference_ids") or [], password=password,
        allow_contact=bool(payload.get("allow_contact", False)),
        include_raw=bool(payload.get("include_raw", False)),
        include_attachments=bool(payload.get("include_attachments", False)),
        include_history=bool(payload.get("include_history", True)),
        include_templates=bool(payload.get("include_templates", False)),
        selected_attachment_ids=payload.get("selected_attachment_ids") or [],
        since_seq=int(payload.get("since_seq") or 0), operator=c["operator"],
        source_label=payload.get("source_label") or "", note=payload.get("note") or "")
    return result


@router.get("/packages")
def list_packages(limit: int = 100, c=Depends(ctx)):
    return sync_conflicts.list_exchanges(c["conn"], limit=limit)


@router.get("/packages/{package_id}/download")
def download_package(package_id: str, c=Depends(ctx)):
    row = c["conn"].execute("SELECT * FROM sync_package WHERE package_id=?", (package_id,)).fetchone()
    if not row or not row["file_name"]:
        raise LookupError("数据包不存在")
    path = c["paths"].packages / row["file_name"]
    if not path.is_file():
        raise LookupError("数据包文件已被移动或清理")
    return FileResponse(str(path), filename=row["file_name"], media_type="application/octet-stream")


@router.post("/packages/inspect")
async def inspect_package(file: UploadFile = File(...), c=Depends(ctx)):
    saved = await _save_upload(c, file)
    try:
        envelope = sync_import.container.read_envelope(saved)
    except Exception:
        saved.unlink(missing_ok=True)
        raise
    return {"file": saved.name, "envelope": {
        "package_id": envelope["package_id"], "package_type": envelope["package_type"],
        "type_label": TYPE_LABELS.get(envelope["package_type"]),
        "format_version": envelope.get("format_version"), "app_version": envelope.get("app_version"),
        "schema_version": envelope.get("schema_version"), "created_at": envelope.get("created_at"),
        "source_instance": envelope.get("source_instance"), "source_label": envelope.get("source_label"),
        "conference_ids": envelope.get("conference_ids") or [], "counts": envelope.get("counts") or {},
        "scope": envelope.get("scope") or {}, "base": envelope.get("base") or {},
        "attachment_scope": envelope.get("attachment_scope") or {},
        "encryption": (envelope.get("encryption") or {}).get("algorithm"),
        "size": saved.stat().st_size}}


@router.post("/packages/preview")
async def preview_package(file: UploadFile = File(...), password: str = Form(...), options: str = Form("{}"),
                          c=Depends(ctx)):
    import json
    saved = await _save_upload(c, file)
    opts = json.loads(options or "{}")
    if not password:
        raise ValueError("请输入数据包密码")
    try:
        plan = sync_import.preview(c["conn"], c["paths"], saved, password, operator=c["operator"],
                                   device_id=c["device_id"], options=opts)
    except Exception:
        saved.unlink(missing_ok=True)
        raise
    plan.pop("file_path", None)
    return plan


@router.post("/packages/commit")
async def commit_package(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    plan_id = str(payload.get("plan_id") or "")
    if not plan_id:
        raise ValueError("缺少导入预览编号")
    return sync_commit.commit(c["conn"], c["paths"], plan_id, password=str(payload.get("password") or ""),
                              operator=c["operator"], device_id=c["device_id"],
                              confirm=bool(payload.get("confirm")))


async def _save_upload(c, file: UploadFile) -> Path:
    folder = c["paths"].packages / "_upload"
    folder.mkdir(parents=True, exist_ok=True)
    name = Path(file.filename or "package.conference").name
    if not name.lower().endswith(".conference"):
        name = name + ".conference"
    target = folder / (now_iso().replace(":", "").replace("-", "") + "_" + name)
    limit = 1024 * 1024 * 1024
    written = 0
    with target.open("wb") as fh:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > limit:
                fh.close()
                target.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail="数据包超过 1 GB 上限，已拒绝接收")
            fh.write(chunk)
    if written == 0:
        target.unlink(missing_ok=True)
        raise ValueError("上传的数据包为空")
    return target


@router.get("/conflicts")
def list_conflicts(conference_id: str = "", status: str = "open", package_id: str = "", c=Depends(ctx)):
    return sync_conflicts.list_conflicts(c["conn"], conference_id=conference_id or None,
                                         status=status or None, package_id=package_id or None)


@router.post("/conflicts/{conflict_id}/resolve")
async def resolve_conflict(conflict_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return sync_conflicts.resolve(c["conn"], conflict_id, payload.get("action") or "",
                                  note=str(payload.get("note") or ""), operator=c["operator"],
                                  device_id=c["device_id"], new_value=payload.get("new_value"))


@router.get("/conflicts/summary")
def conflict_summary(conference_id: str = "", c=Depends(ctx)):
    return sync_conflicts.open_count(c["conn"], conference_id or None)
