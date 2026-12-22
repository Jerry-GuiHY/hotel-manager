"""API 公共依赖：连接、操作人、审计字段。"""

from __future__ import annotations

from contextlib import closing

from fastapi import Request

from ..core import settings as app_settings
from ..db import connect, get_meta

AUDIT_KEYS = ("reason_type", "reason_text", "requested_by", "source_type", "source_ref", "description")


def ctx(request: Request):
    conn = connect(request.app.state.paths.db)
    try:
        operator = (app_settings.get(conn, "operator") or {}).get("name") or request.app.state.paths.operator.get("name") or ""
        yield {
            "conn": conn,
            "device_id": get_meta(conn, "device_id") or request.app.state.runtime.get("device_id") or "",
            "operator": operator,
            "paths": request.app.state.paths,
        }
    finally:
        conn.close()


def audit(payload: dict) -> dict:
    return {key: (str(payload.get(key)).strip() if payload.get(key) is not None else None) or None for key in AUDIT_KEYS}


def body(payload: dict) -> dict:
    return payload if isinstance(payload, dict) else {}
