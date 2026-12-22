"""证据附件接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..core import attachments as svc
from .deps import ctx

router = APIRouter(prefix="/api/attachments", tags=["attachment"])
MAX_ATTACHMENT_BYTES = 256 * 1024 * 1024


@router.get("")
def list_attachments(event_id: str = "", c=Depends(ctx)):
    conn = c["conn"]
    if event_id:
        rows = conn.execute(
            """SELECT a.* FROM event_attachment ea JOIN attachment a ON a.attachment_id=ea.attachment_id
               WHERE ea.event_id=?""", (event_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT a.*,
                      (SELECT COUNT(*) FROM event_attachment ea WHERE ea.attachment_id=a.attachment_id) AS event_count
               FROM attachment a ORDER BY a.created_at DESC LIMIT 200"""
        ).fetchall()
    return {"items": [dict(row) for row in rows]}


@router.post("")
async def upload(file: UploadFile = File(...), event_id: str = Form(""), source: str = Form("界面录入"),
                 c=Depends(ctx)):
    data = await file.read()
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=413, detail="单个附件超过 256 MB 上限，已拒绝保存")
    if not data:
        raise HTTPException(status_code=400, detail="附件为空，不能保存")
    saved = svc.save(c["conn"], c["paths"], filename=file.filename or "未命名",
                     data=data, mime=file.content_type, source=source, created_by=c["operator"])
    if event_id:
        c["conn"].execute(
            "INSERT OR IGNORE INTO event_attachment (event_id, attachment_id, note) VALUES (?,?,NULL)",
            (event_id, saved["attachment_id"]),
        )
        saved["event_id"] = event_id
    return saved


@router.post("/link")
async def link(payload: dict, c=Depends(ctx)):
    attachment_id = payload.get("attachment_id")
    event_id = payload.get("event_id")
    if not attachment_id or not event_id:
        raise ValueError("附件和事件均不能为空")
    if not c["conn"].execute("SELECT 1 FROM attachment WHERE attachment_id=?", (attachment_id,)).fetchone():
        raise LookupError("附件不存在")
    if not c["conn"].execute("SELECT 1 FROM change_event WHERE event_id=?", (event_id,)).fetchone():
        raise LookupError("事件不存在")
    with c["conn"]:
        c["conn"].execute(
            "INSERT OR IGNORE INTO event_attachment (event_id, attachment_id, note) VALUES (?,?,NULL)",
            (event_id, attachment_id),
        )
    return {"ok": True}


@router.get("/{attachment_id}")
def attachment_detail(attachment_id: str, c=Depends(ctx)):
    row = c["conn"].execute("SELECT * FROM attachment WHERE attachment_id=?", (attachment_id,)).fetchone()
    if not row:
        raise LookupError("附件不存在")
    return dict(row)


@router.get("/{attachment_id}/file")
def attachment_file(attachment_id: str, c=Depends(ctx)):
    row = c["conn"].execute("SELECT * FROM attachment WHERE attachment_id=?", (attachment_id,)).fetchone()
    if not row:
        raise LookupError("附件不存在")
    path = svc.absolute_path(c["paths"], row["rel_path"])
    if not path.is_file():
        raise LookupError("附件文件缺失，请运行附件完整性校验")
    return FileResponse(path, media_type=row["mime"], filename=row["original_name"])


@router.post("/verify")
def verify(deep: bool = False, c=Depends(ctx)):
    return svc.verify(c["conn"], c["paths"], deep)
