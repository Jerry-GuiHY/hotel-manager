"""P4 现场总览：统一业务口径的人员与房源统计，支持点击查看明细。

口径约束：
- 人员统计与房源统计分开，不相加、不混用；
- 同一统计数字与明细使用同一个查询条件；
- 所有统计明确分母与判定条件。
"""

from __future__ import annotations

from . import checkin, release, tasks


def overview(conn, conference_id, day=None) -> dict:
    people = checkin.overview(conn, conference_id)
    rooms = release.stats(conn, conference_id, day=day)
    open_tasks = conn.execute(
        "SELECT COUNT(*) c FROM task WHERE conference_id=? AND status NOT IN ('done','cancelled')",
        (conference_id,)).fetchone()["c"]
    open_discrepancies = conn.execute(
        "SELECT COUNT(*) c FROM discrepancy WHERE conference_id=? AND status='open'",
        (conference_id,)).fetchone()["c"]
    # RC2：实际入住日常业务停用，现场总览不再统计实际入住，仅保留历史数据供专门核实。
    no_answer = sum(1 for r in people.get("items", []) if r.get("contact_status") == "no_answer")
    return {
        "conference_id": conference_id, "date": rooms["date"],
        "people": {
            "total": people["total"],
            "attendance": people["attendance"],
            "checked_in": people["checked_in"],
            "not_checked_in_current": people["not_checked_in_current"],
            "delayed": people["delayed_not_checked_in"],
            "declined": people["declined"],
            "no_answer": no_answer,
            "contact": people["contact"],
        },
        "rooms": {
            "room_total": rooms["room_total"],
            "planned_occupied_rooms": rooms["counts"]["planned_occupied_rooms"],
            "must_retain_rooms": rooms["counts"]["must_retain_rooms"],
            "pending_release": rooms["counts"]["pending_release"],
            "confirmed_release": rooms["counts"]["confirmed_release"],
            "vacant": rooms["counts"]["vacant"],
            "releasable_whole_rooms": rooms["releasable_whole_rooms"],
            "releasable_beds": rooms["releasable_beds"],
        },
        "work": {"open_tasks": open_tasks, "open_discrepancies": open_discrepancies},
        "definitions": {
            "people": people["definitions"],
            "rooms": rooms["definitions"],
            "separate": "人员统计与房源统计为两套独立口径，不进行人数与房间数的相加或换算。",
        },
    }


def drill(conn, conference_id, metric, day=None) -> dict:
    people_sql = """SELECT p.participant_id, p.name, p.org_name_snapshot AS org, p.province,
                           p.attendance_status, p.contact_status, p.checkin_status, p.lodging_status,
                           a.delayed, a.expected_at, c.checkin_at, s.verify_status, s.stay_hotel,
                           s.stay_room_no
                    FROM participant p
                    LEFT JOIN arrival_plan a ON a.participant_id=p.participant_id
                    LEFT JOIN checkin_record c ON c.participant_id=p.participant_id AND c.status='active'
                    LEFT JOIN (
                        SELECT participant_id, MAX(verify_status) AS verify_status,
                               MAX(hotel) AS stay_hotel, MAX(room_no) AS stay_room_no
                        FROM stay_record WHERE status='active' AND verify_status<>'rejected' GROUP BY participant_id
                    ) s ON s.participant_id=p.participant_id
                    WHERE p.conference_id=? AND p.is_void=0"""
    conditions = {
        "attended_confirmed": " AND p.attendance_status='confirmed'",
        "checked_in": " AND p.checkin_status='checked_in'",
        "not_checked_in": " AND p.attendance_status='confirmed' AND p.checkin_status<>'checked_in'",
        "delayed": " AND a.delayed=1 AND p.checkin_status<>'checked_in' AND p.attendance_status<>'declined'",
        "declined": " AND p.attendance_status='declined'",
        "pending": " AND p.attendance_status='pending'",
        "no_answer": " AND p.contact_status='no_answer'",
        "actual_stay": " AND s.participant_id IS NOT NULL",
        "stay_without_checkin": " AND s.participant_id IS NOT NULL AND p.checkin_status<>'checked_in'",
        "checked_in_self": " AND p.checkin_status='checked_in' AND p.lodging_status='self'",
        "release_pending": " AND p.lodging_status IN ('self','cancelled','checked_out')",
    }
    if metric in conditions:
        rows = conn.execute(people_sql + conditions[metric], (conference_id,)).fetchall()
        return {"metric": metric, "kind": "people", "items": [dict(r) for r in rows], "total": len(rows)}
    if metric in ("rooms_total", "rooms_actual", "rooms_planned", "rooms_must_retain", "rooms_pending_release",
                  "rooms_confirmed_release", "rooms_vacant", "tasks", "discrepancies"):
        if metric == "rooms_total":
            items = [dict(r) for r in conn.execute(
                """SELECT r.*, rt.name AS room_type_name FROM room r
                   LEFT JOIN room_type rt ON rt.room_type_id=r.room_type_id
                   WHERE r.conference_id=? ORDER BY r.hotel, r.building, r.room_no""",
                (conference_id,)).fetchall()]
            return {"metric": metric, "kind": "rooms", "items": items, "total": len(items)}
        if metric.startswith("rooms_"):
            stats = release.stats(conn, conference_id, day=day)
            key = metric.replace("rooms_", "")
            mapping = {"actual": "actual_occupied_rooms", "planned": "planned_occupied_rooms",
                       "must_retain": "must_retain_rooms", "pending_release": "pending_release",
                       "confirmed_release": "confirmed_release", "vacant": "vacant"}
            items = []
            target = mapping.get(key)
            if target:
                for rid, detail in stats["details"].items():
                    room = conn.execute(
                        """SELECT r.*, rt.name AS room_type_name FROM room r
                           LEFT JOIN room_type rt ON rt.room_type_id=r.room_type_id
                           WHERE r.room_id=?""", (rid,)).fetchone()
                    item = {**dict(room), **detail}
                    items.append(item)
                flags = {"actual": "actual", "planned": "planned", "must_retain": "must_retain",
                         "pending_release": "pending_release", "confirmed_release": "confirmed_release"}
                if key in flags:
                    items = [x for x in items if x.get("flags", {}).get(flags[key])]
                elif key == "vacant":
                    items = [x for x in items if x["primary"] == "vacant"]
            return {"metric": metric, "kind": "rooms", "items": items, "total": len(items)}
        if metric == "tasks":
            items = tasks.list_tasks(conn, conference_id, status="open")
            return {"metric": metric, "kind": "tasks", "items": items, "total": len(items)}
        if metric == "discrepancies":
            from .reconcile import list_discrepancies
            items = list_discrepancies(conn, conference_id, status="open")
            return {"metric": metric, "kind": "discrepancies", "items": items, "total": len(items)}
    raise ValueError("未知统计项")
