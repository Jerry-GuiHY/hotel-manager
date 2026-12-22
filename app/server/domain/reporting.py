"""P5 统一统计口径：住宿意愿满足度、房源统计、住宿分类集合。

当前报表与历史时点报表都调用这里的函数，不按页面分别实现。
分类互斥规则：
- 自行住宿：明确不需要会议住宿或住宿状态为自行住宿/无需住宿；
- 满足原意愿：有正式安排且不违反单住、合住、拒绝房型、指定合住、日期覆盖；
- 需要协调：需要住宿但没有安排，或安排与意愿存在差异/冲突；
合住表、签到表、入住表属于不同业务维度，允许与总表重叠，但必须明确标识。
"""

from __future__ import annotations

import json
from datetime import date, timedelta

from .snapshot import Snapshot

SELF_LODGING_SEMANTICS = {"lodging_self", "lodging_none"}
DECLINED_CANCEL = "attendance_declined"


def _j(value, default):
    if value is None:
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except Exception:  # noqa: BLE001
        return default


def _pref_current(pref: dict) -> dict:
    current = _j(pref.get("current_json"), None) or pref.get("current") or {}
    merged = {**pref, **current}
    for key in ("priorities", "rejects", "preferred_roommates"):
        merged[key] = _j(merged.get(key), []) if not isinstance(merged.get(key), list) else merged[key]
        if isinstance(merged.get(key), str):
            merged[key] = _j(merged[key], [])
    return merged


def _dates_overlap(a_start, a_end, b_start, b_end) -> bool:
    if not a_start or not a_end or not b_start or not b_end:
        return True
    return a_start <= b_end and b_start <= a_end


def assignment_roommates(snap: Snapshot, assignment: dict) -> list[dict]:
    room_id = assignment.get("room_id")
    members = snap.assignments_in_room(room_id)
    return [a for a in members if a.get("participant_id") != assignment.get("participant_id")]


def classify_lodging(snap: Snapshot, participant: dict) -> dict:
    """返回唯一分类：satisfied / coordinate / self / conflict。"""
    pid = participant.get("participant_id")
    pref = snap.pref_of(pid)
    current = _pref_current(pref) if pref else {}
    needs = current.get("needs_lodging", pref.get("needs_lodging", 1) if pref else 1)
    needs = bool(needs)
    lodging_status = participant.get("lodging_status")
    if lodging_status == "self" or (pref is not None and not needs):
        return {"code": "self", "status": "green", "label": "自行住宿", "reasons": [],
                "participant_id": pid, "needs_lodging": False}
    assignment = snap.assignment_of(pid)
    if not needs:
        if assignment:
            return {"code": "conflict", "status": "red", "label": "需要协调",
                    "reasons": ["明确不需要会议住宿，但仍有正式住宿安排"], "participant_id": pid,
                    "needs_lodging": False}
        return {"code": "self", "status": "green", "label": "自行住宿", "reasons": [],
                "participant_id": pid, "needs_lodging": False}
    if not assignment:
        return {"code": "coordinate", "status": "yellow", "label": "需要协调",
                "reasons": ["需要会议住宿，但尚未正式安排"], "participant_id": pid,
                "needs_lodging": True}

    room = snap.room_of(assignment.get("room_id")) or {}
    room_type = snap.room_type_of(room.get("room_type_id")) or {}
    reasons: list[str] = []
    conflict = False
    occupied = "exclusive" if assignment.get("occupancy_mode") in ("exclusive", "single") else "shared"

    single_pref = current.get("single_preference") or "no_preference"
    accept_share = bool(current.get("accept_share", True))
    if single_pref == "must_single" and occupied != "exclusive":
        conflict = True
        reasons.append("明确要求单住，但当前为合住安排")
    elif not accept_share and occupied != "exclusive":
        conflict = True
        reasons.append("不接受合住，但当前为合住安排")
    elif single_pref == "prefer_single" and occupied != "exclusive":
        reasons.append("倾向单住，当前为合住安排")

    rejects = current.get("rejects") or []
    if any(r.get("room_type_id") == room.get("room_type_id") for r in rejects if isinstance(r, dict)):
        conflict = True
        reasons.append("安排了其明确拒绝的房型：" + str(room_type.get("name") or room.get("room_type_id")))

    priorities = current.get("priorities") or []
    if isinstance(priorities, list) and priorities:
        match = []
        for i, item in enumerate(priorities):
            if not isinstance(item, dict) or item.get("room_type_id") != room.get("room_type_id"):
                continue
            want = item.get("occupancy") or "single"
            want = "exclusive" if want in ("single", "exclusive") else "shared"
            if want == occupied:
                match.append(i)
        if not match:
            reasons.append("当前房型/入住方式不在其房型优先顺序内")
        elif match[0] > 0:
            reasons.append("安排在其第 %d 优先房型，而非第一优先" % (match[0] + 1))

    preferred = current.get("preferred_roommates") or []
    if isinstance(preferred, list) and preferred:
        names = []
        for item in preferred:
            if isinstance(item, dict):
                names.append(item.get("name") or item.get("participant_id") or "")
            else:
                names.append(str(item))
        roommate_ids = {a.get("participant_id") for a in assignment_roommates(snap, assignment)}
        matched = any((item.get("participant_id") if isinstance(item, dict) else item) in roommate_ids
                      for item in preferred)
        if not matched:
            reasons.append("指定合住人员未与其同住")

    pref_start = current.get("stay_start") or (pref or {}).get("stay_start")
    pref_end = current.get("stay_end") or (pref or {}).get("stay_end")
    a_start = assignment.get("stay_start") or snap.conference.get("stay_start")
    a_end = assignment.get("stay_end") or snap.conference.get("stay_end")
    if pref_start and pref_end and not _dates_overlap(a_start, a_end, pref_start, pref_end):
        reasons.append("安排日期未覆盖其住宿日期")
    elif pref_start and a_start and a_start > pref_start:
        reasons.append("入住日期晚于其申请日期")
    elif pref_end and a_end and a_end < pref_end:
        reasons.append("退房日期早于其申请日期")

    if participant.get("attendance_status") == "declined":
        conflict = True
        reasons.append("已确认不来，但仍有住宿安排（需核实实际入住后释放）")

    actual = [s for s in snap.active_stays() if s.get("participant_id") == pid]
    if actual and any((s.get("room_no") or "") != (room.get("room_no") or "") for s in actual):
        conflict = True
        reasons.append("酒店实际入住房间与正式安排不一致")

    if conflict:
        code, status = "conflict", "red"
    elif reasons:
        code, status = "coordinate", "yellow"
    else:
        code, status = "satisfied", "green"
    return {"code": code, "status": status, "label": "满足原意愿" if code == "satisfied" else "需要协调",
            "reasons": reasons, "participant_id": pid, "needs_lodging": True,
            "assignment_id": assignment.get("assignment_id"), "room_id": assignment.get("room_id"),
            "room_no": room.get("room_no"), "hotel": room.get("hotel"), "building": room.get("building"),
            "room_type": room_type.get("name"), "occupancy": occupied}


def lodging_members(snap: Snapshot) -> list[dict]:
    """住宿安排总表的人员集合：有效人员中“自行住宿”之外的全部人员。"""
    items = []
    for p in snap.active_participants():
        c = classify_lodging(snap, p)
        if c["code"] == "self":
            continue
        items.append({"participant": p, "classification": c})
    return items


def build_classification_sets(snap: Snapshot) -> dict:
    master, satisfied, coordinate, self_rows, conflict = [], [], [], [], []
    for p in snap.active_participants():
        c = classify_lodging(snap, p)
        if c["code"] == "self":
            self_rows.append((p, c))
            continue
        master.append((p, c))
        if c["code"] == "satisfied":
            satisfied.append((p, c))
        else:
            coordinate.append((p, c))
            if c["code"] == "conflict":
                conflict.append((p, c))
    return {"master": master, "satisfied": satisfied, "coordinate": coordinate,
            "self": self_rows, "conflict": conflict}


def _day_list(start, end) -> list[str]:
    if not start or not end or start > end:
        return []
    d0 = date.fromisoformat(start)
    d1 = date.fromisoformat(end)
    days, cur = [], d0
    while cur <= d1:
        days.append(cur.isoformat())
        cur += timedelta(days=1)
    return days


def _overlap(a_start, a_end, b_start, b_end) -> bool:
    if not a_start or not a_end or not b_start or not b_end:
        return True
    return a_start <= b_end and b_start <= a_end


def room_day_metrics(snap: Snapshot, day: str | None = None) -> list[dict]:
    """逐房间统计：计划占用、实际占用、释放、锁定、空闲、可分配床位。

    整间房互斥：实际占用 > 锁定/不可用 > 预留 > 计划占用 > 空闲。
    """
    conf = snap.conference
    day = day or conf.get("stay_start") or conf.get("start_date") or date.today().isoformat()
    rows = []
    for room in snap.rooms:
        rid = room.get("room_id")
        assignments = [a for a in snap.assignments_in_room(rid)
                       if _overlap(a.get("stay_start") or conf.get("stay_start"),
                                   a.get("stay_end") or conf.get("stay_end"), day, day)]
        stays = [s for s in snap.active_stays()
                 if (s.get("hotel") or "") == (room.get("hotel") or "")
                 and (s.get("building") or "") == (room.get("building") or "")
                 and s.get("room_no") and s.get("room_no") == room.get("room_no")
                 and _overlap(s.get("stay_start"), s.get("stay_end"), day, day)]
        releases = [r for r in snap.releases
                    if r.get("room_id") == rid and r.get("status", "confirmed") == "confirmed"
                    and day in _j(r.get("days_json"), [])]
        rs = next((x for x in snap.room_statuses if x.get("room_id") == rid), {})
        locked = room.get("status") == "locked" or rs.get("semantic") == "room_locked"
        unavailable = room.get("status") == "unavailable" or rs.get("semantic") == "room_unavailable"
        reserved_beds = int(room.get("reserved_beds") or 0)
        capacity = int(room.get("max_occupancy") or 0)
        occupied_people = {a.get("participant_id") for a in assignments}
        actual_people = {s.get("participant_id") for s in stays if s.get("participant_id")}
        released_beds = len([r for r in releases if r.get("scope") != "room"])
        whole_released = any(r.get("scope") == "room" for r in releases)
        if unavailable:
            primary = "unavailable"
        elif actual_people:
            primary = "actual"
        elif locked:
            primary = "locked"
        elif int(room.get("reserved_beds") or 0) > 0 and not assignments:
            primary = "reserved"
        elif assignments:
            primary = "planned"
        elif whole_released:
            primary = "released"
        else:
            primary = "vacant"
        free_beds = max(0, capacity - reserved_beds - len(occupied_people) - len(actual_people))
        releasable = released_beds
        if primary == "vacant" and not actual_people and not locked:
            releasable += max(0, capacity - reserved_beds)
        rt = snap.room_type_of(room.get("room_type_id")) or {}
        rows.append({
            "room_id": rid, "hotel": room.get("hotel"), "building": room.get("building"),
            "floor": room.get("floor"), "room_no": room.get("room_no"), "capacity": capacity,
            "room_type_id": room.get("room_type_id"), "room_type": rt.get("name"),
            "room_type_code": rt.get("code"), "room_type_order": rt.get("sort_order", 100),
            "primary": primary, "locked": locked, "unavailable": unavailable,
            "planned_people": len(occupied_people), "actual_people": len(actual_people),
            "reserved_beds": reserved_beds, "free_beds": free_beds, "releasable_beds": releasable,
            "released": bool(releases), "day": day,
            "planned_ids": sorted(occupied_people), "actual_ids": sorted(actual_people),
        })
    return rows


def room_type_summary(snap: Snapshot, day: str | None = None) -> list[dict]:
    metrics = room_day_metrics(snap, day)
    buckets: dict[tuple, dict] = {}
    for m in metrics:
        key = (m["hotel"] or "", m["room_type_id"] or "")
        b = buckets.setdefault(key, {
            "hotel": m["hotel"], "room_type_id": m["room_type_id"], "room_type": m["room_type"],
            "room_type_code": m["room_type_code"], "room_type_order": m["room_type_order"],
            "rooms": 0, "beds": 0, "planned_rooms": 0, "actual_rooms": 0, "locked_rooms": 0,
            "reserved_rooms": 0, "vacant_rooms": 0, "unavailable_rooms": 0, "released_rooms": 0,
            "planned_beds": 0, "actual_beds": 0, "reserved_beds": 0, "free_beds": 0,
            "releasable_beds": 0, "must_retain_rooms": 0, "day": m["day"],
        })
        b["rooms"] += 1
        b["beds"] += m["capacity"]
        b["planned_beds"] += m["planned_people"]
        b["actual_beds"] += m["actual_people"]
        b["reserved_beds"] += m["reserved_beds"]
        b["free_beds"] += m["free_beds"]
        b["releasable_beds"] += m["releasable_beds"]
        primary = m["primary"]
        if primary == "actual":
            b["actual_rooms"] += 1
            b["must_retain_rooms"] += 1
        elif primary == "locked":
            b["locked_rooms"] += 1
            b["must_retain_rooms"] += 1
        elif primary == "planned":
            b["planned_rooms"] += 1
        elif primary == "reserved":
            b["reserved_rooms"] += 1
        elif primary == "vacant":
            b["vacant_rooms"] += 1
        elif primary == "unavailable":
            b["unavailable_rooms"] += 1
        elif primary == "released":
            b["released_rooms"] += 1
    return sorted(buckets.values(), key=lambda x: (x["hotel"] or "", x["room_type_order"], x["room_type"] or ""))


def shared_pairs(snap: Snapshot) -> list[dict]:
    """合住关系：同房间且住宿日期重叠的两人组合。"""
    pairs = []
    for room_id in sorted({a.get("room_id") for a in snap.assignments if a.get("status") != "cancelled"}):
        members = snap.assignments_in_room(room_id)
        if len(members) < 2:
            continue
        room = snap.room_of(room_id) or {}
        rt = snap.room_type_of(room.get("room_type_id")) or {}
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if _overlap(a.get("stay_start"), a.get("stay_end"), b.get("stay_start"), b.get("stay_end")):
                    pairs.append({"room_id": room_id, "hotel": room.get("hotel"), "building": room.get("building"),
                                  "room_no": room.get("room_no"), "room_type": rt.get("name"),
                                  "a_id": a.get("participant_id"), "b_id": b.get("participant_id"),
                                  "a_start": a.get("stay_start"), "a_end": a.get("stay_end"),
                                  "b_start": b.get("stay_start"), "b_end": b.get("stay_end"),
                                  "mixed_gender": False})
    return pairs
