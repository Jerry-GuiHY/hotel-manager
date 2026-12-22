"""会议人员：与永久专家档案分离的快照，可选同步回永久档案。"""

from __future__ import annotations

import json
import sqlite3

from ..core.events import current_state, register_applier, write_event
from ..core.ids import uuid7

COLUMNS = (
    "name", "gender", "phone", "org_id", "org_name_snapshot", "dept_id", "dept_name_snapshot", "province",
    "position", "title", "level", "age", "age_as_of", "note",
    "attendance_status", "contact_status", "checkin_status", "arrival_status", "expected_arrival_date",
    "lodging_status", "needs_verification", "dedupe_state", "is_void",
)


def _origin_event(conn, obj_id):
    row = conn.execute(
        "SELECT origin_event_id FROM obj_version WHERE obj_type='participant' AND obj_id=? ORDER BY valid_from_seq ASC LIMIT 1",
        (obj_id,),
    ).fetchone()
    return row["origin_event_id"] if row else None


def _apply(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    from ..db import now_iso

    if is_delete or state is None:
        conn.execute("DELETE FROM participant WHERE participant_id=?", (obj_id,))
        conn.execute("DELETE FROM field_value WHERE owner_type='participant' AND owner_id=?", (obj_id,))
        return
    stamp = now_iso()
    conn.execute(
        """INSERT INTO participant
           (participant_id, conference_id, expert_id, origin_expert_id, name, gender, phone, org_id, org_name_snapshot, dept_id,
            dept_name_snapshot, province, position, title, level, age, age_as_of, attendance_status, contact_status,
            checkin_status, arrival_status, expected_arrival_date, lodging_status, needs_verification, dedupe_state,
            is_void, source_batch_id, note, created_at, updated_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(participant_id) DO UPDATE SET
             expert_id=excluded.expert_id,
             origin_expert_id=COALESCE(participant.origin_expert_id, excluded.origin_expert_id),
             name=excluded.name, gender=excluded.gender, phone=excluded.phone, org_id=excluded.org_id,
             org_name_snapshot=excluded.org_name_snapshot, dept_id=excluded.dept_id,
             dept_name_snapshot=excluded.dept_name_snapshot, province=excluded.province,
             position=excluded.position, title=excluded.title, level=excluded.level, age=excluded.age,
             age_as_of=excluded.age_as_of, attendance_status=excluded.attendance_status,
             contact_status=excluded.contact_status, checkin_status=excluded.checkin_status,
             arrival_status=excluded.arrival_status, expected_arrival_date=excluded.expected_arrival_date,
             lodging_status=excluded.lodging_status, needs_verification=excluded.needs_verification,
             dedupe_state=excluded.dedupe_state, is_void=excluded.is_void, note=excluded.note,
             updated_at=excluded.updated_at""",
        (
            obj_id, state.get("conference_id"), state.get("expert_id"), state.get("origin_expert_id"),
            state.get("name"), state.get("gender"),
            state.get("phone"), state.get("org_id"), state.get("org_name_snapshot"), state.get("dept_id"),
            state.get("dept_name_snapshot"), state.get("province"), state.get("position"), state.get("title"),
            state.get("level"), state.get("age"), state.get("age_as_of"),
            state.get("attendance_status") or "pending", state.get("contact_status") or "not_contacted",
            state.get("checkin_status") or "not_checked_in", state.get("arrival_status"),
            state.get("expected_arrival_date"), state.get("lodging_status") or "pending",
            int(bool(state.get("needs_verification"))), state.get("dedupe_state"),
            int(bool(state.get("is_void"))), state.get("source_batch_id"), state.get("note"),
            stamp, stamp, _origin_event(conn, obj_id),
        ),
    )
    _sync_custom(conn, obj_id, state.get("custom") or {}, seq)


def _sync_custom(conn, participant_id: str, custom: dict, seq: int) -> None:
    existing = {
        row["field_id"] for row in conn.execute(
            "SELECT field_id FROM field_value WHERE owner_type='participant' AND owner_id=?", (participant_id,)
        ).fetchall()
    }
    for field_id, value in custom.items():
        conn.execute(
            """INSERT INTO field_value (owner_type, owner_id, field_id, value_json, updated_seq)
               VALUES ('participant', ?, ?, ?, ?)
               ON CONFLICT(owner_type, owner_id, field_id) DO UPDATE SET value_json=excluded.value_json, updated_seq=excluded.updated_seq""",
            (participant_id, field_id, json.dumps(value, ensure_ascii=False), seq),
        )
        existing.discard(field_id)
    for field_id in existing:
        conn.execute("DELETE FROM field_value WHERE owner_type='participant' AND owner_id=? AND field_id=?",
                     (participant_id, field_id))


register_applier("participant", _apply)


def _names(conn, org_id, dept_id):
    org = conn.execute("SELECT standard_name FROM org WHERE org_id=?", (org_id,)).fetchone() if org_id else None
    dept = conn.execute("SELECT name FROM dept WHERE dept_id=?", (dept_id,)).fetchone() if dept_id else None
    return (org["standard_name"] if org else None), (dept["name"] if dept else None)


def _province(conn, payload: dict, org_id: str | None) -> str:
    """省份未填写时，按已登记的单位档案自动补齐，避免逐人手工填写。"""
    province = str(payload.get("province") or "").strip()
    if province:
        return province
    if org_id:
        row = conn.execute("SELECT province FROM org WHERE org_id=?", (org_id,)).fetchone()
        if row and row["province"]:
            return str(row["province"]).strip()
    raw = str(payload.get("org_name_snapshot") or "").strip()
    if raw:
        row = conn.execute("SELECT province FROM org WHERE standard_name=?", (raw,)).fetchone()
        if row and row["province"]:
            return str(row["province"]).strip()
    return ""


def create_manual(conn, conference_id: str, payload: dict, *, device_id: str, operator: str | None,
                  expert_mode: str = "none") -> dict:
    """手动录入会议人员：可选择同时建立永久专家档案、关联已有档案或仅加入本次会议。

    三种录入方式（手动、Excel、专家库）共用同一身份核查与判重口径：
    同一会议内姓名 + 手机号相同视为重复，直接拒绝并不覆盖已有信息。
    """
    if not conn.execute("SELECT 1 FROM conference WHERE conference_id=?", (conference_id,)).fetchone():
        raise ValueError("会议不存在")
    payload = dict(payload or {})
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("姓名不能为空")
    phone = str(payload.get("phone") or "").strip() or None
    duplicate = conn.execute(
        "SELECT name FROM participant WHERE conference_id=? AND is_void=0 AND name=? AND COALESCE(phone,'')=?",
        (conference_id, name, phone or ""),
    ).fetchone()
    if duplicate:
        raise ValueError("本次会议已存在同名同联系方式的人员，请勿重复录入；如需修改请到人员总览编辑")

    mode = (expert_mode or "none").strip()
    if mode == "link":
        expert_id = str(payload.get("expert_id") or "").strip()
        if not expert_id:
            raise ValueError("请选择要关联的专家档案")
        if not current_state(conn, "expert", expert_id):
            raise ValueError("专家档案不存在")
        overrides = {k: v for k, v in payload.items() if k in COLUMNS}
        result = create_from_expert(conn, conference_id, expert_id, overrides,
                                    device_id=device_id, operator=operator)
        _apply_manual_extras(conn, result["participant_id"], payload, audit_payload=None,
                             device_id=device_id, operator=operator)
        return result

    expert_id = None
    mutations = []
    if mode == "create":
        candidate = conn.execute(
            "SELECT expert_id FROM expert WHERE is_active=1 AND merged_into IS NULL AND name=? AND COALESCE(phone,'')=?",
            (name, phone or ""),
        ).fetchone()
        if candidate:
            expert_id = candidate["expert_id"]
        else:
            expert_org_id = payload.get("org_id") or None
            if not expert_org_id:
                raw = str(payload.get("org_name_snapshot") or "").strip()
                if raw:
                    hit = conn.execute("SELECT org_id FROM org WHERE standard_name=?", (raw,)).fetchone()
                    if hit:
                        expert_org_id = hit["org_id"]
            org_name, dept_name = _names(conn, expert_org_id, payload.get("dept_id"))
            expert_id = uuid7()
            expert_state = {
                "name": name, "gender": payload.get("gender") or "unknown", "phone": phone,
                "phone_alt": None, "org_id": expert_org_id,
                "dept_id": payload.get("dept_id") or None, "province": _province(conn, payload, expert_org_id) or None,
                "position": payload.get("position") or None, "title": payload.get("title") or None,
                "level": payload.get("level") or None,
                "age": int(payload["age"]) if str(payload.get("age") or "").isdigit() else None,
                "age_as_of": None, "note": None, "is_active": True, "merged_into": None,
                "custom": payload.get("custom") or {},
            }
            mutations.append({"obj_type": "expert", "obj_id": expert_id, "state": expert_state})

    org_id = payload.get("org_id") or None
    raw_org = str(payload.get("org_name_snapshot") or "").strip()
    if not org_id and raw_org:
        matched = conn.execute("SELECT org_id FROM org WHERE standard_name=?", (raw_org,)).fetchone()
        if matched:
            org_id = matched["org_id"]
    org_name, dept_name = _names(conn, org_id, payload.get("dept_id"))
    org_name = org_name or (raw_org or None)
    state = {
        "conference_id": conference_id, "expert_id": expert_id, "name": name,
        "gender": payload.get("gender") or "unknown", "phone": phone,
        "org_id": org_id, "org_name_snapshot": org_name,
        "dept_id": payload.get("dept_id") or None, "dept_name_snapshot": dept_name,
        "province": _province(conn, payload, org_id) or None, "position": payload.get("position") or None,
        "title": payload.get("title") or None, "level": payload.get("level") or None,
        "age": int(payload["age"]) if str(payload.get("age") or "").isdigit() else None,
        "age_as_of": None, "note": payload.get("note") or None,
        "attendance_status": payload.get("attendance_status") or "pending",
        "contact_status": "not_contacted", "checkin_status": "not_checked_in",
        "arrival_status": None, "expected_arrival_date": None,
        "lodging_status": payload.get("lodging_status") or "pending",
        "needs_verification": bool(payload.get("needs_verification")),
        "dedupe_state": "auto", "is_void": False, "source_batch_id": None,
        "custom": payload.get("custom") or {},
    }
    pid = uuid7()
    mutations.append({"obj_type": "participant", "obj_id": pid, "state": state})
    event = write_event(
        conn, event_type="participant_create", category="participant", conference_id=conference_id,
        mutations=mutations, device_id=device_id, operator=operator, source_type="手动录入",
        description=f"手动录入会议人员：{name}",
    )
    _apply_manual_extras(conn, pid, payload, audit_payload=None, device_id=device_id, operator=operator)
    return {"participant_id": pid, "event": event, "participant": state, "expert_id": expert_id}


def _apply_manual_extras(conn, participant_id: str, payload: dict, *, audit_payload, device_id, operator):
    """手动录入时的住宿意愿（可选）。备注等会议专属信息随人员状态一并落库。"""
    preference = payload.get("preference") or {}
    if not isinstance(preference, dict) or not preference:
        return
    if not any(preference.get(k) is not None for k in
               ("needs_lodging", "single_preference", "accept_share", "priorities", "rejects",
                "preferred_roommates", "special_needs")):
        return
    valid_ids = {r["participant_id"] for r in conn.execute(
        "SELECT participant_id FROM participant WHERE is_void=0").fetchall()}
    mates = [m for m in (preference.get("preferred_roommates") or []) if m != participant_id and m in valid_ids]
    from .lodging_prefs import set_pref
    pref = {
        "needs_lodging": bool(preference.get("needs_lodging", True)),
        "single_preference": preference.get("single_preference") or "no_preference",
        "accept_share": bool(preference.get("accept_share", True)),
        "priorities": preference.get("priorities") or [],
        "rejects": preference.get("rejects") or [],
        "preferred_roommates": mates,
        "special_needs": preference.get("special_needs") or None,
        "stay_start": preference.get("stay_start") or None,
        "stay_end": preference.get("stay_end") or None,
    }
    set_pref(conn, participant_id, pref, device_id=device_id, operator=operator,
             audit={"reason_type": "手动录入", "requested_by": operator or "",
                    "source_type": "界面录入", "description": "手动录入时填写住宿意愿"})


def create_from_expert(conn, conference_id: str, expert_id: str, overrides: dict | None = None, *,
                       device_id: str, operator: str | None) -> dict:
    if not conn.execute("SELECT 1 FROM conference WHERE conference_id=?", (conference_id,)).fetchone():
        raise ValueError("会议不存在")
    expert = current_state(conn, "expert", expert_id)
    if not expert:
        raise ValueError("专家不存在")
    if conn.execute(
        "SELECT 1 FROM participant WHERE conference_id=? AND expert_id=? AND is_void=0",
        (conference_id, expert_id),
    ).fetchone():
        raise ValueError("该专家已在本次会议人员名单中")
    org_name, dept_name = _names(conn, expert.get("org_id"), expert.get("dept_id"))
    state = {
        "conference_id": conference_id,
        "expert_id": expert_id,
        "name": expert["name"],
        "gender": expert.get("gender") or "unknown",
        "phone": expert.get("phone"),
        "org_id": expert.get("org_id"),
        "org_name_snapshot": org_name,
        "dept_id": expert.get("dept_id"),
        "dept_name_snapshot": dept_name,
        "province": expert.get("province"),
        "position": expert.get("position"),
        "title": expert.get("title"),
        "level": expert.get("level"),
        "age": expert.get("age"),
        "age_as_of": expert.get("age_as_of"),
        "note": None,
        "attendance_status": "pending",
        "contact_status": "not_contacted",
        "checkin_status": "not_checked_in",
        "arrival_status": None,
        "expected_arrival_date": None,
        "lodging_status": "pending",
        "needs_verification": False,
        "dedupe_state": None,
        "is_void": False,
        "custom": dict(expert.get("custom") or {}),
    }
    for key, value in (overrides or {}).items():
        if key in COLUMNS:
            state[key] = value
    pid = uuid7()
    event = write_event(
        conn, event_type="participant_create", category="participant", conference_id=conference_id,
        mutations=[{"obj_type": "participant", "obj_id": pid, "state": state}],
        device_id=device_id, operator=operator, source_type="界面加入会议",
        description=f"从专家库加入会议人员：{state['name']}",
    )
    return {"participant_id": pid, "event": event, "participant": state}


def update(conn, participant_id: str, payload: dict, *, sync_to_expert: bool,
           device_id: str, operator: str | None, audit: dict) -> dict:
    before = current_state(conn, "participant", participant_id)
    if not before:
        raise LookupError("人员不存在")
    after = dict(before)
    for key in COLUMNS:
        if key in payload:
            after[key] = payload[key]
    if "custom" in payload:
        after["custom"] = {**before.get("custom", {}), **{k: v for k, v in payload["custom"].items() if v not in (None, "", [])}}
    if not str(after.get("name") or "").strip():
        raise ValueError("姓名不能为空")
    if "org_id" in payload or "dept_id" in payload:
        after["org_name_snapshot"], after["dept_name_snapshot"] = _names(conn, after.get("org_id"), after.get("dept_id"))

    mutations = [{"obj_type": "participant", "obj_id": participant_id, "state": after}]
    if sync_to_expert and after.get("expert_id"):
        expert = current_state(conn, "expert", after["expert_id"])
        if expert:
            expert_after = dict(expert)
            for key in ("name", "gender", "phone", "org_id", "dept_id", "province", "position", "title", "level", "age", "age_as_of"):
                if key in payload:
                    expert_after[key] = after.get(key)
            if "custom" in payload:
                expert_after["custom"] = {**expert.get("custom", {}), **{k: v for k, v in payload["custom"].items() if v not in (None, "", [])}}
            mutations.append({"obj_type": "expert", "obj_id": after["expert_id"], "state": expert_after})

    event = write_event(
        conn, event_type="participant_update", category="participant",
        conference_id=before["conference_id"], mutations=mutations,
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event, "participant": after, "synced_to_expert": bool(sync_to_expert)}


def void(conn, participant_id: str, *, device_id: str, operator: str | None, audit: dict) -> dict:
    before = current_state(conn, "participant", participant_id)
    if not before:
        raise LookupError("人员不存在")
    after = dict(before, is_void=True)
    event = write_event(
        conn, event_type="participant_void", category="participant",
        conference_id=before["conference_id"],
        mutations=[{"obj_type": "participant", "obj_id": participant_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event}


def list_for_conference(conn, conference_id: str) -> list[dict]:
    rows = conn.execute(
        """SELECT * FROM participant WHERE conference_id=? ORDER BY is_void, name""", (conference_id,)
    ).fetchall()
    result = []
    for row in rows:
        state = current_state(conn, "participant", row["participant_id"]) or {}
        result.append({**dict(row), "custom": state.get("custom", {})})
    return result


def detail(conn, participant_id: str) -> dict:
    state = current_state(conn, "participant", participant_id)
    if not state:
        raise LookupError("人员不存在")
    labels = {
        item["field_id"]: item["label"]
        for item in conn.execute("SELECT field_id, label FROM field_def WHERE scope='participant'").fetchall()
    }
    return {
        **state,
        "participant_id": participant_id,
        "custom_fields": [
            {"field_id": fid, "label": labels.get(fid, fid), "value": value}
            for fid, value in (state.get("custom") or {}).items()
        ],
    }


GROUP_COLUMNS = {
    "province": "province", "org": "org_name_snapshot", "dept": "dept_name_snapshot",
    "title": "title", "level": "level", "gender": "gender",
    "attendance": "attendance_status", "lodging": "lodging_status",
}

FIELD_LABELS = {
    "name": "姓名", "gender": "性别", "phone": "手机", "org_id": "单位", "dept_id": "部门",
    "province": "省份", "position": "职务", "title": "职称", "level": "职级", "age": "年龄",
    "attendance_status": "参会状态", "contact_status": "联系状态", "lodging_status": "住宿状态",
    "note": "备注", "checkin_status": "签到状态", "expected_arrival_date": "预计到达",
}


def _overview_items(conn, conference_id: str) -> list[dict]:
    """总览用的人员明细：合并住宿安排、实际入住、意愿与协调原因。"""
    rows = [dict(r) for r in conn.execute(
        """SELECT p.* FROM participant p WHERE p.conference_id=? AND p.is_void=0 ORDER BY p.name""",
        (conference_id,)).fetchall()]
    if not rows:
        return []
    pids = [r["participant_id"] for r in rows]
    ph = ",".join("?" * len(pids))
    assignments = {r["participant_id"]: dict(r) for r in conn.execute(
        f"""SELECT a.*, r.hotel, r.building, r.floor, r.room_no, r.max_occupancy, rt.name AS room_type_name
            FROM lodging_assignment a JOIN room r ON r.room_id=a.room_id
            LEFT JOIN room_type rt ON rt.room_type_id=r.room_type_id
            WHERE a.participant_id IN ({ph}) AND a.status<>'cancelled'""", pids).fetchall()}
    stays = {r["participant_id"]: dict(r) for r in conn.execute(
        f"""SELECT stay_id, participant_id, hotel, building, room_no, physical_room_type, verify_status,
                   checkin_at, checkout_at FROM stay_record
            WHERE participant_id IN ({ph}) AND status='active' ORDER BY checkin_at DESC""", pids).fetchall()}
    names = {r["participant_id"]: r["name"] for r in rows}
    by_room: dict[str, list[str]] = {}
    for pid, a in assignments.items():
        if a.get("room_id"):
            by_room.setdefault(a["room_id"], []).append(pid)
    prefs = {r["participant_id"]: dict(r) for r in conn.execute(
        f"""SELECT participant_id, needs_lodging, single_preference, accept_share, stay_start, stay_end,
                   special_needs FROM lodging_pref WHERE participant_id IN ({ph})""", pids).fetchall()}
    open_disc = {r["participant_id"] for r in conn.execute(
        f"""SELECT participant_id FROM discrepancy
            WHERE conference_id=? AND status='open' AND participant_id IN ({ph})""",
        [conference_id] + pids).fetchall() if r["participant_id"]}
    open_task = {r["related_participant_id"] for r in conn.execute(
        f"""SELECT related_participant_id FROM task
            WHERE conference_id=? AND status IN ('pending','in_progress')
              AND related_participant_id IN ({ph})""", [conference_id] + pids).fetchall()
        if r["related_participant_id"]}
    custom = {}
    for fv in conn.execute(
            f"""SELECT owner_id, field_id, value_json FROM field_value
                WHERE owner_type='participant' AND owner_id IN ({ph})""", pids).fetchall():
        custom.setdefault(fv["owner_id"], {})[fv["field_id"]] = json.loads(fv["value_json"])
    for row in rows:
        a = assignments.get(row["participant_id"]) or {}
        s = stays.get(row["participant_id"]) or {}
        pref = prefs.get(row["participant_id"]) or {}
        reasons = []
        if row["participant_id"] in open_disc:
            reasons.append("未解决差异")
        if row["participant_id"] in open_task:
            reasons.append("待处理任务")
        if row["contact_status"] in ("no_answer", "waiting_feedback"):
            reasons.append("联系未完成")
        if row["needs_verification"]:
            reasons.append("身份待核实")
        if row.get("arrival_status") == "delayed" and row["checkin_status"] != "checked_in":
            reasons.append("延迟到达")
        row.update({
            "custom": custom.get(row["participant_id"], {}),
            "assignment": ({
                "assignment_id": a.get("assignment_id"), "room_id": a.get("room_id"),
                "hotel": a.get("hotel"), "building": a.get("building"), "floor": a.get("floor"),
                "room_no": a.get("room_no"), "room_type_name": a.get("room_type_name"),
                "bed_no": a.get("bed_no"), "occupancy_mode": a.get("occupancy_mode"),
                "locked": bool(a.get("locked")), "stay_start": a.get("stay_start"),
                "stay_end": a.get("stay_end"), "status": a.get("status"),
            } if a else None),
            "stay": ({"hotel": s.get("hotel"), "building": s.get("building"), "room_no": s.get("room_no"),
                      "physical_room_type": s.get("physical_room_type"), "verify_status": s.get("verify_status"),
                      "checkin_at": s.get("checkin_at"), "checkout_at": s.get("checkout_at")} if s else None),
            "preference": ({"needs_lodging": bool(pref.get("needs_lodging")),
                            "single_preference": pref.get("single_preference"),
                            "accept_share": pref.get("accept_share"),
                            "stay_start": pref.get("stay_start"), "stay_end": pref.get("stay_end"),
                            "special_needs": pref.get("special_needs")} if pref else None),
            "actual_stayed": bool(s),
            "roommate_names": [names[x] for x in by_room.get(a.get("room_id"), [])
                               if x != row["participant_id"]] if a else [],
            "pending_arrangement": bool(
                (row.get("lodging_status") or "pending") == "pending" and not a
                and row.get("attendance_status") != "declined"),
            "coordination_reasons": reasons,
            "needs_coordination": bool(reasons),
        })
    return rows


def _bucket_stats(items: list[dict]) -> dict:
    return {
        "registered": len(items),
        "confirmed": sum(1 for x in items if x.get("attendance_status") == "confirmed"),
        "checked_in": sum(1 for x in items if x.get("checkin_status") == "checked_in"),
        "actual_stayed": sum(1 for x in items if x.get("actual_stayed")),
        "pending_arrangement": sum(1 for x in items if x.get("pending_arrangement")),
        "coordination": sum(1 for x in items if x.get("needs_coordination")),
    }


def insight_overview(conn, conference_id: str) -> dict:
    """进入会议后的默认总览：按省份 → 单位 → 人员，六个口径均与明细同源。"""
    conf = conn.execute("SELECT * FROM conference WHERE conference_id=?", (conference_id,)).fetchone()
    if not conf:
        raise LookupError("会议不存在")
    items = _overview_items(conn, conference_id)
    groups: dict[str, dict] = {}
    for p in items:
        province = p.get("province") or "未填写省份"
        g = groups.setdefault(province, {"key": province, "items": [], "orgs": {}})
        g["items"].append(p)
        org = p.get("org_name_snapshot") or "未填写单位"
        o = g["orgs"].setdefault(org, {"key": org, "items": []})
        o["items"].append(p)
    provinces = []
    for key, g in sorted(groups.items(), key=lambda kv: (-len(kv[1]["items"]), kv[0])):
        orgs = [{"key": ok, "stats": _bucket_stats(ov["items"]), "count": len(ov["items"]), "items": ov["items"]}
                for ok, ov in sorted(g["orgs"].items(), key=lambda kv: (-len(kv[1]["items"]), kv[0]))]
        provinces.append({"key": key, "stats": _bucket_stats(g["items"]), "count": len(g["items"]), "orgs": orgs})
    return {
        "conference": {"conference_id": conference_id, "name": conf["name"],
                       "start_date": conf["start_date"], "end_date": conf["end_date"],
                       "stay_start": conf["stay_start"], "stay_end": conf["stay_end"]},
        "total": _bucket_stats(items),
        "provinces": provinces,
        "items": items,
        "definitions": {
            "registered": "有效参会人员总数（不含已作废）",
            "confirmed": "参会状态为“确认参会”",
            "checked_in": "存在有效签到记录",
            "actual_stayed": "存在有效酒店实际入住记录（无论是否已核实）",
            "pending_arrangement": "住宿状态仍为待安排且没有有效正式住宿安排；确认不来不计入",
            "coordination": "存在未解决差异、未完成任务、联系未完成、身份待核实或延迟到达等需人工协调事项",
        },
    }


def insight_drill(conn, conference_id: str, *, metric: str, province: str = "", org: str = "") -> dict:
    data = insight_overview(conn, conference_id)
    items = data["items"]
    if province:
        items = [x for x in items if (x.get("province") or "未填写省份") == province]
    if org:
        items = [x for x in items if (x.get("org_name_snapshot") or "未填写单位") == org]
    rules = {
        "registered": lambda x: True,
        "confirmed": lambda x: x.get("attendance_status") == "confirmed",
        "checked_in": lambda x: x.get("checkin_status") == "checked_in",
        "actual_stayed": lambda x: x.get("actual_stayed"),
        "pending_arrangement": lambda x: x.get("pending_arrangement"),
        "coordination": lambda x: x.get("needs_coordination"),
    }
    if metric not in rules:
        raise ValueError("不支持的总览统计项：" + metric)
    selected = [x for x in items if rules[metric](x)]
    return {"metric": metric, "province": province, "org": org, "total": len(selected),
            "items": selected, "definition": data["definitions"][metric]}


def _pref_label(conn, conference_id: str, pref_row: dict | None) -> str:
    """原住宿意愿的中文摘要，供人员总览直接阅读。"""
    if not pref_row:
        return "未填写"
    parts = ["需要住宿" if pref_row.get("needs_lodging") else "不需要住宿"]
    single = {"must_single": "必须单住", "prefer_single": "优先单住", "no_preference": "单住无偏好"}
    parts.append(single.get(pref_row.get("single_preference") or "no_preference", "单住无偏好"))
    parts.append("接受合住" if pref_row.get("accept_share") else "不接受合住")
    try:
        priorities = json.loads(pref_row.get("priorities_json") or "[]")
    except (TypeError, ValueError):
        priorities = []
    if priorities:
        names = []
        for item in priorities:
            if not isinstance(item, dict):
                continue
            row = conn.execute("SELECT name FROM room_type WHERE room_type_id=?",
                               (item.get("room_type_id"),)).fetchone()
            if row:
                names.append(f"{row['name']}（{'合住' if item.get('occupancy') == 'shared' else '单住'}）")
        if names:
            parts.append("优先：" + "→".join(names))
    if pref_row.get("special_needs"):
        parts.append("特殊：" + str(pref_row["special_needs"]))
    return " · ".join(parts)


def overview(conn, filters: dict, group_by: str = "province", sort: str = "province",
             order: str = "asc") -> dict:
    sql = """SELECT p.*, c.name AS conference_name FROM participant p
             LEFT JOIN conference c ON c.conference_id=p.conference_id WHERE p.is_void=0"""
    params: list = []
    if filters.get("conference_id"):
        sql += " AND p.conference_id=?"
        params.append(filters["conference_id"])
    if filters.get("q"):
        q = f"%{filters['q']}%"
        sql += " AND (p.name LIKE ? OR p.phone LIKE ? OR p.org_name_snapshot LIKE ? OR p.note LIKE ?)"
        params += [q, q, q, q]
    for key, column in (("province", "p.province"), ("org_id", "p.org_id"), ("dept_id", "p.dept_id"),
                        ("title", "p.title"), ("level", "p.level"), ("gender", "p.gender"),
                        ("attendance_status", "p.attendance_status"), ("lodging_status", "p.lodging_status")):
        if filters.get(key):
            sql += f" AND {column}=?"
            params.append(filters[key])
    if filters.get("has_note"):
        sql += " AND COALESCE(p.note,'')<>''"
    if filters.get("needs_verification"):
        sql += " AND p.needs_verification=1"
    sort_map = {**GROUP_COLUMNS, "room_type": "lodging_status", "assignment": "lodging_status"}
    sort_col = sort_map.get(sort, sort if sort in ("name", "created_at", "age", "note") else "province")
    order_sql = "DESC" if str(order).lower() == "desc" else "ASC"
    sql += f" ORDER BY COALESCE(p.{sort_col}, '') {order_sql}, p.name"
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    # 自定义字段值一并带出，供总览显示列与按自定义字段分类
    custom_values: dict[str, dict] = {}
    if rows:
        ids = [r["participant_id"] for r in rows]
        for fv in conn.execute(
                "SELECT owner_id, field_id, value_json FROM field_value WHERE owner_type='participant' AND owner_id IN (%s)"
                % ",".join("?" * len(ids)), ids).fetchall():
            custom_values.setdefault(fv["owner_id"], {})[fv["field_id"]] = json.loads(fv["value_json"])
    if rows:
        ids = [r["participant_id"] for r in rows]
        ph = ",".join("?" * len(ids))
        assignments = {r["participant_id"]: dict(r) for r in conn.execute(
            f"""SELECT a.participant_id, a.room_id, a.bed_no, a.occupancy_mode, a.locked, a.status,
                       r.hotel, r.building, r.room_no, rt.name AS room_type_name
                FROM lodging_assignment a JOIN room r ON r.room_id=a.room_id
                LEFT JOIN room_type rt ON rt.room_type_id=r.room_type_id
                WHERE a.participant_id IN ({ph}) AND a.status<>'cancelled'""", ids).fetchall()}
        names = {r["participant_id"]: r["name"] for r in rows}
        by_room: dict[str, list[str]] = {}
        for pid, a in assignments.items():
            if a.get("room_id"):
                by_room.setdefault(a["room_id"], []).append(pid)
        prefs = {r["participant_id"]: dict(r) for r in conn.execute(
            f"""SELECT participant_id, needs_lodging, single_preference, accept_share, priorities_json,
                       special_needs, stay_start, stay_end
                FROM lodging_pref WHERE participant_id IN ({ph})""", ids).fetchall()}
    else:
        assignments, names, by_room, prefs = {}, {}, {}, {}
    for row in rows:
        a = assignments.get(row["participant_id"]) or {}
        row["custom"] = custom_values.get(row["participant_id"], {})
        row["note"] = row.get("note") or ""
        row["preference_text"] = _pref_label(conn, row.get("conference_id") or "", prefs.get(row["participant_id"]))
        row["assignment"] = ({
            "room_id": a.get("room_id"), "hotel": a.get("hotel"), "building": a.get("building"),
            "room_no": a.get("room_no"), "room_type_name": a.get("room_type_name"),
            "bed_no": a.get("bed_no"), "occupancy_mode": a.get("occupancy_mode"),
            "locked": bool(a.get("locked")), "status": a.get("status"),
            "label": " ".join(x for x in (a.get("hotel"), a.get("building"), a.get("room_no")) if x),
        } if a else None)
        row["roommate_names"] = [names[x] for x in by_room.get(a.get("room_id"), [])
                                 if x != row["participant_id"]] if a else []
    if str(group_by).startswith("custom:"):
        fid = group_by.split(":", 1)[1]
        for row in rows:
            value = row["custom"].get(fid)
            row["_custom_group"] = "、".join(map(str, value)) if isinstance(value, list) else (value or "未填写")
        group_col = "_custom_group"
    else:
        group_col = GROUP_COLUMNS.get(group_by, "province")
    groups: dict[str, int] = {}
    for row in rows:
        key = row.get(group_col) or "未填写"
        groups[str(key)] = groups.get(str(key), 0) + 1
    return {"items": rows, "groups": [{"key": k, "count": v} for k, v in sorted(groups.items())],
            "group_by": group_by, "total": len(rows)}


def batch_preview(conn, ids: list[str], changes: dict) -> dict:
    items, labels = [], {f["field_id"]: f["label"] for f in conn.execute(
        "SELECT field_id, label FROM field_def WHERE scope='participant'").fetchall()}
    for pid in ids:
        state = current_state(conn, "participant", pid)
        if not state or state.get("is_void"):
            continue
        diffs = []
        for key, new in changes.items():
            if key == "custom":
                for fid, value in (new or {}).items():
                    old = (state.get("custom") or {}).get(fid)
                    if old != value:
                        diffs.append({"field": labels.get(fid, fid), "before": old, "after": value})
                continue
            old = state.get(key)
            if old != new:
                diffs.append({"field": FIELD_LABELS.get(key, key), "before": old, "after": new})
        items.append({"participant_id": pid, "name": state.get("name"),
                      "conference_id": state.get("conference_id"), "diffs": diffs})
    return {"items": items, "changed": sum(1 for i in items if i["diffs"]), "total": len(items)}


def batch_update(conn, ids: list[str], changes: dict, *, audit: dict, device_id: str,
                 operator: str | None, sync_to_expert: bool = False, paths=None) -> dict:
    from ..core.backups import create_restore_point
    from ..db import transaction
    from ..config import load_paths

    paths = paths or load_paths()
    create_restore_point(conn, paths, reason="batch_update", manual=False)
    result = []
    with transaction(conn):
        for idx, pid in enumerate(ids, start=1):
            state = current_state(conn, "participant", pid)
            if not state or state.get("is_void"):
                continue
            item_audit = dict(audit)
            item_audit["description"] = f"{audit.get('description') or '批量修改'}（第 {idx} 人：{state.get('name')}）"
            try:
                res = update(conn, pid, changes, sync_to_expert=sync_to_expert,
                             device_id=device_id, operator=operator, audit=item_audit)
                result.append({"participant_id": pid, "name": state.get("name"),
                               "event_id": res["event"].get("event_id")})
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"批量修改第 {idx} 人（{state.get('name')}）失败，已全部回滚：{exc}") from exc
    return {"updated": len(result), "items": result}
