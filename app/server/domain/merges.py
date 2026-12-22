"""P2 专家合并、拆分与错误合并纠正（不物理删除历史身份）。"""

from __future__ import annotations

import sqlite3

from ..config import AppPaths
from ..core.backups import create_restore_point
from ..core.events import current_state, write_event
from ..core.ids import uuid7
from ..db import now_iso


def _participants(conn, expert_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM participant WHERE expert_id=? AND is_void=0 ORDER BY conference_id", (expert_id,)).fetchall()]


def preview(conn, source_id: str, target_id: str) -> dict:
    if source_id == target_id:
        raise ValueError("不能合并到自身")
    source = current_state(conn, "expert", source_id)
    target = current_state(conn, "expert", target_id)
    if not source or not target:
        raise LookupError("专家档案不存在")
    if not source.get("is_active", True):
        raise ValueError("来源专家已停用或已合并，不能再次合并")
    src_parts = _participants(conn, source_id)
    tgt_confs = {p["conference_id"] for p in _participants(conn, target_id)}
    conflicts = [p for p in src_parts if p["conference_id"] in tgt_confs]
    return {
        "source": {"expert_id": source_id, **source},
        "target": {"expert_id": target_id, **target},
        "source_participants": src_parts,
        "conflicts": conflicts,
        "event_count": conn.execute(
            "SELECT COUNT(*) c FROM change_item WHERE object_type='expert' AND object_id IN (?,?)",
            (source_id, target_id)).fetchone()["c"],
        "merge_count": conn.execute("SELECT COUNT(*) c FROM expert_merge_log WHERE master_id=? AND status='active'",
                                    (target_id,)).fetchone()["c"],
    }


def merge(conn, paths: AppPaths, source_id: str, target_id: str, *, device_id: str, operator: str | None,
          audit: dict) -> dict:
    data = preview(conn, source_id, target_id)
    restore = create_restore_point(conn, paths, reason="expert_merge", manual=False)
    merge_id = uuid7()
    source = data["source"]
    target = data["target"]
    mutations = [
        {"obj_type": "expert", "obj_id": source_id,
         "state": {**source, "is_active": False, "merged_into": target_id}},
        {"obj_type": "expert", "obj_id": target_id,
         "state": {**target, "merged_into": None}},
    ]
    moves = []
    for p in data["source_participants"]:
        state = current_state(conn, "participant", p["participant_id"])
        if p["conference_id"] in {c["conference_id"] for c in data["conflicts"]}:
            mutations.append({"obj_type": "participant", "obj_id": p["participant_id"],
                              "state": {**state, "needs_verification": True, "dedupe_state": "merge_conflict"}})
            continue
        mutations.append({"obj_type": "participant", "obj_id": p["participant_id"],
                          "state": {**state, "expert_id": target_id, "needs_verification": False}})
        moves.append({"participant_id": p["participant_id"], "from": source_id, "to": target_id})

    pair_id = "pair_" + "".join(sorted([source_id, target_id]))
    pair_state = {"a_expert_id": min(source_id, target_id), "b_expert_id": max(source_id, target_id),
                  "decision": "same", "note": audit.get("description"), "decided_by": audit.get("requested_by")}
    mutations.append({"obj_type": "identity_pair", "obj_id": pair_id, "state": pair_state})

    def post(conn2, event_id):
        conn2.execute("INSERT INTO expert_merge_log (merge_id, master_id, source_id, status, event_id, created_at) VALUES (?,?,?,?,?,?)",
                      (merge_id, target_id, source_id, "active", event_id, now_iso()))
        for m in moves:
            conn2.execute("INSERT INTO expert_merge_move (move_id, merge_id, participant_id, from_expert_id, to_expert_id, action) VALUES (?,?,?,?,?,?)",
                          (uuid7(), merge_id, m["participant_id"], m["from"], m["to"], "move"))

    event_audit = {k: v for k, v in audit.items() if k != "description"}
    event = write_event(
        conn, event_type="expert_merge", category="expert", mutations=mutations,
        device_id=device_id, operator=operator, require_reason=True, **event_audit,
        description=audit.get("description") or f"专家合并：{source.get('name')} → {target.get('name')}",
        post_apply=post,
    )
    return {"merge_id": merge_id, "event": event, "moved": len(moves), "conflicts": len(data["conflicts"]),
            "restore_point": restore}


def list_merges(conn, active_only: bool = True) -> list[dict]:
    sql = """SELECT m.*, s.name AS source_name, t.name AS master_name
             FROM expert_merge_log m JOIN expert s ON s.expert_id=m.source_id JOIN expert t ON t.expert_id=m.master_id"""
    if active_only:
        sql += " WHERE m.status='active'"
    sql += " ORDER BY m.created_at DESC"
    result = []
    for row in conn.execute(sql).fetchall():
        item = dict(row)
        item["moves"] = conn.execute("SELECT COUNT(*) c FROM expert_merge_move WHERE merge_id=?", (row["merge_id"],)).fetchone()["c"]
        result.append(item)
    return result


def split(conn, paths: AppPaths, merge_id: str, *, device_id: str, operator: str | None, audit: dict) -> dict:
    log = conn.execute("SELECT * FROM expert_merge_log WHERE merge_id=?", (merge_id,)).fetchone()
    if not log:
        raise LookupError("合并记录不存在")
    if log["status"] != "active":
        raise ValueError("该合并记录已拆分")
    source = current_state(conn, "expert", log["source_id"])
    master = current_state(conn, "expert", log["master_id"])
    if not source or not master:
        raise LookupError("专家档案不存在")
    restore = create_restore_point(conn, paths, reason="expert_split", manual=False)
    mutations = [
        {"obj_type": "expert", "obj_id": log["source_id"], "state": {**source, "is_active": True, "merged_into": None}},
        {"obj_type": "expert", "obj_id": log["master_id"], "state": {**master, "merged_into": None}},
    ]
    moves = conn.execute("SELECT * FROM expert_merge_move WHERE merge_id=?", (merge_id,)).fetchall()
    for m in moves:
        state = current_state(conn, "participant", m["participant_id"])
        if not state:
            continue
        mutations.append({"obj_type": "participant", "obj_id": m["participant_id"],
                          "state": {**state, "expert_id": m["from_expert_id"], "needs_verification": False,
                                    "dedupe_state": "split_restored"}})
    split_id = uuid7()

    def post(conn2, event_id):
        conn2.execute("UPDATE expert_merge_log SET status='undone', undone_event_id=? WHERE merge_id=?", (event_id, merge_id))
        conn2.execute("INSERT INTO expert_split_log (split_id, merge_id, master_id, source_id, event_id, created_at) VALUES (?,?,?,?,?,?)",
                      (split_id, merge_id, log["master_id"], log["source_id"], event_id, now_iso()))

    event_audit = {k: v for k, v in audit.items() if k != "description"}
    event = write_event(
        conn, event_type="expert_split", category="expert", mutations=mutations,
        device_id=device_id, operator=operator, require_reason=True, **event_audit,
        description=audit.get("description") or f"撤销专家合并：{source.get('name')} 恢复为独立档案",
        post_apply=post,
    )
    return {"split_id": split_id, "event": event, "moved_back": len(moves), "restore_point": restore}
