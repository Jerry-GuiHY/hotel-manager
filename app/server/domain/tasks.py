"""P4 工作任务中心：人工创建、系统自动生成、去重、处理记录与变更关联。

原则：
- 同一未解决问题重复核查不重复生成任务（dedupe_key + 未关闭唯一索引）；
- 任务完成不等于业务数据修改，正式修改仍需走各自审计接口；
- 任务日志与关联变更事件均可追溯。
"""

from __future__ import annotations

from ..core.events import merge_audit, register_applier, write_event
from ..core.ids import uuid7
from ..db import now_iso

PRIORITIES = ("low", "normal", "high", "urgent")
STATUSES = ("pending", "processing", "waiting", "done", "cancelled")


def _apply_task(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("UPDATE task SET status='cancelled', updated_at=? WHERE task_id=?", (now_iso(), obj_id))
        return
    conn.execute(
        """INSERT INTO task (task_id, conference_id, title, category, source_type, source_ref, reason, priority,
           status, assignee, due_at, related_participant_id, related_room_id, related_org_name, dedupe_key,
           result, created_by, created_at, updated_at, closed_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(task_id) DO UPDATE SET title=excluded.title, category=excluded.category,
             source_type=excluded.source_type, source_ref=excluded.source_ref, reason=excluded.reason,
             priority=excluded.priority, status=excluded.status, assignee=excluded.assignee,
             due_at=excluded.due_at, related_participant_id=excluded.related_participant_id,
             related_room_id=excluded.related_room_id, related_org_name=excluded.related_org_name,
             dedupe_key=excluded.dedupe_key, result=excluded.result, updated_at=excluded.updated_at,
             closed_at=excluded.closed_at""",
        (obj_id, state.get("conference_id"), state["title"], state["category"], state["source_type"],
         state.get("source_ref"), state.get("reason"), state.get("priority") or "normal",
         state.get("status") or "pending", state.get("assignee"), state.get("due_at"),
         state.get("related_participant_id"), state.get("related_room_id"), state.get("related_org_name"),
         state.get("dedupe_key"), state.get("result"), state.get("created_by"),
         state.get("created_at") or now_iso(), state.get("updated_at") or now_iso(),
         state.get("closed_at"), state.get("created_event_id")),
    )


def _apply_task_log(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        return
    conn.execute(
        """INSERT INTO task_log (log_id, task_id, at, operator, action, note, result, status_after, event_id)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(log_id) DO UPDATE SET note=excluded.note, result=excluded.result""",
        (obj_id, state["task_id"], state["at"], state.get("operator"), state["action"], state.get("note"),
         state.get("result"), state.get("status_after"), state.get("event_id")),
    )


register_applier("task", _apply_task)
register_applier("task_log", _apply_task_log)


def list_tasks(conn, conference_id=None, status=None, category=None):
    sql = "SELECT * FROM task WHERE 1=1"
    params = []
    if conference_id:
        sql += " AND conference_id=?"
        params.append(conference_id)
    if status:
        if status == "open":
            sql += " AND status NOT IN ('done','cancelled')"
        else:
            sql += " AND status=?"
            params.append(status)
    if category:
        sql += " AND category=?"
        params.append(category)
    sql += " ORDER BY CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, created_at DESC"
    items = [dict(r) for r in conn.execute(sql, params).fetchall()]
    for item in items:
        item["logs"] = [dict(r) for r in conn.execute(
            "SELECT * FROM task_log WHERE task_id=? ORDER BY at", (item["task_id"],)).fetchall()]
        item["event_links"] = [dict(r) for r in conn.execute(
            "SELECT * FROM task_event WHERE task_id=?", (item["task_id"],)).fetchall()]
    return items


def create_task(conn, *, conference_id, title, category="manual", source_type="人工创建", source_ref=None,
                reason=None, priority="normal", assignee=None, due_at=None, related_participant_id=None,
                related_room_id=None, related_org_name=None, dedupe_key=None, device_id, operator, audit=None):
    if priority not in PRIORITIES:
        raise ValueError("任务优先级不合法")
    if dedupe_key:
        existing = conn.execute(
            """SELECT * FROM task WHERE conference_id=? AND dedupe_key=? AND status NOT IN ('done','cancelled')""",
            (conference_id or "", dedupe_key)).fetchone()
        if existing:
            conn.execute("UPDATE task SET updated_at=? WHERE task_id=?", (now_iso(), existing["task_id"]))
            conn.commit()
            return {"task": dict(existing), "duplicate": True}
    task_id = uuid7()
    state = {
        "conference_id": conference_id, "title": title, "category": category, "source_type": source_type,
        "source_ref": source_ref, "reason": reason, "priority": priority, "status": "pending",
        "assignee": assignee, "due_at": due_at, "related_participant_id": related_participant_id,
        "related_room_id": related_room_id, "related_org_name": related_org_name,
        "dedupe_key": dedupe_key, "created_by": operator, "created_at": now_iso(), "updated_at": now_iso(),
    }
    event = write_event(conn, event_type="task_create", category="task", conference_id=conference_id,
                        mutations=[{"obj_type": "task", "obj_id": task_id, "state": state}],
                        device_id=device_id, operator=operator,
                        **merge_audit(audit, source_type=source_type, description=f"创建任务：{title}"))
    return {"task": {**state, "task_id": task_id}, "event": event, "duplicate": False}


def update_task(conn, task_id, payload, *, device_id, operator, audit):
    row = conn.execute("SELECT * FROM task WHERE task_id=?", (task_id,)).fetchone()
    if not row:
        raise LookupError("任务不存在")
    before = dict(row)
    after = {**before}
    status = payload.get("status")
    if status:
        if status not in STATUSES:
            raise ValueError("任务状态不合法")
        after["status"] = status
        if status in ("done", "cancelled"):
            after["closed_at"] = now_iso()
            after["result"] = payload.get("result") or before.get("result")
        else:
            after["closed_at"] = None
    for key in ("title", "priority", "assignee", "due_at", "result", "category", "reason"):
        if key in payload and payload[key] is not None:
            if key == "priority" and payload[key] not in PRIORITIES:
                raise ValueError("任务优先级不合法")
            after[key] = payload[key]
    after["updated_at"] = now_iso()
    log_note = payload.get("note")
    event = write_event(conn, event_type="task_update", category="task", conference_id=before["conference_id"],
                        mutations=[{"obj_type": "task", "obj_id": task_id, "state": after}],
                        device_id=device_id, operator=operator, require_reason=True,
                        **merge_audit(audit, description=f"更新任务：{after['title']}"))

    def post(conn2, event_id):
        if payload.get("note") or status:
            conn2.execute(
                """INSERT INTO task_log (log_id, task_id, at, operator, action, note, result, status_after, event_id)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (uuid7(), task_id, now_iso(), operator, "status_change" if status else "note",
                 log_note, payload.get("result"), after["status"], event_id))

    if event.get("event_id"):
        post(conn, event["event_id"])
        conn.commit()
    return {"task": after, "event": event}


def add_log(conn, task_id, payload, *, device_id, operator, audit):
    row = conn.execute("SELECT * FROM task WHERE task_id=?", (task_id,)).fetchone()
    if not row:
        raise LookupError("任务不存在")
    after = {**dict(row)}
    if payload.get("status") and payload["status"] in STATUSES:
        after["status"] = payload["status"]
        after["closed_at"] = now_iso() if payload["status"] in ("done", "cancelled") else None
    after["result"] = payload.get("result") or after.get("result")
    after["updated_at"] = now_iso()
    log = {"task_id": task_id, "at": now_iso(), "operator": operator, "action": payload.get("action") or "note",
           "note": payload.get("note"), "result": payload.get("result"), "status_after": after["status"]}
    event = write_event(conn, event_type="task_log", category="task", conference_id=row["conference_id"],
                        mutations=[{"obj_type": "task_log", "obj_id": uuid7(), "state": log},
                                   {"obj_type": "task", "obj_id": task_id, "state": after}],
                        device_id=device_id, operator=operator,
                        **merge_audit(audit, description=f"任务处理记录：{row['title']}"))
    return {"event": event, "task": after}


def link_event(conn, task_id, event_id):
    conn.execute("INSERT OR IGNORE INTO task_event (task_id, event_id) VALUES (?, ?)", (task_id, event_id))
    conn.commit()
    return {"task_id": task_id, "event_id": event_id}


def close_for_discrepancy(conn, discrepancy_id, note, *, device_id, operator):
    row = conn.execute("SELECT * FROM discrepancy WHERE discrepancy_id=?", (discrepancy_id,)).fetchone()
    if not row:
        raise LookupError("差异不存在")
    task_id = row["task_id"]
    if task_id:
        task = conn.execute("SELECT * FROM task WHERE task_id=?", (task_id,)).fetchone()
        if task and task["status"] not in ("done", "cancelled"):
            update_task(conn, task_id, {"status": "done", "result": note or "差异已消除"},
                        device_id=device_id, operator=operator,
                        audit={"reason_text": note or "差异已消除", "requested_by": operator,
                               "source_type": "系统核查", "description": "核查差异消除后关闭任务"})
