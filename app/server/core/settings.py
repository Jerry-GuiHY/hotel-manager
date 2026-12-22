"""应用设置：作为统一写入通道的首个业务对象类型（P0 自检与后续配置复用）。"""

from __future__ import annotations

import json
import sqlite3

from ..db import now_iso
from .events import register_applier, write_event


def _apply(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    if is_delete or state is None:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (obj_id,))
        return
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (obj_id, json.dumps(state.get("value"), ensure_ascii=False), now_iso()),
    )


register_applier("app_setting", _apply)


def get(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except Exception:  # noqa: BLE001
        return default


def set_value(
    conn,
    key: str,
    value,
    *,
    device_id: str,
    operator: str | None = None,
    description: str | None = None,
    source_type: str = "系统设置",
    event_type: str = "setting_update",
) -> dict:
    return write_event(
        conn,
        event_type=event_type,
        category="settings",
        mutations=[{"obj_type": "app_setting", "obj_id": key, "state": {"value": value}}],
        operator=operator,
        device_id=device_id,
        source_type=source_type,
        description=description,
    )
