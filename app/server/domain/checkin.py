"""P4 签到、预计到达、联系登记、确认不来与签到表导入。

原则：
- 签到是独立记录（含签到时间、方式、来源），撤销签到保留原记录；
- 延迟到达是独立标记，不代替签到状态；
- 批量签到、批量导入整批原子提交，任一失败全部回滚；
- 重复导入不产生重复业务记录；
- 签到导入的编码含义由管理员确认（code_map），系统不猜测。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

from ..config import AppPaths
from ..core.backups import create_restore_point
from ..core.events import current_state, merge_audit, register_applier, write_event
from ..core.ids import uuid7
from ..db import now_iso, transaction
from . import statuses, sync_conflicts


def _apply_checkin(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("UPDATE checkin_record SET status='revoked', revoked_at=? WHERE checkin_id=?",
                     (now_iso(), obj_id))
        return
    conn.execute(
        """INSERT INTO checkin_record
           (checkin_id, conference_id, participant_id, checkin_at, method, source, status, revoked_at,
            revoke_reason, note, import_batch_id, operator, created_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(checkin_id) DO UPDATE SET checkin_at=excluded.checkin_at, method=excluded.method,
             source=excluded.source, status=excluded.status, revoked_at=excluded.revoked_at,
             revoke_reason=excluded.revoke_reason, note=excluded.note""",
        (obj_id, state["conference_id"], state["participant_id"], state["checkin_at"],
         state.get("method") or "manual", state.get("source"), state.get("status") or "active",
         state.get("revoked_at"), state.get("revoke_reason"), state.get("note"),
         state.get("import_batch_id"), state.get("operator"), now_iso(), state.get("created_event_id")),
    )


def _apply_arrival(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("DELETE FROM arrival_plan WHERE participant_id=?", (obj_id,))
        return
    conn.execute(
        """INSERT INTO arrival_plan (participant_id, conference_id, expected_at, delayed, delay_reason,
           transport_note, contact_note, updated_at, updated_by)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(participant_id) DO UPDATE SET expected_at=excluded.expected_at, delayed=excluded.delayed,
             delay_reason=excluded.delay_reason, transport_note=excluded.transport_note,
             contact_note=excluded.contact_note, updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
        (obj_id, state["conference_id"], state.get("expected_at"), int(bool(state.get("delayed"))),
         state.get("delay_reason"), state.get("transport_note"), state.get("contact_note"),
         state.get("updated_at") or now_iso(), state.get("updated_by")),
    )


def _apply_contact(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("DELETE FROM contact_log WHERE log_id=?", (obj_id,))
        return
    conn.execute(
        """INSERT INTO contact_log (log_id, conference_id, participant_id, contacted_at, channel, result,
           note, operator, created_at, created_event_id) VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(log_id) DO UPDATE SET result=excluded.result, note=excluded.note""",
        (obj_id, state["conference_id"], state["participant_id"], state["contacted_at"],
         state.get("channel"), state["result"], state.get("note"), state.get("operator"),
         state.get("created_at") or now_iso(), state.get("created_event_id")),
    )


def _apply_ops_batch(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        return
    conn.execute(
        """INSERT INTO ops_import_batch (batch_id, conference_id, kind, filename, rel_path, sha256, sheet,
           header_row, mapping_json, status, created_by, created_at, committed_at, event_id, summary_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(batch_id) DO UPDATE SET sheet=excluded.sheet, header_row=excluded.header_row,
             mapping_json=excluded.mapping_json, status=excluded.status, committed_at=excluded.committed_at,
             event_id=excluded.event_id, summary_json=excluded.summary_json""",
        (obj_id, state["conference_id"], state["kind"], state["filename"], state["rel_path"], state["sha256"],
         state.get("sheet"), int(state.get("header_row") or 1), state.get("mapping_json"), state["status"],
         state.get("created_by"), state["created_at"], state.get("committed_at"), state.get("event_id"),
         state.get("summary_json")),
    )


register_applier("checkin_record", _apply_checkin)
register_applier("arrival_plan", _apply_arrival)
register_applier("contact_log", _apply_contact)
register_applier("ops_import_batch", _apply_ops_batch)


def _participant(conn, participant_id):
    state = current_state(conn, "participant", participant_id)
    if not state:
        raise LookupError("人员不存在")
    if state.get("is_void"):
        raise ValueError("已移出会议的人员不能签到")
    return state


def _now(payload_at: str | None = None) -> str:
    value = (payload_at or "").strip()
    if not value:
        return datetime.now().astimezone().isoformat(timespec="seconds")
    return value


def check_in(conn, participant_id, *, at=None, method="manual", source="现场签到", note=None,
             device_id, operator, audit) -> dict:
    state = _participant(conn, participant_id)
    if state.get("attendance_status") == "declined":
        raise ValueError("该人员已确认不来，不能签到")
    sync_conflicts.assert_no_conflict(conn, participant_ids=[participant_id], action="签到")
    active = conn.execute(
        "SELECT * FROM checkin_record WHERE conference_id=? AND participant_id=? AND status='active'",
        (state["conference_id"], participant_id)).fetchone()
    if active:
        return {"already_checked_in": True, "checkin": dict(active), "event": None}
    plan = conn.execute("SELECT * FROM arrival_plan WHERE participant_id=?", (participant_id,)).fetchone()
    cid = state["conference_id"]
    checkin_id = uuid7()
    record = {
        "conference_id": cid, "participant_id": participant_id, "checkin_at": _now(at),
        "method": method or "manual", "source": source, "status": "active", "note": note,
        "operator": operator,
    }
    after = {**state, "checkin_status": "checked_in",
             "arrival_status": "delayed" if plan and plan["delayed"] else "arrived",
             "updated_at": now_iso()}
    event = write_event(conn, event_type="checkin", category="checkin", conference_id=cid,
                        mutations=[{"obj_type": "checkin_record", "obj_id": checkin_id, "state": record},
                                   {"obj_type": "participant", "obj_id": participant_id, "state": after}],
                        device_id=device_id, operator=operator,
                        **merge_audit(audit, source_type="现场签到",
                                      description=f"签到：{state.get('name')}"))
    return {"checkin_id": checkin_id, "checkin_at": record["checkin_at"], "event": event}


def batch_check_in(conn, paths, participant_ids, *, at=None, method="batch", source="批量签到", note=None,
                   device_id, operator, audit) -> dict:
    ids = [pid for pid in (participant_ids or []) if pid]
    if not ids:
        raise ValueError("请选择需要签到的人员")
    sync_conflicts.assert_no_conflict(conn, participant_ids=ids, action="批量签到")
    results, mutations, skipped = [], [], []
    restore = None
    conference_id = None
    with transaction(conn):
        for pid in ids:
            state = _participant(conn, pid)
            conference_id = state["conference_id"]
            if state.get("attendance_status") == "declined":
                raise ValueError(f"{state.get('name')} 已确认不来，批量签到已整批回滚")
            if conn.execute("SELECT 1 FROM checkin_record WHERE participant_id=? AND status='active'", (pid,)).fetchone():
                skipped.append({"participant_id": pid, "name": state.get("name"), "reason": "已签到"})
                continue
            plan = conn.execute("SELECT * FROM arrival_plan WHERE participant_id=?", (pid,)).fetchone()
            checkin_id = uuid7()
            record = {"conference_id": state["conference_id"], "participant_id": pid,
                      "checkin_at": _now(at), "method": method, "source": source, "status": "active",
                      "note": note, "operator": operator}
            after = {**state, "checkin_status": "checked_in",
                     "arrival_status": "delayed" if plan and plan["delayed"] else "arrived",
                     "updated_at": now_iso()}
            mutations += [{"obj_type": "checkin_record", "obj_id": checkin_id, "state": record},
                          {"obj_type": "participant", "obj_id": pid, "state": after}]
            results.append({"participant_id": pid, "name": state.get("name"), "checkin_id": checkin_id})
        if not mutations:
            return {"checked": 0, "skipped": skipped, "event": None}
        restore = create_restore_point(conn, paths, reason="batch_checkin", manual=False)
        event = write_event(conn, event_type="checkin_batch", category="checkin",
                            conference_id=conference_id,
                            mutations=mutations, device_id=device_id, operator=operator,
                            **merge_audit(audit, source_type="批量签到",
                                          description=f"批量签到 {len(results)} 人"))
    return {"checked": len(results), "items": results, "skipped": skipped, "event": event, "restore_point": restore}


def revoke(conn, checkin_id, *, reason, device_id, operator, audit) -> dict:
    row = conn.execute("SELECT * FROM checkin_record WHERE checkin_id=?", (checkin_id,)).fetchone()
    if not row:
        raise LookupError("签到记录不存在")
    if row["status"] != "active":
        raise ValueError("该签到记录已撤销")
    state = _participant(conn, row["participant_id"])
    sync_conflicts.assert_no_conflict(conn, participant_ids=[row["participant_id"]], action="撤销签到")
    after_record = {**dict(row), "status": "revoked", "revoked_at": _now(), "revoke_reason": reason}
    after_person = {**state, "checkin_status": "not_checked_in", "updated_at": now_iso()}
    event = write_event(conn, event_type="checkin_revoke", category="checkin", conference_id=row["conference_id"],
                        mutations=[{"obj_type": "checkin_record", "obj_id": checkin_id, "state": after_record},
                                   {"obj_type": "participant", "obj_id": row["participant_id"], "state": after_person}],
                        device_id=device_id, operator=operator, require_reason=True,
                        **merge_audit(audit, description=f"撤销签到：{state.get('name')}（{reason}）"))
    return {"event": event}


def set_arrival_plan(conn, participant_id, payload, *, device_id, operator, audit) -> dict:
    state = _participant(conn, participant_id)
    existing = conn.execute("SELECT * FROM arrival_plan WHERE participant_id=?", (participant_id,)).fetchone()
    cid = state["conference_id"]
    plan = {
        "conference_id": cid,
        "expected_at": payload.get("expected_at") or payload.get("expected_arrival_date"),
        "delayed": bool(payload.get("delayed")),
        "delay_reason": payload.get("delay_reason"),
        "transport_note": payload.get("transport_note"),
        "contact_note": payload.get("contact_note"),
        "updated_at": now_iso(), "updated_by": operator,
    }
    if not plan["expected_at"] and not plan["delayed"]:
        raise ValueError("预计到达时间与延迟到达标记至少填写一项")
    after = {**state, "expected_arrival_date": (plan["expected_at"] or "")[:10] or None,
             "arrival_status": "delayed" if plan["delayed"] else (state.get("arrival_status") or "planned"),
             "updated_at": now_iso()}
    event = write_event(conn, event_type="arrival_plan_set", category="checkin", conference_id=cid,
                        mutations=[{"obj_type": "arrival_plan", "obj_id": participant_id, "state": plan},
                                   {"obj_type": "participant", "obj_id": participant_id, "state": after}],
                        device_id=device_id, operator=operator,
                        **merge_audit(audit, source_type="到达计划",
                                      description=f"登记预计到达：{state.get('name')}" + (
                                          "（延迟到达）" if plan["delayed"] else "")))
    return {"arrival_plan": plan, "event": event}


def log_contact(conn, participant_id, payload, *, device_id, operator, audit) -> dict:
    state = _participant(conn, participant_id)
    cid = state["conference_id"]
    result_code = str(payload.get("result") or "").strip()
    status_map = {"contacted": "contacted", "no_answer": "no_answer",
                  "waiting_feedback": "waiting_feedback", "not_contacted": "not_contacted"}
    if result_code not in status_map:
        status = statuses.list_statuses(conn, cid, "contact")
        codes = {s["code"] for s in status}
        if result_code not in codes:
            raise ValueError("联系结果不合法")
        semantic = statuses.semantic_of(conn, cid, "contact", result_code)
        target_status = next((c for c in status_map if statuses.semantic_of(conn, cid, "contact", status_map[c]) == semantic), None)
        if not target_status:
            raise ValueError("联系状态语义无法映射")
        result_code = target_status
    record = {
        "conference_id": cid, "participant_id": participant_id, "contacted_at": _now(payload.get("contacted_at")),
        "channel": payload.get("channel"), "result": result_code, "note": payload.get("note"),
        "operator": operator, "created_at": now_iso(),
    }
    after = {**state, "contact_status": result_code, "updated_at": now_iso()}
    event = write_event(conn, event_type="contact_log", category="participant", conference_id=cid,
                        mutations=[{"obj_type": "contact_log", "obj_id": uuid7(), "state": record},
                                   {"obj_type": "participant", "obj_id": participant_id, "state": after}],
                        device_id=device_id, operator=operator,
                        **merge_audit(audit, source_type=payload.get("channel") or "联系登记",
                                      description=f"联系登记：{state.get('name')}（{result_code}）"))
    return {"record": record, "event": event}


def overview(conn, conference_id, filters=None) -> dict:
    filters = filters or {}
    base = """SELECT p.*, a.delayed, a.expected_at, c.checkin_at, s.verify_status
              FROM participant p
              LEFT JOIN arrival_plan a ON a.participant_id=p.participant_id
              LEFT JOIN checkin_record c ON c.participant_id=p.participant_id AND c.status='active'
              LEFT JOIN (
                  SELECT participant_id,
                         CASE WHEN SUM(CASE WHEN verify_status='pending' THEN 1 ELSE 0 END) > 0
                              THEN 'pending' ELSE MAX(verify_status) END AS verify_status
                  FROM stay_record WHERE status='active' AND verify_status<>'rejected' GROUP BY participant_id
              ) s ON s.participant_id=p.participant_id
              WHERE p.conference_id=? AND p.is_void=0"""
    params = [conference_id]
    if filters.get("province"):
        base += " AND p.province=?"
        params.append(filters["province"])
    if filters.get("org"):
        base += " AND p.org_name_snapshot LIKE ?"
        params.append(f"%{filters['org']}%")
    rows = [dict(r) for r in conn.execute(base, params).fetchall()]
    by_bucket = {}
    for row in rows:
        att = row["attendance_status"]
        checked = row["checkin_status"] == "checked_in"
        declined = att == "declined"
        key = ("declined" if declined else
               ("checked_in" if checked else
                ("delayed" if row.get("delayed") and not checked else
                 ("not_checked_in" if att == "confirmed" else "pending"))))
        by_bucket.setdefault(key, []).append(row)
    confirmed = [r for r in rows if r["attendance_status"] == "confirmed"]
    not_checked = [r for r in confirmed if r["checkin_status"] != "checked_in"]
    delayed = [r for r in rows if r.get("delayed") and r["checkin_status"] != "checked_in" and r["attendance_status"] != "declined"]
    stay_no_checkin = [r for r in rows if r.get("verify_status") and r["checkin_status"] != "checked_in"]
    return {
        "conference_id": conference_id,
        "total": len(rows),
        "attendance": {k: sum(1 for r in rows if r["attendance_status"] == k)
                       for k in ("pending", "confirmed", "declined")},
        "contact": {k: sum(1 for r in rows if r["contact_status"] == k)
                    for k in set(r["contact_status"] for r in rows)},
        "checked_in": sum(1 for r in rows if r["checkin_status"] == "checked_in"),
        "not_checked_in_current": len(not_checked),
        "delayed_not_checked_in": len(delayed),
        "declined": len([r for r in rows if r["attendance_status"] == "declined"]),
        "stay_without_checkin": len(stay_no_checkin),
        "definitions": {
            "current_should_arrive": "当前应到 = 参会状态为“确认参会”的有效人员；确认不来不计入。",
            "not_checked_in_current": "当前应到但未签到人数；延迟到达不重复计入，单独统计。",
            "delayed_not_checked_in": "已标记延迟到达且尚未签到人数；仍属于未签到，但不释放房源。",
            "declined": "确认不来人数，单独统计，不计入当前应到未签到。",
        },
        "buckets": {k: [{"participant_id": r["participant_id"], "name": r["name"],
                         "org": r["org_name_snapshot"], "province": r["province"],
                         "attendance_status": r["attendance_status"], "checkin_status": r["checkin_status"],
                         "contact_status": r["contact_status"], "delayed": bool(r.get("delayed"))} for r in v]
                    for k, v in by_bucket.items()},
        "items": [{k: r[k] for k in ("participant_id", "name", "gender", "org_name_snapshot", "province",
                                     "attendance_status", "contact_status", "checkin_status",
                                     "expected_arrival_date", "lodging_status")} |
                  {"delayed": bool(r.get("delayed")), "checkin_at": r.get("checkin_at"),
                   "verify_status": r.get("verify_status")} for r in rows],
    }


# ---------------- 签到表导入 -----------------------------

def _s(v):
    return str(v).strip() if v is not None else ""


def _digits(v):
    return re.sub(r"[^0-9]", "", _s(v))


def save_batch(conn, paths: AppPaths, conference_id, kind, filename, content: bytes, operator) -> dict:
    if kind not in ("checkin", "stay"):
        raise ValueError("导入类型不合法")
    if not conn.execute("SELECT 1 FROM conference WHERE conference_id=?", (conference_id,)).fetchone():
        raise ValueError("会议不存在")
    ext = Path(filename).suffix.lower()
    if ext not in (".xlsx", ".xlsm"):
        raise ValueError("仅支持 .xlsx / .xlsm")
    batch_id = uuid7()
    digest = hashlib.sha256(content).hexdigest()
    rel = f"imports/{batch_id}/{Path(filename).name}"
    target = paths.data / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    wb = load_workbook(target, read_only=True, data_only=True)
    sheets = list(wb.sheetnames)
    wb.close()
    conn.execute(
        """INSERT INTO ops_import_batch (batch_id, conference_id, kind, filename, rel_path, sha256, status,
           created_by, created_at) VALUES (?,?,?,?,?,?, 'uploaded', ?, ?)""",
        (batch_id, conference_id, kind, Path(filename).name, rel, digest, operator, now_iso()),
    )
    conn.commit()
    duplicate = conn.execute(
        """SELECT batch_id, committed_at FROM ops_import_batch WHERE conference_id=? AND kind=? AND sha256=?
           AND status='committed' ORDER BY committed_at DESC LIMIT 1""",
        (conference_id, kind, digest),
    ).fetchone()
    return {"batch_id": batch_id, "kind": kind, "sheet_names": sheets, "sha256": digest,
            "duplicate_of": dict(duplicate) if duplicate else None}


def get_batch(conn, paths, batch_id):
    row = conn.execute("SELECT * FROM ops_import_batch WHERE batch_id=?", (batch_id,)).fetchone()
    if not row:
        raise LookupError("导入批次不存在")
    data = dict(row)
    data["abs_path"] = str((paths.data / row["rel_path"]).resolve())
    return data


def read_rows(path: Path, sheet: str, header_row: int, header_start: int | None = None):
    """读取表头与数据行；支持多级表头（header_start..header_row）。"""
    from . import excel_intake
    headers, rows = excel_intake.headers_at(path, sheet, header_start or header_row, header_row)
    return headers, rows


def _match_participant(conn, conference_id, name, phone, org):
    rows = conn.execute(
        "SELECT * FROM participant WHERE conference_id=? AND is_void=0 AND name=?", (conference_id, name)).fetchall()
    if not rows:
        return None, "unmatched", "名单中无此姓名"
    if len(rows) > 1:
        phone_rows = [r for r in rows if phone and _digits(r["phone"]) == phone]
        org_rows = [r for r in rows if org and _s(r["org_name_snapshot"]) == org]
        narrowed = [r for r in rows if r in phone_rows and (not org or r in org_rows)]
        if len(narrowed) == 1:
            return dict(narrowed[0]), "matched", "同名多人，按手机号与单位唯一匹配"
        return None, "ambiguous", f"同名 {len(rows)} 人，无法确认身份，需人工核实"
    row = dict(rows[0])
    if phone and _digits(row["phone"]) and _digits(row["phone"]) != phone:
        return row, "matched", "姓名匹配，但手机号与名单不同，已提示"
    return row, "matched", "姓名匹配"


def preview_checkin(conn, paths, batch, sheet, header_row, mapping, code_map, header_start=None) -> dict:
    path = Path(batch["abs_path"])
    _, rows = read_rows(path, sheet, header_row, header_start)
    mapping = {k: v for k, v in (mapping or {}).items() if v}
    code_map = {str(k): str(v) for k, v in (code_map or {}).items() if v}
    out = []
    for raw in rows:
        v = raw["values"]
        name = _s(v.get(mapping.get("name")))
        phone = _digits(v.get(mapping.get("phone")))
        org = _s(v.get(mapping.get("org")))
        code_raw = _s(v.get(mapping.get("checkin_code")))
        at = _s(v.get(mapping.get("checkin_time")))
        match, state, reason = _match_participant(conn, batch["conference_id"], name, phone, org) if name else (None, "invalid", "姓名为空")
        issues = []
        if state == "matched" and "手机号" in reason:
            issues.append(reason)
        target_code = code_map.get(code_raw)
        if code_raw and not target_code:
            issues.append(f"签到编码“{code_raw}”的含义尚未由管理员确认")
        current = None
        action = "review"
        if match:
            current = conn.execute(
                "SELECT checkin_status, checkin_record.checkin_at FROM participant p "
                "LEFT JOIN checkin_record ON checkin_record.participant_id=p.participant_id AND checkin_record.status='active' "
                "WHERE p.participant_id=?", (match["participant_id"],)).fetchone()
            current = dict(current) if current else {"checkin_status": match["checkin_status"]}
            target_semantic = statuses.semantic_of(conn, batch["conference_id"], "checkin", target_code) if target_code else None
            if target_semantic == "checkin_done":
                action = "skip" if match["checkin_status"] == "checked_in" else "checkin"
            elif target_semantic == "checkin_none":
                action = "skip" if match["checkin_status"] != "checked_in" else "revoke"
            elif target_code:
                issues.append("编码对应的签到状态语义无法识别")
        out.append({
            "row_no": raw["row_no"], "name": name, "phone": phone, "org": org,
            "code_raw": code_raw, "checkin_at": at,
            "participant_id": match["participant_id"] if match else None,
            "current": current, "action": action, "match_state": state,
            "reason": reason, "issues": issues, "raw": v,
        })
    summary = {
        "total": len(out),
        "matched": sum(1 for r in out if r["match_state"] == "matched"),
        "unmatched": sum(1 for r in out if r["match_state"] == "unmatched"),
        "ambiguous": sum(1 for r in out if r["match_state"] in ("ambiguous", "invalid")),
        "to_checkin": sum(1 for r in out if r["action"] == "checkin"),
        "to_revoke": sum(1 for r in out if r["action"] == "revoke"),
        "skip": sum(1 for r in out if r["action"] == "skip"),
        "needs_code_map": any(r["code_raw"] and not code_map.get(r["code_raw"]) for r in out),
    }
    return {"rows": out, "summary": summary, "headers": list(rows[0]["values"].keys()) if rows else [],
            "code_map": code_map}


def commit_checkin(conn, paths, batch, *, sheet, header_row, mapping, code_map, decisions, device_id,
                   operator, audit, header_start=None) -> dict:
    if batch.get("status") == "committed" and batch.get("sha256"):
        raise ValueError("该文件已提交过；重复导入不会产生新的签到记录。如确需再次处理，请重新上传为新的批次。")
    preview = preview_checkin(conn, paths, batch, sheet, header_row, mapping, code_map, header_start)
    selected = {str(d.get("row_no")): d for d in (decisions or [])}
    affected = [r["participant_id"] for r in preview["rows"]
                if selected.get(str(r["row_no"]), {}).get("include") is not False
                and r.get("action") in ("checkin", "revoke") and r.get("participant_id")]
    if affected:
        sync_conflicts.assert_no_conflict(conn, participant_ids=affected, action="签到表导入")
    outcomes, mutations, checkin_ids, revoke_pairs = [], [], [], []
    for item in preview["rows"]:
        decision = selected.get(str(item["row_no"]), {})
        if decision.get("include") is False:
            outcomes.append({**item, "status": "excluded", "message": "管理员排除"})
            continue
        if item["action"] not in ("checkin", "revoke"):
            outcomes.append({**item, "status": "skipped", "message": item["reason"] if item["action"] == "review" else "无需变更"})
            continue
        state = _participant(conn, item["participant_id"])
        plan = conn.execute("SELECT * FROM arrival_plan WHERE participant_id=?", (item["participant_id"],)).fetchone()
        if item["action"] == "checkin":
            cid_record = uuid7()
            record = {"conference_id": state["conference_id"], "participant_id": item["participant_id"],
                      "checkin_at": item["checkin_at"] or _now(), "method": "import", "source": "签到表导入",
                      "status": "active", "import_batch_id": batch["batch_id"], "operator": operator}
            after = {**state, "checkin_status": "checked_in",
                     "arrival_status": "delayed" if plan and plan["delayed"] else "arrived", "updated_at": now_iso()}
            mutations += [{"obj_type": "checkin_record", "obj_id": cid_record, "state": record},
                          {"obj_type": "participant", "obj_id": item["participant_id"], "state": after}]
            checkin_ids.append(cid_record)
            outcomes.append({**item, "status": "checked_in", "message": "已签到"})
        else:
            active = conn.execute("SELECT * FROM checkin_record WHERE participant_id=? AND status='active'",
                                  (item["participant_id"],)).fetchone()
            if not active:
                outcomes.append({**item, "status": "skipped", "message": "没有可撤销的有效签到"})
                continue
            after_record = {**dict(active), "status": "revoked", "revoked_at": _now(),
                            "revoke_reason": "签到表导入：编码含义由管理员确认为未签到"}
            after_person = {**state, "checkin_status": "not_checked_in", "updated_at": now_iso()}
            mutations += [{"obj_type": "checkin_record", "obj_id": active["checkin_id"], "state": after_record},
                          {"obj_type": "participant", "obj_id": item["participant_id"], "state": after_person}]
            revoke_pairs.append(active["checkin_id"])
            outcomes.append({**item, "status": "revoked", "message": "已撤销签到"})
    if not mutations:
        conn.execute("UPDATE ops_import_batch SET status='committed', sheet=?, header_row=?, mapping_json=?, "
                     "committed_at=? WHERE batch_id=?",
                     (sheet, header_row, json.dumps({"mapping": mapping, "code_map": code_map}, ensure_ascii=False),
                      now_iso(), batch["batch_id"]))
        conn.commit()
        return {"summary": _count_checkin(outcomes), "rows": outcomes, "event": None}
    restore = create_restore_point(conn, paths, reason="checkin_import", manual=False)

    def post(conn2, event_id):
        for idx, item in enumerate(outcomes):
            conn2.execute(
                """INSERT INTO ops_import_row (row_id, batch_id, row_no, raw_json, action, match_state,
                   participant_id, message, applied_event_id) VALUES (?,?,?,?,?,?,?,?,?)""",
                (uuid7(), batch["batch_id"], item["row_no"], json.dumps(item["raw"], ensure_ascii=False),
                 item["status"], item["match_state"], item.get("participant_id"), item.get("message"), event_id))
        conn2.execute("UPDATE ops_import_batch SET status='committed', sheet=?, header_row=?, mapping_json=?, "
                      "committed_at=?, event_id=? WHERE batch_id=?",
                      (sheet, header_row, json.dumps({"mapping": mapping, "code_map": code_map}, ensure_ascii=False),
                       now_iso(), event_id, batch["batch_id"]))
        for rid in checkin_ids:
            conn2.execute("UPDATE checkin_record SET created_event_id=? WHERE checkin_id=?", (event_id, rid))

    event = write_event(conn, event_type="checkin_import_commit", category="checkin",
                        conference_id=batch["conference_id"], mutations=mutations,
                        device_id=device_id, operator=operator, require_reason=True,
                        **merge_audit(audit, source_type="签到表导入", source_ref=batch["batch_id"],
                                      description=f"签到表导入：{batch['filename']}"), post_apply=post)
    return {"summary": _count_checkin(outcomes), "rows": outcomes, "event": event, "restore_point": restore}


def _count_checkin(outcomes):
    return {
        "total": len(outcomes),
        "checked_in": sum(1 for r in outcomes if r["status"] == "checked_in"),
        "revoked": sum(1 for r in outcomes if r["status"] == "revoked"),
        "skipped": sum(1 for r in outcomes if r["status"] == "skipped"),
        "excluded": sum(1 for r in outcomes if r["status"] == "excluded"),
        "needs_review": sum(1 for r in outcomes if r["match_state"] in ("ambiguous", "invalid")),
    }
