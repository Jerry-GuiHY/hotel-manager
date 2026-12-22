"""实例身份、本机数据指纹与对端同步进度。"""

from __future__ import annotations

import hashlib
import json
import sqlite3

from ..core.ids import uuid7
from ..db import get_meta, now_iso


def instance_info(conn: sqlite3.Connection) -> dict:
    instance_id = get_meta(conn, "device_id") or ""
    label = ""
    row = None
    if instance_id:
        row = conn.execute("SELECT * FROM device_identity WHERE device_id=?", (instance_id,)).fetchone()
        if row:
            label = row["label"] or ""
    if not label:
        label = get_meta(conn, "instance_label") or ""
    return {"instance_id": instance_id, "label": label,
            "origin_device_id": (row["origin_device_id"] if row else None),
            "pending_decision": bool(row["pending_change"]) if row else False}


def set_label(conn: sqlite3.Connection, label: str) -> None:
    instance_id = get_meta(conn, "device_id")
    if not instance_id:
        raise ValueError("本机尚未建立实例标识")
    conn.execute("UPDATE device_identity SET label=?, updated_at=? WHERE device_id=?",
                 (label, now_iso(), instance_id))
    conn.commit()


def fingerprint(conn: sqlite3.Connection) -> str:
    """本机数据指纹：任何正式写入、附件或核查变化都会改变它。用于拦截过期预览。"""
    parts: list[str] = []
    for table in ("change_event", "participant", "room", "room_type", "lodging_assignment",
                  "checkin_record", "stay_record", "task", "discrepancy", "attachment",
                  "sync_conflict", "conference"):
        try:
            row = conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()
            parts.append(f"{table}:{row['c']}")
        except sqlite3.OperationalError:
            parts.append(f"{table}:0")
    try:
        row = conn.execute("SELECT COALESCE(MAX(seq),0) s FROM change_event").fetchone()
        parts.append(f"seq:{row['s']}")
    except sqlite3.OperationalError:
        parts.append("seq:0")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def record_peer(conn: sqlite3.Connection, *, instance_id: str, label: str = "", package_id: str = "",
                received_events: int = 0, origin_seqs: list[int] | None = None,
                direction: str = "import") -> dict:
    if not instance_id:
        return {}
    outbound = 0
    try:
        outbound = int(conn.execute("SELECT COALESCE(MAX(seq),0) s FROM change_event").fetchone()["s"])
    except sqlite3.OperationalError:
        outbound = 0
    row = conn.execute("SELECT * FROM sync_peer WHERE instance_id=?", (instance_id,)).fetchone()
    if row:
        merged = dict(row)
    else:
        merged = {"instance_id": instance_id, "label": label, "first_seen_at": now_iso(),
                  "received_events": 0, "last_origin_seq": None, "missing_json": None,
                  "outbound_seq": None}
    merged["label"] = label or merged.get("label") or ""
    merged["last_seen_at"] = now_iso()
    if package_id:
        merged["last_package_at"] = now_iso()
    if direction == "import":
        merged["received_events"] = int(merged.get("received_events") or 0) + int(received_events)
        seqs = [int(s) for s in (origin_seqs or []) if s]
        prev = merged.get("last_origin_seq")
        merged["last_origin_seq"] = max(seqs) if seqs else prev
        merged["missing_json"] = json.dumps(missing_ranges(conn, instance_id), ensure_ascii=False)
    else:
        merged["outbound_seq"] = outbound
    conn.execute(
        """INSERT INTO sync_peer (instance_id, label, first_seen_at, last_seen_at, last_package_at,
           received_events, last_origin_seq, outbound_seq, missing_json, note)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(instance_id) DO UPDATE SET label=excluded.label, last_seen_at=excluded.last_seen_at,
             last_package_at=excluded.last_package_at, received_events=excluded.received_events,
             last_origin_seq=excluded.last_origin_seq, outbound_seq=excluded.outbound_seq,
             missing_json=excluded.missing_json""",
        (merged["instance_id"], merged.get("label"), merged["first_seen_at"], merged["last_seen_at"],
         merged.get("last_package_at"), merged.get("received_events") or 0, merged.get("last_origin_seq"),
         merged.get("outbound_seq"), merged.get("missing_json"), merged.get("note")))
    conn.commit()
    return merged


def missing_ranges(conn: sqlite3.Connection, instance_id: str) -> list[dict]:
    """某来源实例已收到的事件序号是否连续；返回缺失区间（用于提示补齐）。"""
    rows = conn.execute(
        """SELECT origin_seq FROM change_event WHERE COALESCE(origin_device, device_id)=?
           AND origin_seq IS NOT NULL ORDER BY origin_seq""", (instance_id,)).fetchall()
    seqs = sorted({int(r["origin_seq"]) for r in rows})
    if not seqs:
        return []
    gaps = []
    start = None
    prev = None
    for s in seqs:
        if prev is not None and s > prev + 1:
            gaps.append({"from": prev + 1, "to": s - 1})
        prev = s
    return gaps


def peers(conn: sqlite3.Connection) -> list[dict]:
    items = []
    for row in conn.execute("SELECT * FROM sync_peer ORDER BY last_seen_at DESC").fetchall():
        item = dict(row)
        try:
            item["missing"] = json.loads(item["missing_json"]) if item.get("missing_json") else []
        except Exception:  # noqa: BLE001
            item["missing"] = []
        items.append(item)
    return items


def new_package_id() -> str:
    return "pkg-" + uuid7()
