"""P3 房源：自定义房型、房间库存、按日期统计与预留。"""

from __future__ import annotations

import sqlite3

from ..core.events import current_state, register_applier, write_event
from ..core.ids import uuid7
from ..db import now_iso


def _upsert(table, key, obj_id, state, columns):
    values = [state.get(c) for c in columns]
    marks = ",".join("?" * len(columns))
    updates = ",".join(f"{c}=excluded.{c}" for c in columns if c != key)
    sql = (f"INSERT INTO {table} ({key},{','.join(columns)}) VALUES (?,{marks}) "
           f"ON CONFLICT({key}) DO UPDATE SET {updates}")
    return sql, [obj_id, *values]


def _apply_room_type(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("UPDATE room_type SET is_active=0 WHERE room_type_id=?", (obj_id,))
        return
    state = {**state, "is_active": int(bool(state.get("is_active", 1))), "updated_at": state.get("updated_at") or now_iso(),
             "created_at": state.get("created_at") or now_iso()}
    sql, params = _upsert("room_type", "room_type_id", obj_id, state,
                          ["code", "name", "conference_id", "max_occupancy", "price_single", "price_shared",
                           "sort_order", "reserved_beds", "note", "is_active", "created_at", "updated_at"])
    conn.execute(sql, params)


def _apply_room(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("DELETE FROM room WHERE room_id=?", (obj_id,))
        return
    state = {**state, "updated_at": state.get("updated_at") or now_iso(), "created_at": state.get("created_at") or now_iso()}
    sql, params = _upsert("room", "room_id", obj_id, state,
                          ["conference_id", "room_type_id", "hotel", "building", "floor", "room_no",
                           "internal_code", "max_occupancy", "status", "reserved_beds", "stay_start",
                           "stay_end", "note", "sort_order", "created_at", "updated_at"])
    conn.execute(sql, params)


register_applier("room_type", _apply_room_type)
register_applier("room", _apply_room)


def _conf(conn, conference_id):
    row = conn.execute("SELECT * FROM conference WHERE conference_id=?", (conference_id,)).fetchone()
    if not row:
        raise LookupError("会议不存在")
    return dict(row)


def _type_state(row):
    return {
        "conference_id": row["conference_id"], "code": row["code"], "name": row["name"],
        "max_occupancy": int(row["max_occupancy"]), "price_single": row["price_single"],
        "price_shared": row["price_shared"], "sort_order": int(row["sort_order"]),
        "reserved_beds": int(row["reserved_beds"]), "note": row["note"],
        "is_active": bool(row["is_active"]), "updated_at": now_iso(),
    }


def _room_state(row):
    keys = ("conference_id", "room_type_id", "hotel", "building", "floor", "room_no", "internal_code",
            "max_occupancy", "status", "reserved_beds", "stay_start", "stay_end", "note", "sort_order")
    return {**{k: row[k] for k in keys}, "updated_at": now_iso()}


def list_room_types(conn, conference_id):
    rows = conn.execute(
        """SELECT rt.*, (SELECT COUNT(*) FROM room r WHERE r.room_type_id=rt.room_type_id AND r.status<>'unavailable') AS room_count,
                  (SELECT COALESCE(SUM(r.max_occupancy),0) FROM room r WHERE r.room_type_id=rt.room_type_id AND r.status<>'unavailable') AS bed_count
           FROM room_type rt WHERE rt.conference_id=? ORDER BY rt.sort_order, rt.name""", (conference_id,)
    ).fetchall()
    return [{**dict(r), "is_active": bool(r["is_active"])} for r in rows]


def create_room_type(conn, conference_id, payload, *, device_id, operator):
    _conf(conn, conference_id)
    code = str(payload.get("code") or "").strip()
    name = str(payload.get("name") or "").strip()
    if not code or not name:
        raise ValueError("房型编号与名称不能为空")
    if conn.execute("SELECT 1 FROM room_type WHERE conference_id=? AND code=?", (conference_id, code)).fetchone():
        raise ValueError("房型编号已存在")
    capacity = int(payload.get("max_occupancy") or 1)
    if capacity < 1 or capacity > 20:
        raise ValueError("每间最大入住人数须在 1–20 之间")
    obj_id = uuid7()
    state = {
        "conference_id": conference_id, "code": code, "name": name, "max_occupancy": capacity,
        "price_single": payload.get("price_single"), "price_shared": payload.get("price_shared"),
        "sort_order": int(payload.get("sort_order") or 100), "reserved_beds": max(0, int(payload.get("reserved_beds") or 0)),
        "note": payload.get("note"), "is_active": True,
    }
    event = write_event(conn, event_type="room_type_create", category="lodging", conference_id=conference_id,
                        mutations=[{"obj_type": "room_type", "obj_id": obj_id, "state": state}],
                        device_id=device_id, operator=operator, source_type="房源配置",
                        description=f"新增自定义房型：{name}（{code}）")
    return {"room_type_id": obj_id, "event": event}


def update_room_type(conn, room_type_id, payload, *, device_id, operator, audit):
    before = current_state(conn, "room_type", room_type_id)
    if not before:
        raise LookupError("房型不存在")
    after = {**before, **_type_state({**before, **{k: payload.get(k, before.get(k)) for k in before}})}
    for key in ("code", "name", "max_occupancy", "price_single", "price_shared", "sort_order",
                "reserved_beds", "note", "is_active"):
        if key in payload:
            after[key] = payload[key]
    after["is_active"] = bool(after.get("is_active", 1))
    if not str(after.get("name") or "").strip() or not str(after.get("code") or "").strip():
        raise ValueError("房型编号与名称不能为空")
    if conn.execute("SELECT 1 FROM room_type WHERE conference_id=? AND code=? AND room_type_id<>?",
                    (before["conference_id"], after["code"], room_type_id)).fetchone():
        raise ValueError("房型编号已存在")
    event = write_event(conn, event_type="room_type_update", category="lodging", conference_id=before["conference_id"],
                        mutations=[{"obj_type": "room_type", "obj_id": room_type_id, "state": after}],
                        device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"event": event}


def list_rooms(conn, conference_id, room_type_id=None):
    sql = """SELECT r.*, t.name AS room_type_name, t.code AS room_type_code,
             (SELECT COUNT(*) FROM lodging_assignment a WHERE a.room_id=r.room_id AND a.status NOT IN ('cancelled')) AS assigned_count
             FROM room r JOIN room_type t ON t.room_type_id=r.room_type_id
             WHERE r.conference_id=?"""
    params = [conference_id]
    if room_type_id:
        sql += " AND r.room_type_id=?"
        params.append(room_type_id)
    sql += " ORDER BY t.sort_order, r.sort_order, r.internal_code"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def create_room(conn, conference_id, payload, *, device_id, operator):
    _conf(conn, conference_id)
    rt = conn.execute("SELECT * FROM room_type WHERE room_type_id=? AND conference_id=?",
                      (payload.get("room_type_id"), conference_id)).fetchone()
    if not rt:
        raise ValueError("房型不存在或不属于本会议")
    capacity = int(payload.get("max_occupancy") or rt["max_occupancy"])
    if capacity < 1 or capacity > int(rt["max_occupancy"]):
        raise ValueError("房间最大入住人数不能超过房型上限")
    count = conn.execute("SELECT COUNT(*) c FROM room WHERE conference_id=? AND room_type_id=?",
                         (conference_id, rt["room_type_id"])).fetchone()["c"]
    internal = str(payload.get("internal_code") or f"{rt['code']}-{count + 1:03d}").strip()
    if conn.execute("SELECT 1 FROM room WHERE conference_id=? AND internal_code=?", (conference_id, internal)).fetchone():
        raise ValueError("内部房间编号已存在")
    obj_id = uuid7()
    state = {
        "conference_id": conference_id, "room_type_id": rt["room_type_id"], "hotel": payload.get("hotel"),
        "building": payload.get("building"), "floor": payload.get("floor"), "room_no": payload.get("room_no"),
        "internal_code": internal, "max_occupancy": capacity, "status": payload.get("status") or "available",
        "reserved_beds": max(0, int(payload.get("reserved_beds") or 0)),
        "stay_start": payload.get("stay_start"), "stay_end": payload.get("stay_end"),
        "note": payload.get("note"), "sort_order": int(payload.get("sort_order") or 100),
    }
    if state["reserved_beds"] > capacity:
        raise ValueError("预留床位数不能超过房间容量")
    event = write_event(conn, event_type="room_create", category="lodging", conference_id=conference_id,
                        mutations=[{"obj_type": "room", "obj_id": obj_id, "state": state}],
                        device_id=device_id, operator=operator, source_type="房源配置",
                        description=f"新增房间：{internal}")
    return {"room_id": obj_id, "internal_code": internal, "event": event}


def update_room(conn, room_id, payload, *, device_id, operator, audit):
    before = current_state(conn, "room", room_id)
    if not before:
        raise LookupError("房间不存在")
    after = {**before, **payload, "updated_at": now_iso()}
    if int(after.get("max_occupancy") or 0) < 1:
        raise ValueError("房间容量必须大于 0")
    if int(after.get("reserved_beds") or 0) > int(after.get("max_occupancy") or 0):
        raise ValueError("预留床位数不能超过房间容量")
    if str(after.get("status")) == "unavailable" and conn.execute(
            "SELECT 1 FROM lodging_assignment WHERE room_id=? AND status NOT IN ('cancelled')", (room_id,)).fetchone():
        raise ValueError("房间仍有有效住宿安排，不能直接标记为不可用")
    event = write_event(conn, event_type="room_update", category="lodging", conference_id=before["conference_id"],
                        mutations=[{"obj_type": "room", "obj_id": room_id, "state": after}],
                        device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"event": event}


def _date_in_range(day, start, end):
    return (not start or start <= day) and (not end or day <= end)


def stats(conn, conference_id, day=None):
    conf = _conf(conn, conference_id)
    day = day or conf.get("stay_start") or conf.get("start_date")
    if not day:
        from datetime import date
        day = date.today().isoformat()
    rooms = conn.execute("SELECT r.*, t.name AS type_name FROM room r JOIN room_type t ON t.room_type_id=r.room_type_id "
                         "WHERE r.conference_id=?", (conference_id,)).fetchall()
    rows = [dict(r) for r in rooms]
    assignments = [dict(a) for a in conn.execute(
        "SELECT a.*, p.name, p.gender FROM lodging_assignment a JOIN participant p ON p.participant_id=a.participant_id "
        "WHERE a.conference_id=? AND a.status NOT IN ('cancelled')", (conference_id,)).fetchall()]
    by_room = {}
    for a in assignments:
        start = a.get("stay_start") or conf.get("stay_start")
        end = a.get("stay_end") or conf.get("stay_end")
        if _date_in_range(day, start, end):
            by_room.setdefault(a["room_id"], []).append(a)
    total_rooms = len(rows)
    physical_beds = sum(int(r["max_occupancy"]) for r in rows if r["status"] != "unavailable")
    arranged = sum(len(v) for v in by_room.values())
    occupied_rooms = sum(1 for r in rows if by_room.get(r["room_id"]))
    exclusive = shareable = shared = reserved = vacant = unavailable = 0
    allocatable = 0
    allocatable_rooms = 0
    empty_allocatable_rooms = 0
    locked_rooms = 0
    occupied_beds = 0
    for r in rows:
        occ = by_room.get(r["room_id"], [])
        occupied_beds += len(occ)
        if r["status"] == "locked":
            locked_rooms += 1
        if r["status"] == "unavailable":
            unavailable += 1
            continue
        if not occ and int(r["reserved_beds"] or 0) > 0:
            reserved += 1
        elif len(occ) >= 2:
            shared += 1
        elif len(occ) == 1 and occ[0]["occupancy_mode"] in ("single", "exclusive"):
            exclusive += 1
        elif len(occ) == 1:
            shareable += 1
        elif not occ:
            vacant += 1
        if occ and any(a["occupancy_mode"] == "exclusive" for a in occ):
            continue
        if r["status"] == "locked":
            continue
        beds = max(0, int(r["max_occupancy"]) - int(r["reserved_beds"] or 0) - len(occ))
        allocatable += beds
        if beds > 0:
            allocatable_rooms += 1
            if not occ:
                empty_allocatable_rooms += 1
    locked_assignment_beds = sum(1 for a in assignments if a["locked"] and a["room_id"] in by_room)
    reserved_beds_total = sum(int(r["reserved_beds"] or 0) for r in rows if r["status"] != "unavailable")
    eligible = conn.execute(
        """SELECT COUNT(*) c FROM participant p JOIN lodging_pref lp ON lp.participant_id=p.participant_id
           WHERE p.conference_id=? AND p.is_void=0 AND p.attendance_status<>'declined' AND p.lodging_status NOT IN ('self','none')
           AND lp.needs_lodging=1 AND lp.status='active'""", (conference_id,)).fetchone()["c"]
    assigned_ids = {a["participant_id"] for a in assignments}
    pending_ids = set()
    for row in conn.execute(
            """SELECT p.participant_id FROM participant p JOIN lodging_pref lp ON lp.participant_id=p.participant_id
               WHERE p.conference_id=? AND p.is_void=0 AND p.attendance_status<>'declined'
               AND p.lodging_status NOT IN ('self','none') AND lp.needs_lodging=1 AND lp.status='active'""",
            (conference_id,)).fetchall():
        pending_ids.add(row["participant_id"])
    pending = len(pending_ids - assigned_ids)
    coordinating = conn.execute("SELECT COUNT(*) c FROM roommate_request WHERE conference_id=? AND status IN ('pending','unregistered')",
                                 (conference_id,)).fetchone()["c"]
    return {
        "date": day,
        "conference_id": conference_id,
        "room_total": total_rooms,
        "physical_beds": physical_beds,
        "theoretical_max": sum(int(r["max_occupancy"]) for r in rows if r["status"] != "unavailable"),
        "arranged": arranged,
        "occupied_beds": occupied_beds,
        "locked_assignment_beds": locked_assignment_beds,
        "reserved_beds": reserved_beds_total,
        "locked_rooms": locked_rooms,
        "occupied_rooms": occupied_rooms,
        "reserved_rooms": reserved,
        "exclusive_rooms": exclusive,
        "shareable_rooms": shareable,
        "shared_rooms": shared,
        "vacant_rooms": vacant,
        "unavailable_rooms": unavailable,
        "allocatable_beds": allocatable,
        "allocatable_rooms": allocatable_rooms,
        "empty_allocatable_rooms": empty_allocatable_rooms,
        "pending": pending,
        "coordinating": coordinating,
        "unassigned": pending,
        "definitions": {
            "room_categories": "不可用房、预留（无入住且预留>0）、独占、可补位、已合住、空闲六类互斥；预留且有人入住时计入实际占用类别。",
            "allocatable_beds": "仅统计可用房间、扣除预留与已占床位；独占房间剩余床位不计入。",
            "arranged": "当前日期有有效住宿安排的人数，不等于床位总数。",
            "occupied_beds": "当前日期已占用的物理床位数量。",
            "locked_assignment_beds": "已占用且被人工锁定、自动分房不可改写的床位。",
            "reserved_beds": "所有可用房间配置的预留床位总数；与已占床位分别统计。",
            "locked_rooms": "被人工整体锁定、不参与自动分房的房间数量。",
            "allocatable_rooms": "当前日期至少还有 1 个可分配床位的房间数量，不等于可分配整间空房数量。",
            "empty_allocatable_rooms": "当前日期完全空置且至少还有 1 个可分配床位的整间房数量。",
        },
    }
