"""统一写入通道：所有正式业务写入的唯一入口。

一次写入 = 一个事务 = 一个事件：
  计算字段差异 → 写 change_item → 写 obj_version（全量状态）→ 写 change_event → 应用到当前状态表。

对应：需求说明 §9.1、§9.3、§13.1，验收 T04/T05/T18/T28。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from typing import Any

from ..db import now_iso, transaction
from .ids import uuid7

# obj_type -> 应用函数(conn, obj_id, state, is_delete, seq)
APPLIERS: dict[str, Callable[[Any, str, dict | None, bool, int], None]] = {}

REQUIRED_REASON_FIELDS = (
    ("requested_by", "谁提出/要求修改"),
    ("source_type", "信息来源"),
    ("description", "具体发生了什么"),
)


def _has_reason(reason_type: str | None, reason_text: str | None) -> bool:
    """需求 9.1：原因类型必填，补充说明为选填；两者填其一即视为已说明原因。"""
    return bool(str(reason_type or "").strip() or str(reason_text or "").strip())


class ChangeValidationError(ValueError):
    """变更信息不完整（T04：缺少原因/提出人/描述必须拒绝保存）。"""


def register_applier(obj_type: str, fn: Callable[[Any, str, dict | None, bool, int], None]) -> None:
    APPLIERS[obj_type] = fn


def merge_audit(audit: dict | None, **explicit) -> dict:
    """合并审计字段：显式参数优先，避免与 **audit 中的同名字段冲突。"""
    merged = {k: v for k, v in (audit or {}).items() if k not in explicit}
    merged.update({k: v for k, v in explicit.items() if v is not None})
    return merged


def _loads(raw: str | None) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return raw


def latest_version(conn, obj_type: str, obj_id: str):
    return conn.execute(
        "SELECT * FROM obj_version WHERE obj_type = ? AND obj_id = ? "
        "ORDER BY valid_from_seq DESC LIMIT 1",
        (obj_type, obj_id),
    ).fetchone()


def current_state(conn, obj_type: str, obj_id: str) -> dict | None:
    row = latest_version(conn, obj_type, obj_id)
    if row is None or row["is_delete"]:
        return None
    return _loads(row["state_json"])


def state_at(conn, obj_type: str, obj_id: str, seq: int) -> dict | None:
    """历史时点：取 valid_from_seq <= seq 的最后一版（只读）。"""
    row = conn.execute(
        "SELECT * FROM obj_version WHERE obj_type = ? AND obj_id = ? AND valid_from_seq <= ? "
        "ORDER BY valid_from_seq DESC LIMIT 1",
        (obj_type, obj_id, seq),
    ).fetchone()
    if row is None or row["is_delete"]:
        return None
    return _loads(row["state_json"])


def seq_at_time(conn, recorded_at: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS s FROM change_event WHERE recorded_at <= ?",
        (recorded_at,),
    ).fetchone()
    return int(row["s"] or 0)


def _next_seq(conn) -> int:
    row = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS s FROM change_event").fetchone()
    return int(row["s"])


def _diff_fields(before: dict | None, after: dict | None) -> list[tuple[str, Any, Any]]:
    before = before or {}
    after = after or {}
    keys = list(before.keys()) + [k for k in after.keys() if k not in before]
    changes = []
    for key in keys:
        old = before.get(key)
        new = after.get(key)
        if key not in before and key not in after:
            continue
        if json.dumps(old, ensure_ascii=False, sort_keys=True) != json.dumps(new, ensure_ascii=False, sort_keys=True):
            changes.append((key, old, new))
    return changes


def write_event(
    conn,
    *,
    event_type: str,
    mutations: Iterable[dict],
    conference_id: str | None = None,
    category: str | None = None,
    operator: str | None = None,
    device_id: str,
    require_reason: bool = False,
    reason_type: str | None = None,
    reason_text: str | None = None,
    requested_by: str | None = None,
    source_type: str | None = None,
    source_ref: str | None = None,
    description: str | None = None,
    batch_id: str | None = None,
    rule_snapshot: dict | None = None,
    parent_event_id: str | None = None,
    occurred_at: str | None = None,
    attachments: list[str] | None = None,
    post_apply: Callable[[Any, str], None] | None = None,
) -> dict:
    """写入一个事件及其全部对象变更，返回 event_id / seq / 变更条数。"""
    mutations = list(mutations)
    if not mutations:
        raise ChangeValidationError("没有需要写入的变更")

    if require_reason:
        missing = [label for field, label in REQUIRED_REASON_FIELDS if not str(locals().get(field) or "").strip()]
        if not _has_reason(reason_type, reason_text):
            missing.insert(0, "为什么修改")
        if missing:
            raise ChangeValidationError("以下变更信息必须填写：" + "、".join(missing))

    with transaction(conn):
        prepared = []
        for mutation in mutations:
            obj_type = mutation["obj_type"]
            obj_id = mutation["obj_id"]
            after = mutation.get("state")
            is_delete = bool(mutation.get("delete") or after is None)
            before_row = latest_version(conn, obj_type, obj_id)
            before = _loads(before_row["state_json"]) if before_row and not before_row["is_delete"] else None
            changes = [] if is_delete else _diff_fields(before, after)
            if not is_delete and not changes:
                continue  # 无实际变化，不产生噪音事件
            prepared.append(
                {
                    "obj_type": obj_type,
                    "obj_id": obj_id,
                    "after": after,
                    "before": before,
                    "is_delete": is_delete,
                    "base_version_id": before_row["version_id"] if before_row else None,
                    "changes": changes,
                }
            )

        if not prepared:
            return {"event_id": None, "seq": None, "items": 0, "noop": True, "recorded_at": now_iso()}

        seq = _next_seq(conn)
        event_id = uuid7()
        recorded_at = now_iso()
        item_count = 0

        conn.execute(
            """INSERT INTO change_event (
                event_id, seq, conference_id, event_type, category, occurred_at, recorded_at,
                device_id, operator, source_type, source_ref, reason_type, reason_text,
                requested_by, description, batch_id, rule_snapshot, parent_event_id
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event_id, seq, conference_id, event_type, category, occurred_at or recorded_at, recorded_at,
                device_id, operator, source_type, source_ref, reason_type, reason_text,
                requested_by, description, batch_id,
                json.dumps(rule_snapshot, ensure_ascii=False) if rule_snapshot else None,
                parent_event_id,
            ),
        )

        for item in prepared:
            obj_type = item["obj_type"]
            obj_id = item["obj_id"]
            after = item["after"]
            is_delete = item["is_delete"]

            conn.execute(
                """INSERT INTO obj_version (
                    version_id, obj_type, obj_id, valid_from_seq, state_json,
                    is_delete, base_version_id, origin_device, origin_event_id
                ) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    uuid7(), obj_type, obj_id, seq,
                    json.dumps(after if after is not None else {}, ensure_ascii=False),
                    int(is_delete), item["base_version_id"], device_id, event_id,
                ),
            )

            for field_key, old, new in item["changes"]:
                conn.execute(
                    """INSERT INTO change_item (
                        item_id, event_id, seq, object_type, object_id, field_key, before_json, after_json
                    ) VALUES (?,?,?,?,?,?,?,?)""",
                    (
                        uuid7(), event_id, seq, obj_type, obj_id, field_key,
                        json.dumps(old, ensure_ascii=False) if old is not None else None,
                        json.dumps(new, ensure_ascii=False) if new is not None else None,
                    ),
                )
                item_count += 1

            if is_delete:
                conn.execute(
                    """INSERT INTO change_item (
                        item_id, event_id, seq, object_type, object_id, field_key, before_json, after_json
                    ) VALUES (?,?,?,?,?,?,?,?)""",
                    (uuid7(), event_id, seq, obj_type, obj_id, "__deleted__",
                     json.dumps(item["before"], ensure_ascii=False) if item["before"] is not None else None, None),
                )
                item_count += 1

            applier = APPLIERS.get(obj_type)
            if applier:
                applier(conn, obj_id, after, is_delete, seq)

        for attachment_id in attachments or []:
            conn.execute(
                "INSERT OR IGNORE INTO event_attachment (event_id, attachment_id, note) VALUES (?, ?, NULL)",
                (event_id, attachment_id),
            )

        if post_apply:
            post_apply(conn, event_id)

        # 业务不变量在提交前校验，任一失败整次回滚（S1 5.3）
        from .invariants import run_validators

        run_validators(conn)

    return {"event_id": event_id, "seq": seq, "items": item_count, "noop": False, "recorded_at": recorded_at}
