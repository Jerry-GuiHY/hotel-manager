"""合并前的业务不变量校验：即使双方修改不同对象，也要按整体业务规则判断。

覆盖需求 9 列出的冲突类型：超额分配、重复住宿、合住关系、独占补位、已入住被重排、
锁定被解除、取消参会与实际入住冲突、房源减少导致超额、专家合并引用、字段定义变更影响。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime


def _days(start: str | None, end: str | None) -> list[str]:
    if not start or not end:
        return []
    try:
        d0 = datetime.fromisoformat(str(start)[:10]).date()
        d1 = datetime.fromisoformat(str(end)[:10]).date()
    except Exception:  # noqa: BLE001
        return []
    if d1 < d0:
        return []
    out = []
    cur = d0
    while cur <= d1 and len(out) < 400:
        out.append(cur.isoformat())
        cur = date.fromordinal(cur.toordinal() + 1)
    return out


def _issue(code, level, message, *, obj_type=None, obj_id=None, participant_ids=None, room_ids=None):
    return {"code": code, "level": level, "message": message, "obj_type": obj_type, "obj_id": obj_id,
            "participant_ids": participant_ids or [], "room_ids": room_ids or []}


def _ts(value) -> float:
    """时间戳归一化为绝对秒，避免不同设备时区写法直接比较字符串。"""
    if not value:
        return 0.0
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except Exception:  # noqa: BLE001
        return 0.0
    if dt.tzinfo is None:
        return dt.timestamp() if dt.year > 1970 else 0.0
    return dt.timestamp()


def business_issues(conn: sqlite3.Connection, conference_ids: list[str] | None = None) -> list[dict]:
    issues: list[dict] = []
    confs = [r["conference_id"] for r in conn.execute("SELECT conference_id FROM conference").fetchall()]
    targets = conference_ids or confs
    for cid in targets:
        issues += _check_conference(conn, cid)
    return issues


def _check_conference(conn, cid: str) -> list[dict]:
    issues: list[dict] = []
    try:
        rooms = {r["room_id"]: dict(r) for r in conn.execute(
            "SELECT * FROM room WHERE conference_id=?", (cid,)).fetchall()}
        assignments = [dict(r) for r in conn.execute(
            """SELECT * FROM lodging_assignment WHERE conference_id=? AND status<>'cancelled'""",
            (cid,)).fetchall()]
        participants = {r["participant_id"]: dict(r) for r in conn.execute(
            "SELECT * FROM participant WHERE conference_id=?", (cid,)).fetchall()}
        conf = conn.execute("SELECT * FROM conference WHERE conference_id=?", (cid,)).fetchone()
    except sqlite3.OperationalError:
        return issues

    # 1) 按日期计算每间房的实际占用人数
    occupancy: dict[str, dict[str, list[str]]] = {}
    person_days: dict[str, dict[str, set]] = {}
    for a in assignments:
        room = rooms.get(a["room_id"])
        if not room:
            issues.append(_issue("assignment_room_missing", "error",
                                 f"住宿安排指向不存在的房间：{a['assignment_id']}",
                                 obj_type="lodging_assignment", obj_id=a["assignment_id"],
                                 participant_ids=[a["participant_id"]]))
            continue
        days = _days(a.get("stay_start") or room.get("stay_start") or (conf["stay_start"] if conf else None),
                     a.get("stay_end") or room.get("stay_end") or (conf["stay_end"] if conf else None))
        for day in days:
            occupancy.setdefault(a["room_id"], {}).setdefault(day, []).append(a["participant_id"])
            person_days.setdefault(a["participant_id"], {}).setdefault(day, set()).add(a["room_id"])

    for room_id, by_day in occupancy.items():
        room = rooms[room_id]
        cap = int(room.get("max_occupancy") or 1)
        for day, people in by_day.items():
            if len(people) > cap:
                issues.append(_issue("room_over_capacity", "error",
                                     f"房间 {room.get('hotel') or ''}{room.get('building') or ''}{room.get('room_no') or room.get('internal_code')}"
                                     f" 在 {day} 安排 {len(people)} 人，超过容量 {cap} 人",
                                     obj_type="room", obj_id=room_id, participant_ids=sorted(set(people)),
                                     room_ids=[room_id]))
                break
            if len(people) > 1 and _is_exclusive_room(room, assignments, room_id, day):
                issues.append(_issue("exclusive_room_padded", "error",
                                     f"房间 {room.get('room_no') or room.get('internal_code')} 为独占/锁定，"
                                     f"却在 {day} 安排了 {len(people)} 人",
                                     obj_type="room", obj_id=room_id, participant_ids=sorted(set(people)),
                                     room_ids=[room_id]))
                break

    # 2) 同一人员同一日期重复占用多个房间
    for pid, by_day in person_days.items():
        for day, room_ids in by_day.items():
            if len(room_ids) > 1:
                name = participants.get(pid, {}).get("name") or pid
                issues.append(_issue("duplicate_lodging", "error",
                                     f"{name} 在 {day} 同时占用 {len(room_ids)} 个房间",
                                     obj_type="participant", obj_id=pid, participant_ids=[pid],
                                     room_ids=sorted(room_ids)))
                break

    # 3) 已确认合住关系与实际安排不一致
    try:
        reqs = [dict(r) for r in conn.execute(
            "SELECT * FROM roommate_request WHERE conference_id=? AND status='confirmed'", (cid,)).fetchall()]
    except sqlite3.OperationalError:
        reqs = []
    assigned = {a["participant_id"]: a["room_id"] for a in assignments if a["room_id"] in rooms}
    for r in reqs:
        if not r.get("target_id"):
            continue
        if assigned.get(r["requester_id"]) != assigned.get(r["target_id"]):
            issues.append(_issue("roommate_relation_mismatch", "error",
                                 f"已确认合住关系与房间安排不一致：{r['requester_id']} / {r['target_id']}",
                                 obj_type="roommate_request", obj_id=r["request_id"],
                                 participant_ids=[r["requester_id"], r["target_id"]],
                                 room_ids=[x for x in (assigned.get(r["requester_id"]), assigned.get(r["target_id"])) if x]))

    # 4) 已实际入住人员被重新安排到其他房间
    try:
        stays = [dict(r) for r in conn.execute(
            "SELECT * FROM stay_record WHERE conference_id=? AND status='active'", (cid,)).fetchall()]
    except sqlite3.OperationalError:
        stays = []
    for s in stays:
        pid = s.get("participant_id")
        if not pid or pid not in assigned:
            continue
        room = rooms.get(assigned[pid], {})
        if s.get("room_no") and room.get("room_no") and str(s["room_no"]) != str(room["room_no"]):
            issues.append(_issue("checked_in_reassigned", "warning",
                                 f"{participants.get(pid, {}).get('name') or pid} 已实际入住 {s.get('room_no')}，"
                                 f"计划安排为 {room.get('room_no')}，不得自动改写实际入住",
                                 obj_type="stay_record", obj_id=s["stay_id"], participant_ids=[pid],
                                 room_ids=[assigned[pid]]))
        if s.get("hotel") and room.get("hotel") and str(s["hotel"]) != str(room.get("hotel")):
            issues.append(_issue("checked_in_reassigned", "warning",
                                 f"实际入住酒店 {s['hotel']} 与计划酒店 {room['hotel']} 不一致",
                                 obj_type="stay_record", obj_id=s["stay_id"], participant_ids=[pid]))

    # 4b) 已签到人员出现指向不同房间的多条住宿安排（另一设备重排、补位等）
    try:
        checkins = [dict(r) for r in conn.execute(
            "SELECT * FROM checkin_record WHERE conference_id=? AND status='active'", (cid,)).fetchall()]
    except sqlite3.OperationalError:
        checkins = []
    for ck in checkins:
        pid = ck.get("participant_id")
        rows = [dict(r) for r in conn.execute(
            """SELECT * FROM lodging_assignment WHERE conference_id=? AND participant_id=? AND room_id IS NOT NULL""",
            (cid, pid)).fetchall()]
        room_ids = sorted({a["room_id"] for a in rows})
        if len(room_ids) < 2:
            continue
        name = participants.get(pid, {}).get("name") or pid
        issues.append(_issue(
            "checked_in_reassigned", "warning",
            f"{name} 已签到，但存在 {len(room_ids)} 个不同房间的住宿安排，需人工确认实际入住房间",
            obj_type="lodging_assignment", obj_id=rows[-1]["assignment_id"],
            participant_ids=[pid], room_ids=room_ids))

    # 4c) 本机人工锁定的安排被另一设备改写或补位
    for a in assignments:
        if not a.get("locked"):
            continue
        others = [x for x in assignments
                  if x["participant_id"] == a["participant_id"] and x["assignment_id"] != a["assignment_id"]
                  and x.get("room_id") and x.get("room_id") != a.get("room_id")]
        if not others:
            continue
        name = participants.get(a["participant_id"], {}).get("name") or a["participant_id"]
        room_ids = sorted({x["room_id"] for x in others} | ({a["room_id"]} if a.get("room_id") else set()))
        issues.append(_issue(
            "manual_lock_overridden", "error",
            f"{name} 的住宿安排已人工锁定，但出现了指向其他房间的新安排，需人工确认",
            obj_type="lodging_assignment", obj_id=a["assignment_id"],
            participant_ids=[a["participant_id"]], room_ids=room_ids))

    # 5) 确认不来但仍存在有效实际入住
    for s in stays:
        pid = s.get("participant_id")
        if pid and (participants.get(pid, {}).get("attendance_status") == "declined"):
            issues.append(_issue("declined_with_actual_stay", "error",
                                 f"{participants[pid].get('name')} 已标记确认不来，但存在有效实际入住记录，需人工核实",
                                 obj_type="participant", obj_id=pid, participant_ids=[pid]))

    # 6) 字段定义停用但仍有人员字段值
    try:
        inactive = {r["field_id"] for r in conn.execute(
            "SELECT field_id FROM field_def WHERE is_active=0").fetchall()}
        if inactive:
            for row in conn.execute(
                    """SELECT v.owner_id, v.field_id FROM field_value v JOIN participant p ON p.participant_id=v.owner_id
                       WHERE v.owner_type='participant' AND p.conference_id=?""", (cid,)).fetchall():
                if row["field_id"] in inactive:
                    issues.append(_issue("field_def_inactive", "warning",
                                         "人员仍在使用已停用字段，合并后需人工确认字段含义",
                                         obj_type="field_def", obj_id=row["field_id"],
                                         participant_ids=[row["owner_id"]]))
    except sqlite3.OperationalError:
        pass

    # 7) 专家已被合并，但人员仍引用被合并掉的档案
    try:
        merged_away = {r["source_id"] for r in conn.execute("SELECT source_id FROM expert_merge_log").fetchall()}
        for pid, p in participants.items():
            if p.get("expert_id") and p["expert_id"] in merged_away:
                issues.append(_issue("expert_merged_reference", "error",
                                     f"{p.get('name')} 引用的专家档案已被合并，需人工确认归属",
                                     obj_type="participant", obj_id=pid, participant_ids=[pid]))
    except sqlite3.OperationalError:
        pass
    return issues


def _is_exclusive_room(room: dict, assignments: list[dict], room_id: str, day: str) -> bool:
    if room.get("status") == "locked":
        return True
    for a in assignments:
        if a["room_id"] != room_id:
            continue
        if a.get("locked"):
            return True
        if a.get("occupancy_mode") == "exclusive":
            return True
    return False


def issues_for_objects(issues: list[dict], touched: set[tuple[str, str]]) -> list[dict]:
    """筛出与本次导入变更对象相关的业务问题（本地既有问题不归因于导入）。"""
    related = []
    for issue in issues:
        keys = {(issue.get("obj_type"), issue.get("obj_id"))}
        pids = set(issue.get("participant_ids") or [])
        rids = set(issue.get("room_ids") or [])
        hit = keys & touched
        if not hit:
            hit = {("participant", p) for p in pids} & touched or {("room", r) for r in rids} & touched
        if hit:
            related.append(issue)
    return related


def summary(issues: list[dict]) -> dict:
    return {"error": sum(1 for i in issues if i["level"] == "error"),
            "warning": sum(1 for i in issues if i["level"] == "warning"),
            "items": issues}
