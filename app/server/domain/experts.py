"""永久专家数据库：唯一 ID、自定义字段、查重候选、身份确认。"""

from __future__ import annotations

import json
import re
import sqlite3

from ..core.events import current_state, register_applier, write_event
from ..core.ids import uuid7

COLUMNS = ("name", "gender", "phone", "phone_alt", "org_id", "dept_id", "province",
           "position", "title", "level", "age", "age_as_of", "note", "is_active", "merged_into")


def _origin_event(conn, obj_id):
    row = conn.execute(
        "SELECT origin_event_id FROM obj_version WHERE obj_type='expert' AND obj_id=? ORDER BY valid_from_seq ASC LIMIT 1",
        (obj_id,),
    ).fetchone()
    return row["origin_event_id"] if row else None


def _apply(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    if is_delete or state is None:
        conn.execute("DELETE FROM expert WHERE expert_id = ?", (obj_id,))
        conn.execute("DELETE FROM field_value WHERE owner_type = 'expert' AND owner_id = ?", (obj_id,))
        return
    from ..db import now_iso

    stamp = now_iso()
    conn.execute(
        """INSERT INTO expert
           (expert_id, name, gender, phone, phone_alt, org_id, dept_id, province, position, title, level, age, age_as_of, note,
            is_active, merged_into, created_at, updated_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(expert_id) DO UPDATE SET
             name=excluded.name, gender=excluded.gender, phone=excluded.phone, phone_alt=excluded.phone_alt,
             org_id=excluded.org_id, dept_id=excluded.dept_id, province=excluded.province,
             position=excluded.position, title=excluded.title, level=excluded.level, age=excluded.age,
             age_as_of=excluded.age_as_of, note=excluded.note, is_active=excluded.is_active,
             merged_into=excluded.merged_into, updated_at=excluded.updated_at""",
        (
            obj_id, state.get("name"), state.get("gender"), state.get("phone"), state.get("phone_alt"),
            state.get("org_id"), state.get("dept_id"), state.get("province"), state.get("position"),
            state.get("title"), state.get("level"), state.get("age"), state.get("age_as_of"), state.get("note"),
            int(bool(state.get("is_active", True))), state.get("merged_into"),
            stamp, stamp, _origin_event(conn, obj_id),
        ),
    )
    _sync_custom(conn, obj_id, state.get("custom") or {}, seq)


def _sync_custom(conn, expert_id: str, custom: dict, seq: int) -> None:
    existing = {
        row["field_id"] for row in conn.execute(
            "SELECT field_id FROM field_value WHERE owner_type = 'expert' AND owner_id = ?", (expert_id,)
        ).fetchall()
    }
    for field_id, value in custom.items():
        conn.execute(
            """INSERT INTO field_value (owner_type, owner_id, field_id, value_json, updated_seq)
               VALUES ('expert', ?, ?, ?, ?)
               ON CONFLICT(owner_type, owner_id, field_id) DO UPDATE SET value_json=excluded.value_json, updated_seq=excluded.updated_seq""",
            (expert_id, field_id, json.dumps(value, ensure_ascii=False), seq),
        )
        existing.discard(field_id)
    for field_id in existing:
        conn.execute("DELETE FROM field_value WHERE owner_type='expert' AND owner_id=? AND field_id=?", (expert_id, field_id))


register_applier("expert", _apply)


def _norm_phone(phone: str | None) -> str:
    return re.sub(r"[^0-9]", "", phone or "")


def _state_from_row(conn, row) -> dict:
    custom = {
        item["field_id"]: json.loads(item["value_json"])
        for item in conn.execute(
            "SELECT field_id, value_json FROM field_value WHERE owner_type='expert' AND owner_id=?", (row["expert_id"],)
        ).fetchall()
    }
    return {**{k: row[k] for k in COLUMNS}, "custom": custom}


def create(conn, payload: dict, *, device_id: str, operator: str | None) -> dict:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("姓名不能为空")
    org_id = payload.get("org_id") or None
    province = (payload.get("province") or "").strip() or None
    if org_id and not province:
        org = conn.execute("SELECT province FROM org WHERE org_id=?", (org_id,)).fetchone()
        province = org["province"] if org else None
    state = {
        "name": name,
        "gender": payload.get("gender") or "unknown",
        "phone": (payload.get("phone") or "").strip() or None,
        "phone_alt": (payload.get("phone_alt") or "").strip() or None,
        "org_id": org_id,
        "dept_id": payload.get("dept_id") or None,
        "province": province,
        "position": (payload.get("position") or "").strip() or None,
        "title": (payload.get("title") or "").strip() or None,
        "level": (payload.get("level") or "").strip() or None,
        "age": int(payload["age"]) if str(payload.get("age") or "").isdigit() else None,
        "age_as_of": payload.get("age_as_of") or None,
        "note": (payload.get("note") or "").strip() or None,
        "is_active": True,
        "merged_into": None,
        "custom": {k: v for k, v in (payload.get("custom") or {}).items() if v not in (None, "", [])},
    }
    eid = uuid7()
    event = write_event(
        conn, event_type="expert_create", category="expert",
        mutations=[{"obj_type": "expert", "obj_id": eid, "state": state}],
        device_id=device_id, operator=operator, source_type="界面新建",
        description=f"新增长期专家档案：{name}",
    )
    return {"expert_id": eid, "event": event}


def update(conn, expert_id: str, payload: dict, *, device_id: str, operator: str | None, audit: dict) -> dict:
    before = current_state(conn, "expert", expert_id)
    if not before:
        raise LookupError("专家不存在")
    after = dict(before)
    for key in COLUMNS:
        if key in payload:
            after[key] = payload[key]
    if "custom" in payload:
        after["custom"] = {**before.get("custom", {}), **{k: v for k, v in payload["custom"].items() if v not in (None, "", [])}}
    if not str(after.get("name") or "").strip():
        raise ValueError("姓名不能为空")
    if after.get("org_id") and not after.get("province"):
        org = conn.execute("SELECT province FROM org WHERE org_id=?", (after["org_id"],)).fetchone()
        after["province"] = org["province"] if org else after.get("province")
    event = write_event(
        conn, event_type="expert_update", category="expert",
        mutations=[{"obj_type": "expert", "obj_id": expert_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event, "expert": after}


def deactivate(conn, expert_id: str, *, device_id: str, operator: str | None, audit: dict) -> dict:
    before = current_state(conn, "expert", expert_id)
    if not before:
        raise LookupError("专家不存在")
    after = dict(before, is_active=False)
    event = write_event(
        conn, event_type="expert_deactivate", category="expert",
        mutations=[{"obj_type": "expert", "obj_id": expert_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event}


def list_all(conn, q: str = "", province: str = "", org_id: str = "", include_inactive: bool = False) -> list[dict]:
    sql = """SELECT e.*, o.standard_name AS org_name, d.name AS dept_name,
                    (SELECT COUNT(*) FROM participant p WHERE p.expert_id = e.expert_id AND p.is_void = 0) AS participation_count
             FROM expert e LEFT JOIN org o ON o.org_id = e.org_id LEFT JOIN dept d ON d.dept_id = e.dept_id WHERE 1=1"""
    params: list = []
    if not include_inactive:
        sql += " AND e.is_active = 1"
    if q:
        sql += " AND (e.name LIKE ? OR e.phone LIKE ? OR e.position LIKE ? OR e.title LIKE ?)"
        params += [f"%{q}%"] * 4
    if province:
        sql += " AND e.province = ?"
        params.append(province)
    if org_id:
        sql += " AND e.org_id = ?"
        params.append(org_id)
    sql += " ORDER BY e.name, e.created_at"
    rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def detail(conn, expert_id: str) -> dict:
    row = conn.execute(
        """SELECT e.*, o.standard_name AS org_name, d.name AS dept_name
           FROM expert e LEFT JOIN org o ON o.org_id=e.org_id LEFT JOIN dept d ON d.dept_id=e.dept_id
           WHERE e.expert_id=?""",
        (expert_id,),
    ).fetchone()
    if not row:
        raise LookupError("专家不存在")
    state = _state_from_row(conn, row)
    labels = {
        item["field_id"]: dict(item)
        for item in conn.execute(
            "SELECT field_id, label, data_type FROM field_def WHERE scope='expert'"
        ).fetchall()
    }
    custom = [
        {"field_id": fid, "label": labels.get(fid, {}).get("label", fid), "value": value}
        for fid, value in state["custom"].items()
    ]
    history = [
        dict(item) for item in conn.execute(
            """SELECT c.conference_id, c.name AS conference_name, c.start_date, c.status, p.participant_id
               FROM participant p JOIN conference c ON c.conference_id=p.conference_id
               WHERE p.expert_id=? AND p.is_void=0 ORDER BY c.start_date DESC""",
            (expert_id,),
        ).fetchall()
    ]
    return {**state, "expert_id": expert_id, "org_name": row["org_name"], "dept_name": row["dept_name"],
            "custom_fields": custom, "history": history}


def duplicate_groups(conn) -> list[dict]:
    rows = conn.execute("SELECT expert_id, name, gender, phone, org_id, province, position, title FROM expert WHERE is_active=1").fetchall()
    decided = {
        tuple(sorted([r["a_expert_id"], r["b_expert_id"]]))
        for r in conn.execute("SELECT a_expert_id, b_expert_id FROM identity_pair").fetchall()
    }
    groups: dict[str, dict] = {}

    def add(reason: str, key: str, items: list[dict]):
        if len(items) < 2:
            return
        gid = f"{reason}:{key}"
        groups[gid] = {"reason": reason, "key": key, "experts": items}

    by_phone: dict[str, list] = {}
    by_name_org: dict[str, list] = {}
    by_name_province: dict[str, list] = {}
    for row in rows:
        item = dict(row)
        phone = _norm_phone(row["phone"])
        if len(phone) >= 7:
            by_phone.setdefault(phone, []).append(item)
        if row["org_id"]:
            by_name_org.setdefault(f"{row['name']}|{row['org_id']}", []).append(item)
        if row["province"]:
            by_name_province.setdefault(f"{row['name']}|{row['province']}", []).append(item)

    for phone, items in by_phone.items():
        add("手机号相同", phone, items)
    for key, items in by_name_org.items():
        add("同单位同名", key, items)
    for key, items in by_name_province.items():
        add("同省份同名", key, items)

    result = []
    for group in groups.values():
        pairs = []
        items = group["experts"]
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                pair = tuple(sorted([items[i]["expert_id"], items[j]["expert_id"]]))
                if pair in decided:
                    continue
                pairs.append(list(pair))
        if pairs:
            group["pairs"] = pairs
            result.append(group)
    return result


def decide_pair(conn, a_id: str, b_id: str, decision: str, *, device_id: str, operator: str | None, audit: dict) -> dict:
    if decision not in ("same", "different"):
        raise ValueError("decision 只能是 same 或 different")
    if a_id == b_id:
        raise ValueError("不能与自己比较")
    pair_id = "pair_" + "".join(sorted([a_id, b_id]))
    state = {
        "a_expert_id": a_id, "b_expert_id": b_id, "decision": decision,
        "note": audit.get("description"), "decided_by": audit.get("requested_by"),
    }
    event = write_event(
        conn, event_type="identity_pair_decide", category="expert",
        mutations=[{"obj_type": "identity_pair", "obj_id": pair_id, "state": state}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"pair_id": pair_id, "event": event}


def _apply_pair(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    if is_delete or state is None:
        conn.execute("DELETE FROM identity_pair WHERE pair_id=?", (obj_id,))
        return
    from ..db import now_iso

    conn.execute(
        """INSERT INTO identity_pair (pair_id, a_expert_id, b_expert_id, decision, note, decided_by, decided_at, event_id)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(pair_id) DO UPDATE SET decision=excluded.decision, note=excluded.note,
             decided_by=excluded.decided_by, decided_at=excluded.decided_at""",
        (obj_id, state["a_expert_id"], state["b_expert_id"], state["decision"], state.get("note"),
         state.get("decided_by"), now_iso(), None),
    )


register_applier("identity_pair", _apply_pair)

