"""P5 全局动态记录与工作汇报。

按时间范围统计新增/取消人员、住宿与合住变化、签到与入住、释放房源、任务、未解决事项。
每项统计区分“事件次数”和“涉及唯一人数”，并可展开人员/房间/事件明细。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from ..core.ids import uuid7
from ..db import now_iso, transaction
from . import exports

CATEGORIES = [
    ("new_participants", "新增参会人员"),
    ("cancelled_participants", "取消参会人员"),
    ("lodging_changes", "住宿安排变化"),
    ("roommate_changes", "合住人员变化"),
    ("checkins", "新增签到人员"),
    ("stays", "新增实际入住人员"),
    ("releases", "已释放房间及床位"),
    ("tasks_new", "新增工作任务"),
    ("tasks_done", "已完成工作任务"),
    ("unresolved", "未解决事项"),
]

LODGING_EVENTS = {"lodging_manual_assign", "lodging_unassign", "lodging_swap", "lodging_mode_change",
                  "lodging_allocation_apply", "lodging_lock_change", "history_restore"}
CHECKIN_EVENTS = {"checkin", "checkin_batch", "checkin_import_commit"}


def _load(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return raw


def _range(conn, cid, from_at: str, to_at: str):
    if not from_at or not to_at:
        now = datetime.now()
        to_at = to_at or now.isoformat(timespec="seconds")
        from_at = from_at or (now - timedelta(days=7)).isoformat(timespec="seconds")
    events = [dict(r) for r in conn.execute(
        """SELECT * FROM change_event WHERE recorded_at>=? AND recorded_at<=?
           AND (conference_id=? OR conference_id IS NULL) ORDER BY seq""",
        (from_at, to_at, cid)).fetchall()]
    items = [dict(r) for r in conn.execute(
        """SELECT i.* FROM change_item i JOIN change_event e ON e.event_id=i.event_id
           WHERE e.recorded_at>=? AND e.recorded_at<=? AND (e.conference_id=? OR e.conference_id IS NULL)
           ORDER BY i.seq""", (from_at, to_at, cid)).fetchall()]
    return events, items


def _person_names(conn, cid):
    return {r["participant_id"]: r["name"] for r in conn.execute(
        "SELECT participant_id, name FROM participant WHERE conference_id=?", (cid,)).fetchall()}


def _rooms(conn, cid):
    return {r["room_id"]: f"{r['hotel'] or ''}{r['building'] or ''}{r['room_no'] or ''}".strip()
            for r in conn.execute("SELECT room_id, hotel, building, room_no FROM room WHERE conference_id=?", (cid,)).fetchall()}


def build(conn, cid: str, *, from_at: str = "", to_at: str = "") -> dict:
    events, items = _range(conn, cid, from_at, to_at)
    names = _person_names(conn, cid)
    rooms = _rooms(conn, cid)
    assignment_people = {}
    assignment_rooms = {}
    for row in conn.execute(
            "SELECT assignment_id, participant_id, room_id FROM lodging_assignment WHERE conference_id=?",
            (cid,)).fetchall():
        assignment_people[row["assignment_id"]] = row["participant_id"]
        assignment_rooms[row["assignment_id"]] = row["room_id"]
    object_people = {}
    for table, key, person_col in (("checkin_record", "checkin_id", "participant_id"),
                                   ("stay_record", "stay_id", "participant_id"),
                                   ("task", "task_id", "related_participant_id"),
                                   ("release_record", "release_id", "participant_id")):
        try:
            for row in conn.execute(f"SELECT {key}, {person_col} FROM {table} WHERE conference_id=?", (cid,)).fetchall():
                if row[person_col]:
                    object_people[(table, row[key])] = row[person_col]
        except Exception:  # noqa: BLE001
            continue
    by_event = {}
    seen_details = set()
    for item in items:
        by_event.setdefault(item["event_id"], []).append(item)

    def person_of(item):
        after = _load(item.get("after_json"))
        if isinstance(after, dict):
            pid = after.get("participant_id")
            if pid:
                return pid
        if item.get("object_type") == "participant":
            return item.get("object_id")
        if item.get("object_type") == "lodging_assignment":
            return assignment_people.get(item.get("object_id"))
        mapped = object_people.get((item.get("object_type"), item.get("object_id")))
        if mapped:
            return mapped
        return None

    details: dict[str, list] = {k: [] for k, _ in CATEGORIES}
    event_counts: dict[str, int] = {k: 0 for k, _ in CATEGORIES}
    people: dict[str, set] = {k: set() for k, _ in CATEGORIES}
    room_sets: dict[str, set] = {k: set() for k, _ in CATEGORIES}

    def add(cat, event, *, pid=None, room_id=None, text="", event_id=None):
        eid = event_id or (event or {}).get("event_id")
        key = (cat, eid, pid, room_id, text)
        if key in seen_details:
            return
        seen_details.add(key)
        details[cat].append({"event_id": eid,
                             "time": (event or {}).get("recorded_at"), "type": (event or {}).get("event_type"),
                             "operator": (event or {}).get("operator"), "description": (event or {}).get("description"),
                             "participant_id": pid, "name": names.get(pid, ""),
                             "room_id": room_id, "room": rooms.get(room_id, ""), "detail": text})
        if pid:
            people[cat].add(pid)
        if room_id:
            room_sets[cat].add(room_id)

    for event in events:
        et = event["event_type"]
        ev_items = by_event.get(event["event_id"], [])
        if et == "participant_create":
            event_counts["new_participants"] += 1
            for it in ev_items:
                if it["object_type"] == "participant":
                    add("new_participants", event, pid=it["object_id"], text="新增参会人员")
        if et == "participant_update" or et.startswith("person_"):
            for it in ev_items:
                if it["object_type"] != "participant":
                    continue
                after = _load(it.get("after_json"))
                if it["field_key"] == "attendance_status" and after == "declined":
                    event_counts["cancelled_participants"] += 1
                    add("cancelled_participants", event, pid=it["object_id"], text="参会状态改为确认不来")
        if et in LODGING_EVENTS:
            event_counts["lodging_changes"] += 1
            for it in ev_items:
                if it["object_type"] in ("lodging_assignment", "room"):
                    after = _load(it.get("after_json"))
                    pid = person_of(it)
                    rid = after.get("room_id") if isinstance(after, dict) else (
                        assignment_rooms.get(it["object_id"]) if it["object_type"] == "lodging_assignment"
                        else (it["object_id"] if it["object_type"] == "room" else None))
                    add("lodging_changes", event, pid=pid, room_id=rid,
                        text=f"{it['field_key']}：" + json.dumps(it.get("before_json"), ensure_ascii=False) +
                             " → " + json.dumps(it.get("after_json"), ensure_ascii=False))
            if any(it["field_key"] in ("occupancy_mode", "room_id") or it["object_type"] == "roommate_request"
                   for it in ev_items):
                event_counts["roommate_changes"] += 1
                for it in ev_items:
                    if it["field_key"] in ("occupancy_mode", "room_id") or it["object_type"] == "roommate_request":
                        add("roommate_changes", event, pid=person_of(it),
                            text=it["field_key"] + "：" + json.dumps(it.get("after_json"), ensure_ascii=False))
        if et in CHECKIN_EVENTS:
            event_counts["checkins"] += 1
            for it in ev_items:
                if it["object_type"] == "checkin_record":
                    add("checkins", event, pid=person_of(it), text="新增签到记录")
        if et in ("stay_import_commit",) or et.startswith("stay_"):
            event_counts["stays"] += 1
            for it in ev_items:
                if it["object_type"] == "stay_record" and it["field_key"] != "__deleted__":
                    add("stays", event, pid=person_of(it), text="新增实际入住记录")
        if et == "lodging_release":
            event_counts["releases"] += 1
            rel_items = [it for it in ev_items if it["object_type"] == "release_record"]
            if rel_items:
                fields = {it["field_key"]: _load(it["after_json"]) for it in rel_items if it.get("field_key")}
                add("releases", event, pid=fields.get("participant_id"), room_id=fields.get("room_id"),
                    text=f"释放范围：{fields.get('scope') or '床位'}；日期：{fields.get('days_json') or ''}")
            else:
                for row in conn.execute(
                        "SELECT * FROM release_record WHERE conference_id=? AND created_event_id=?",
                        (cid, event["event_id"])).fetchall():
                    add("releases", event, pid=row["participant_id"], room_id=row["room_id"],
                        text=f"释放范围：{row['scope'] or '床位'}；日期：{row['days_json'] or ''}")
        if et == "task_create":
            event_counts["tasks_new"] += 1
            task_items = [it for it in ev_items if it["object_type"] == "task"]
            if task_items:
                fields = {it["field_key"]: _load(it["after_json"]) for it in task_items if it.get("field_key")}
                add("tasks_new", event, pid=fields.get("related_participant_id"), room_id=fields.get("related_room_id"),
                    text=fields.get("title") or "新增任务")
        if et == "task_update":
            for it in ev_items:
                if it["object_type"] == "task" and it["field_key"] == "status" and _load(it.get("after_json")) == "done":
                    event_counts["tasks_done"] += 1
                    add("tasks_done", event, text="任务完成")

    # 未解决事项（当前仍未关闭）：待核实差异与未完成任务分开计数，并去除重复登记
    unresolved = [dict(r) for r in conn.execute(
        "SELECT * FROM discrepancy WHERE conference_id=? AND status='open'", (cid,)).fetchall()]
    open_tasks = [dict(r) for r in conn.execute(
        "SELECT * FROM task WHERE conference_id=? AND status NOT IN ('done','cancelled')", (cid,)).fetchall()]
    task_ids = {t["task_id"] for t in open_tasks}
    discrepancy_keys, task_keys = set(), set()
    for d in unresolved:
        # 同一差异若已挂到任务上，只按任务计一次，避免重复统计
        key = ("task", d["task_id"]) if d.get("task_id") in task_ids else ("discrepancy", d["discrepancy_id"])
        if key in discrepancy_keys or key in task_keys:
            continue
        discrepancy_keys.add(key)
        event_counts["unresolved"] += 1
        add("unresolved", None, pid=d.get("participant_id"), room_id=d.get("room_id"),
            text="待核实差异：" + str(d.get("code")), event_id="discrepancy:" + d["discrepancy_id"])
    for t in open_tasks:
        if ("task", t["task_id"]) in discrepancy_keys or ("task", t["task_id"]) in task_keys:
            continue
        task_keys.add(("task", t["task_id"]))
        event_counts["unresolved"] += 1
        add("unresolved", None, pid=t.get("related_participant_id"), room_id=t.get("related_room_id"),
            text="未完成任务：" + str(t.get("title")), event_id="task:" + t["task_id"])

    # 实际释放的房间数与可分配床位（按 release_record 的释放范围与日期逐条核算）
    released_rooms, released_beds = set(), 0
    room_caps = {r["room_id"]: int(r["max_occupancy"] or 1) for r in conn.execute(
        "SELECT room_id, max_occupancy FROM room WHERE conference_id=?", (cid,)).fetchall()}
    for row in conn.execute("SELECT * FROM release_record WHERE conference_id=?", (cid,)).fetchall():
        scope = str(row["scope"] or "bed")
        days = _load(row["days_json"]) or []
        n_days = len(days) if isinstance(days, list) and days else 1
        if scope == "room" and row["room_id"]:
            released_rooms.add(row["room_id"])
            released_beds += room_caps.get(row["room_id"], 1) * n_days
        else:
            released_beds += n_days
            if row["room_id"]:
                released_rooms.add(row["room_id"])

    metric_extra = {
        "released_room_count": len(released_rooms),
        "released_bed_count": released_beds,
        "unresolved_discrepancy_count": len([k for k in discrepancy_keys if k[0] == "discrepancy"]),
        "unresolved_task_count": len(task_keys),
        "unresolved_total": len(discrepancy_keys) + len(task_keys),
    }

    summary = []
    for key, label in CATEGORIES:
        item = {"key": key, "label": label, "event_count": event_counts[key],
                "person_count": len(people[key]), "room_count": len(room_sets[key]),
                "details": details[key]}
        if key == "releases":
            item.update({"released_room_count": metric_extra["released_room_count"],
                         "released_bed_count": metric_extra["released_bed_count"],
                         "primary_count": metric_extra["released_bed_count"],
                         "primary_label": f"释放 {metric_extra['released_room_count']} 间房、"
                                          f"{metric_extra['released_bed_count']} 个床位",
                         "secondary_label": f"{event_counts[key]} 次释放操作"})
        elif key == "unresolved":
            item.update({"unresolved_discrepancy_count": metric_extra["unresolved_discrepancy_count"],
                         "unresolved_task_count": metric_extra["unresolved_task_count"],
                         "unresolved_total": metric_extra["unresolved_total"],
                         "primary_count": metric_extra["unresolved_total"],
                         "primary_label": f"待核实差异 {metric_extra['unresolved_discrepancy_count']} 项、"
                                          f"未完成任务 {metric_extra['unresolved_task_count']} 项",
                         "secondary_label": f"合计 {metric_extra['unresolved_total']} 项（同一事项不重复计数）"})
        elif key in ("tasks_new", "tasks_done"):
            # 任务类以“任务条数”为实际业务数量，涉及人数/房间只作为次行说明
            item.update({
                "primary_count": event_counts[key],
                "primary_label": f"{event_counts[key]} 项任务",
                "secondary_label": f"涉及 {len(people[key])} 人、{len(room_sets[key])} 个房间",
            })
        else:
            item.update({
                "primary_count": len(people[key]),
                "primary_label": f"{len(people[key])} 人",
                "secondary_label": f"{event_counts[key]} 次事件",
            })
        summary.append(item)
    return {"conference_id": cid, "from_at": from_at, "to_at": to_at,
            "summary": summary, "events": len(events), **metric_extra,
            "definitions": ("事件次数按变更事件计数；涉及人数按唯一人员去重；涉及房间数按唯一房间去重；"
                            "实际释放房间与床位按释放记录的范围与日期核算；未解决事项区分待核实差异与未完成任务，"
                            "同一差异已挂到任务时只计一次。")}


def report_tables(conn, cid: str, *, from_at: str = "", to_at: str = "", title: str = "工作汇报") -> list[dict]:
    data = build(conn, cid, from_at=from_at, to_at=to_at)
    summary = {
        "code": "worklog_summary", "title": f"{title}（{data['from_at']} 至 {data['to_at']}）",
        "columns": [
            {"key": "label", "label": "统计项", "type": "text", "width": 18},
            {"key": "primary_text", "label": "实际业务数量", "type": "text", "width": 26},
            {"key": "event_count", "label": "事件次数", "type": "number", "width": 10},
            {"key": "person_count", "label": "涉及唯一人数", "type": "number", "width": 12},
            {"key": "room_count", "label": "涉及唯一房间数", "type": "number", "width": 12},
            {"key": "released_room_count", "label": "实际释放房间数", "type": "number", "width": 12},
            {"key": "released_bed_count", "label": "实际释放可分配床位", "type": "number", "width": 14},
            {"key": "unresolved_total", "label": "当前未解决事项", "type": "number", "width": 12},
        ],
        "rows": [dict(row, primary_text=f"{row.get('primary_label') or ''}（{row.get('secondary_label') or ''}）")
                 for row in data["summary"]],
        "sections": [], "totals": {"变更事件总数": data["events"]},
        "classification": "dimension_overlap", "member_ids": [],
        "meta": {"from_at": data["from_at"], "to_at": data["to_at"], "conference_name": ""},
    }
    detail_rows = []
    for item in data["summary"]:
        for d in item["details"]:
            detail_rows.append({"category": item["label"], "time": d.get("time"), "type": d.get("type"),
                                "name": d.get("name"), "room": d.get("room"), "detail": d.get("detail"),
                                "operator": d.get("operator"), "event_id": d.get("event_id")})
    detail = {
        "code": "worklog_detail", "title": "详细变更记录",
        "columns": [
            {"key": "category", "label": "统计项", "type": "text", "width": 14},
            {"key": "time", "label": "时间", "type": "date", "width": 20},
            {"key": "type", "label": "事件类型", "type": "text", "width": 16},
            {"key": "name", "label": "涉及人员", "type": "text", "width": 10},
            {"key": "room", "label": "涉及房间", "type": "text", "width": 14},
            {"key": "detail", "label": "变更说明", "type": "text", "width": 40},
            {"key": "operator", "label": "操作人", "type": "text", "width": 10},
            {"key": "event_id", "label": "事件编号", "type": "text", "width": 26},
        ],
        "rows": detail_rows, "sections": [], "totals": {"明细条数": len(detail_rows)},
        "classification": "dimension_overlap", "member_ids": [],
        "meta": {"from_at": data["from_at"], "to_at": data["to_at"], "conference_name": ""},
    }
    return [summary, detail]


def export(conn, paths, cid: str, *, from_at: str, to_at: str, operator: str, fmt: str,
           title: str = "工作汇报") -> dict:
    from .snapshot import snapshot_current
    from ..config import read_config
    reports = report_tables(conn, cid, from_at=from_at, to_at=to_at, title=title)
    snap = snapshot_current(conn, cid)
    config = read_config(paths.root)
    if fmt == "pdf":
        content, notes = exports.write_pdf({**reports[0], "sections": [
            {"title": reports[0]["title"], "count": len(reports[0]["rows"]), "rows": reports[0]["rows"]}]},
            {"format": "pdf", "operator": operator, "title": title}, snap, config)
        ext = "pdf"
    else:
        content, notes = exports.write_multi_report_xlsx(reports, {"operator": operator, "title": title}, config, snap)
        ext = "xlsx"
    export_id = uuid7()
    folder = paths.data / "exports" / export_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (exports._safe_name(title) + "_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "." + ext)
    path.write_bytes(content)
    import hashlib
    sha = hashlib.sha256(content).hexdigest()
    with transaction(conn):
        conn.execute(
            """INSERT INTO report_export (export_id, conference_id, template_id, template_code, name, format,
               scope_kind, as_of, seq, params_json, row_count, file_rel, file_size, sha256, status, warnings_json,
               created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (export_id, cid, None, "worklog", title, ext, "period", now_iso(), snap.seq,
             json.dumps({"from_at": from_at, "to_at": to_at}, ensure_ascii=False),
             len(reports[1]["rows"]), str(path.relative_to(paths.data)), len(content), sha, "exported",
             json.dumps(notes, ensure_ascii=False), operator, now_iso()))
    return {"export_id": export_id, "filename": path.name, "file_rel": str(path.relative_to(paths.data)),
            "size": len(content), "format": ext, "row_count": len(reports[1]["rows"])}