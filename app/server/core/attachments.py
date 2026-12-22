"""证据附件管理：受管目录、完整性校验、相对路径（需求补充 5.4）。"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import sqlite3
from pathlib import Path

from ..config import AppPaths
from ..db import now_iso
from .ids import uuid7

ALLOWED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".txt", ".csv", ".zip", ".rar", ".7z",
}
MAX_BYTES = 30 * 1024 * 1024

MIME_FALLBACK = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".bmp": "image/bmp",
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".txt": "text/plain; charset=utf-8", ".csv": "text/csv; charset=utf-8",
}


def _ext_of(filename: str) -> str:
    return Path(filename).suffix.lower()


def save(
    conn: sqlite3.Connection,
    paths: AppPaths,
    *,
    filename: str,
    data: bytes,
    mime: str | None,
    source: str | None,
    created_by: str | None,
) -> dict:
    ext = _ext_of(filename)
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"不支持的文件类型：{ext or '无扩展名'}")
    if not data:
        raise ValueError("文件为空")
    if len(data) > MAX_BYTES:
        raise ValueError(f"文件超过 {MAX_BYTES // 1024 // 1024} MB 限制")

    digest = hashlib.sha256(data).hexdigest()
    rel_path = f"attachments/{digest[:2]}/{digest}{ext}"
    target = paths.data / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)

    attachment_id = uuid7()
    conn.execute(
        """INSERT INTO attachment
           (attachment_id, sha256, original_name, mime, size, rel_path, source, created_at, created_by)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            attachment_id, digest, Path(filename).name,
            mime or MIME_FALLBACK.get(ext) or mimetypes.guess_type(filename)[0] or "application/octet-stream",
            len(data), rel_path, source, now_iso(), created_by,
        ),
    )
    return {
        "attachment_id": attachment_id,
        "sha256": digest,
        "original_name": Path(filename).name,
        "mime": mime or MIME_FALLBACK.get(ext),
        "size": len(data),
        "rel_path": rel_path,
    }


def absolute_path(paths: AppPaths, rel_path: str) -> Path:
    candidate = (paths.data / rel_path).resolve()
    if not candidate.is_relative_to(paths.data.resolve()):
        raise ValueError("附件路径越界")
    return candidate


def verify(conn: sqlite3.Connection, paths: AppPaths, deep: bool = False) -> dict:
    missing: list[str] = []
    size_mismatch: list[str] = []
    hash_mismatch: list[str] = []
    rows = conn.execute("SELECT attachment_id, rel_path, size, sha256, original_name FROM attachment").fetchall()
    for row in rows:
        try:
            path = absolute_path(paths, row["rel_path"])
        except ValueError:
            missing.append(f"{row['attachment_id']}（路径非法）")
            continue
        if not path.is_file():
            missing.append(f"{row['original_name']}（{row['rel_path']}）")
            continue
        if path.stat().st_size != row["size"]:
            size_mismatch.append(row["original_name"])
            continue
        if deep:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != row["sha256"]:
                hash_mismatch.append(row["original_name"])
    return {
        "total": len(rows),
        "missing": missing,
        "size_mismatch": size_mismatch,
        "hash_mismatch": hash_mismatch,
        "ok": not (missing or size_mismatch or hash_mismatch),
    }
