"""P4 状态维度管理：参会、联系、签到、住宿、房源。

规则：
- 五个维度各自独立，一次操作只改一个维度，不连带覆盖其他维度；
- 状态显示名可按会议自定义，但每个状态必须绑定明确的业务语义；
- 房源释放等业务动作只依据 semantic 判断，绝不依据状态文字；
- 签到状态只能通过签到/撤销签到接口写入，避免绕过签到时间记录。
"""

from __future__ import annotations

import re
import sqlite3

from ..core.events import current_state, merge_audit, register_applier, write_event
from ..core.ids import uuid7
from ..db import now_iso
from . import sync_conflicts

DIMENSIONS = {
    "attendance": "参会状态",
    "contact": "联系状态",
    "checkin": "签到状态",
    "lodging": "住宿状态",
    "room": "房源状态",
    "stay_verify": "入住核实状态",
}

SEMANTICS = {
    "attendance": {
        "attendance_pending": "待确认（不参与房源释放）",
        "attendance_confirmed": "确认参会",
        "attendance_declined": "确认不来（需核实实际入住后才可释放）",
    },
    "contact": {
        "contact_none": "未联系（不参与房源释放）",
        "contact_done": "已联系",
        "contact_no_answer": "未接电话（不参与房源释放）",
        "contact_waiting": "等待反馈（不参与房源释放）",
    },
    "checkin": {
        "checkin_none": "未签到（不参与房源释放）",
        "checkin_done": "已签到",
    },
    "lodging": {
        "lodging_pending": "待安排",
        "lodging_arranged": "已安排",
        "lodging_await_checkin": "待入住",
        "lodging_checked_in": "实际入住（不得自动清除）",
        "lodging_self": "自行住宿（需核实后可释放）",
        "lodging_cancelled": "取消住宿（需核实后可释放）",
        "lodging_checked_out": "已退房（只释放确认不再使用的日期）",
        "lodging_none": "无需住宿",
    },
    "room": {
        "room_vacant": "空闲",
        "room_reserved": "预留",
        "room_locked": "人工锁定",
        "room_planned": "计划占用",
        "room_actual": "实际占用",
        "room_pending_release": "待核实释放",
        "room_unavailable": "不可用",
    },
    "stay_verify": {
        "verify_pending": "待核实",
        "verify_confirmed": "已核实",
        "verify_rejected": "已排除",
    },
}

RELEASE_RELEVANT = {
    "lodging_self", "lodging_cancelled", "lodging_checked_out",
    "attendance_declined",
}

PERSON_DIMENSION_COLUMN = {
    "attendance": "attendance_status",
    "contact": "contact_status",
    "checkin": "checkin_status",
    "lodging": "lodging_status",
}


def _apply_status_def(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("UPDATE status_def SET is_active=0 WHERE status_id=?", (obj_id,))
        return
    conn.execute(
        """INSERT INTO status_def
           (status_id, dimension, conference_id, code, label, impact, order_index, is_default, is_active,
            semantic, description, is_custom)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(status_id) DO UPDATE SET
             label=excluded.label, impact=excluded.impact, order_index=excluded.order_index,
             is_active=excluded.is_active, semantic=excluded.semantic,
             description=excluded.description, is_custom=excluded.is_custom""",
        (obj_id, state["dimension"], state.get("conference_id"), state["code"], state["label"],
         state.get("impact") or "neutral", int(state.get("order_index") or 100),
         int(bool(state.get("is_default"))), int(bool(state.get("is_active", 1))),
         state["semantic"], state.get("description"), int(bool(state.get("is_custom")))),
    )


register_applier("status_def", _apply_status_def)


def ensure_defaults(conn, conference_id: str) -> None:
    """默认状态为全局行；会议内自定义行按需创建，不重复写入。"""
    if not conference_id:
        return
    conn.execute(
        """SELECT 1 FROM status_def g WHERE g.conference_id IS NULL AND g.is_active=1
           AND NOT EXISTS (SELECT 1 FROM status_def c WHERE c.conference_id=? AND c.dimension=g.dimension
                           AND c.code=g.code) LIMIT 1""",
        (conference_id,),
    ).fetchone()


def list_statuses(conn, conference_id: str, dimension: str | None = None) -> list[dict]:
    sql = """SELECT * FROM status_def s
             WHERE s.is_active=1 AND (s.conference_id IS NULL OR s.conference_id=?)
             AND NOT EXISTS (
                 SELECT 1 FROM status_def c WHERE c.conference_id=? AND c.dimension=s.dimension
                 AND c.code=s.code AND c.is_active=1 AND s.conference_id IS NULL)
             {dim} ORDER BY s.dimension, s.order_index, s.label"""
    params = [conference_id, conference_id]
    dim_sql = ""
    if dimension:
        if dimension not in DIMENSIONS:
            raise ValueError("状态维度不合法")
        dim_sql = "AND s.dimension=?"
        params.append(dimension)
    rows = conn.execute(sql.format(dim=dim_sql), params).fetchall()
    return [{**dict(r), "is_default": bool(r["is_default"]), "is_custom": bool(r["is_custom"])} for r in rows]


def semantic_of(conn, conference_id: str, dimension: str, code: str) -> str | None:
    row = conn.execute(
        """SELECT semantic FROM status_def WHERE dimension=? AND code=?
           AND (conference_id=? OR conference_id IS NULL) AND is_active=1
           ORDER BY conference_id IS NULL LIMIT 1""",
        (dimension, code, conference_id),
    ).fetchone()
    if row:
        return row["semantic"]
    # 兼容 P3 数据：历史代码映射到内置语义
    return {
        ("attendance", "pending"): "attendance_pending",
        ("attendance", "confirmed"): "attendance_confirmed",
        ("attendance", "declined"): "attendance_declined",
        ("lodging", "pending"): "lodging_pending",
        ("lodging", "arranged"): "lodging_arranged",
        ("lodging", "self"): "lodging_self",
        ("lodging", "none"): "lodging_none",
    }.get((dimension, code))


def create_status(conn, conference_id: str, payload: dict, *, device_id, operator, audit=None) -> dict:
    dimension = str(payload.get("dimension") or "").strip()
    code = str(payload.get("code") or "").strip()
    label = str(payload.get("label") or "").strip()
    semantic = str(payload.get("semantic") or "").strip()
    if dimension not in DIMENSIONS:
        raise ValueError("状态维度不合法")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", code):
        raise ValueError("状态编码需为小写字母开头的 2–40 位字母、数字或下划线")
    if not label:
        raise ValueError("状态显示名称不能为空")
    if semantic not in SEMANTICS[dimension]:
        raise ValueError("自定义状态必须关联明确的业务语义；语义只能从该维度允许的列表中选择")
    if conn.execute("SELECT 1 FROM status_def WHERE conference_id=? AND dimension=? AND code=?",
                    (conference_id, dimension, code)).fetchone():
        raise ValueError("该维度下状态编码已存在")
    state = {
        "conference_id": conference_id, "dimension": dimension, "code": code, "label": label,
        "semantic": semantic, "description": payload.get("description"),
        "impact": payload.get("impact") or "neutral", "order_index": int(payload.get("order_index") or 100),
        "is_default": False, "is_active": True, "is_custom": True,
    }
    event = write_event(conn, event_type="status_def_create", category="settings", conference_id=conference_id,
                        mutations=[{"obj_type": "status_def", "obj_id": uuid7(), "state": state}],
                        device_id=device_id, operator=operator,
                        **merge_audit(audit, source_type="状态配置",
                                      description=f"新增自定义{DIMENSIONS[dimension]}：{label}"))
    return {"status": state, "event": event}


def update_status(conn, status_id: str, payload: dict, *, device_id, operator, audit) -> dict:
    row = conn.execute("SELECT * FROM status_def WHERE status_id=?", (status_id,)).fetchone()
    if not row:
        raise LookupError("状态不存在")
    base = dict(row)
    after = {**base}
    for key in ("label", "impact", "order_index", "is_active", "description"):
        if key in payload and payload[key] is not None:
            after[key] = payload[key]
    if "semantic" in payload and payload["semantic"]:
        if payload["semantic"] not in SEMANTICS[base["dimension"]]:
            raise ValueError("状态语义不合法")
        after["semantic"] = payload["semantic"]
    if base["conference_id"] is None:
        # 全局默认状态不允许改名影响所有会议；改名会复制为会议级覆盖
        if payload.get("conference_id"):
            after["conference_id"] = payload["conference_id"]
            after["status_id"] = uuid7()
            after["is_custom"] = False
            after["is_default"] = False
        else:
            raise ValueError("默认状态请在会议内覆盖显示名，不要直接修改全局定义")
    after["is_active"] = bool(after.get("is_active", 1))
    event = write_event(conn, event_type="status_def_update", category="settings",
                        conference_id=after.get("conference_id"),
                        mutations=[{"obj_type": "status_def", "obj_id": after["status_id"], "state": after}],
                        device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"status": after, "event": event}


def _apply_room_status(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("DELETE FROM room_status WHERE room_id=?", (obj_id,))
        return
    conn.execute(
        """INSERT INTO room_status (room_id, conference_id, status_code, semantic, source, note, updated_at,
           updated_by, created_event_id) VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(room_id) DO UPDATE SET status_code=excluded.status_code, semantic=excluded.semantic,
             source=excluded.source, note=excluded.note, updated_at=excluded.updated_at,
             updated_by=excluded.updated_by, created_event_id=excluded.created_event_id""",
        (obj_id, state["conference_id"], state["status_code"], state["semantic"], state.get("source"),
         state.get("note"), state.get("updated_at") or now_iso(), state.get("updated_by"),
         state.get("created_event_id")),
    )


register_applier("room_status", _apply_room_status)


def set_room_status(conn, room_id, code, *, device_id, operator, audit, note=None) -> dict:
    room = conn.execute("SELECT * FROM room WHERE room_id=?", (room_id,)).fetchone()
    if not room:
        raise LookupError("房间不存在")
    cid = room["conference_id"]
    options = {s["code"]: s for s in list_statuses(conn, cid, "room")}
    if code not in options:
        raise ValueError("房源状态不存在")
    semantic = options[code]["semantic"]
    if semantic == "room_unavailable" and conn.execute(
            "SELECT 1 FROM lodging_assignment WHERE room_id=? AND status<>'cancelled'", (room_id,)).fetchone():
        raise ValueError("房间仍有有效住宿安排，不能标记为不可用")
    state = {"conference_id": cid, "status_code": code, "semantic": semantic, "source": "人工设置",
             "note": note, "updated_at": now_iso(), "updated_by": operator}
    event = write_event(conn, event_type="room_status_set", category="lodging", conference_id=cid,
                        mutations=[{"obj_type": "room_status", "obj_id": room_id, "state": state}],
                        device_id=device_id, operator=operator, require_reason=True,
                        **merge_audit(audit, description=f"设置房源状态：{options[code]['label']}"))
    return {"room_id": room_id, "status": state, "event": event}


def set_person_status(conn, participant_id: str, dimension: str, code: str, *, device_id, operator,
                     audit: dict, note: str | None = None) -> dict:
    """只修改一个状态维度；不触碰住宿安排、房源和其他状态。"""
    if dimension not in PERSON_DIMENSION_COLUMN:
        raise ValueError("人员状态维度只能为参会、联系、签到或住宿")
    if dimension == "checkin":
        raise ValueError("签到状态必须通过签到或撤销签到操作写入，以便记录签到时间")
    state = current_state(conn, "participant", participant_id)
    if not state:
        raise LookupError("人员不存在")
    sync_conflicts.assert_no_conflict(conn, participant_ids=[participant_id],
                                      action=f"修改{DIMENSIONS[dimension]}")
    cid = state["conference_id"]
    available = {s["code"]: s for s in list_statuses(conn, cid, dimension)}
    if code not in available:
        raise ValueError(f"{DIMENSIONS[dimension]}不存在该状态：{code}")
    semantic = available[code]["semantic"]
    if dimension == "lodging" and semantic == "lodging_checked_in":
        verified = conn.execute(
            "SELECT 1 FROM stay_record WHERE participant_id=? AND status='active' AND verify_status='verified' LIMIT 1",
            (participant_id,),
        ).fetchone()
        if not verified:
            raise ValueError("没有已核实的酒店实际入住记录，不能直接标记为实际入住")
    before_value = state.get(PERSON_DIMENSION_COLUMN[dimension])
    if before_value == code:
        return {"noop": True, "warnings": [], "event": None}
    after = {**state, PERSON_DIMENSION_COLUMN[dimension]: code, "updated_at": now_iso()}
    event = write_event(conn, event_type=f"person_{dimension}_status", category="participant", conference_id=cid,
                        mutations=[{"obj_type": "participant", "obj_id": participant_id, "state": after}],
                        device_id=device_id, operator=operator, require_reason=True,
                        **merge_audit(audit, description=f"修改{DIMENSIONS[dimension]}：{before_value} → {code}"))
    warnings = []
    if semantic == "attendance_declined":
        active = conn.execute(
            "SELECT COUNT(*) c FROM lodging_assignment WHERE participant_id=? AND status<>'cancelled'",
            (participant_id,)).fetchone()["c"]
        stay = conn.execute(
            "SELECT COUNT(*) c FROM stay_record WHERE participant_id=? AND status='active'", (participant_id,)).fetchone()["c"]
        if active:
            warnings.append("该人员仍有正式住宿安排。确认不来不会自动释放房源，需在房源释放中核实实际入住后处理。")
        if stay:
            warnings.append("该人员存在酒店实际入住记录，系统将保留并生成待核实事项，不会自动清除。")
    return {"event": event, "status": code, "semantic": semantic, "warnings": warnings}
