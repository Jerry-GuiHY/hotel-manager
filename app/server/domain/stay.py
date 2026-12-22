"""P4 酒店实际入住：导入、匹配、差异预览、核实与房间实际状态。

边界（需求第 5、6 条）：
- 实际入住数据独立保存：酒店、楼栋、房号、实际物理房型、人数、单住/合住、
  合住人员、入住/退房时间、信息来源、核实状态、证据附件；
- 不覆盖原始住宿意愿，也不覆盖正式住宿安排；
- 实际房型与安排房型不同时两者分别保留；
- 同一房号多人时按入住日期、物理房型、容量与实际记录判断合住；
- 只有一条酒店记录不等于该房间已独占。
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from ..config import AppPaths
from ..core.backups import create_restore_point
from ..core.events import current_state, merge_audit, register_applier, write_event
from ..core.ids import uuid7
from ..db import now_iso
from . import checkin as checkin_svc
from . import statuses, sync_conflicts


def _apply_stay(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("UPDATE stay_record SET status='void', updated_at=? WHERE stay_id=?", (now_iso(), obj_id))
        return
    conn.execute(
        """INSERT INTO stay_record
           (stay_id, conference_id, participant_id, guest_name_raw, hotel, building, room_no, physical_room_type,
            physical_capacity, stay_start, stay_end, checkin_at, checkout_at, share_mode, roommates_text, source,
            verify_status, verify_note, evidence_attachment_id, import_batch_id, raw_json, status, created_at,
            updated_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(stay_id) DO UPDATE SET participant_id=excluded.participant_id,
             guest_name_raw=excluded.guest_name_raw, hotel=excluded.hotel, building=excluded.building,
             room_no=excluded.room_no, physical_room_type=excluded.physical_room_type,
             physical_capacity=excluded.physical_capacity, stay_start=excluded.stay_start,
             stay_end=excluded.stay_end, checkin_at=excluded.checkin_at, checkout_at=excluded.checkout_at,
             share_mode=excluded.share_mode, roommates_text=excluded.roommates_text, source=excluded.source,
             verify_status=excluded.verify_status, verify_note=excluded.verify_note,
             evidence_attachment_id=excluded.evidence_attachment_id, raw_json=excluded.raw_json,
             status=excluded.status, updated_at=excluded.updated_at""",
        (obj_id, state["conference_id"], state.get("participant_id"), state["guest_name_raw"],
         state.get("hotel"), state.get("building"), state.get("room_no"), state.get("physical_room_type"),
         state.get("physical_capacity"), state.get("stay_start"), state.get("stay_end"),
         state.get("checkin_at"), state.get("checkout_at"), state.get("share_mode") or "unknown",
         state.get("roommates_text"), state.get("source"), state.get("verify_status") or "pending",
         state.get("verify_note"), state.get("evidence_attachment_id"), state.get("import_batch_id"),
         state.get("raw_json"), state.get("status") or "active", state.get("created_at") or now_iso(),
         now_iso(), state.get("created_event_id")),
    )


register_applier("stay_record", _apply_stay)


def _s(v):
    return str(v).strip() if v is not None else ""


def _day(v):
    return _s(v)[:10] or None


def _overlap(a_start, a_end, b_start, b_end):
    a_start = a_start or "1900-01-01"
    a_end = a_end or "2999-12-31"
    b_start = b_start or "1900-01-01"
    b_end = b_end or "2999-12-31"
    return not (a_end < b_start or b_end < a_start)


def list_stays(conn, conference_id, filters=None):
    filters = filters or {}
    sql = """SELECT s.*, p.name AS participant_name, p.org_name_snapshot, p.checkin_status
             FROM stay_record s LEFT JOIN participant p ON p.participant_id=s.participant_id
             WHERE s.conference_id=? AND s.status='active'"""
    params = [conference_id]
    for key, column in (("hotel", "s.hotel"), ("building", "s.building"), ("room_no", "s.room_no")):
        if filters.get(key):
            sql += f" AND {column}=?"
            params.append(filters[key])
    if filters.get("verify_status"):
        sql += " AND s.verify_status=?"
        params.append(filters["verify_status"])
    sql += " ORDER BY s.hotel, s.building, s.room_no, s.stay_start, p.name"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def preview_stay(conn, paths, batch, sheet, header_row, mapping, header_start=None) -> dict:
    path = Path(batch["abs_path"])
    _, rows = checkin_svc.read_rows(path, sheet, header_row, header_start)
    mapping = {k: v for k, v in (mapping or {}).items() if v}
    cid = batch["conference_id"]
    out = []
    room_groups = {}
    for raw in rows:
        v = raw["values"]
        name = _s(v.get(mapping.get("name")))
        phone = re.sub(r"[^0-9]", "", _s(v.get(mapping.get("phone"))))
        org = _s(v.get(mapping.get("org")))
        hotel = _s(v.get(mapping.get("hotel"))) or None
        building = _s(v.get(mapping.get("building"))) or None
        room_no = _s(v.get(mapping.get("room_no"))) or None
        physical_type = _s(v.get(mapping.get("room_type"))) or None
        capacity_raw = _s(v.get(mapping.get("capacity")))
        capacity = int(capacity_raw) if capacity_raw.isdigit() else None
        stay_start = _day(v.get(mapping.get("stay_start"))) or _day(v.get(mapping.get("checkin_at")))
        stay_end = _day(v.get(mapping.get("stay_end"))) or _day(v.get(mapping.get("checkout_at")))
        checkin_at = _s(v.get(mapping.get("checkin_at"))) or None
        checkout_at = _s(v.get(mapping.get("checkout_at"))) or None
        roommates = _s(v.get(mapping.get("roommates"))) or None
        source = _s(v.get(mapping.get("source"))) or "酒店入住表"
        match, match_state, reason = (checkin_svc._match_participant(conn, cid, name, phone, org)
                                      if name else (None, "invalid", "姓名为空"))
        issues = []
        if match_state == "matched" and "手机号" in reason:
            issues.append(reason)
        if not room_no:
            issues.append("房号为空，无法用于房间占用判断")
        if not hotel:
            issues.append("酒店名称为空")
        existing = None
        if match:
            existing = conn.execute(
                """SELECT stay_id FROM stay_record WHERE conference_id=? AND participant_id=? AND status='active'
                   AND hotel=? AND room_no=? AND COALESCE(stay_start,'')=COALESCE(?, '')""",
                (cid, match["participant_id"], hotel, room_no, stay_start)).fetchone()
        action = "review" if match_state != "matched" else ("duplicate" if existing else "create")
        item = {
            "row_no": raw["row_no"], "name": name, "phone": phone, "org": org, "hotel": hotel,
            "building": building, "room_no": room_no, "physical_room_type": physical_type,
            "physical_capacity": capacity, "stay_start": stay_start, "stay_end": stay_end,
            "checkin_at": checkin_at, "checkout_at": checkout_at, "roommates_text": roommates,
            "participant_id": match["participant_id"] if match else None,
            "participant_name": match["name"] if match else None,
            "match_state": match_state, "reason": reason, "issues": issues, "action": action,
            "existing_stay_id": existing["stay_id"] if existing else None, "raw": v,
        }
        out.append(item)
        if room_no:
            room_groups.setdefault((hotel, building, room_no, stay_start, stay_end), []).append(item)

    # 房间容量与合住判断：仅凭一条记录不能认定为独占
    for key, group in room_groups.items():
        hotel, building, room_no, start, end = key
        capacity = max([g["physical_capacity"] for g in group if g.get("physical_capacity")] or [0])
        for g in group:
            g["room_actual_occupants"] = len(group)
            g["room_capacity"] = capacity or None
            if len(group) > 1:
                g["share_mode"] = "shared"
                if not g["roommates_text"]:
                    g["roommates_text"] = "、".join(x["name"] for x in group if x["name"] != g["name"])
            elif capacity and capacity > 1:
                g["share_mode"] = "single_but_capacity_multiple"
            else:
                g["share_mode"] = "unknown"
            if capacity and len(group) > capacity:
                g["issues"].append(f"同一房号同一时段记录 {len(group)} 人，超过物理容量 {capacity} 人")
    summary = {
        "total": len(out),
        "matched": sum(1 for r in out if r["match_state"] == "matched"),
        "unmatched": sum(1 for r in out if r["match_state"] == "unmatched"),
        "ambiguous": sum(1 for r in out if r["match_state"] in ("ambiguous", "invalid")),
        "create": sum(1 for r in out if r["action"] == "create"),
        "duplicate": sum(1 for r in out if r["action"] == "duplicate"),
        "needs_review": sum(1 for r in out if r["match_state"] != "matched"),
    }
    return {"rows": out, "summary": summary, "headers": list(rows[0]["values"].keys()) if rows else []}


def commit_stay(conn, paths, batch, *, sheet, header_row, mapping, decisions, device_id, operator, audit,
                header_start=None) -> dict:
    preview = preview_stay(conn, paths, batch, sheet, header_row, mapping, header_start)
    selected = {str(d.get("row_no")): d for d in (decisions or [])}
    affected = [r["participant_id"] for r in preview["rows"]
                if selected.get(str(r["row_no"]), {}).get("include") is not False
                and r.get("action") != "duplicate" and r.get("participant_id")]
    if affected:
        sync_conflicts.assert_no_conflict(conn, participant_ids=affected, action="导入实际入住")
    outcomes, mutations = [], []
    for item in preview["rows"]:
        decision = selected.get(str(item["row_no"]), {})
        if decision.get("include") is False:
            outcomes.append({**item, "status": "excluded", "message": "管理员排除"})
            continue
        if item["action"] == "duplicate":
            outcomes.append({**item, "status": "duplicate_skip", "message": "相同人员、酒店、房号与入住日期已有有效记录，跳过"})
            continue
        cid = batch["conference_id"]
        stay_id = uuid7()
        record = {
            "conference_id": cid, "participant_id": item["participant_id"],
            "guest_name_raw": item["name"], "hotel": item["hotel"], "building": item["building"],
            "room_no": item["room_no"], "physical_room_type": item["physical_room_type"],
            "physical_capacity": item["physical_capacity"], "stay_start": item["stay_start"],
            "stay_end": item["stay_end"], "checkin_at": item["checkin_at"], "checkout_at": item["checkout_at"],
            "share_mode": item.get("share_mode") or "unknown", "roommates_text": item["roommates_text"],
            "source": item["raw"].get(mapping.get("source")) or "酒店入住表",
            "verify_status": "pending", "import_batch_id": batch["batch_id"],
            "raw_json": json.dumps(item["raw"], ensure_ascii=False), "status": "active",
        }
        mutations.append({"obj_type": "stay_record", "obj_id": stay_id, "state": record})
        person_state = None
        if item["participant_id"]:
            person = current_state(conn, "participant", item["participant_id"])
            person_state = {**person, "lodging_status": "checked_in", "updated_at": now_iso()}
            mutations.append({"obj_type": "participant", "obj_id": item["participant_id"], "state": person_state})
        outcomes.append({**item, "status": "created" if item["participant_id"] else "unregistered",
                         "stay_id": stay_id,
                         "message": "已写入实际入住记录（待核实）" if item["participant_id"] else "酒店记录人员不在名单，进入待核实"})
    if not mutations:
        conn.execute("UPDATE ops_import_batch SET status='committed', sheet=?, header_row=?, mapping_json=?, "
                     "committed_at=? WHERE batch_id=?",
                     (sheet, header_row, json.dumps(mapping, ensure_ascii=False), now_iso(), batch["batch_id"]))
        conn.commit()
        return {"summary": _count(outcomes), "rows": outcomes, "event": None}
    restore = create_restore_point(conn, paths, reason="stay_import", manual=False)

    def post(conn2, event_id):
        for item in outcomes:
            conn2.execute(
                """INSERT INTO ops_import_row (row_id, batch_id, row_no, raw_json, action, match_state,
                   participant_id, stay_id, message, applied_event_id) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (uuid7(), batch["batch_id"], item["row_no"], json.dumps(item["raw"], ensure_ascii=False),
                 item["status"], item["match_state"], item.get("participant_id"), item.get("stay_id"),
                 item.get("message"), event_id))
        conn2.execute("UPDATE ops_import_batch SET status='committed', sheet=?, header_row=?, mapping_json=?, "
                      "committed_at=?, event_id=? WHERE batch_id=?",
                      (sheet, header_row, json.dumps(mapping, ensure_ascii=False), now_iso(), event_id, batch["batch_id"]))
        for item in outcomes:
            if item.get("stay_id"):
                conn2.execute("UPDATE stay_record SET created_event_id=? WHERE stay_id=?", (event_id, item["stay_id"]))

    event = write_event(conn, event_type="stay_import_commit", category="stay",
                        conference_id=batch["conference_id"], mutations=mutations,
                        device_id=device_id, operator=operator, require_reason=True,
                        **merge_audit(audit, source_type="酒店入住表导入", source_ref=batch["batch_id"],
                                      description=f"酒店实际入住导入：{batch['filename']}"), post_apply=post)
    return {"summary": _count(outcomes), "rows": outcomes, "event": event, "restore_point": restore}


def _count(outcomes):
    return {
        "total": len(outcomes),
        "created": sum(1 for r in outcomes if r["status"] == "created"),
        "unregistered": sum(1 for r in outcomes if r["status"] == "unregistered"),
        "duplicate_skip": sum(1 for r in outcomes if r["status"] == "duplicate_skip"),
        "excluded": sum(1 for r in outcomes if r["status"] == "excluded"),
        "needs_review": sum(1 for r in outcomes if r["match_state"] in ("ambiguous", "invalid")),
    }


def verify(conn, stay_id, *, verify_status, note=None, evidence_attachment_id=None, device_id, operator,
           audit) -> dict:
    row = conn.execute("SELECT * FROM stay_record WHERE stay_id=?", (stay_id,)).fetchone()
    if not row:
        raise LookupError("入住记录不存在")
    if verify_status not in ("pending", "verified", "rejected"):
        raise ValueError("核实状态不合法")
    before = dict(row)
    if before.get("participant_id"):
        sync_conflicts.assert_no_conflict(conn, participant_ids=[before["participant_id"]], action="核实实际入住")
    after = {**before, "verify_status": verify_status, "verify_note": note,
             "evidence_attachment_id": evidence_attachment_id or before.get("evidence_attachment_id")}
    mutations = [{"obj_type": "stay_record", "obj_id": stay_id, "state": after}]
    person = current_state(conn, "participant", before["participant_id"]) if before.get("participant_id") else None
    if person:
        if verify_status == "verified":
            person = {**person, "lodging_status": "checked_in", "updated_at": now_iso()}
            mutations.append({"obj_type": "participant", "obj_id": before["participant_id"], "state": person})
        elif verify_status == "rejected":
            other = conn.execute(
                "SELECT 1 FROM stay_record WHERE participant_id=? AND stay_id<>? AND status='active' AND verify_status='verified'",
                (before["participant_id"], stay_id)).fetchone()
            if not other and person.get("lodging_status") == "checked_in":
                person = {**person, "lodging_status": "arranged" if person.get("lodging_status") else "pending",
                          "updated_at": now_iso()}
                mutations.append({"obj_type": "participant", "obj_id": before["participant_id"], "state": person})
    event = write_event(conn, event_type="stay_verify", category="stay", conference_id=before["conference_id"],
                        mutations=mutations, device_id=device_id, operator=operator, require_reason=True,
                        **merge_audit(audit, description=f"入住记录核实：{verify_status}"))
    return {"event": event, "stay_id": stay_id}


def room_actual_state(conn, conference_id, hotel, building, room_no, day) -> dict:
    day = day or date.today().isoformat()
    rows = [dict(r) for r in conn.execute(
        """SELECT s.*, p.name AS participant_name FROM stay_record s
           LEFT JOIN participant p ON p.participant_id=s.participant_id
           WHERE s.conference_id=? AND s.status='active' AND COALESCE(s.hotel,'')=COALESCE(?, '')
             AND COALESCE(s.building,'')=COALESCE(?, '') AND s.room_no=?""",
        (conference_id, hotel, building, room_no)).fetchall()]
    active = [r for r in rows if _overlap(r.get("stay_start"), r.get("stay_end"), day, day)]
    capacity = max([int(r["physical_capacity"] or 0) for r in active] or [0]) or None
    if len(active) >= 2:
        mode = "shared"
    elif active and capacity and capacity > 1:
        mode = "single_not_exclusive"
    elif active:
        mode = "unknown"
    else:
        mode = "vacant"
    return {
        "hotel": hotel, "building": building, "room_no": room_no, "day": day,
        "records": active, "occupant_count": len(active), "capacity": capacity, "share_mode": mode,
        "explanation": {
            "shared": "同一房号同一日期存在多条有效入住记录，按实际记录判断为合住。",
            "single_not_exclusive": "只有一条记录，但物理容量大于 1；不能仅凭本次名单只有一人就认定为独占单住。",
            "unknown": "只有一条记录且物理容量未知，需核实实际房型与容量。",
            "vacant": "该日期没有有效酒店入住记录；不能据此直接认定外住，需另行核实。",
        }[mode],
    }
