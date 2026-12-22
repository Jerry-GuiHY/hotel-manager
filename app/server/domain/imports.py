"""P2 Excel 增量导入：解析、字段映射、身份预判、预览与原子提交。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from difflib import SequenceMatcher
from pathlib import Path

from openpyxl import load_workbook

from ..config import AppPaths
from ..core.backups import create_restore_point
from ..core.events import current_state, write_event
from ..core.ids import uuid7
from ..db import now_iso, transaction
from . import orgs as org_svc

NAME_SPLIT = re.compile(r"[、,，;；/\n\r]+")
TARGETS = ("name", "gender", "phone", "phone_alt", "org", "dept", "province", "position",
           "title", "level", "age", "note", "companions")

GENDER_MAP = {"男": "male", "女": "female", "male": "male", "female": "female", "未知": "unknown"}


def _s(v) -> str:
    return str(v).strip() if v is not None else ""


def _phone(v: str) -> str:
    return re.sub(r"[^0-9]", "", v or "")


def _sheet_names(path: Path) -> list[str]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def _read_rows(path: Path, sheet: str, header_row: int) -> tuple[list[str], list[dict]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[sheet]
        headers = [_s(c.value) for c in next(ws.iter_rows(min_row=header_row, max_row=header_row))]
        rows = []
        for row_no, values in enumerate(ws.iter_rows(min_row=header_row + 1, values_only=True), start=header_row + 1):
            if not any(_s(v) for v in values):
                continue
            rows.append({"row_no": row_no, "values": {headers[i]: _s(v) for i, v in enumerate(values) if i < len(headers)}})
        return headers, rows
    finally:
        wb.close()


def _org_lookup(conn, name: str):
    norm = org_svc.normalize(name)
    if not norm:
        return None
    rows = conn.execute("SELECT org_id, standard_name, province, (SELECT GROUP_CONCAT(alias, '|') FROM org_alias WHERE org_id=o.org_id) AS aliases FROM org o WHERE is_active=1").fetchall()
    for row in rows:
        if org_svc.normalize(row["standard_name"]) == norm:
            return {"org_id": row["org_id"], "standard_name": row["standard_name"], "province": row["province"]}
    for row in rows:
        if any(org_svc.normalize(a) == norm for a in (row["aliases"] or "").split("|") if a):
            return {"org_id": row["org_id"], "standard_name": row["standard_name"], "province": row["province"]}
    return None


def _dept_lookup(conn, org_id: str | None, name: str):
    if not name:
        return None
    if org_id:
        rows = conn.execute("SELECT dept_id, name, alias_json FROM dept WHERE org_id=? AND is_active=1", (org_id,)).fetchall()
    else:
        rows = conn.execute("SELECT dept_id, name, alias_json FROM dept WHERE is_active=1").fetchall()
    target = org_svc.normalize(name)
    for row in rows:
        aliases = json.loads(row["alias_json"] or "[]")
        if org_svc.normalize(row["name"]) == target or any(org_svc.normalize(a) == target for a in aliases):
            return {"dept_id": row["dept_id"], "name": row["name"]}
    return None


def _follow_merge(conn, expert_id: str | None) -> str | None:
    seen = set()
    while expert_id and expert_id not in seen:
        seen.add(expert_id)
        row = conn.execute("SELECT merged_into FROM expert WHERE expert_id=?", (expert_id,)).fetchone()
        if not row or not row["merged_into"]:
            return expert_id
        expert_id = row["merged_into"]
    return expert_id


def _candidate_payload(conn, conference_id: str, row) -> dict:
    participant = conn.execute(
        "SELECT participant_id FROM participant WHERE conference_id=? AND expert_id=? AND is_void=0",
        (conference_id, row["expert_id"]),
    ).fetchone() if row.get("expert_id") else None
    return {
        "expert_id": row.get("expert_id"),
        "name": row.get("expert_name"),
        "org_name": row.get("expert_org"),
        "phone": row.get("expert_phone"),
        "participant_id": participant["participant_id"] if participant else None,
        "in_conference": bool(participant),
    }


def _match(conn, conference_id: str, data: dict) -> dict:
    name = _s(data.get("name"))
    phone = _phone(data.get("phone"))
    org = _org_lookup(conn, _s(data.get("org")))
    org_id = org["org_id"] if org else None
    dept = _dept_lookup(conn, org_id, _s(data.get("dept")))
    experts = conn.execute("SELECT * FROM expert WHERE is_active=1").fetchall()
    exact = [e for e in experts if e["name"] == name]
    by_phone = [e for e in experts if phone and _phone(e["phone"]) == phone]
    fuzzy = [e for e in experts if e["name"] != name and len(name) >= 2
             and SequenceMatcher(None, e["name"], name).ratio() >= 0.8]
    decided = {}
    for pair in conn.execute("SELECT a_expert_id, b_expert_id, decision FROM identity_pair").fetchall():
        decided[(pair["a_expert_id"], pair["b_expert_id"])] = pair["decision"]
        decided[(pair["b_expert_id"], pair["a_expert_id"])] = pair["decision"]

    def is_diff(cand):
        return any(decided.get((e["expert_id"], cand["expert_id"])) == "different" for e in exact)

    if len({e["expert_id"] for e in exact}) > 1:
        return {"decision": "review", "reason": "同名存在多个候选专家", "candidates": [dict(e) for e in exact],
                "org": org, "dept": dept}
    if by_phone and any(e["name"] != name for e in by_phone):
        return {"decision": "review", "reason": "手机号相同但姓名不同", "candidates": [dict(e) for e in by_phone],
                "org": org, "dept": dept}
    if exact:
        cand = exact[0]
        resolved = _follow_merge(conn, cand["expert_id"])
        row = conn.execute("SELECT * FROM expert WHERE expert_id=?", (resolved,)).fetchone()
        cand = dict(row) if row else dict(cand)
        if is_diff(cand):
            exact = []
        else:
            diffs = []
            if phone and _phone(cand["phone"]) and phone != _phone(cand["phone"]):
                diffs.append("手机号不同")
            if org_id and cand["org_id"] and org_id != cand["org_id"]:
                diffs.append("单位不同")
            if dept and cand["dept_id"] and dept["dept_id"] != cand["dept_id"]:
                diffs.append("部门不同")
            for key, label in (("title", "职称"), ("position", "职务"), ("level", "职级")):
                value = _s(data.get(key))
                if value and _s(cand[key]) and value != _s(cand[key]):
                    diffs.append(f"{label}与永久档案不同（{cand[key]} → {value}）")
            if diffs:
                return {"decision": "review", "reason": "；".join(diffs) + "，需人工核实", "candidates": [cand],
                        "org": org, "dept": dept}
            return {"decision": "match", "reason": "姓名与单位等信息一致", "expert": cand,
                    "org": org, "dept": dept}
    if fuzzy:
        return {"decision": "review", "reason": "姓名相近，疑似错别字或不同人", "candidates": [dict(e) for e in fuzzy],
                "org": org, "dept": dept}
    return {"decision": "new", "reason": "未找到匹配档案", "org": org, "dept": dept}


def _split_names(values: dict, mapping: dict) -> list[tuple[int, str]]:
    source_name = mapping.get("name")
    main = _s(values.get(source_name)) if source_name else ""
    companions = _s(values.get(mapping.get("companions"))) if mapping.get("companions") else ""
    names = [n.strip() for n in NAME_SPLIT.split(" ".join(x for x in (main, companions) if x)) if n.strip()]
    return [(i, n) for i, n in enumerate(names)] or [(0, "")]


def preview(conn, batch: dict, sheet: str, header_row: int, mapping: dict) -> dict:
    path = Path(batch["abs_path"])
    _, rows = _read_rows(path, sheet, header_row)
    mapping = {k: v for k, v in mapping.items() if v}
    out = []
    for raw in rows:
        values = raw["values"]
        splits = _split_names(values, mapping)
        for idx, name in splits:
            data = {
                "name": name,
                "gender": GENDER_MAP.get(_s(values.get(mapping.get("gender"))), "unknown"),
                "phone": _phone(values.get(mapping.get("phone"))),
                "phone_alt": _s(values.get(mapping.get("phone_alt"))),
                "org": _s(values.get(mapping.get("org"))),
                "dept": _s(values.get(mapping.get("dept"))),
                "province": _s(values.get(mapping.get("province"))),
                "position": _s(values.get(mapping.get("position"))),
                "title": _s(values.get(mapping.get("title"))),
                "level": _s(values.get(mapping.get("level"))),
                "age": _s(values.get(mapping.get("age"))),
                "note": _s(values.get(mapping.get("note"))),
            }
            issues = []
            if not name:
                issues.append("姓名为空")
            match = _match(conn, batch["conference_id"], data)
            # 回复表未填省份时，按已登记单位档案自动补齐，减少逐人手工填写
            if not data["province"] and match.get("org") and match["org"].get("province"):
                data["province"] = match["org"]["province"]
            candidates = [_candidate_payload(conn, batch["conference_id"], c) for c in match.get("candidates", [])] or (
                [_candidate_payload(conn, batch["conference_id"], match["expert"])] if match.get("expert") else [])
            action = "review" if match["decision"] == "review" else ("duplicate" if candidates and candidates[0]["in_conference"] else ("link" if match["decision"] == "match" else "add"))
            if not name:
                action = "invalid"
            if _s(values.get(mapping.get("org"))) and not match.get("org"):
                issues.append("单位未登记，提交时将新建单位档案")
            if data["dept"] and not match.get("dept"):
                issues.append("部门未登记，提交时将新建部门")
            out.append({
                "row_key": f"{raw['row_no']}:{idx}",
                "row_no": raw["row_no"],
                "split_index": idx,
                "data": data,
                "raw": values,
                "action": action,
                "decision": match["decision"],
                "reason": match["reason"],
                "org": match.get("org"),
                "dept": match.get("dept"),
                "candidates": candidates,
                "issues": issues,
                "needs_review": match["decision"] == "review",
            })
    # 同一文件内不同姓名共用手机号：提示人工核实，但绝不自动合并
    by_phone = {}
    for item in out:
        if item["data"]["phone"]:
            by_phone.setdefault(item["data"]["phone"], []).append(item)
    for phone, group in by_phone.items():
        if len({g["data"]["name"] for g in group}) > 1:
            for g in group:
                g["needs_review"] = True
                g["issues"].append(f"手机号与同文件其他姓名共用（{len(group)} 人），需人工核实身份")
    # 同文件内同单位同名：分别保留，不自动合并，但提示人工判断
    by_name = {}
    for item in out:
        if item["data"]["name"]:
            by_name.setdefault((item["data"]["name"], item["data"]["org"]), []).append(item)
    for group in by_name.values():
        if len(group) > 1:
            for g in group:
                g["needs_review"] = True
                g["issues"].append("同文件内同单位同名，已分别保留，需人工核实是否同一人")
    new_like = [r for r in out if r["action"] == "add" or (
        r["action"] == "review" and len(r.get("candidates") or []) != 1 and r["action"] != "invalid")]
    link_like = [r for r in out if r["action"] in ("link", "duplicate") or (
        r["action"] == "review" and len(r.get("candidates") or []) == 1)]
    summary = {"total": len(out),
               "add": len(new_like),
               "link": len(link_like),
               "duplicate": sum(1 for r in out if r["action"] == "duplicate"),
               "review": sum(1 for r in out if r["needs_review"]),
               "invalid": sum(1 for r in out if r["action"] == "invalid")}
    return {"rows": out, "summary": summary, "headers": list(rows[0]["values"].keys()) if rows else []}


def _expert_state(data, org_id, dept_id, expert_id=None, custom=None):
    return {
        "name": data["name"], "gender": data.get("gender") or "unknown", "phone": data.get("phone") or None,
        "phone_alt": data.get("phone_alt") or None, "org_id": org_id, "dept_id": dept_id,
        "province": data.get("province") or None, "position": data.get("position") or None,
        "title": data.get("title") or None, "level": data.get("level") or None,
        "age": int(data["age"]) if str(data.get("age") or "").isdigit() else None, "age_as_of": None,
        # 备注属于会议专属信息（RC2 起默认不同步永久专家档案）
        "note": None, "is_active": True, "merged_into": None,
        "custom": custom or {},
    }


def _participant_state(conference_id, expert_state, expert_id, batch_id, needs_review, note=None):
    org_name = expert_state.get("_org_name")
    dept_name = expert_state.get("_dept_name")
    return {
        "conference_id": conference_id, "expert_id": expert_id, "name": expert_state["name"],
        "gender": expert_state.get("gender") or "unknown", "phone": expert_state.get("phone"),
        "org_id": expert_state.get("org_id"), "org_name_snapshot": org_name,
        "dept_id": expert_state.get("dept_id"), "dept_name_snapshot": dept_name,
        "province": expert_state.get("province"), "position": expert_state.get("position"),
        "title": expert_state.get("title"), "level": expert_state.get("level"), "age": expert_state.get("age"),
        "age_as_of": None, "note": note, "attendance_status": "pending", "contact_status": "not_contacted",
        "checkin_status": "not_checked_in", "arrival_status": None, "expected_arrival_date": None,
        "lodging_status": "pending", "needs_verification": bool(needs_review),
        "dedupe_state": "review" if needs_review else "auto", "is_void": False, "source_batch_id": batch_id,
        "custom": expert_state.get("custom") or {},
    }


def commit(conn: sqlite3.Connection, paths: AppPaths, batch: dict, *, sheet: str, header_row: int,
           mapping: dict, rows: list[dict], device_id: str, operator: str | None, audit: dict) -> dict:
    result = preview(conn, batch, sheet, header_row, mapping)
    overrides = {r["row_key"]: r for r in rows if r.get("row_key")}
    outcomes = []
    mutations = []
    org_cache, dept_cache, expert_cache = {}, {}, {}
    seen_experts = set()
    seen_new = set()
    field_defs = {row["key"]: row["field_id"] for row in conn.execute(
        "SELECT key, field_id FROM field_def WHERE scope='expert' AND is_active=1").fetchall()}

    for item in result["rows"]:
        override = overrides.get(item["row_key"], {})
        if override.get("include") is False:
            outcomes.append({**item, "status": "excluded", "message": "管理员排除"})
            continue
        if item["action"] == "invalid":
            outcomes.append({**item, "status": "failed", "message": "姓名为空，未导入"})
            continue
        data, match = item["data"], item
        org = match.get("org")
        org_id, org_name = (org["org_id"], org["standard_name"]) if org else (None, None)
        if not org_id and data["org"]:
            if data["org"] not in org_cache:
                oid = uuid7()
                state = {"standard_name": data["org"], "province": data.get("province") or None, "city": None,
                         "org_type": None, "parent_id": None, "contact": None, "phone": None, "note": None,
                         "is_active": True, "aliases": []}
                mutations.append({"obj_type": "org", "obj_id": oid, "state": state})
                org_cache[data["org"]] = {"org_id": oid, "standard_name": data["org"]}
            org = org_cache[data["org"]]
            org_id, org_name = org["org_id"], org["standard_name"]
        dept = match.get("dept")
        dept_id, dept_name = (dept["dept_id"], dept["name"]) if dept else (None, None)
        if not dept_id and data["dept"] and org_id:
            key = f"{org_id}|{data['dept']}"
            if key not in dept_cache:
                did = uuid7()
                state = {"org_id": org_id, "name": data["dept"], "aliases": [], "is_active": True}
                mutations.append({"obj_type": "dept", "obj_id": did, "state": state})
                dept_cache[key] = {"dept_id": did, "name": data["dept"]}
            dept = dept_cache[key]
            dept_id, dept_name = dept["dept_id"], dept["name"]

        cands = item.get("candidates") or []
        expert_id = cands[0].get("expert_id") if item["decision"] == "match" or (
            item["decision"] == "review" and len(cands) == 1) else None
        if item["action"] == "duplicate":
            outcomes.append({**item, "status": "duplicate_skip", "message": "该专家已在本次会议名单中，跳过重复新增",
                             "expert_id": expert_id})
            continue
        needs_review = bool(item.get("needs_review"))
        if needs_review and item["decision"] == "match":
            pass
        custom = {}
        for target, header in mapping.items():
            if not target.startswith("custom."):
                continue
            key = target.split(".", 1)[1]
            value = _s(item["raw"].get(header))
            if value and key in field_defs:
                custom[field_defs[key]] = value
        state = _expert_state(data, org_id, dept_id, custom=custom)
        state["_org_name"], state["_dept_name"] = org_name, dept_name
        pid = uuid7()
        participant_state = _participant_state(batch["conference_id"], state, expert_id or "", batch["batch_id"],
                                              needs_review, note=data.get("note") or None)

        if expert_id is None:
            new_key = (data["name"], data["phone"], data["org"])
            if new_key in seen_new:
                outcomes.append({**item, "status": "duplicate_skip", "message": "同一文件内姓名、手机号与单位相同，跳过重复"})
                continue
            expert_id = uuid7()
            if expert_id in seen_experts:
                outcomes.append({**item, "status": "duplicate_skip", "message": "同一文件内重复人员，跳过"})
                continue
            expert_state = {k: v for k, v in state.items() if not k.startswith("_")}
            mutations.append({"obj_type": "expert", "obj_id": expert_id, "state": expert_state})
            status = "added"
        else:
            if expert_id in seen_experts or conn.execute(
                "SELECT 1 FROM participant WHERE conference_id=? AND expert_id=? AND is_void=0",
                (batch["conference_id"], expert_id),
            ).fetchone():
                outcomes.append({**item, "status": "duplicate_skip", "message": "同一会议已存在该人员，跳过",
                                 "expert_id": expert_id})
                continue
            status = "linked"
        if item["action"] == "add":
            seen_new.add(new_key)
        seen_experts.add(expert_id)
        participant_state["expert_id"] = expert_id
        mutations.append({"obj_type": "participant", "obj_id": pid, "state": participant_state})
        msg = "已新增至本次会议" if status == "added" else "已关联到本次会议"
        if needs_review:
            msg = f"待核实：{item['reason']}；{msg}"
        outcomes.append({**item, "status": status, "participant_id": pid,
                         "expert_id": expert_id, "_new": status == "added", "_linked": status == "linked",
                         "needs_review": needs_review, "message": msg})

    if not mutations:
        with transaction(conn):
            _persist_rows(conn, batch, outcomes, sheet, header_row, mapping, None)
        return {"event": {"noop": True}, "summary": _count(outcomes), "rows": outcomes}

    restore = create_restore_point(conn, paths, reason="excel_import", manual=False)

    def post(conn2, event_id):
        _persist_rows(conn2, batch, outcomes, sheet, header_row, mapping, event_id)

    event_audit = {k: v for k, v in audit.items() if k not in ("description", "source_type", "source_ref")}
    event = write_event(
        conn, event_type="import_commit", category="import", conference_id=batch["conference_id"],
        mutations=mutations, device_id=device_id, operator=operator, require_reason=True, **event_audit,
        description=audit.get("description") or f"Excel 导入提交：{batch['filename']}",
        source_type="Excel 导入", source_ref=batch["batch_id"], post_apply=post,
    )
    return {"event": event, "summary": _count(outcomes), "rows": outcomes, "restore_point": restore}


def _count(outcomes: list[dict]) -> dict:
    return {
        "added": sum(1 for r in outcomes if r["status"] == "added"),
        "linked": sum(1 for r in outcomes if r["status"] == "linked"),
        "needs_review": sum(1 for r in outcomes if r.get("needs_review")),
        "duplicate_skip": sum(1 for r in outcomes if r["status"] == "duplicate_skip"),
        "excluded": sum(1 for r in outcomes if r["status"] == "excluded"),
        "failed": sum(1 for r in outcomes if r["status"] == "failed"),
        "total": len(outcomes),
    }


def _persist_rows(conn, batch, outcomes, sheet, header_row, mapping, event_id):
    conn.execute("UPDATE import_batch SET sheet=?, header_row=?, mapping_json=?, status='committed', event_id=? WHERE batch_id=?",
                 (sheet, header_row, json.dumps(mapping, ensure_ascii=False), event_id, batch["batch_id"]))
    for item in outcomes:
        conn.execute(
            """INSERT INTO import_row (row_id, batch_id, sheet, row_no, split_index, raw_json, status, message, participant_id, expert_id)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (uuid7(), batch["batch_id"], sheet, item["row_no"], item["split_index"],
             json.dumps({"values": item["raw"], "name": item["data"]["name"], "reason": item["reason"]}, ensure_ascii=False),
             item["status"], item.get("message"), item.get("participant_id"), item.get("expert_id")),
        )
    counts = _count(outcomes)
    conn.execute(
        """UPDATE import_batch SET total_rows=?, added_rows=?, matched_rows=?, duplicate_rows=?, review_rows=?,
           excluded_rows=?, failed_rows=? WHERE batch_id=?""",
        (counts["total"], counts["added"], counts["linked"], counts["duplicate_skip"], counts["needs_review"],
         counts["excluded"], counts["failed"], batch["batch_id"]),
    )


def save_batch(conn, paths: AppPaths, conference_id: str, filename: str, content: bytes, created_by: str) -> dict:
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
    conn.execute(
        """INSERT INTO import_batch (batch_id, conference_id, filename, rel_path, sha256, status, created_by, created_at)
           VALUES (?,?,?,?,?, 'uploaded', ?, ?)""",
        (batch_id, conference_id, Path(filename).name, rel, digest, created_by, now_iso()),
    )
    conn.commit()
    previous = conn.execute(
        "SELECT batch_id, created_at FROM import_batch WHERE sha256=? AND conference_id=? AND status='committed' ORDER BY created_at DESC LIMIT 1",
        (digest, conference_id),
    ).fetchone()
    return {"batch_id": batch_id, "sheet_names": _sheet_names(target), "sha256": digest,
            "duplicate_of": dict(previous) if previous else None}


def batch_rows(conn, batch_id: str) -> dict:
    batch = conn.execute("SELECT * FROM import_batch WHERE batch_id=?", (batch_id,)).fetchone()
    if not batch:
        raise LookupError("导入批次不存在")
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM import_row WHERE batch_id=? ORDER BY row_no, split_index", (batch_id,)).fetchall()]
    return {**dict(batch), "rows": rows}


def list_batches(conn, conference_id: str | None = None) -> list[dict]:
    sql = "SELECT * FROM import_batch"
    params = []
    if conference_id:
        sql += " WHERE conference_id=?"
        params.append(conference_id)
    sql += " ORDER BY created_at DESC LIMIT 100"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]
