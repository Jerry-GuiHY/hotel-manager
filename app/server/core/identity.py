"""设备/实例身份：完整迁移与复制协作的区分（需求补充 P1 5.1）。

- 完整迁移：保留原设备身份；
- 复制协作：生成新的设备标识，历史事件中的原始设备标识不改；
- 新事件始终按当前 device_id 记录来源。
"""

from __future__ import annotations

import hashlib
import socket
import sqlite3
import winreg

from ..config import AppPaths
from ..db import get_meta, now_iso, set_meta
from .events import register_applier, write_event
from .ids import new_device_id


def machine_key() -> str:
    """机器指纹：仅用于判断"数据目录是否被搬到另一台电脑"，不含路径，改名换盘不触发。"""
    guid = ""
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        )
        try:
            guid = str(winreg.QueryValueEx(key, "MachineGuid")[0])
        finally:
            key.Close()
    except OSError:
        guid = ""
    raw = f"{guid}|{socket.gethostname()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _apply(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    if is_delete or state is None:
        return
    conn.execute(
        """INSERT INTO device_identity
           (device_id, label, machine_key, program_root, origin_device_id, pending_change, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(device_id) DO UPDATE SET
             label=excluded.label, machine_key=excluded.machine_key, program_root=excluded.program_root,
             origin_device_id=excluded.origin_device_id, pending_change=excluded.pending_change,
             updated_at=excluded.updated_at""",
        (
            obj_id, state.get("label"), state.get("machine_key"), state.get("program_root"),
            state.get("origin_device_id"), int(state.get("pending_change") or 0),
            now_iso(), now_iso(),
        ),
    )
    if state.get("is_current"):
        set_meta(conn, "device_id", obj_id)


register_applier("device", _apply)


def _row(conn: sqlite3.Connection, device_id: str):
    return conn.execute("SELECT * FROM device_identity WHERE device_id = ?", (device_id,)).fetchone()


def ensure_identity(conn: sqlite3.Connection, paths: AppPaths, operator: str | None = None) -> dict:
    """启动时调用：首次生成身份；检测到换机器时标记待确认（不擅自改 ID）。"""
    device_id = get_meta(conn, "device_id")
    current_key = machine_key()
    if not device_id:
        device_id = new_device_id()
        set_meta(conn, "device_id", device_id)
        write_event(
            conn,
            event_type="device_created",
            category="identity",
            mutations=[{
                "obj_type": "device",
                "obj_id": device_id,
                "state": {
                    "label": "",
                    "machine_key": current_key,
                    "program_root": str(paths.root),
                    "origin_device_id": None,
                    "pending_change": 0,
                    "is_current": True,
                },
            }],
            device_id=device_id,
            operator=operator,
            source_type="系统初始化",
            description="创建本实例设备标识",
        )
        return identity_info(conn)

    row = _row(conn, device_id)
    if row is None:
        write_event(
            conn,
            event_type="device_registered",
            category="identity",
            mutations=[{
                "obj_type": "device",
                "obj_id": device_id,
                "state": {
                    "label": "",
                    "machine_key": current_key,
                    "program_root": str(paths.root),
                    "origin_device_id": None,
                    "pending_change": 0,
                    "is_current": True,
                },
            }],
            device_id=device_id,
            operator=operator,
            source_type="系统初始化",
            description="补登记本实例设备标识",
        )
        return identity_info(conn)

    if row["machine_key"] and row["machine_key"] != current_key and not row["pending_change"]:
        write_event(
            conn,
            event_type="device_relocated",
            category="identity",
            mutations=[{
                "obj_type": "device",
                "obj_id": device_id,
                "state": {
                    "label": row["label"] or "",
                    "machine_key": row["machine_key"],
                    "program_root": str(paths.root),
                    "origin_device_id": row["origin_device_id"],
                    "pending_change": 1,
                    "is_current": True,
                },
            }],
            device_id=device_id,
            operator=operator,
            source_type="系统检测",
            description="检测到数据目录位于新的电脑，等待确认是完整迁移还是复制协作",
        )
    return identity_info(conn)


def identity_info(conn: sqlite3.Connection) -> dict:
    device_id = get_meta(conn, "device_id") or ""
    row = _row(conn, device_id) if device_id else None
    return {
        "device_id": device_id,
        "label": (row["label"] if row else "") or "",
        "origin_device_id": (row["origin_device_id"] if row else None),
        "pending_decision": bool(row["pending_change"]) if row else False,
        "machine_key": (row["machine_key"] if row else ""),
        "program_root": (row["program_root"] if row else ""),
    }


def resolve(conn: sqlite3.Connection, mode: str, *, device_id: str, operator: str | None, label: str = "",
            paths: AppPaths | None = None) -> dict:
    """mode=migrate 保留身份；mode=copy 生成新身份。"""
    info = identity_info(conn)
    current_key = machine_key()
    current_root = str(paths.root) if paths else info["program_root"]
    if mode == "migrate":
        mutation = {
            "obj_type": "device", "obj_id": device_id,
            "state": {
                "label": label or info["label"],
                "machine_key": current_key,
                "program_root": current_root,
                "origin_device_id": info["origin_device_id"],
                "pending_change": 0,
                "is_current": True,
            },
        }
        write_event(
            conn, event_type="device_migrated", category="identity", mutations=[mutation],
            device_id=device_id, operator=operator, source_type="身份确认",
            description="确认为完整迁移，保留原设备身份",
        )
        return identity_info(conn)

    if mode == "copy":
        new_id = new_device_id()
        mutations = [
            {
                "obj_type": "device", "obj_id": device_id,
                "state": {
                    "label": info["label"],
                    "machine_key": info["machine_key"],
                    "program_root": info["program_root"],
                    "origin_device_id": info["origin_device_id"],
                    "pending_change": 0,
                    "is_current": False,
                },
            },
            {
                "obj_type": "device", "obj_id": new_id,
                "state": {
                    "label": label or "",
                    "machine_key": current_key,
                    "program_root": current_root,
                    "origin_device_id": device_id,
                    "pending_change": 0,
                    "is_current": True,
                },
            },
        ]
        write_event(
            conn, event_type="device_copied", category="identity", mutations=mutations,
            device_id=new_id, operator=operator, source_type="身份确认",
            description=f"确认为复制协作，生成新设备标识（来源 {device_id}）",
        )
        return identity_info(conn)

    raise ValueError("mode 必须为 migrate 或 copy")


def rotate_for_copy(conn: sqlite3.Connection, *, device_id: str, operator: str | None, label: str = "",
                    paths: AppPaths | None = None) -> dict:
    """交付副本前主动生成新标识（允许在未触发迁移检测时使用）。"""
    return resolve(conn, "copy", device_id=device_id, operator=operator, label=label, paths=paths)
