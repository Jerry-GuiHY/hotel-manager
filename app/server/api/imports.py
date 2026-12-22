"""Excel 增量导入与字段映射接口。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, UploadFile, Request

from ..core.ids import uuid7
from ..db import now_iso
from ..domain import imports as svc
from .deps import audit, body, ctx

router = APIRouter(tags=["import"])


def _batch(conn, paths, batch_id):
    batch = conn.execute("SELECT * FROM import_batch WHERE batch_id=?", (batch_id,)).fetchone()
    if not batch:
        raise LookupError("导入批次不存在")
    data = dict(batch)
    data["abs_path"] = str((paths.data / batch["rel_path"]).resolve())
    return data


@router.post("/api/imports")
async def upload(file: UploadFile = File(...), conference_id: str = Form(...), c=Depends(ctx)):
    data = await file.read()
    return svc.save_batch(c["conn"], c["paths"], conference_id, file.filename or "名单.xlsx", data, c["operator"])


@router.get("/api/imports")
def list_batches(conference_id: str = "", c=Depends(ctx)):
    items = svc.list_batches(c["conn"], conference_id or None)
    return {"items": [dict(i) for i in items]}


@router.get("/api/imports/{batch_id}")
def batch_detail(batch_id: str, c=Depends(ctx)):
    return svc.batch_rows(c["conn"], batch_id)


@router.get("/api/imports/{batch_id}/headers")
def headers(batch_id: str, sheet: str = "Sheet1", header_row: int = 1, c=Depends(ctx)):
    batch = _batch(c["conn"], c["paths"], batch_id)
    _, rows = svc._read_rows(Path(batch["abs_path"]), sheet, header_row)
    cols = list(rows[0]["values"].keys()) if rows else []
    return {"sheet": sheet, "header_row": header_row, "headers": cols}


@router.post("/api/imports/{batch_id}/preview")
async def preview(batch_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    batch = _batch(c["conn"], c["paths"], batch_id)
    mapping = payload.get("mapping") or {}
    if not mapping.get("name"):
        raise ValueError("必须映射姓名列")
    result = svc.preview(c["conn"], batch, payload.get("sheet") or "Sheet1",
                         int(payload.get("header_row") or 1), mapping)
    c["conn"].execute("UPDATE import_batch SET sheet=?, header_row=?, mapping_json=? WHERE batch_id=?",
                      (payload.get("sheet"), int(payload.get("header_row") or 1),
                       json.dumps(mapping, ensure_ascii=False), batch_id))
    c["conn"].commit()
    return result


@router.post("/api/imports/{batch_id}/commit")
async def commit(batch_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    batch = _batch(c["conn"], c["paths"], batch_id)
    result = svc.commit(
        c["conn"], c["paths"], batch,
        sheet=payload.get("sheet") or batch.get("sheet") or "Sheet1",
        header_row=int(payload.get("header_row") or batch.get("header_row") or 1),
        mapping=payload.get("mapping") or json.loads(batch.get("mapping_json") or "{}"),
        rows=payload.get("rows") or [],
        device_id=c["device_id"], operator=c["operator"], audit=audit(payload),
    )
    return result


@router.get("/api/import-mappings")
def list_mappings(conference_id: str = "", c=Depends(ctx)):
    rows = c["conn"].execute(
        "SELECT * FROM import_mapping WHERE conference_id IS NULL OR conference_id=? ORDER BY updated_at DESC",
        (conference_id or "",),
    ).fetchall()
    return {"items": [{**dict(r), "mapping": json.loads(r["mapping_json"])} for r in rows]}


@router.post("/api/import-mappings")
async def save_mapping(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    name = str(payload.get("name") or "").strip()
    mapping = payload.get("mapping") or {}
    if not name or not mapping:
        raise ValueError("模板名称与映射不能为空")
    mid = uuid7()
    c["conn"].execute(
        """INSERT INTO import_mapping (mapping_id, name, conference_id, mapping_json, created_by, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?)""",
        (mid, name, payload.get("conference_id") or None, json.dumps(mapping, ensure_ascii=False),
         c["operator"], now_iso(), now_iso()),
    )
    c["conn"].commit()
    return {"mapping_id": mid, "name": name, "mapping": mapping}


@router.delete("/api/import-mappings/{mapping_id}")
def delete_mapping(mapping_id: str, c=Depends(ctx)):
    c["conn"].execute("DELETE FROM import_mapping WHERE mapping_id=?", (mapping_id,))
    c["conn"].commit()
    return {"ok": True}
