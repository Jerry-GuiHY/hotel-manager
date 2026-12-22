"""P4 三方数据核查：正式住宿安排 × 签到记录 × 酒店实际入住。

系统只生成差异明细与待核实任务，不猜测原因、不自动修改业务数据。
同一未解决差异重复核查只累加次数，不重复创建任务。
"""

from __future__ import annotations

import hashlib
import json
from datetime import date

from ..core.events import write_event
from ..core.ids import uuid7
from ..db import now_iso, transaction
from . import statuses
from . import tasks as task_svc
from .lodging_allocation import _overlap

CODE_LABELS = {
    "CHECKED_IN_NO_STAY": "已签到但没有实际入住记录",
    "STAY_NO_CHECKIN": "实际入住但尚未签到",
    "CHECKED_IN_SELF": "已签到且确认在外住宿",
    "NOT_CHECKED_IN_NO_STAY": "未签到且未入住",
    "DECLINED_BUT_ROOM": "确认不来但仍占用房源",
    "DECLINED_BUT_STAY": "确认不来但酒店仍显示实际入住",
    "ROOM_TYPE_MISMATCH": "实际房型与原定房型不一致",
    "ROOM_NO_MISMATCH": "实际房号与原安排房号不一致",
    "ROOMMATE_MISMATCH": "实际合住人与原合住人不一致",
    "UNREGISTERED_GUEST": "酒店入住记录存在未登记人员",
    "ROOM_CAPACITY_EXCEEDED": "酒店房间容量异常",
    "STAY_DATE_MISMATCH": "实际入住日期与计划日期不一致",
    "RELEASE_VERIFY": "住宿已放弃但房源尚未核实释放",
}

SEVERITY = {
    "CHECKED_IN_NO_STAY": "warning",
    "STAY_NO_CHECKIN": "warning",
    "CHECKED_IN_SELF": "info",
    "NOT_CHECKED_IN_NO_STAY": "info",
    "DECLINED_BUT_ROOM": "critical",
    "DECLINED_BUT_STAY": "critical",
    "ROOM_TYPE_MISMATCH": "warning",
    "ROOM_NO_MISMATCH": "warning",
    "ROOMMATE_MISMATCH": "warning",
    "UNREGISTERED_GUEST": "critical",
    "ROOM_CAPACITY_EXCEEDED": "critical",
    "STAY_DATE_MISMATCH": "warning",
    "RELEASE_VERIFY": "warning",
}

PRIORITY = {"critical": "urgent", "warning": "high", "info": "normal"}
TASK_CREATE = {"warning", "critical"}


def _fingerprint(code, participant_id=None, room_id=None, extra=""):
    raw = "|".join([code, participant_id or "", room_id or "", str(extra)])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _add(findings, code, *, participant_id=None, room_id=None, detail=None, extra=""):
    findings.append({
        "code": code, "label": CODE_LABELS[code], "severity": SEVERITY[code],
        "participant_id": participant_id, "room_id": room_id,
        "detail": detail or {}, "fingerprint": _fingerprint(code, participant_id, room_id, extra),
    })


def collect(conn, conference_id, *, include_actual_stay: bool = False) -> list[dict]:
    """收集差异。RC2 起实际入住日常业务停用，默认不再产出实际入住类差异与任务；
    历史数据核查需要显式开启 include_actual_stay（仅供旧数据核实，不进入日常工作流程）。"""
    findings: list[dict] = []
    participants = {r["participant_id"]: dict(r) for r in conn.execute(
        "SELECT * FROM participant WHERE conference_id=? AND is_void=0", (conference_id,)).fetchall()}
    assignments = [dict(r) for r in conn.execute(
        "SELECT a.*, r.room_type_id, r.room_no, r.internal_code, r.hotel, r.building, r.floor, t.name AS type_name "
        "FROM lodging_assignment a JOIN room r ON r.room_id=a.room_id "
        "JOIN room_type t ON t.room_type_id=r.room_type_id "
        "WHERE a.conference_id=? AND a.status<>'cancelled'", (conference_id,)).fetchall()]
    stays = [dict(r) for r in conn.execute(
        "SELECT * FROM stay_record WHERE conference_id=? AND status='active'", (conference_id,)).fetchall()] \
        if include_actual_stay else []
    by_person = {}
    for a in assignments:
        by_person.setdefault(a["participant_id"], []).append(a)
    stays_by_person = {}
    for s in stays:
        if s.get("participant_id"):
            stays_by_person.setdefault(s["participant_id"], []).append(s)

    for pid, p in participants.items():
        a = by_person.get(pid, [])
        s = stays_by_person.get(pid, [])
        if include_actual_stay and p["checkin_status"] == "checked_in" and not s:
            semantic = statuses.semantic_of(conn, conference_id, "lodging", p.get("lodging_status") or "")
            if semantic == "lodging_self":
                _add(findings, "CHECKED_IN_SELF", participant_id=pid,
                     detail={"name": p["name"], "lodging_status": p["lodging_status"],
                             "assignment": [x["internal_code"] for x in a]})
            elif semantic != "lodging_cancelled":
                _add(findings, "CHECKED_IN_NO_STAY", participant_id=pid,
                     detail={"name": p["name"], "checkin_status": p["checkin_status"],
                             "assignment": [x["internal_code"] for x in a], "lodging_status": p["lodging_status"]})
        if s and p["checkin_status"] != "checked_in":
            _add(findings, "STAY_NO_CHECKIN", participant_id=pid,
                 detail={"name": p["name"], "hotel": s[0].get("hotel"), "room_no": s[0].get("room_no"),
                         "checkin_at": s[0].get("checkin_at")})
        if p["attendance_status"] == "declined" and a:
            _add(findings, "DECLINED_BUT_ROOM", participant_id=pid,
                 detail={"name": p["name"], "rooms": [x["internal_code"] for x in a]})
        if p["attendance_status"] == "declined" and s:
            _add(findings, "DECLINED_BUT_STAY", participant_id=pid,
                 detail={"name": p["name"], "hotel": s[0].get("hotel"), "room_no": s[0].get("room_no")})
        if include_actual_stay and p["attendance_status"] == "confirmed" \
                and p["checkin_status"] != "checked_in" and not s:
            _add(findings, "NOT_CHECKED_IN_NO_STAY", participant_id=pid,
                 detail={"name": p["name"], "attendance_status": p["attendance_status"]})
        semantic = statuses.semantic_of(conn, conference_id, "lodging", p.get("lodging_status") or "")
        if a and semantic in ("lodging_self", "lodging_cancelled") and not s:
            released = conn.execute(
                "SELECT 1 FROM release_record WHERE participant_id=? AND status='confirmed'", (pid,)).fetchone()
            if not released:
                _add(findings, "RELEASE_VERIFY", participant_id=pid,
                     detail={"name": p["name"], "lodging_status": p["lodging_status"],
                             "rooms": [x["internal_code"] for x in a]})
        # 房型、房号、日期、合住人
        for stay in s:
            for plan in a:
                if stay.get("physical_room_type") and stay["physical_room_type"] != plan["type_name"]:
                    _add(findings, "ROOM_TYPE_MISMATCH", participant_id=pid, room_id=plan["room_id"],
                         detail={"name": p["name"], "planned_type": plan["type_name"],
                                 "actual_type": stay["physical_room_type"], "stay_id": stay["stay_id"]},
                         extra=stay["stay_id"])
                if stay.get("room_no") and plan.get("room_no") and stay["room_no"] != plan["room_no"]:
                    _add(findings, "ROOM_NO_MISMATCH", participant_id=pid, room_id=plan["room_id"],
                         detail={"name": p["name"], "planned_room_no": plan["room_no"],
                                 "actual_room_no": stay["room_no"], "stay_id": stay["stay_id"]},
                         extra=stay["stay_id"])
                if stay.get("stay_start") and plan.get("stay_start") and stay["stay_start"] != plan["stay_start"]:
                    _add(findings, "STAY_DATE_MISMATCH", participant_id=pid, room_id=plan["room_id"],
                         detail={"name": p["name"], "planned_start": plan["stay_start"],
                                 "actual_start": stay["stay_start"], "stay_id": stay["stay_id"]},
                         extra=stay["stay_id"])
                planned_roommates = {x["participant_id"] for x in
                                     conn.execute("SELECT participant_id FROM lodging_assignment WHERE room_id=? "
                                                  "AND status<>'cancelled' AND participant_id<>?",
                                                  (plan["room_id"], pid)).fetchall()}
                actual_names = [x.strip() for x in (stay.get("roommates_text") or "").replace("、", ",").split(",") if x.strip()]
                if actual_names:
                    actual_ids = {r["participant_id"] for r in conn.execute(
                        "SELECT participant_id, name FROM participant WHERE conference_id=?", (conference_id,)).fetchall()
                        if r["name"] in actual_names}
                    if actual_ids and actual_ids != planned_roommates:
                        _add(findings, "ROOMMATE_MISMATCH", participant_id=pid, room_id=plan["room_id"],
                             detail={"name": p["name"], "planned": sorted(planned_roommates),
                                     "actual_names": actual_names, "stay_id": stay["stay_id"]},
                             extra=stay["stay_id"])

    # 未登记人员
    for s in stays:
        if not s.get("participant_id"):
            _add(findings, "UNREGISTERED_GUEST", participant_id=None, room_id=None,
                 detail={"guest": s["guest_name_raw"], "hotel": s.get("hotel"), "room_no": s.get("room_no"),
                         "stay_id": s["stay_id"]}, extra=s["stay_id"])

    # 房号容量与同一日期多条记录
    rooms = {}
    for s in stays:
        key = (s.get("hotel") or "", s.get("building") or "", s.get("room_no") or "")
        rooms.setdefault(key, []).append(s)
    for key, group in rooms.items():
        capacity = max([int(x["physical_capacity"] or 0) for x in group] or [0])
        by_day = {}
        for x in group:
            for day in _day_list(x.get("stay_start"), x.get("stay_end")):
                by_day.setdefault(day, set()).add(x["stay_id"])
        for day, ids in by_day.items():
            if capacity and len(ids) > capacity:
                _add(findings, "ROOM_CAPACITY_EXCEEDED", participant_id=None, room_id=None,
                     detail={"hotel": key[0], "building": key[1], "room_no": key[2], "date": day,
                             "records": len(ids), "capacity": capacity}, extra=f"{key}|{day}")
    return findings


def _day_list(start, end):
    try:
        d0 = date.fromisoformat((start or "")[:10])
        d1 = date.fromisoformat((end or start or "")[:10])
        if d1 < d0:
            d1 = d0
        return [(d0.fromordinal(d0.toordinal() + i)).isoformat() for i in range(min((d1 - d0).days + 1, 366))]
    except ValueError:
        return []


def run(conn, conference_id, *, device_id, operator, audit=None, include_actual_stay: bool = False) -> dict:
    findings = collect(conn, conference_id, include_actual_stay=include_actual_stay)
    existing = {r["fingerprint"]: dict(r) for r in conn.execute(
        "SELECT * FROM discrepancy WHERE conference_id=? AND status='open'", (conference_id,)).fetchall()}
    created = updated = resolved = 0
    tasks_created = 0
    task_ids = []
    with transaction(conn):
        for f in findings:
            row = existing.pop(f["fingerprint"], None)
            if row:
                conn.execute("UPDATE discrepancy SET last_detected_at=?, occurrence_count=occurrence_count+1, "
                             "detail_json=? WHERE discrepancy_id=?",
                             (now_iso(), json.dumps(f["detail"], ensure_ascii=False), row["discrepancy_id"]))
                updated += 1
                task_id = row.get("task_id")
            else:
                disc_id = uuid7()
                task_id = None
                if f["severity"] in TASK_CREATE:
                    title = f"{f['label']}：" + (f["detail"].get("name") or f["detail"].get("guest") or f["detail"].get("room_no") or "待核实")
                    t = task_svc.create_task(
                        conn, conference_id=conference_id, title=title, category="reconcile",
                        source_type="三方核查", source_ref=f["fingerprint"],
                        reason=f["label"], priority=PRIORITY[f["severity"]],
                        related_participant_id=f["participant_id"], related_room_id=f["room_id"],
                        dedupe_key="reconcile:" + f["fingerprint"], device_id=device_id, operator=operator,
                        audit=audit)
                    if not t.get("duplicate"):
                        tasks_created += 1
                    task_id = t["task"].get("task_id")
                    task_ids.append(task_id)
                conn.execute(
                    """INSERT INTO discrepancy (discrepancy_id, conference_id, code, severity, participant_id,
                       room_id, detail_json, fingerprint, status, task_id, detected_at, last_detected_at,
                       occurrence_count) VALUES (?,?,?,?,?,?,?,?, 'open', ?, ?, ?, 1)""",
                    (disc_id, conference_id, f["code"], f["severity"], f["participant_id"], f["room_id"],
                     json.dumps(f["detail"], ensure_ascii=False), f["fingerprint"], task_id, now_iso(), now_iso()))
                created += 1
        for fingerprint, row in existing.items():
            conn.execute("UPDATE discrepancy SET status='resolved', resolved_at=?, resolved_note=? "
                         "WHERE discrepancy_id=?",
                         (now_iso(), "复核时该差异条件已不再成立；原因仍需人工确认",
                          row["discrepancy_id"]))
            if row.get("task_id"):
                conn.execute(
                    """INSERT INTO task_log (log_id, task_id, at, operator, action, note, status_after)
                       VALUES (?,?,?,?,?,?,?)""",
                    (uuid7(), row["task_id"], now_iso(), operator, "recheck_clear",
                     "本次复核该差异已不再出现；请人工确认后再关闭任务", None))
            resolved += 1
    return {"created": created, "updated": updated, "resolved": resolved,
            "tasks_created": tasks_created, "open": len(findings),
            "findings": findings}


def list_discrepancies(conn, conference_id, status="open", code=None):
    sql = "SELECT * FROM discrepancy WHERE conference_id=?"
    params = [conference_id]
    if status:
        sql += " AND status=?"
        params.append(status)
    if code:
        sql += " AND code=?"
        params.append(code)
    sql += " ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, last_detected_at DESC"
    items = []
    for r in conn.execute(sql, params).fetchall():
        item = dict(r)
        item["detail"] = json.loads(item["detail_json"] or "{}")
        item["label"] = CODE_LABELS.get(item["code"], item["code"])
        items.append(item)
    return items


def resolve(conn, discrepancy_id, *, note, device_id, operator):
    row = conn.execute("SELECT * FROM discrepancy WHERE discrepancy_id=?", (discrepancy_id,)).fetchone()
    if not row:
        raise LookupError("差异不存在")
    conn.execute("UPDATE discrepancy SET status='resolved', resolved_at=?, resolved_note=? WHERE discrepancy_id=?",
                 (now_iso(), note, discrepancy_id))
    conn.commit()
    return {"discrepancy_id": discrepancy_id, "status": "resolved"}
