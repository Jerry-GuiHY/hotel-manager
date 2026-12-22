"""P4 房源动态释放与释放统计。

硬规则（需求第 7 条）：
- 未签到、未接电话、延迟到达都不得自动释放；
- 没有酒店入住记录不得直接认定为外住；
- 确认外住/确认取消参会后，必须核实实际入住情况才允许释放计划占用；
- 实际入住人员不得仅因参会状态变化被自动清除；
- 提前退房只释放确认不再使用的住宿日期；
- 人工锁定解除必须显式确认；合住一人取消不得释放整间；
- 释放必须记录原因、提出人、来源、事件、前后值和日期。
"""

from __future__ import annotations

import json
from datetime import date, timedelta

from ..core.events import current_state, merge_audit, register_applier, write_event
from ..core.ids import uuid7
from ..db import now_iso
from . import statuses, sync_conflicts
from .lodging_allocation import _overlap


def _apply_release(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        return
    conn.execute(
        """INSERT INTO release_record (release_id, conference_id, room_id, participant_id, assignment_id, bed_no,
           scope, days_json, reason, requested_by, source_type, source_ref, before_json, after_json, status,
           note, created_by, created_at, confirmed_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(release_id) DO UPDATE SET status=excluded.status, note=excluded.note""",
        (obj_id, state["conference_id"], state["room_id"], state.get("participant_id"),
         state.get("assignment_id"), state.get("bed_no"), state.get("scope") or "bed", state["days_json"],
         state["reason"], state.get("requested_by"), state.get("source_type"), state.get("source_ref"),
         state.get("before_json"), state.get("after_json"), state.get("status") or "confirmed",
         state.get("note"), state.get("created_by"), state.get("created_at") or now_iso(),
         state.get("confirmed_at") or now_iso(), state.get("created_event_id")),
    )


register_applier("release_record", _apply_release)


def _days(start, end):
    if not start or not end:
        return []
    try:
        d0 = date.fromisoformat(str(start)[:10])
        d1 = date.fromisoformat(str(end)[:10])
        if (d1 - d0).days > 3650:
            d1 = d0 + timedelta(days=3650)
        return [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]
    except ValueError:
        return []


def _active_stays(conn, participant_id, days):
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM stay_record WHERE participant_id=? AND status='active'", (participant_id,)).fetchall()]
    return [r for r in rows if any(_overlap(r.get("stay_start"), r.get("stay_end"), d, d) for d in days)]


def assess_person(conn, participant_id, days=None) -> dict:
    p = current_state(conn, "participant", participant_id)
    if not p:
        raise LookupError("人员不存在")
    cid = p["conference_id"]
    assignment = conn.execute(
        "SELECT * FROM lodging_assignment WHERE participant_id=? AND status<>'cancelled'", (participant_id,)).fetchone()
    assignment = dict(assignment) if assignment else None
    if not assignment:
        return {"participant_id": participant_id, "name": p.get("name"), "eligible": False,
                "blockers": ["no_assignment"], "messages": ["该人员当前没有正式住宿安排"], "assignment": None}
    conf = conn.execute("SELECT * FROM conference WHERE conference_id=?", (cid,)).fetchone()
    fallback_start = conf["stay_start"] or conf["start_date"] if conf else None
    fallback_end = conf["stay_end"] or conf["end_date"] if conf else None
    days = days or _days(assignment.get("stay_start") or fallback_start,
                         assignment.get("stay_end") or fallback_end)
    semantic_lodging = statuses.semantic_of(conn, cid, "lodging", p.get("lodging_status") or "")
    release_days = days
    if semantic_lodging == "lodging_checked_out":
        checkout_dates = [x.get("checkout_at") or x.get("stay_end") for x in _active_stays(conn, participant_id, days)
                          if x.get("checkout_at") or x.get("stay_end")]
        if checkout_dates:
            cutoff = max(checkout_dates)[:10]
            release_days = [d for d in days if d > cutoff]
    blockers, messages = [], []
    locked = bool(assignment.get("locked"))
    if locked:
        blockers.append("locked")
        messages.append("该住宿安排已人工锁定，解除锁定必须显式确认")
    stays = _active_stays(conn, participant_id, release_days)
    if stays:
        blockers.append("actual_stay")
        messages.append("存在酒店实际入住记录，不得释放；需先核实并在酒店侧处理退房")
    if p.get("checkin_status") != "checked_in":
        if p.get("contact_status") == "no_answer":
            blockers.append("no_answer")
            messages.append("未接电话不得释放房源，需继续联系")
        if p.get("arrival_status") == "delayed":
            blockers.append("delayed")
            messages.append("延迟到达不得释放房源")
    if p.get("checkin_status") == "checked_in" and semantic_lodging not in (
            "lodging_self", "lodging_cancelled", "lodging_checked_out"):
        blockers.append("still_staying")
        messages.append("该人员已签到且仍在计划住宿中，不能整间释放；如确认外住请先修改住宿状态")
    # RC2：实际入住日常业务已停用，不再以“缺少酒店入住记录”阻断释放；
    # 释放改为以正式安排、签到、联系和参会状态为准。历史入住记录若存在，仍作为安全约束保留。
    if p.get("attendance_status") == "declined" and stays:
        blockers.append("declined_but_stay")
        messages.append("确认不来但酒店仍显示实际入住，禁止释放并需核实")
    if not release_days:
        blockers.append("no_release_days")
        messages.append("没有需要释放的住宿日期")
    eligible = not blockers and bool(release_days)
    return {
        "participant_id": participant_id, "name": p.get("name"), "assignment": assignment,
        "days": release_days, "eligible": eligible, "blockers": blockers, "messages": messages,
        "checkin_status": p.get("checkin_status"), "contact_status": p.get("contact_status"),
        "attendance_status": p.get("attendance_status"), "lodging_status": p.get("lodging_status"),
        "actual_stay": stays,
    }


def preview(conn, conference_id, *, room_id=None, participant_ids=None, days=None) -> dict:
    if room_id:
        room = conn.execute("SELECT * FROM room WHERE room_id=? AND conference_id=?",
                            (room_id, conference_id)).fetchone()
        if not room:
            raise LookupError("房间不存在")
        people = [dict(r)["participant_id"] for r in conn.execute(
            "SELECT participant_id FROM lodging_assignment WHERE room_id=? AND status<>'cancelled'",
            (room_id,)).fetchall()]
        if not people:
            return {"room_id": room_id, "candidates": [], "eligible_whole_room": True,
                    "summary": {"people": 0, "eligible": 0, "blocked": 0}, "messages": ["房间没有任何正式住宿安排"]}
    else:
        people = participant_ids or []
    candidates = [assess_person(conn, pid, days) for pid in people]
    room_ids = {c["assignment"]["room_id"] for c in candidates if c.get("assignment")}
    eligible_whole = False
    if len(room_ids) == 1:
        rid = next(iter(room_ids))
        other = conn.execute(
            "SELECT COUNT(*) c FROM lodging_assignment WHERE room_id=? AND status<>'cancelled' AND participant_id NOT IN (%s)"
            % ",".join("?" * len(people)), (rid, *people)).fetchone()["c"]
        eligible_whole = all(c["eligible"] for c in candidates) and other == 0
    return {
        "room_id": room_id, "candidates": candidates,
        "eligible_whole_room": eligible_whole,
        "summary": {"people": len(candidates), "eligible": sum(1 for c in candidates if c["eligible"]),
                    "blocked": sum(1 for c in candidates if not c["eligible"]),
                    "whole_room_possible": eligible_whole},
        "messages": [m for c in candidates for m in c["messages"]],
    }


def confirm(conn, conference_id, *, room_id=None, participant_ids=None, days=None, reason, verification,
            allow_locked=False, device_id, operator, audit) -> dict:
    """正式释放。verification 必须明确已验证无实际入住（或已核实退房）。"""
    if not verification or verification.get("verified_no_actual_stay") is not True:
        raise ValueError("释放前必须核实实际入住情况；未核实不得释放房源")
    result = preview(conn, conference_id, room_id=room_id, participant_ids=participant_ids, days=days)
    candidates = result["candidates"]
    if not candidates:
        raise ValueError("没有可释放的住宿安排")
    blocked = [c for c in candidates if not c["eligible"]]
    if blocked:
        message = "；".join(f"{c['name']}：{c['messages'][0]}" for c in blocked if c["messages"])
        raise ValueError("以下人员不满足释放条件：" + message)
    locked = [c for c in candidates if c["assignment"]["locked"]]
    if locked and not allow_locked:
        raise ValueError("包含人工锁定的住宿安排；解除锁定必须显式确认 allow_locked")
    sync_conflicts.assert_no_conflict(
        conn,
        participant_ids=[c["participant_id"] for c in candidates],
        room_ids=[c["assignment"]["room_id"] for c in candidates],
        assignment_ids=[c["assignment"]["assignment_id"] for c in candidates],
        action="释放房源")
    mutations, releases = [], []
    for c in candidates:
        assignment = c["assignment"]
        release_days = c["days"]
        all_days = _days(assignment.get("stay_start"), assignment.get("stay_end"))
        scope = "room" if result["eligible_whole_room"] and len(candidates) == 1 else "bed"
        before = dict(assignment)
        if set(release_days) >= set(all_days):
            after = {**before, "status": "cancelled", "updated_at": now_iso()}
        else:
            # 提前退房：只缩短到最后一个需释放日期的前一天；或从释放首日截断
            first = min(release_days)
            if assignment.get("stay_start") and first <= assignment["stay_start"]:
                last = max(release_days)
                try:
                    new_start = (date.fromisoformat(last) + timedelta(days=1)).isoformat()
                except ValueError:
                    new_start = first
                after = {**before, "stay_start": new_start, "updated_at": now_iso()}
            else:
                try:
                    new_end = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
                except ValueError:
                    new_end = first
                after = {**before, "stay_end": new_end, "updated_at": now_iso()}
        mutations.append({"obj_type": "lodging_assignment", "obj_id": assignment["assignment_id"], "state": after})
        releases.append({
            "conference_id": conference_id, "room_id": assignment["room_id"],
            "participant_id": c["participant_id"], "assignment_id": assignment["assignment_id"],
            "bed_no": assignment.get("bed_no"), "scope": scope,
            "days_json": json.dumps(release_days, ensure_ascii=False), "reason": reason,
            "requested_by": audit.get("requested_by"), "source_type": audit.get("source_type"),
            "source_ref": audit.get("source_ref"), "before_json": json.dumps(before, ensure_ascii=False),
            "after_json": json.dumps(after, ensure_ascii=False), "status": "confirmed",
            "created_by": operator, "created_at": now_iso(),
        })
    def post(conn2, event_id):
        for rel in releases:
            rid = uuid7()
            conn2.execute(
                """INSERT INTO release_record (release_id, conference_id, room_id, participant_id, assignment_id,
                   bed_no, scope, days_json, reason, requested_by, source_type, source_ref, before_json, after_json,
                   status, created_by, created_at, confirmed_at, created_event_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rid, rel["conference_id"], rel["room_id"], rel["participant_id"], rel["assignment_id"],
                 rel["bed_no"], rel["scope"], rel["days_json"], rel["reason"], rel["requested_by"],
                 rel["source_type"], rel["source_ref"], rel["before_json"], rel["after_json"], "confirmed",
                 rel["created_by"], rel["created_at"], now_iso(), event_id))

    event = write_event(conn, event_type="lodging_release", category="lodging", conference_id=conference_id,
                        mutations=mutations, device_id=device_id, operator=operator, require_reason=True,
                        **merge_audit(audit, description=reason), post_apply=post)
    return {"event": event, "released": len(candidates), "room_id": room_id,
            "whole_room": result["eligible_whole_room"], "details": candidates}


def _room_status_semantic(conn, room_id):
    row = conn.execute("SELECT semantic FROM room_status WHERE room_id=?", (room_id,)).fetchone()
    return row["semantic"] if row else None


def stats(conn, conference_id, *, hotel=None, building=None, room_type_id=None, day=None) -> dict:
    conf = conn.execute("SELECT * FROM conference WHERE conference_id=?", (conference_id,)).fetchone()
    if not conf:
        raise LookupError("会议不存在")
    day = day or (conf["stay_start"] or conf["start_date"] or date.today().isoformat())
    sql = """SELECT r.*, t.name AS type_name, t.code AS type_code FROM room r
             JOIN room_type t ON t.room_type_id=r.room_type_id WHERE r.conference_id=?"""
    params = [conference_id]
    for key, column in (("hotel", "r.hotel"), ("building", "r.building"), ("room_type_id", "r.room_type_id")):
        if locals()[key]:
            sql += f" AND {column}=?"
            params.append(locals()[key])
    rooms = [dict(r) for r in conn.execute(sql, params).fetchall()]
    assignments = [dict(r) for r in conn.execute(
        """SELECT a.*, p.name, p.attendance_status, p.checkin_status, p.contact_status, p.arrival_status,
                  p.lodging_status
           FROM lodging_assignment a JOIN participant p ON p.participant_id=a.participant_id
           WHERE a.conference_id=? AND a.status<>'cancelled'""", (conference_id,)).fetchall()]
    stays = [dict(r) for r in conn.execute(
        "SELECT * FROM stay_record WHERE conference_id=? AND status='active'", (conference_id,)).fetchall()]
    releases = [dict(r) for r in conn.execute(
        "SELECT * FROM release_record WHERE conference_id=? AND status='confirmed'", (conference_id,)).fetchall()]
    plans = {r["participant_id"]: dict(r) for r in conn.execute(
        "SELECT * FROM arrival_plan WHERE conference_id=?", (conference_id,)).fetchall()}

    per_room = {}
    for room in rooms:
        per_room[room["room_id"]] = {"room": room, "planned": [], "actual": [], "released": []}
    for a in assignments:
        a_start = a.get("stay_start") or conf["stay_start"] or conf["start_date"]
        a_end = a.get("stay_end") or conf["stay_end"] or conf["end_date"]
        if a["room_id"] in per_room and a_start and a_end and _overlap(a_start, a_end, day, day):
            per_room[a["room_id"]]["planned"].append(a)
    for s in stays:
        for room in rooms:
            if (s.get("hotel") or "") == (room.get("hotel") or "") and (s.get("building") or "") == (room.get("building") or "") \
                    and s.get("room_no") and s.get("room_no") == room.get("room_no") \
                    and _overlap(s.get("stay_start"), s.get("stay_end"), day, day):
                per_room[room["room_id"]]["actual"].append(s)
                break
    for rel in releases:
        if rel["room_id"] in per_room and day in json.loads(rel["days_json"] or "[]"):
            per_room[rel["room_id"]]["released"].append(rel)

    buckets = {k: {"people": set(), "rooms": set()} for k in (
        "planned", "actual", "must_retain", "no_answer", "delayed", "declined", "external",
        "pending_release", "confirmed_release", "vacant", "unavailable", "reserved")}
    releasable_beds = 0
    releasable_rooms = 0
    room_primary = {}
    for rid, info in per_room.items():
        room = info["room"]
        if room["status"] == "unavailable":
            buckets["unavailable"]["rooms"].add(rid)
            room_primary[rid] = "unavailable"
            continue
        semantic = _room_status_semantic(conn, rid)
        if room["status"] == "locked" or semantic == "room_locked":
            buckets["must_retain"]["rooms"].add(rid)
            room_primary[rid] = "locked"
            continue
        if int(room["reserved_beds"] or 0) > 0 and not info["planned"]:
            buckets["reserved"]["rooms"].add(rid)
            room_primary[rid] = "reserved"
            continue
        if info["actual"]:
            buckets["actual"]["rooms"].add(rid)
            buckets["must_retain"]["rooms"].add(rid)
            for s in info["actual"]:
                if s.get("participant_id"):
                    buckets["actual"]["people"].add(s["participant_id"])
            room_primary[rid] = "actual"
        elif info["planned"]:
            buckets["planned"]["rooms"].add(rid)
            room_primary[rid] = "planned"
            for a in info["planned"]:
                buckets["planned"]["people"].add(a["participant_id"])
        else:
            buckets["vacant"]["rooms"].add(rid)
            room_primary[rid] = "vacant"
        for a in info["planned"]:
            p = a["participant_id"]
            semantic_l = statuses.semantic_of(conn, conference_id, "lodging", a.get("lodging_status") or "")
            if a.get("contact_status") == "no_answer":
                buckets["no_answer"]["people"].add(p)
                buckets["no_answer"]["rooms"].add(rid)
                buckets["must_retain"]["rooms"].add(rid)
            if a.get("arrival_status") == "delayed" or (plans.get(p, {}).get("delayed")):
                buckets["delayed"]["people"].add(p)
                buckets["delayed"]["rooms"].add(rid)
                buckets["must_retain"]["rooms"].add(rid)
            if a.get("attendance_status") == "declined":
                buckets["declined"]["people"].add(p)
                buckets["declined"]["rooms"].add(rid)
                if any(s.get("participant_id") == p for s in info["actual"]):
                    buckets["must_retain"]["rooms"].add(rid)
            if semantic_l == "lodging_self":
                buckets["external"]["people"].add(p)
                buckets["external"]["rooms"].add(rid)
            if a.get("checkin_status") != "checked_in" and a.get("contact_status") != "no_answer" \
                    and a.get("arrival_status") != "delayed":
                buckets["must_retain"]["rooms"].add(rid)
        for rel in info["released"]:
            if rel.get("participant_id"):
                buckets["confirmed_release"]["people"].add(rel["participant_id"])
            buckets["confirmed_release"]["rooms"].add(rid)
            if rel["scope"] == "room":
                releasable_rooms += 1
        # 待核实释放：满足放弃住宿语义但尚未有释放记录
        for a in info["planned"]:
            semantic_l = statuses.semantic_of(conn, conference_id, "lodging", a.get("lodging_status") or "")
            if semantic_l in ("lodging_self", "lodging_cancelled", "lodging_checked_out"):
                if a["participant_id"] not in buckets["confirmed_release"]["people"]:
                    buckets["pending_release"]["people"].add(a["participant_id"])
                    buckets["pending_release"]["rooms"].add(rid)
        # 可释放床位：计划占用中可释放人员 + 空床位（非独占）
        approved_people = buckets["confirmed_release"]["people"]
        beds = 0
        for a in info["planned"]:
            if a["participant_id"] in approved_people:
                beds += 1
        if not info["planned"] and not info["actual"]:
            beds += max(0, int(room["max_occupancy"] or 0) - int(room["reserved_beds"] or 0))
        releasable_beds += beds
        if beds >= max(1, int(room["max_occupancy"] or 1)) and not info["actual"]:
            releasable_rooms += 1

    def pack(key):
        return {"people": len(buckets[key]["people"]), "rooms": len(buckets[key]["rooms"])}

    return {
        "date": day, "conference_id": conference_id,
        "filters": {"hotel": hotel, "building": building, "room_type_id": room_type_id},
        "counts": {
            "actual_occupied_rooms": pack("actual"),
            "planned_occupied_rooms": pack("planned"),
            "must_retain_rooms": pack("must_retain"),
            "no_answer": pack("no_answer"),
            "delayed": pack("delayed"),
            "declined": pack("declined"),
            "external_stay": pack("external"),
            "pending_release": pack("pending_release"),
            "confirmed_release": pack("confirmed_release"),
            "vacant": pack("vacant"),
            "unavailable": pack("unavailable"),
            "reserved": pack("reserved"),
        },
        "releasable_whole_rooms": releasable_rooms,
        "releasable_beds": releasable_beds,
        "room_total": len(rooms),
        "room_primary": room_primary,
        "primary_counts": {k: sum(1 for v in room_primary.values() if v == k)
                           for k in set(room_primary.values())},
        "details": {rid: {"planned": [a["participant_id"] for a in info["planned"]],
                          "actual": [s.get("participant_id") for s in info["actual"]],
                          "released": [r["participant_id"] for r in info["released"]],
                          "primary": room_primary.get(rid),
                          "flags": {
                              "actual": rid in buckets["actual"]["rooms"],
                              "planned": rid in buckets["planned"]["rooms"],
                              "must_retain": rid in buckets["must_retain"]["rooms"],
                              "pending_release": rid in buckets["pending_release"]["rooms"],
                              "confirmed_release": rid in buckets["confirmed_release"]["rooms"],
                              "vacant": rid in buckets["vacant"]["rooms"],
                          }}
                    for rid, info in per_room.items()},
        "definitions": {
            "整间房统计": "room_primary 为互斥分类：不可用 > 锁定/预留 > 实际占用 > 计划占用 > 空闲；同一房间只计入一类。",
            "涉及房间数": "按人员状态分类统计时，同一房间若涉及多种状态可在不同分类中出现，但同一分类内不重复；整间房可释放数使用互斥分类。",
            "可释放整间房": "房间无实际入住、无锁定/预留、全部计划占用人员均已确认释放，或本就空闲。",
            "可释放床位": "已确认释放的人员床位 + 空闲房间的可分配床位；实际入住、未签到、未接电话、延迟到达、锁定床位不计入。",
        },
    }
