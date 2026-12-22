"""数据包导出：三类数据包、共享范围裁剪、清单与校验值生成。

- 完整备份包：全库逻辑导出（全部表 + 全部事件 + 附件 + 原始文件 + 模板 + 配置）；
- 单次会议包：仅该会议对象与事件、必要人员档案副本，不包含其他会议与永久专家库；
- 增量变更包：自基础版本之后的变更事件、对象版本与依赖数据。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ..config import APP_VERSION, TARGET_SCHEMA_VERSION, AppPaths
from ..core import labels as label_mod
from ..core.ids import uuid7
from ..db import now_iso
from ..pkg import container, scope as scope_mod

PACKAGE_TYPES = {
    "full": "完整备份包",
    "meeting": "单次会议包",
    "incremental": "增量变更包",
}

# 完整备份导出时跳过的表：同步日志、临时计划与导出/备份登记（不属于业务数据本身）
SKIP_TABLES = {"sqlite_sequence", "sync_plan", "sync_conflict", "sync_package", "sync_event_seen",
               "sync_peer", "sync_raw_event", "report_export", "backup_record", "history_restore",
               "allocation_run", "allocation_issue"}

MEETING_TABLES = ["discrepancy", "task_event", "import_batch", "import_row", "import_mapping",
                  "ops_import_batch", "ops_import_row"]

CONF_TABLES = ["discrepancy", "checkin_record", "stay_record", "release_record", "task", "task_log",
               "import_batch", "ops_import_batch", "allocation_run"]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _scrub_obj(value, mask):
    """递归抹去自由文本中的联系方式（备注、任务说明、事件描述等）。"""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [_scrub_obj(v, mask) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_obj(v, mask) for k, v in value.items()}
    return value


def _table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    return [r["name"] for r in rows if not r["name"].startswith("sqlite_")]


def _fk_order(conn: sqlite3.Connection, tables: list[str]) -> list[str]:
    """按外键依赖排序，保证逐表插入时不违反外键。"""
    deps: dict[str, set[str]] = {t: set() for t in tables}
    for table in tables:
        try:
            for fk in conn.execute(f"PRAGMA foreign_key_list('{table}')").fetchall():
                parent = fk["table"]
                if parent in deps and parent != table:
                    deps[table].add(parent)
        except sqlite3.OperationalError:
            continue
    ordered: list[str] = []
    pending = {t: set(v) for t, v in deps.items()}
    while pending:
        ready = [t for t, d in pending.items() if not (d - set(ordered))]
        if not ready:  # 循环依赖：按名称兜底
            ready = [sorted(pending)[0]]
        for t in sorted(ready):
            ordered.append(t)
            pending.pop(t, None)
    return ordered


def _rows(conn, table: str, where: str = "", params: tuple = ()) -> list[dict]:
    sql = f"SELECT * FROM {table}"
    if where:
        sql += " WHERE " + where
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []


def _latest_objects(conn, conference_ids: list[str] | None, obj_types: list[str] | None = None) -> list[dict]:
    rows = conn.execute(
        """SELECT v.* FROM obj_version v
           WHERE v.valid_from_seq = (SELECT MAX(v2.valid_from_seq) FROM obj_version v2
                                     WHERE v2.obj_type=v.obj_type AND v2.obj_id=v.obj_id)
           ORDER BY v.obj_type, v.obj_id""").fetchall()
    items = []
    for row in rows:
        if row["is_delete"]:
            continue
        if obj_types and row["obj_type"] not in obj_types:
            continue
        try:
            state = json.loads(row["state_json"])
        except Exception:  # noqa: BLE001
            continue
        if conference_ids is not None:
            cid = state.get("conference_id")
            if cid not in conference_ids:
                continue
        items.append({"obj_type": row["obj_type"], "obj_id": row["obj_id"], "version_id": row["version_id"],
                      "base_version_id": row["base_version_id"], "state": state})
    return items


def _events(conn, *, conference_ids: list[str] | None, since_seq: int = 0,
            exclude_device: bool = True) -> list[dict]:
    sql = "SELECT * FROM change_event WHERE seq > ?"
    params: list = [int(since_seq)]
    if conference_ids is not None:
        sql += " AND conference_id IN (" + ",".join("?" * len(conference_ids)) + ")"
        params += conference_ids
    rows = conn.execute(sql + " ORDER BY seq", params).fetchall()
    out = []
    for row in rows:
        e = dict(row)
        if exclude_device and e["event_type"].startswith("device_"):
            continue
        versions = []
        for v in conn.execute("SELECT * FROM obj_version WHERE origin_event_id=?", (e["event_id"],)).fetchall():
            base_event, base_state = "", None
            if v["base_version_id"]:
                brow = conn.execute("SELECT origin_event_id, state_json, is_delete FROM obj_version WHERE version_id=?",
                                    (v["base_version_id"],)).fetchone()
                if brow:
                    base_event = brow["origin_event_id"] or ""
                    base_state = {} if brow["is_delete"] else json.loads(brow["state_json"])
            versions.append({"obj_type": v["obj_type"], "obj_id": v["obj_id"], "version_id": v["version_id"],
                             "base_version_id": v["base_version_id"], "base_origin_event_id": base_event,
                             "base_state": base_state,
                             "is_delete": bool(v["is_delete"]),
                             "origin_device": v["origin_device"],
                             "state": json.loads(v["state_json"])})
        items = []
        for it in conn.execute("SELECT * FROM change_item WHERE event_id=?", (e["event_id"],)).fetchall():
            items.append({"object_type": it["object_type"], "object_id": it["object_id"],
                          "field_key": it["field_key"],
                          "before": json.loads(it["before_json"]) if it["before_json"] else None,
                          "after": json.loads(it["after_json"]) if it["after_json"] else None})
        e["objects"] = versions
        e["items"] = items
        e["attachment_ids"] = [r["attachment_id"] for r in conn.execute(
            "SELECT attachment_id FROM event_attachment WHERE event_id=?", (e["event_id"],)).fetchall()]
        e["origin_instance"] = e.get("origin_device") or e["device_id"]
        e["origin_seq"] = e.get("origin_seq") if e.get("origin_seq") is not None else e["seq"]
        e["content_sha256"] = _event_hash(e)
        out.append(e)
    return out


def _event_hash(event: dict) -> str:
    core = {
        "event_id": event["event_id"],
        "event_type": event["event_type"],
        "occurred_at": event["occurred_at"],
        "conference_id": event.get("conference_id"),
        "objects": [{k: o.get(k) for k in ("obj_type", "obj_id", "version_id", "is_delete", "base_version_id")}
                    for o in event.get("objects") or []],
        "items": [{k: i.get(k) for k in ("object_type", "object_id", "field_key", "before", "after")}
                  for i in event.get("items") or []],
    }
    return _sha(_dump(core).encode("utf-8"))


def _mask_contact_text(text: str) -> str:
    """未授权共享联系方式时，抹去文件名中的手机号、邮箱与身份证号。"""
    text = re.sub(r"1[3-9]\d{9}", "***", text)
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "***", text)
    text = re.sub(r"(?<!\d)\d{15,18}(?!\d)", "***", text)
    return text


def _attach_files(conn, paths: AppPaths, attachment_ids: list[str],
                  *, allow_contact: bool = True) -> tuple[list[dict], dict[str, bytes], list[str]]:
    manifest, blobs, missing = [], {}, []
    seen = set()
    for aid in attachment_ids:
        if not aid or aid in seen:
            continue
        seen.add(aid)
        row = conn.execute("SELECT * FROM attachment WHERE attachment_id=?", (aid,)).fetchone()
        if not row:
            missing.append(aid)
            continue
        path = (paths.data / row["rel_path"])
        if not path.is_file():
            missing.append(aid)
            continue
        data = path.read_bytes()
        if _sha(data) != row["sha256"]:
            missing.append(aid)
            continue
        display_name = row["original_name"] if allow_contact else _mask_contact_text(row["original_name"])
        safe_name = "".join(ch for ch in Path(display_name).name if ch.isalnum() or ch in "._-（）()、 ") or "file"
        rel = f"attachments/{row['sha256'][:16]}_{safe_name}"
        blobs[rel] = data
        manifest.append({"attachment_id": aid, "sha256": row["sha256"], "name": display_name,
                         "name_masked": display_name != row["original_name"],
                         "size": row["size"], "mime": row["mime"], "path": rel,
                         "rel_path": row["rel_path"]})
    return manifest, blobs, missing


def _attachment_ids_for(conn, conference_ids: list[str] | None, event_ids: list[str]) -> list[str]:
    ids: list[str] = []
    for eid in event_ids:
        for row in conn.execute("SELECT attachment_id FROM event_attachment WHERE event_id=?", (eid,)).fetchall():
            ids.append(row["attachment_id"])
    if conference_ids:
        for cid in conference_ids:
            for row in conn.execute(
                    "SELECT evidence_attachment_id FROM stay_record WHERE conference_id=? AND evidence_attachment_id IS NOT NULL",
                    (cid,)).fetchall():
                ids.append(row["evidence_attachment_id"])
    return ids


def attachment_catalog(conn, conference_ids: list[str] | None, event_ids: list[str] | None = None,
                       *, mask_contact: bool = False) -> list[dict]:
    """导出前附件清单：名称、关联事件、类型与共享范围；系统不做正文级 DLP。"""
    ids = _attachment_ids_for(conn, conference_ids, event_ids or [])
    if not ids and conference_ids:
        # 会议包还应列出本地已上传但尚未挂接事件的证据附件，交由管理员决定是否共享
        for cid in conference_ids:
            ids += [r["attachment_id"] for r in conn.execute(
                "SELECT attachment_id FROM attachment WHERE source LIKE ?", (f"%{cid}%",)).fetchall()]
    seen, items = set(), []
    for aid in ids:
        if not aid or aid in seen:
            continue
        seen.add(aid)
        row = conn.execute("SELECT * FROM attachment WHERE attachment_id=?", (aid,)).fetchone()
        if not row:
            continue
        event = conn.execute(
            """SELECT e.event_id, e.event_type, e.recorded_at, e.description
               FROM event_attachment ea JOIN change_event e ON e.event_id=ea.event_id
               WHERE ea.attachment_id=? ORDER BY e.seq DESC LIMIT 1""", (aid,)).fetchone()
        ext = (Path(str(row["original_name"] or "")).suffix or "").lower()
        risky = ext in (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".rtf", ".ofd")
        display_name = _mask_contact_text(str(row["original_name"] or "")) if mask_contact else row["original_name"]
        event_desc = event["description"] if event else ""
        if mask_contact and event_desc:
            event_desc = _mask_contact_text(str(event_desc))
        items.append({
            "attachment_id": aid, "name": display_name, "name_masked": bool(mask_contact and
                                                                         display_name != row["original_name"]),
            "mime": row["mime"],
            "size": row["size"], "ext": ext,
            "event_id": event["event_id"] if event else None,
            "event_label": label_mod.event_label(event["event_type"]) if event else "未挂接事件",
            "event_description": event_desc if event else "",
            "event_at": event["recorded_at"] if event else None,
            "scope": "可随包共享" if event else "未挂接事件（仅本地证据）",
            "risk": ("该文件正文可能包含联系方式或其他敏感信息，系统无法可靠检查正文内容；"
                     "确认接收方可信任后再勾选") if risky else
                    "系统不检查附件正文；请确认文件内容可共享",
        })
    return items



def _raw_files(conn, paths: AppPaths, conference_ids: list[str] | None) -> tuple[list[dict], dict[str, bytes]]:
    items, blobs = [], {}
    batches = []
    if conference_ids:
        for cid in conference_ids:
            batches += _rows(conn, "import_batch", "conference_id=?", (cid,))
    else:
        batches = _rows(conn, "import_batch")
    for b in batches:
        rel = str(b.get("rel_path") or "")
        if not rel:
            continue
        path = paths.imports / rel
        if not path.is_file():
            items.append({"batch_id": b["batch_id"], "filename": b.get("filename"), "status": "missing"})
            continue
        data = path.read_bytes()
        target = f"raw/{b['batch_id']}_{Path(rel).name}"
        blobs[target] = data
        items.append({"batch_id": b["batch_id"], "filename": b.get("filename"), "path": target,
                      "rel_path": rel, "sha256": _sha(data), "size": len(data)})
    return items, blobs


def build_payload(conn: sqlite3.Connection, paths: AppPaths, *, package_type: str, conference_ids: list[str],
                  allow_contact: bool, include_raw: bool, include_attachments: bool,
                  include_history: bool, include_templates: bool, since_seq: int = 0,
                  selected_attachment_ids: list[str] | None = None,
                  created_by: str = "") -> dict:
    if package_type not in PACKAGE_TYPES:
        raise ValueError("数据包类型不合法")
    if package_type != "full" and not conference_ids:
        raise ValueError("单次会议包/增量包必须指定会议")
    for cid in conference_ids:
        if not conn.execute("SELECT 1 FROM conference WHERE conference_id=?", (cid,)).fetchone():
            raise LookupError("会议不存在：" + cid)
    if package_type == "full":
        # 完整备份必须完整：强制保留个人信息、原始文件、附件与模板。
        allow_contact = True
        include_raw = True
        include_attachments = True
        include_templates = True

    field_defs = [o["state"] for o in _latest_objects(conn, None, ["field_def"])]
    sensitive_ids = scope_mod.sensitive_field_ids(field_defs)
    ids_for_objects = conference_ids if package_type != "full" else None

    if package_type == "full":
        events = _events(conn, conference_ids=None, since_seq=0, exclude_device=False)
    elif package_type == "meeting":
        events = _events(conn, conference_ids=conference_ids, since_seq=0)
    else:
        events = _events(conn, conference_ids=conference_ids, since_seq=since_seq)

    objects = _latest_objects(conn, None if package_type == "full" else ids_for_objects)
    if package_type == "incremental":
        # 增量包只带本次变更涉及的对象及其直接依赖，避免整库搬运
        needed = {(e["obj_type"], e["obj_id"]) for ev in events for e in ev["objects"]}
        deps = set(needed)
        for obj_type, obj_id in list(needed):
            if obj_type in ("lodging_assignment", "checkin_record", "stay_record", "lodging_pref",
                            "roommate_request", "release_record"):
                state = next((o["state"] for o in objects if o["obj_type"] == obj_type and o["obj_id"] == obj_id), {})
                for key, dep_type in (("participant_id", "participant"), ("room_id", "room")):
                    if state.get(key):
                        deps.add((dep_type, state[key]))
                if state.get("room_id"):
                    room = next((o["state"] for o in objects if o["obj_type"] == "room" and o["obj_id"] == state["room_id"]), {})
                    if room.get("room_type_id"):
                        deps.add(("room_type", room["room_type_id"]))
        objects = [o for o in objects if (o["obj_type"], o["obj_id"]) in deps]

    participants = [o["state"] for o in objects if o["obj_type"] == "participant"]
    redacted_events = []
    for ev in events:
        ev = dict(ev)
        ev["objects"] = [{**o, "state": scope_mod.redact_state(o.get("state"), allow_contact=allow_contact,
                                                               sensitive_ids=sensitive_ids),
                          "base_state": scope_mod.redact_state(o.get("base_state"), allow_contact=allow_contact,
                                                               sensitive_ids=sensitive_ids)
                          if o.get("base_state") else o.get("base_state")}
                         for o in ev.get("objects") or []]
        kept_items, redacted_fields = [], []
        for it in ev.get("items") or []:
            if not allow_contact and str(it.get("field_key") or "").lower() in scope_mod.SENSITIVE_KEYS:
                redacted_fields.append(it["field_key"])
                continue
            kept_items.append(it)
        ev["items"] = kept_items
        if redacted_fields:
            ev["redacted_fields"] = redacted_fields
        if not allow_contact:
            for key in ("description", "reason_text", "merge_note"):
                if isinstance(ev.get(key), str):
                    ev[key] = _mask_contact_text(ev[key])
        if not include_history:
            ev["items"] = []
        redacted_events.append(ev)
    objects = [{**o, "state": scope_mod.redact_state(o.get("state"), allow_contact=allow_contact,
                                                     sensitive_ids=sensitive_ids)} for o in objects]

    event_ids = [e["event_id"] for e in events]
    if package_type == "full":
        all_attachment_ids = [r["attachment_id"] for r in conn.execute(
            "SELECT attachment_id FROM attachment ORDER BY created_at").fetchall()]
    else:
        all_attachment_ids = _attachment_ids_for(conn, conference_ids, event_ids)
    catalog = attachment_catalog(conn, None if package_type == "full" else conference_ids, event_ids,
                                 mask_contact=not allow_contact)
    if package_type == "full" or not include_attachments:
        selected_ids = all_attachment_ids if package_type == "full" else []
    elif selected_attachment_ids:
        selected_ids = [aid for aid in all_attachment_ids if aid in set(selected_attachment_ids)]
    else:
        selected_ids = list(all_attachment_ids)
    omitted_ids = [aid for aid in all_attachment_ids if aid not in set(selected_ids)]
    attachments, blobs, missing = ([], {}, [])
    if selected_ids:
        attachments, blobs, missing = _attach_files(conn, paths, selected_ids, allow_contact=allow_contact)

    raw_items, raw_blobs = ([], {})
    if include_raw:
        raw_items, raw_blobs = _raw_files(conn, paths, None if package_type == "full" else conference_ids)

    meta = {"conferences": [], "field_defs": field_defs if package_type == "full" else
            [f for f in field_defs if f.get("conference_id") in conference_ids or not f.get("conference_id")],
            "discrepancy": [], "task_event": [], "import_batches": [], "report_templates": [],
            "app_settings": [], "config": {}}
    confs = _rows(conn, "conference") if package_type == "full" else _rows(conn, "conference")
    meta["conferences"] = [c for c in confs if package_type == "full" or c["conference_id"] in conference_ids]
    if package_type != "full":
        for cid in conference_ids:
            meta["discrepancy"] += _rows(conn, "discrepancy", "conference_id=?", (cid,))
        meta["task_event"] = [t for t in _rows(conn, "task_event")
                              if not t.get("conference_id") or t["conference_id"] in conference_ids]
        meta["import_batches"] = [] if not include_raw else [
            {**b, "rows": _rows(conn, "import_row", "batch_id=?", (b["batch_id"],))}
            for cid in conference_ids for b in _rows(conn, "import_batch", "conference_id=?", (cid,))]
    if package_type == "full" or include_templates:
        meta["report_templates"] = _rows(conn, "report_template")
    if package_type == "full":
        meta["app_settings"] = _rows(conn, "app_settings")
        try:
            config_path = paths.root / "config.json"
            meta["config"] = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.is_file() else paths.config
        except Exception:  # noqa: BLE001
            meta["config"] = {}
        meta["tables"] = _full_tables(conn)

    if package_type != "full" and not allow_contact:
        meta = _scrub_obj(meta, _mask_contact_text)

    summary = scope_mod.scope_summary(
        conference_ids=conference_ids if package_type != "full" else [c["conference_id"] for c in meta["conferences"]],
        participants=participants, events=events, attachments=attachments, raw_files=raw_items,
        fields=meta["field_defs"], allow_contact=allow_contact)

    per_conf_base = {}
    for cid in (conference_ids if package_type != "full" else [c["conference_id"] for c in meta["conferences"]]):
        row = conn.execute("SELECT COALESCE(MAX(seq),0) s FROM change_event WHERE conference_id=? OR conference_id IS NULL",
                           (cid,)).fetchone()
        cnt = conn.execute("SELECT COUNT(*) c FROM change_event WHERE conference_id=?", (cid,)).fetchone()
        per_conf_base[cid] = {"local_seq": int(row["s"]), "event_count": int(cnt["c"])}

    if package_type == "incremental":
        # 增量包记录本次已覆盖到的本机事件序号，下一次增量从该序号之后继续，避免重复携带已同步事件
        new_since = max([int(e["seq"]) for e in redacted_events] + [int(since_seq)])

    return {
        "events": redacted_events, "objects": objects, "meta": meta, "attachments": attachments,
        "attachment_blobs": blobs, "missing_attachments": missing, "raw_items": raw_items,
        "raw_blobs": raw_blobs, "summary": summary,
        "attachment_scope": {
            "security_default": package_type != "full",
            "included": bool(selected_ids) or package_type == "full",
            "selected_ids": selected_ids,
            "omitted_ids": omitted_ids,
            "catalog": catalog,
            "notice": ("单次会议包/增量包默认不共享证据附件与原始问卷；"
                       "管理员勾选的附件才随包共享；接收方不得将未共享附件视为数据损坏。"
                       if package_type != "full" else "完整备份保留全部附件。"),
        },
        "base": {"since_seq": new_since if package_type == "incremental" else int(since_seq),
                 "mode": package_type, "conferences": per_conf_base},
        "counts": {"events": len(redacted_events), "objects": len(objects),
                   "participants": len(participants), "attachments": len(attachments),
                   "attachments_omitted": len(omitted_ids),
                   "raw_files": len(raw_items)},
    }


def _full_tables(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    names = [t for t in _table_names(conn) if t not in SKIP_TABLES]
    order = _fk_order(conn, names)
    return {name: _rows(conn, name) for name in order}


def scope_preview(conn: sqlite3.Connection, paths: AppPaths, *, package_type: str, conference_ids: list[str],
                  allow_contact: bool, include_raw: bool, include_attachments: bool,
                  include_history: bool, include_templates: bool,
                  selected_attachment_ids: list[str] | None = None) -> dict:
    """导出前的共享清单预告（不生成文件）。"""
    if package_type == "full":
        # 完整备份用于换机与灾难恢复，必须保留全部个人信息、原始文件、附件与模板；
        # 否则“完整”名不副实，恢复后会出现不可逆的数据缺失。
        allow_contact = True
        include_raw = True
        include_attachments = True
        include_templates = True
        participants = _rows(conn, "participant")
        field_defs = [o["state"] for o in _latest_objects(conn, None, ["field_def"])]
        events = conn.execute("SELECT COUNT(*) c FROM change_event").fetchone()["c"]
        batches = _rows(conn, "import_batch")
        all_attachments = [r["attachment_id"] for r in conn.execute(
            "SELECT attachment_id FROM attachment ORDER BY created_at").fetchall()]
        attachments = len(all_attachments)
        confs = _rows(conn, "conference")
        catalog = attachment_catalog(conn, None, None, mask_contact=not allow_contact)
    else:
        if not conference_ids:
            raise ValueError("请选择会议")
        participants = [p for cid in conference_ids for p in _rows(conn, "participant", "conference_id=?", (cid,))]
        field_defs = [o["state"] for o in _latest_objects(conn, conference_ids, ["field_def"])]
        events = sum(conn.execute("SELECT COUNT(*) c FROM change_event WHERE conference_id=?",
                                  (cid,)).fetchone()["c"] for cid in conference_ids)
        batches = [b for cid in conference_ids for b in _rows(conn, "import_batch", "conference_id=?", (cid,))]
        event_ids = [r["event_id"] for cid in conference_ids for r in conn.execute(
            "SELECT event_id FROM change_event WHERE conference_id=?", (cid,)).fetchall()]
        all_attachments = _attachment_ids_for(conn, conference_ids, event_ids)
        catalog = attachment_catalog(conn, conference_ids, event_ids, mask_contact=not allow_contact)
        if include_attachments:
            selected = [aid for aid in all_attachments if not selected_attachment_ids or aid in set(selected_attachment_ids)]
            attachments = len(selected)
        else:
            attachments = 0
        confs = _rows(conn, "conference")
    if not include_history:
        events = 0
    summary = scope_mod.scope_summary(
        conference_ids=conference_ids if package_type != "full" else [c["conference_id"] for c in confs],
        participants=participants, events=[{}] * events, attachments=[{}] * attachments,
        raw_files=batches if include_raw else [], fields=field_defs, allow_contact=allow_contact)
    warnings = []
    if package_type == "full":
        summary["note"] = ("完整备份包用于换机、迁移与灾难恢复，必须包含全部个人信息、原始文件、附件与模板；"
                           "不得作为对外共享包使用。")
        warnings.append("完整备份包含全部个人信息与原始文件，只能交给受信任的接收方，不得对外分享")
    if not allow_contact:
        warnings.append("联系方式不会写入数据包，接收方人员手机号为空（标记为未授权共享，不是数据缺失）")
    if not include_raw and batches:
        warnings.append(f"有 {len(batches)} 份原始导入文件不会共享，接收方无法复核原始行数据")
    if not include_attachments and all_attachments:
        warnings.append(f"证据附件默认不共享（共 {len(all_attachments)} 个）；"
                        "接收方看到的“附件未授权共享”不是数据损坏，历史事件与身份仍然完整")
    elif include_attachments and package_type != "full":
        omitted = len(set(all_attachments) - set(selected_attachment_ids or all_attachments))
        if omitted:
            warnings.append(f"仅共享管理员勾选的附件，另有 {omitted} 个附件未共享（不是数据损坏）")
    if not include_history:
        warnings.append("只共享当前状态，不共享历史变更（对方无法查看本次会议的历史还原）")
    selected_ids = [] if (not include_attachments and package_type != "full") else \
        [aid for aid in all_attachments if not selected_attachment_ids or aid in set(selected_attachment_ids)]
    return {"summary": summary, "warnings": warnings,
            "attachments": {"catalog": catalog,
                            "all_count": len(all_attachments),
                            "selected_count": len(selected_ids),
                            "selected_ids": selected_ids,
                            "omitted_ids": [aid for aid in all_attachments if aid not in set(selected_ids)],
                            "default_shared": package_type == "full",
                            "body_scan_note": "系统不解析附件正文，无法保证识别全部敏感信息；请人工确认共享范围"},
            "options": {"allow_contact": allow_contact, "include_raw": include_raw,
                        "include_attachments": include_attachments, "include_history": include_history,
                        "include_templates": include_templates,
                        "selected_attachment_ids": selected_attachment_ids or []}}


def export_package(conn: sqlite3.Connection, paths: AppPaths, *, package_type: str, conference_ids: list[str],
                   password: str, allow_contact: bool, include_raw: bool, include_attachments: bool,
                   include_history: bool, include_templates: bool, since_seq: int = 0,
                   selected_attachment_ids: list[str] | None = None,
                   operator: str, source_label: str = "", note: str = "") -> dict:
    """生成并落盘数据包，写入交换记录（导出方向）。"""
    from . import sync_meta  # 延迟导入，避免循环

    instance = sync_meta.instance_info(conn)
    payload = build_payload(conn, paths, package_type=package_type, conference_ids=conference_ids,
                            allow_contact=allow_contact, include_raw=include_raw,
                            include_attachments=include_attachments, include_history=include_history,
                            include_templates=include_templates, since_seq=since_seq,
                            selected_attachment_ids=selected_attachment_ids, created_by=operator)
    package_id = "pkg-" + uuid7()
    created_at = now_iso()
    envelope_core = {
        "package_id": package_id, "package_type": package_type, "format_version": container.FORMAT_VERSION,
        "app_version": APP_VERSION, "schema_version": TARGET_SCHEMA_VERSION, "created_at": created_at,
        "source_instance": instance["instance_id"], "source_label": instance["label"] or source_label,
        "conference_ids": conference_ids,
        "base": payload["base"], "scope": payload["summary"], "counts": payload["counts"],
        "attachment_scope": payload["attachment_scope"],
        "generator": "会议嘉宾与住宿管理系统",
    }
    files: dict[str, bytes] = {}
    events_jsonl = "\n".join(_dump(e) for e in payload["events"]).encode("utf-8") if payload["events"] else b""
    files["events.jsonl"] = events_jsonl
    files["objects.json"] = _dump({"objects": payload["objects"]}).encode("utf-8")
    files["meta.json"] = _dump(payload["meta"]).encode("utf-8")
    files.update(payload["attachment_blobs"])
    files.update(payload["raw_blobs"])
    file_list = [{"path": name, "size": len(data), "sha256": _sha(data)} for name, data in sorted(files.items())]
    manifest = {
        "package_id": package_id, "package_type": package_type,
        "format_version": container.FORMAT_VERSION, "app_version": APP_VERSION,
        "schema_version": TARGET_SCHEMA_VERSION, "created_at": created_at,
        "source_instance": instance["instance_id"], "source_label": envelope_core["source_label"],
        "conference_ids": conference_ids, "base": payload["base"], "scope": payload["summary"],
        "counts": payload["counts"], "operator": operator, "note": note,
        "attachments": payload["attachments"], "raw_files": payload["raw_items"],
        "missing_attachments": payload["missing_attachments"],
        "attachment_scope": payload["attachment_scope"],
        "events_sha256": _sha(events_jsonl), "objects_sha256": _sha(files["objects.json"]),
        "files": file_list,
        "generated_by": "会议嘉宾与住宿管理系统",
    }
    files["package.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    data, envelope = container.build(files, envelope_core=envelope_core, password=password)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    name = f"{PACKAGE_TYPES[package_type]}_{stamp}.conference"
    path = paths.packages / name
    written = container.write_to(path, data)

    from ..db import transaction
    with transaction(conn):
        conn.execute(
            """INSERT INTO sync_package (package_id, direction, package_type, format_version, app_version,
               schema_version, created_at, source_instance, target_instance, conference_ids, base_json, scope_json,
               file_name, file_size, sha256, encrypted, status, counts_json, operator, note)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (package_id, "export", package_type, container.FORMAT_VERSION, APP_VERSION, TARGET_SCHEMA_VERSION,
             created_at, instance["instance_id"], None, _dump(conference_ids), _dump(payload["base"]),
             _dump(payload["summary"]), name, written["size"], written["sha256"], 1, "exported",
             _dump(payload["counts"]), operator, note))

    return {"package_id": package_id, "package_type": package_type, "name": name,
            "path": str(path), "size": written["size"], "sha256": written["sha256"],
            "scope": payload["summary"], "counts": payload["counts"], "base": payload["base"],
            "missing_attachments": payload["missing_attachments"], "envelope": envelope}
