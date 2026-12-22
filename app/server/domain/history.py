"""P5 历史时点视图与状态恢复。

- 历史投影只来自 obj_version 真实版本记录；
- 历史视图只读，页面与导出均带历史时点标记；
- 恢复生成新的变更事件，不删除旧历史；恢复前展示差异、检查实际入住与锁定，并自动创建恢复点。
"""

from __future__ import annotations

import json

from ..core.events import current_state, write_event
from ..core.ids import uuid7
from ..db import now_iso, transaction
from . import statuses
from .snapshot import Snapshot, snapshot_at, snapshot_current

RESTORE_PREF_FIELDS = ("needs_lodging", "single_preference", "accept_share", "priorities", "rejects",
                       "preferred_roommates", "allow_roommate_change", "allow_auto_match", "special_needs",
                       "stay_start", "stay_end", "original", "current")
RESTORE_ROOM_FIELDS = ("room_type_id", "hotel", "building", "floor", "room_no", "max_occupancy", "status",
                       "reserved_beds", "stay_start", "stay_end", "sort_order")
RESTORE_ROOM_TYPE_FIELDS = ("code", "name", "max_occupancy", "sort_order", "reserved_beds", "is_active")


def _assignment(snap: Snapshot, pid: str) -> dict | None:
    return snap.assignment_of(pid)


def _room_label(room: dict) -> str:
    return f"{room.get('hotel') or ''}{room.get('building') or ''}{room.get('room_no') or ''}".strip() or str(room.get("room_id"))


def _assignment_view(snap: Snapshot, assignment: dict | None) -> dict:
    if not assignment:
        return {}
    room = snap.room_of(assignment.get("room_id")) or {}
    rt = snap.room_type_of(room.get("room_type_id")) or {}
    return {"room_id": assignment.get("room_id"), "room": _room_label(room),
            "room_type": rt.get("name"), "occupancy": "单住" if assignment.get("occupancy_mode") in ("exclusive", "single") else "合住",
            "stay_start": assignment.get("stay_start"), "stay_end": assignment.get("stay_end"),
            "locked": bool(assignment.get("locked"))}


def _pref_view(pref: dict | None) -> dict:
    if not pref:
        return {}
    current = pref.get("current") if isinstance(pref.get("current"), dict) else {}
    if not current:
        try:
            current = json.loads(pref.get("current_json") or "{}")
        except Exception:  # noqa: BLE001
            current = {}
    return {"needs_lodging": current.get("needs_lodging", pref.get("needs_lodging", True)),
            "single": current.get("single_preference") or pref.get("single_preference"),
            "accept_share": current.get("accept_share", pref.get("accept_share", True)),
            "priorities": current.get("priorities") or [], "rejects": current.get("rejects") or [],
            "roommates": current.get("preferred_roommates") or [],
            "stay_start": current.get("stay_start") or pref.get("stay_start"),
            "stay_end": current.get("stay_end") or pref.get("stay_end")}


def _diff_values(before: dict, after: dict, fields: tuple[str, ...]) -> list[dict]:
    changes = []
    for key in fields:
        b = before.get(key)
        a = after.get(key)
        if json.dumps(b, ensure_ascii=False, sort_keys=True, default=str) != json.dumps(a, ensure_ascii=False, sort_keys=True, default=str):
            changes.append({"field": key, "before": b, "after": a})
    return changes


def diff(conn, conference_id: str, *, at: str | None = None, seq: int | None = None) -> dict:
    hist = snapshot_at(conn, conference_id, at=at, seq=seq)
    cur = snapshot_current(conn, conference_id)
    persons = []
    changed_pids = set()
    pids = {p.get("participant_id") for p in hist.participants if not p.get("is_void")}
    pids |= {p.get("participant_id") for p in cur.participants if not p.get("is_void")}
    for pid in sorted(pids):
        hp = next((p for p in hist.participants if p.get("participant_id") == pid), None)
        cp = next((p for p in cur.participants if p.get("participant_id") == pid), None)
        if not hp or not cp:
            continue
        ha = _assignment_view(hist, _assignment(hist, pid))
        ca = _assignment_view(cur, _assignment(cur, pid))
        hpref = _pref_view(hist.pref_of(pid))
        cpref = _pref_view(cur.pref_of(pid))
        fields = []
        if ha != ca:
            fields.append({"field": "住宿安排", "before": ca, "after": ha})
        if hpref != cpref:
            fields.append({"field": "住宿意愿", "before": cpref, "after": hpref})
        hl = hp.get("lodging_status")
        cl = cp.get("lodging_status")
        if hl != cl:
            fields.append({"field": "住宿状态", "before": cl, "after": hl})
        if fields:
            changed_pids.add(pid)
            persons.append({"participant_id": pid, "name": hp.get("name"),
                            "org": hp.get("org_name_snapshot"), "changes": fields,
                            "locked_now": bool(ca.get("locked")), "actual_stay": _actual_stay(cur, pid)})
    rooms = []
    for rid in sorted({r.get("room_id") for r in hist.rooms} | {r.get("room_id") for r in cur.rooms}):
        hr = hist.room_of(rid)
        cr = cur.room_of(rid)
        if not hr or not cr:
            rooms.append({"room_id": rid, "label": _room_label(hr or cr or {}),
                          "changes": [{"field": "存在状态", "before": "当前有" if cr else "当前无",
                                       "after": "历史有" if hr else "历史无"}]})
            continue
        changes = _diff_values(cr, hr, RESTORE_ROOM_FIELDS)
        if changes:
            rooms.append({"room_id": rid, "label": _room_label(hr), "changes": changes})
    tasks = []
    for t in cur.open_tasks():
        if t.get("related_participant_id") in changed_pids or any(
                r["room_id"] == t.get("related_room_id") for r in rooms):
            tasks.append({"task_id": t.get("task_id"), "title": t.get("title"), "status": t.get("status"),
                          "related_participant_id": t.get("related_participant_id"),
                          "related_room_id": t.get("related_room_id")})
    conflicts = _conflicts(hist, cur)
    summary = {
        "persons_changed": len(persons),
        "rooms_changed": len(rooms),
        "tasks_affected": len(tasks),
        "assignments_before": len([a for a in cur.assignments if a.get("status") != "cancelled"]),
        "assignments_after": len([a for a in hist.assignments if a.get("status") != "cancelled"]),
        "locks_changed": sum(1 for p in persons if p["locked_now"] != bool((_assignment(hist, p["participant_id"]) or {}).get("locked"))),
        "conflicts": len(conflicts),
    }
    return {"conference_id": conference_id, "source_at": hist.as_of, "source_seq": hist.seq,
            "current_seq": cur.seq, "persons": persons, "rooms": rooms, "tasks": tasks,
            "conflicts": conflicts, "summary": summary, "blocked": bool(conflicts)}


def _actual_stay(snap: Snapshot, pid: str) -> dict:
    stays = [s for s in snap.active_stays() if s.get("participant_id") == pid]
    if not stays:
        return {}
    return {"hotel": stays[0].get("hotel"), "building": stays[0].get("building"),
            "room_no": stays[0].get("room_no"), "verify": stays[0].get("verify_status")}


def _conflicts(hist: Snapshot, cur: Snapshot) -> list[dict]:
    conflicts = []
    actual = {pid: _actual_stay(cur, pid) for pid in
              {s.get("participant_id") for s in cur.active_stays() if s.get("participant_id")}}
    for pid, stay in actual.items():
        ha = _assignment(hist, pid)
        if not ha:
            conflicts.append({"code": "actual_stay_without_history_assignment", "participant_id": pid,
                              "name": next((p.get("name") for p in cur.participants if p.get("participant_id") == pid), ""),
                              "message": "该人员当前已有酒店实际入住，但历史时点没有住宿安排"})
            continue
        hr = hist.room_of(ha.get("room_id")) or {}
        same = (hr.get("room_no") or "") == (stay.get("room_no") or "") \
            and (hr.get("hotel") or "") == (stay.get("hotel") or "") \
            and (hr.get("building") or "") == (stay.get("building") or "")
        if not same:
            conflicts.append({"code": "actual_stay_room_mismatch", "participant_id": pid,
                              "name": next((p.get("name") for p in cur.participants if p.get("participant_id") == pid), ""),
                              "message": f"当前实际入住 {stay.get('hotel') or ''}{stay.get('room_no') or ''}，"
                                        f"历史安排为 {_room_label(hr)}，不能直接覆盖"})
    for pid, a in {x.get("participant_id"): x for x in cur.assignments if x.get("status") != "cancelled"}.items():
        if a.get("locked"):
            ha = _assignment(hist, pid)
            if not ha or ha.get("room_id") != a.get("room_id"):
                conflicts.append({"code": "locked_assignment_changed", "participant_id": pid,
                                  "name": next((p.get("name") for p in cur.participants if p.get("participant_id") == pid), ""),
                                  "message": "当前存在人工锁定安排，历史方案会改动该锁定，请先人工解锁并核实"})
    # 历史方案把人员安排到当前实际被他人占用的房间
    for pid in {a.get("participant_id") for a in hist.assignments if a.get("status") != "cancelled"}:
        ha = _assignment(hist, pid)
        hr = hist.room_of(ha.get("room_id")) or {}
        for other, stay in actual.items():
            if other == pid:
                continue
            if (stay.get("room_no") or "") == (hr.get("room_no") or "") \
                    and (stay.get("hotel") or "") == (hr.get("hotel") or "") \
                    and (stay.get("building") or "") == (hr.get("building") or ""):
                conflicts.append({"code": "history_room_occupied_now", "participant_id": pid,
                                  "name": next((p.get("name") for p in hist.participants if p.get("participant_id") == pid), ""),
                                  "message": f"历史方案安排的房间 {_room_label(hr)} 当前已被实际入住人员占用"})
    for rid in {r.get("room_id") for r in cur.rooms} - {r.get("room_id") for r in hist.rooms}:
        room = cur.room_of(rid) or {}
        if any((s.get("room_no") or "") == (room.get("room_no") or "") and (s.get("hotel") or "") == (room.get("hotel") or "")
               for s in cur.active_stays()):
            conflicts.append({"code": "new_room_has_actual_stay", "room_id": rid,
                              "message": f"当前新增房间 {_room_label(room)} 有实际入住，历史时点不存在该房间"})
    return conflicts


def view(conn, conference_id: str, *, at: str | None = None, seq: int | None = None) -> dict:
    snap = snapshot_at(conn, conference_id, at=at, seq=seq)
    pids = [p.get("participant_id") for p in snap.participants if not p.get("is_void")]
    locks = sum(1 for a in snap.assignments if a.get("locked") and a.get("status") != "cancelled")
    return {
        "conference_id": conference_id, "conference": snap.conference, "as_of": snap.as_of, "seq": snap.seq,
        "read_only": True,
        "counts": {
            "参会人员": len(pids), "住宿意愿": len(snap.prefs), "正式住宿安排": len([a for a in snap.assignments if a.get("status") != "cancelled"]),
            "合住房间": len({a.get("room_id") for a in snap.assignments if a.get("status") != "cancelled"
                            and len(snap.assignments_in_room(a.get("room_id"))) >= 2}),
            "人工锁定": locks, "房间": len(snap.rooms), "房型": len(snap.room_types),
            "已签到": len(snap.active_checkins()), "实际入住记录": len(snap.active_stays()),
            "工作任务": len(snap.tasks), "变更记录": len(snap.events),
        },
        "tables": {
            "participants": [{k: p.get(k) for k in ("participant_id", "name", "org_name_snapshot", "province",
                                                    "position", "title", "attendance_status", "lodging_status")}
                             for p in snap.participants if not p.get("is_void")],
            "assignments": [{"participant_id": a.get("participant_id"), "room_id": a.get("room_id"),
                             "room": _room_label(snap.room_of(a.get("room_id")) or {}),
                             "room_type": (snap.room_type_of((snap.room_of(a.get("room_id")) or {}).get("room_type_id")) or {}).get("name"),
                             "occupancy_mode": a.get("occupancy_mode"), "locked": bool(a.get("locked")),
                             "stay_start": a.get("stay_start"), "stay_end": a.get("stay_end")}
                            for a in snap.assignments if a.get("status") != "cancelled"],
            "stays": [{"participant_id": s.get("participant_id"), "guest": s.get("guest_name_raw"),
                       "hotel": s.get("hotel"), "room_no": s.get("room_no"), "verify_status": s.get("verify_status")}
                      for s in snap.active_stays()],
            "checkins": [{"participant_id": c.get("participant_id"), "checkin_at": c.get("checkin_at")}
                         for c in snap.active_checkins()],
            "tasks": [{"task_id": t.get("task_id"), "title": t.get("title"), "status": t.get("status")}
                      for t in snap.tasks],
            "events": [{"seq": e.get("seq"), "recorded_at": e.get("recorded_at"), "event_type": e.get("event_type"),
                        "operator": e.get("operator"), "description": e.get("description")}
                       for e in snap.events],
        },
        "warnings": ["历史视图为只读；所有统计与当前报表使用同一套函数与业务口径。",
                     "历史画面基于真实版本记录，不使用当前数据伪装历史数据。"],
    }


def preview_restore(conn, conference_id: str, *, at: str | None = None, seq: int | None = None,
                    operator: str = "") -> dict:
    result = diff(conn, conference_id, at=at, seq=seq)
    restore_id = uuid7()
    with transaction(conn):
        conn.execute(
            """INSERT INTO history_restore (restore_id, conference_id, source_at, source_seq, diff_json,
               conflict_json, reason, status, created_by, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (restore_id, conference_id, result["source_at"], result["source_seq"],
             json.dumps({k: result[k] for k in ("persons", "rooms", "tasks", "summary")}, ensure_ascii=False, default=str),
             json.dumps(result["conflicts"], ensure_ascii=False), "", "preview", operator, now_iso()))
    return {"restore_id": restore_id, **result}


def confirm_restore(conn, paths, restore_id: str, *, reason: str, source_type: str, source_ref: str | None,
                    confirmed: bool, device_id: str, operator: str, audit: dict | None = None) -> dict:
    row = conn.execute("SELECT * FROM history_restore WHERE restore_id=?", (restore_id,)).fetchone()
    if not row:
        raise LookupError("恢复预览不存在，请重新预览")
    if row["status"] != "preview":
        raise ValueError("该恢复预览已处理，不能重复执行")
    if not confirmed:
        raise ValueError("必须明确确认后才能恢复历史状态")
    if not str(reason or "").strip():
        raise ValueError("必须填写恢复原因")
    if not str(source_type or "").strip():
        raise ValueError("必须填写恢复来源")
    cid = row["conference_id"]
    cur = snapshot_current(conn, cid)
    if cur.seq != int(conn.execute("SELECT COALESCE(MAX(seq),0) s FROM change_event").fetchone()["s"]):
        pass
    result = diff(conn, cid, seq=row["source_seq"])
    if result["blocked"]:
        with transaction(conn):
            conn.execute("UPDATE history_restore SET status='blocked', conflict_json=? WHERE restore_id=?",
                         (json.dumps(result["conflicts"], ensure_ascii=False), restore_id))
        raise ValueError("历史安排与当前实际入住或人工锁定存在冲突，不能直接恢复，请先人工核实："
                         + "；".join(c["message"] for c in result["conflicts"]))
    if result["current_seq"] != cur.seq:
        raise ValueError("预览后数据已发生变化，请重新预览历史恢复差异")
    restore_point = None
    from ..core.backups import create_backup
    restore_point = create_backup(conn, paths, kind="pre_operation", reason="历史状态恢复前恢复点",
                                  operator=operator)["backup_id"]
    hist = snapshot_at(conn, cid, seq=row["source_seq"])
    mutations = _build_mutations(hist, cur)
    if not mutations:
        raise ValueError("历史状态与当前状态一致，没有需要恢复的变更")
    event = write_event(conn, event_type="history_restore", category="history", conference_id=cid,
                        mutations=mutations, device_id=device_id, operator=operator, require_reason=True,
                        reason_type="历史状态恢复", reason_text=reason, requested_by=operator,
                        source_type=source_type, source_ref=source_ref,
                        description=f"从历史时点 {hist.as_of} 恢复住宿方案；生成新事件，不删除原历史",
                        rule_snapshot={"source_at": hist.as_of, "source_seq": hist.seq,
                                       "restore_id": restore_id, "restore_point": restore_point})
    with transaction(conn):
        conn.execute(
            """UPDATE history_restore SET status='applied', reason=?, source_type=?, source_ref=?,
               restore_point=?, event_id=?, applied_at=? WHERE restore_id=?""",
            (reason, source_type, source_ref, restore_point, event["event_id"], now_iso(), restore_id))
    return {"ok": True, "restore_id": restore_id, "event": event, "restore_point": restore_point,
            "summary": result["summary"], "source_at": hist.as_of}


def _build_mutations(hist: Snapshot, cur: Snapshot) -> list[dict]:
    mutations: list[dict] = []
    # 1. 住宿意愿
    cur_pref = {p.get("participant_id"): p for p in cur.prefs}
    hist_pref = {p.get("participant_id"): p for p in hist.prefs}
    for pid, hp in hist_pref.items():
        cp = cur_pref.get(pid)
        after = {**hp}
        after["status"] = "active"
        if cp and _pref_view(cp) == _pref_view(hp):
            continue
        obj_id = cp.get("pref_id") if cp else hp.get("pref_id") or uuid7()
        if cp:
            after["pref_id"] = obj_id
        mutations.append({"obj_type": "lodging_pref", "obj_id": obj_id, "state": after})
    for pid, cp in cur_pref.items():
        if pid not in hist_pref:
            mutations.append({"obj_type": "lodging_pref", "obj_id": cp.get("pref_id"),
                              "state": {**cp, "status": "cancelled"}})
    # 2. 正式住宿安排
    cur_asg = {a.get("participant_id"): a for a in cur.assignments if a.get("status") != "cancelled"}
    hist_asg = {a.get("participant_id"): a for a in hist.assignments if a.get("status") != "cancelled"}
    for pid, ha in hist_asg.items():
        ca = cur_asg.get(pid)
        same = ca and ca.get("room_id") == ha.get("room_id") and ca.get("occupancy_mode") == ha.get("occupancy_mode") \
            and ca.get("stay_start") == ha.get("stay_start") and ca.get("stay_end") == ha.get("stay_end") \
            and bool(ca.get("locked")) == bool(ha.get("locked"))
        if same:
            continue
        if ca:
            mutations.append({"obj_type": "lodging_assignment", "obj_id": ca.get("assignment_id"),
                              "state": {**ca, "status": "cancelled"}})
        after = {**ha, "status": "planned", "run_id": None}
        after.pop("_obj_id", None)
        after.pop("_valid_from_seq", None)
        after.setdefault("conference_id", hist.conference_id)
        mutations.append({"obj_type": "lodging_assignment",
                          "obj_id": ha.get("assignment_id") or uuid7(), "state": after})
    for pid, ca in cur_asg.items():
        if pid not in hist_asg:
            mutations.append({"obj_type": "lodging_assignment", "obj_id": ca.get("assignment_id"),
                              "state": {**ca, "status": "cancelled"}})
    # 3. 房间与房型
    cur_rooms = {r.get("room_id"): r for r in cur.rooms}
    for hr in hist.rooms:
        cr = cur_rooms.get(hr.get("room_id"))
        after = {**hr}
        after.pop("_obj_id", None)
        after.pop("_valid_from_seq", None)
        if cr and not _diff_values(cr, hr, RESTORE_ROOM_FIELDS):
            continue
        mutations.append({"obj_type": "room", "obj_id": hr.get("room_id"), "state": after})
    cur_types = {t.get("room_type_id"): t for t in cur.room_types}
    for ht in hist.room_types:
        ct = cur_types.get(ht.get("room_type_id"))
        after = {**ht}
        after.pop("_obj_id", None)
        after.pop("_valid_from_seq", None)
        if ct and not _diff_values(ct, ht, RESTORE_ROOM_TYPE_FIELDS):
            continue
        mutations.append({"obj_type": "room_type", "obj_id": ht.get("room_type_id"), "state": after})
    # 4. 房源状态
    cur_rs = {r.get("room_id"): r for r in cur.room_statuses}
    hist_rs = {r.get("room_id"): r for r in hist.room_statuses}
    for rid, hr in hist_rs.items():
        cr = cur_rs.get(rid)
        if cr and cr.get("status_code") == hr.get("status_code") and cr.get("semantic") == hr.get("semantic"):
            continue
        after = {**hr}
        after.pop("_obj_id", None)
        after.pop("_valid_from_seq", None)
        mutations.append({"obj_type": "room_status", "obj_id": rid, "state": after})
    for rid in set(cur_rs) - set(hist_rs):
        mutations.append({"obj_type": "room_status", "obj_id": rid, "state": None})
    # 5. 住宿状态维度（不触碰签到、实际入住、联系、参会事实）
    for hp in hist.participants:
        if hp.get("is_void"):
            continue
        cp = next((p for p in cur.participants if p.get("participant_id") == hp.get("participant_id")), None)
        if not cp or cp.get("lodging_status") == hp.get("lodging_status"):
            continue
        after = {**cp, "lodging_status": hp.get("lodging_status"), "updated_at": now_iso()}
        mutations.append({"obj_type": "participant", "obj_id": hp.get("participant_id"), "state": after})
    return mutations
