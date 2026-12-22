"""数据包导入：解析、预览、字段/业务冲突识别、事务合并、恢复点与交换记录。

设计要点（对应需求 6–14）：
- 事件去重以 event_id + 内容哈希为准，不依赖时间；
- 先后顺序由对象版本的 base_version_id 依赖链决定，本机 seq 只是本地顺序；
- 字段级三方合并（基础/本机/导入），相同修改保留双方真实事件；
- 关联冲突按业务变更组整体挂起，不做部分写入；
- 预览在数据库副本上真实执行，正式写入前重新校验指纹；
- 正式合并前创建完整恢复点，失败整事务回滚，附件与数据库一致。
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import APP_VERSION, TARGET_SCHEMA_VERSION, AppPaths
from ..core import backups
from ..core.events import APPLIERS, latest_version
from ..core.ids import uuid7
from ..db import connect, now_iso, transaction
from ..pkg import container
from ..pkg import scope as scope_mod
from . import sync_meta, sync_rules

LOCAL_ONLY_FIELDS = {"created_at", "updated_at", "created_event_id", "source_batch_id",
                     "expert_id", "org_id", "dept_id", "origin_expert_id", "__scope__"}
PREVIEW_TTL_MINUTES = 30
MAX_HOLD_ROUNDS = 3

# 同步写入当前对象上下文：供 applier 判断“是否只能取消基础版本及更早安排”，
# 避免旧数据包把接收方更晚形成的正式安排静默取消。
CURRENT_SYNC_OBJECT = contextvars.ContextVar("current_sync_object", default=None)


class ImportBlocked(ValueError):
    """导入被拦截（版本、身份、依赖、损坏等）。"""

    def __init__(self, message: str, code: str = "blocked", details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _canon(value) -> str:
    """规范化比较值：空字符串与缺失视为同一状态，避免把“空值写法不同”误判为字段冲突。"""
    if value is None:
        return "null"
    if isinstance(value, str) and not value.strip():
        return "null"
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_dt() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _parse_iso(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- 解析


def load_package(path: Path, password: str) -> dict:
    envelope = container.read_envelope(path)
    files = container.read_payload(path, envelope, password)
    try:
        manifest = json.loads(files["package.json"].decode("utf-8"))
        events = [json.loads(line) for line in files["events.jsonl"].decode("utf-8").splitlines() if line.strip()] \
            if "events.jsonl" in files else []
        objects = json.loads(files["objects.json"].decode("utf-8")).get("objects", []) if "objects.json" in files else []
        meta = json.loads(files["meta.json"].decode("utf-8")) if "meta.json" in files else {}
    except Exception as exc:  # noqa: BLE001
        raise ImportBlocked("数据包内容结构损坏，无法解析", "format", {"error": str(exc)}) from exc

    blobs = {}
    for item in manifest.get("attachments") or []:
        data = files.get(item.get("path"))
        if data is None:
            item["missing"] = True
            continue
        if hashlib.sha256(data).hexdigest() != item.get("sha256"):
            item["damaged"] = True
            continue
        blobs[item["sha256"]] = data
    raw_blobs = {}
    for item in manifest.get("raw_files") or []:
        data = files.get(item.get("path"))
        if data is not None:
            raw_blobs[item.get("path")] = data
    return {"envelope": envelope, "manifest": manifest, "events": events, "objects": objects,
            "meta": meta, "attachment_blobs": blobs, "raw_blobs": raw_blobs,
            "path": path, "size": path.stat().st_size}


def _version_checks(conn, package, *, bootstrap: bool) -> dict:
    local_versions = set()
    local_origin_events = set()
    for row in conn.execute("SELECT version_id, origin_event_id FROM obj_version").fetchall():
        local_versions.add(row["version_id"])
        if row["origin_event_id"]:
            local_origin_events.add(row["origin_event_id"])
    package_versions = {v["version_id"] for e in package["events"] for v in e.get("objects") or []
                        if v.get("version_id")}
    missing = []
    for event in package["events"]:
        for obj in event.get("objects") or []:
            base = obj.get("base_version_id")
            if not base:
                continue
            if base in local_versions or base in package_versions:
                continue
            # 不同实例对同一历史事件生成的版本 ID 各不相同：包内自带 base_state 或能按事件 ID 找回基础版本即视为可解析
            if "base_state" in obj and obj.get("base_state") is not None:
                continue
            base_event = obj.get("base_origin_event_id")
            if base_event and (base_event in local_origin_events
                               or any(e["event_id"] == base_event for e in package["events"])):
                continue
            missing.append({"event_id": event["event_id"], "obj_type": obj.get("obj_type"),
                            "obj_id": obj.get("obj_id"), "base_version_id": base,
                            "base_origin_event_id": obj.get("base_origin_event_id")})
    return {"missing": missing}


def _identity_checks(conn, package, package_type: str) -> list[dict]:
    checks = []
    envelope = package["envelope"]
    local = sync_meta.instance_info(conn)
    source = envelope.get("source_instance")
    if source and local["instance_id"] and source == local["instance_id"]:
        if package_type == "full":
            checks.append({"code": "self_instance_full", "level": "warning",
                           "message": "数据包来源与本机实例相同：仅允许作为完整迁移/灾难恢复，且需确认原实例不再产生新事件"})
        else:
            checks.append({"code": "duplicate_instance", "level": "blocker",
                           "message": "数据包来源实例与本机实例相同。复制协作必须先生成新的实例标识，不能与自己交换数据包"})
    known = {r["instance_id"] for r in conn.execute("SELECT instance_id FROM sync_peer").fetchall()}
    if source and local["instance_id"] and source != local["instance_id"] and source not in known:
        checks.append({"code": "new_instance", "level": "info",
                       "message": "首次与该实例交换，导入后会登记来源实例与同步进度"})
    for event in package["events"]:
        origin = event.get("origin_instance") or event.get("origin_device")
        if not (origin and local["instance_id"] and origin == local["instance_id"]):
            continue
        if conn.execute("SELECT 1 FROM change_event WHERE event_id=?", (event["event_id"],)).fetchone():
            continue  # 本机自己产生的事件回流，属正常重复，交由事件去重处理
        checks.append({"code": "duplicate_instance_event", "level": "blocker",
                       "message": f"数据包含本机实例产生但本机不存在的事件 {event['event_id']}，"
                                  "可能复制了数据目录但未生成新实例标识"})
        break
    return checks


def _conference_state(conn, conference_ids: list[str]) -> dict:
    out = {}
    for cid in conference_ids:
        row = conn.execute("SELECT * FROM conference WHERE conference_id=?", (cid,)).fetchone()
        out[cid] = dict(row) if row else None
    return out


def _attachment_stats(conn, package) -> dict:
    new, duplicate, damaged, missing, conflict, omitted = [], [], [], [], [], []
    scope = package["manifest"].get("attachment_scope") or package["envelope"].get("attachment_scope") or {}
    for aid in scope.get("omitted_ids") or []:
        omitted.append({"attachment_id": aid,
                        "message": "来源未授权共享该附件；事件与身份仍完整，不属于数据损坏"})
    for item in package["manifest"].get("attachments") or []:
        aid, sha = item.get("attachment_id"), item.get("sha256")
        if item.get("missing"):
            missing.append(item)
            continue
        if item.get("damaged"):
            damaged.append(item)
            continue
        row = conn.execute("SELECT * FROM attachment WHERE attachment_id=?", (aid,)).fetchone()
        if row:
            if row["sha256"] != sha:
                conflict.append({**item, "local_sha256": row["sha256"],
                                 "message": "同一附件编号在本机对应不同内容"})
            else:
                duplicate.append(item)
            continue
        exists = conn.execute("SELECT 1 FROM attachment WHERE sha256=?", (sha,)).fetchone()
        (duplicate if exists else new).append(item)
    return {"new": new, "duplicate": duplicate, "damaged": damaged, "missing": missing,
            "conflict": conflict, "omitted": omitted}


# ---------------------------------------------------------------- 预览


def preview(conn: sqlite3.Connection, paths: AppPaths, file_path: Path, password: str, *,
            operator: str, device_id: str, options: dict | None = None) -> dict:
    options = options or {}
    package = load_package(Path(file_path), password)
    envelope = package["envelope"]
    if int(envelope.get("schema_version") or 0) > TARGET_SCHEMA_VERSION:
        raise ImportBlocked(
            f"数据包数据库结构版本 {envelope.get('schema_version')} 高于当前程序支持版本 {TARGET_SCHEMA_VERSION}，"
            "不得强制导入，请使用更新版本的程序", "schema_too_new")
    checks = _identity_checks(conn, package, envelope["package_type"])
    if envelope["package_type"] == "full":
        from .sync_commit import plan_full
        plan = plan_full(conn, paths, package, options)
    else:
        plan = _plan_merge(conn, package, options)
    plan["checks"] = checks + plan.get("checks", [])
    plan["blockers"] = [c for c in plan["checks"] if c["level"] == "blocker"]
    plan["can_commit"] = not plan["blockers"] and not plan.get("missing_dependencies")
    plan["package"] = _package_view(envelope, package)
    plan["options"] = options
    plan["file_path"] = str(Path(file_path).resolve())
    plan["created_at"] = now_iso()
    plan["expires_at"] = _iso(_now_dt() + timedelta(minutes=PREVIEW_TTL_MINUTES))
    plan["fingerprint"] = sync_meta.fingerprint(conn)

    plan_id = "plan-" + uuid7()
    plan["plan_id"] = plan_id
    with transaction(conn):
        conn.execute(
            """INSERT INTO sync_plan (plan_id, package_id, created_at, expires_at, fingerprint, summary_json,
               plan_json, status) VALUES (?,?,?,?,?,?,?,'preview')""",
            (plan_id, envelope["package_id"], plan["created_at"], plan["expires_at"], plan["fingerprint"],
             json.dumps(plan.get("summary"), ensure_ascii=False),
             json.dumps(plan, ensure_ascii=False)))
        conn.execute(
            """INSERT INTO sync_package (package_id, direction, package_type, format_version, app_version,
               schema_version, created_at, source_instance, target_instance, conference_ids, base_json, scope_json,
               file_name, file_size, sha256, encrypted, status, counts_json, plan_id, operator)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,'previewed',?,?,?)
               ON CONFLICT(package_id) DO UPDATE SET status='previewed', plan_id=excluded.plan_id""",
            (envelope["package_id"], "import", envelope["package_type"], envelope.get("format_version"),
             envelope.get("app_version"), envelope.get("schema_version"), envelope.get("created_at"),
             envelope.get("source_instance"), sync_meta.instance_info(conn)["instance_id"],
             json.dumps(envelope.get("conference_ids") or [], ensure_ascii=False),
             json.dumps(envelope.get("base") or {}, ensure_ascii=False),
             json.dumps(envelope.get("scope") or {}, ensure_ascii=False),
             Path(file_path).name, package["size"], _sha_bytes(Path(file_path)), json.dumps(plan.get("summary"),
                                                                                         ensure_ascii=False),
             plan_id, operator))
    return plan


def _sha_bytes(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _package_view(envelope: dict, package: dict) -> dict:
    return {
        "package_id": envelope["package_id"],
        "package_type": envelope["package_type"],
        "type_label": container.CLASSIFY_EXT.get(envelope["package_type"], envelope["package_type"]),
        "format_version": envelope.get("format_version"),
        "app_version": envelope.get("app_version"),
        "schema_version": envelope.get("schema_version"),
        "created_at": envelope.get("created_at"),
        "source_instance": envelope.get("source_instance"),
        "source_label": envelope.get("source_label"),
        "conference_ids": envelope.get("conference_ids") or [],
        "base": envelope.get("base") or {},
        "scope": envelope.get("scope") or {},
        "counts": envelope.get("counts") or {},
        "file_name": Path(package["path"]).name,
        "file_size": package["size"],
        "encrypted": True,
        "attachment_count": len(package["manifest"].get("attachments") or []),
        "attachment_scope": package["manifest"].get("attachment_scope")
                            or envelope.get("attachment_scope") or {},
    }


# ---------------------------------------------------------------- 会议/增量包


def _plan_merge(conn, package, options) -> dict:
    envelope = package["envelope"]
    cids = envelope.get("conference_ids") or []
    checks: list[dict] = []
    conf_state = _conference_state(conn, cids)
    bootstrap = [cid for cid, row in conf_state.items() if row is None]
    if bootstrap:
        checks.append({"code": "bootstrap", "level": "info",
                       "message": f"本机没有会议 {len(bootstrap)} 个，将作为新会议完整建立（含人员档案副本）"})

    # 会议包不应包含其他会议数据
    if envelope["package_type"] == "meeting":
        others = set()
        for event in package["events"]:
            if event.get("conference_id") and event["conference_id"] not in cids:
                others.add(event["conference_id"])
        for obj in package["objects"]:
            st = obj.get("state") or {}
            if st.get("conference_id") and st["conference_id"] not in cids and obj.get("obj_type") in (
                    "participant", "room", "lodging_assignment", "room_type"):
                others.add(st["conference_id"])
        if others:
            checks.append({"code": "scope_leak", "level": "blocker",
                           "message": f"单次会议包中包含其他会议数据（{len(others)} 个），拒绝导入，请重新导出"})

    # 永久库回写检查：会议包内的专家/单位对象一律不落永久库
    permanent_objects = [o for o in package["objects"] if o.get("obj_type") in ("expert", "org", "dept")]
    if permanent_objects and envelope["package_type"] != "full":
        checks.append({"code": "permanent_ref_only", "level": "warning",
                       "message": f"数据包含 {len(permanent_objects)} 条专家/单位档案引用，只作为会议内副本，"
                                  "不会回写本机永久专家库与单位库"})

    dep = _version_checks(conn, package, bootstrap=bool(bootstrap))
    if dep["missing"]:
        checks.append({"code": "missing_dependency", "level": "blocker",
                       "message": f"缺少 {len(dep['missing'])} 条基础版本或中间事件，请先补齐基础数据包后再导入"})

    events, dedupe = _prepare_events(conn, package)
    attachments = _attachment_stats(conn, package)
    for item in attachments["conflict"]:
        checks.append({"code": "attachment_identity", "level": "blocker",
                       "message": f"附件 {item.get('name')} 编号在本机对应不同内容，需人工核实"})
    for item in attachments["damaged"] + attachments["missing"]:
        checks.append({"code": "attachment_incomplete", "level": "warning",
                       "message": f"附件 {item.get('name')} 缺失或损坏，不会生成指向空文件的有效记录"})
    if attachments["omitted"]:
        checks.append({"code": "attachment_not_shared", "level": "info",
                       "message": f"有 {len(attachments['omitted'])} 个附件来源未授权共享；"
                                  "事件、人员与身份记录完整，不属于数据损坏"})

    clone = _clone_db(conn)
    try:
        result = plan_merge(clone, package, events)
    finally:
        clone.close()

    if result.get("scope_notes"):
        checks.append({"code": "scope_retained", "level": "info",
                       "message": "以下字段未授权共享，已保留本机值：" + "；".join(result["scope_notes"])})

    return {
        "mode": "merge",
        "summary": result["summary"],
        "conflicts": result["conflicts"],
        "held_events": result["held_events"],
        "new_objects": result["new_objects"],
        "duplicates": dedupe,
        "attachments": {k: len(v) for k, v in attachments.items()},
        "attachment_items": {k: v[:50] for k, v in attachments.items()},
        "missing_dependencies": dep["missing"][:50],
        "business_issues": [],
        "checks": checks,
        "conference_state": {cid: ("存在" if conf_state[cid] else "新建") for cid in cids},
        "events_planned": [{"event_id": a["event_id"], "kind": a["kind"]} for a in (result.get("applied") or [])],
    }


def _prepare_events(conn, package) -> tuple[list[dict], dict]:
    seen_local = {r["event_id"]: r for r in conn.execute("SELECT event_id FROM change_event").fetchall()}
    seen_sync = {r["event_id"]: dict(r) for r in conn.execute("SELECT * FROM sync_event_seen").fetchall()}
    order = []
    dup = {"same_event": 0, "same_content": 0, "different_content": [], "local_exists": 0}
    package_ids = {}
    for event in package["events"]:
        eid = event.get("event_id")
        if not eid:
            continue
        digest = event.get("content_sha256") or _sha(_canon({"e": eid, "t": event.get("event_type")}))
        if eid in package_ids:
            if package_ids[eid] != digest:
                dup["different_content"].append({"event_id": eid, "where": "数据包内部重复且内容不同"})
            else:
                dup["same_event"] += 1
                continue
        package_ids[eid] = digest
        if eid in seen_sync:
            if seen_sync[eid]["content_sha256"] == digest:
                dup["same_content"] += 1
                continue
            dup["different_content"].append({"event_id": eid, "where": "本机已收到同一事件编号但内容不同"})
            continue
        if eid in seen_local:
            dup["different_content"].append({"event_id": eid, "where": "本机存在同一事件编号但无同步登记"})
            continue
        order.append(event)
    order.sort(key=lambda e: (int(e.get("origin_seq") or 0), str(e.get("recorded_at") or "")))
    return order, dup


def _clone_db(conn) -> sqlite3.Connection:
    tmp = tempfile.NamedTemporaryFile(prefix="p6_clone_", suffix=".db", delete=False)
    tmp.close()
    dest = connect(Path(tmp.name))
    try:
        conn.backup(dest)
    except Exception:  # noqa: BLE001
        dest.close()
        Path(tmp.name).unlink(missing_ok=True)
        raise
    return dest


# ---------------------------------------------------------------- 合并执行


def _precheck_old_assignment(conn, event, merged) -> list[dict]:
    """旧包安排预检：不得取消本机更晚、已锁定、已入住或已有实际入住的正式安排。"""
    from . import lodging_allocation
    incoming_objs = {o.get("obj_id"): o for o in event.get("objects") or []}
    conflicts = []
    for m in merged:
        if m.get("obj_type") != "lodging_assignment" or not (m.get("is_delete") or m.get("state")):
            continue
        incoming = incoming_objs.get(m.get("obj_id")) or {}
        blocked = lodging_allocation.blocking_assignment(
            conn, m.get("obj_id"), m.get("state"), event, incoming.get("base_origin_event_id"),
            is_delete=bool(m.get("is_delete")))
        if not blocked:
            continue
        state = m.get("state") or {}
        detail = f"{blocked['hotel'] or ''}{blocked['building'] or ''} {blocked['room_no'] or ''}".strip()
        message = (f"{blocked['participant_name'] or '该人员'}在本机已有更新的正式住宿安排"
                   f"{'（' + detail + '）' if detail else ''}，旧数据包不得取消或改派；"
                   f"请到冲突处理页面确认后处理")
        conflicts.append({
            "kind": "business", "code": "assignment_newer_local", "message": message,
            "conference_id": state.get("conference_id") or event.get("conference_id"),
            "obj_type": "lodging_assignment", "obj_id": m.get("obj_id"), "field_key": "", "base": None,
            "local": blocked, "incoming": state,
            "participant_ids": [blocked["participant_id"]],
            "room_ids": [r for r in (blocked.get("room_id"), state.get("room_id")) if r],
            "origin_instance": event.get("origin_instance") or event.get("origin_device"),
            "incoming_event_id": event.get("event_id"),
            "merge_group": event.get("batch_id") or event.get("event_id"),
        })
    return conflicts


def _precheck_duplicate_checkin(conn, event, merged) -> list[dict]:
    """多台设备同时给同一人员签到时，保留本机记录并把来源事实挂为待核实，不覆盖、不重复建档。"""
    conflicts = []
    for m in merged:
        if m.get("obj_type") != "checkin_record" or m.get("is_delete") or not m.get("state"):
            continue
        state = m["state"]
        if (state.get("status") or "active") != "active":
            continue
        local = conn.execute(
            """SELECT checkin_id, checkin_at, method, source FROM checkin_record
               WHERE conference_id=? AND participant_id=? AND checkin_id<>? AND status='active'
               LIMIT 1""",
            (state.get("conference_id"), state.get("participant_id"), m.get("obj_id"))).fetchone()
        if not local:
            continue
        name = conn.execute("SELECT name FROM participant WHERE participant_id=?",
                            (state.get("participant_id"),)).fetchone()
        conflicts.append({
            "kind": "business", "code": "duplicate_checkin",
            "message": (f"{(name['name'] if name else '该人员')}在本机已有有效签到记录"
                        f"（{local['checkin_at']}），来源数据包又登记一次签到；"
                        "两条均为真实事实，已挂起等待核实，未重复建档"),
            "conference_id": state.get("conference_id"), "obj_type": "checkin_record",
            "obj_id": m.get("obj_id"), "field_key": "", "base": None,
            "local": {"checkin_id": local["checkin_id"], "checkin_at": local["checkin_at"],
                      "method": local["method"], "source": local["source"]},
            "incoming": state,
            "participant_ids": [state.get("participant_id")],
            "room_ids": [],
            "origin_instance": event.get("origin_instance") or event.get("origin_device"),
            "incoming_event_id": event.get("event_id"),
            "merge_group": event.get("batch_id") or event.get("event_id"),
        })
    return conflicts


def _apply_all(conn, package, events, *, held: set[str], package_id, device_id, operator, mode) -> dict:
    """单次应用：跳过已挂起事件，返回字段冲突、已应用事件与触及对象。"""
    conflicts: list[dict] = []
    applied: list[dict] = []
    scope_notes: list[str] = []
    versions_created: dict[str, dict] = {}
    touched_by_event: dict[str, set] = {}
    missing_refs: dict[str, int] = {}
    held_set = set(held)
    bootstrap = conn.execute("SELECT COUNT(*) c FROM conference").fetchone()["c"] == 0
    relation = _relation_index(conn, package)
    for event in events:
        if event["event_id"] in held_set:
            continue
        local_conflicts, merged = _merge_event(conn, event, versions_created, bootstrap)
        touched = _event_touched(event)
        touched_by_event[event["event_id"]] = touched
        if local_conflicts:
            conflicts += local_conflicts
            held_set |= _hold_group(events, event, touched, relation)
            continue
        pre_conflicts = _precheck_duplicate_checkin(conn, event, merged)
        if pre_conflicts:
            conflicts += pre_conflicts
            held_set |= _hold_group(events, event, touched, relation)
            continue
        pre_conflicts = _precheck_old_assignment(conn, event, merged)
        if pre_conflicts:
            conflicts += pre_conflicts
            held_set |= _hold_group(events, event, touched, relation)
            continue
        inserted = _insert_event(conn, event, merged, package_id=package_id, device_id=device_id,
                                 operator=operator, mode=mode, versions_created=versions_created)
        for note in inserted.get("missing_refs") or []:
            missing_refs[note] = missing_refs.get(note, 0) + 1
        for item in merged:
            scope_notes.extend(item.get("scope_notes") or [])
        if inserted["kind"] != "noop":
            applied.append({"event_id": event["event_id"], "local_event_id": inserted["event_id"],
                            "kind": inserted["kind"], "objects": len(merged)})
    return {"conflicts": conflicts, "applied": applied, "held_events": sorted(held_set),
            "held": held_set, "touched_by_event": touched_by_event, "versions_created": versions_created,
            "missing_refs": missing_refs, "scope_notes": sorted(set(scope_notes))}


def plan_merge(conn, package, events) -> dict:
    """在数据库副本上反复试算，直到业务冲突涉及的变更组整体挂起。"""
    held: set[str] = set()
    business: list[dict] = []
    result: dict = {}
    touched_all: set = set()
    for _ in range(MAX_HOLD_ROUNDS):
        clone = _clone_db(conn)
        try:
            result = _apply_all(clone, package, events, held=held, package_id=package["envelope"]["package_id"],
                                device_id=None, operator=None, mode="preview")
            issues = sync_rules.business_issues(clone, package["envelope"].get("conference_ids") or None)
        finally:
            clone.close()
        touched_all = set().union(*result["touched_by_event"].values()) if result["touched_by_event"] else set()
        related = sync_rules.issues_for_objects(issues, touched_all)
        if not related:
            break
        new_holds: set[str] = set()
        for issue in related:
            keys = {(issue.get("obj_type"), issue.get("obj_id"))}
            keys |= {("participant", p) for p in issue.get("participant_ids") or []}
            keys |= {("room", r) for r in issue.get("room_ids") or []}
            for eid, touched in result["touched_by_event"].items():
                if touched & keys:
                    new_holds.add(eid)
            business.append(_business_conflict(package, issue))
        if not new_holds:
            break
        held |= new_holds

    seen = set()
    merged_conflicts = []
    for c in (result.get("conflicts") or []) + business:
        key = (c.get("kind"), c.get("code"), c.get("obj_type"), c.get("obj_id"), c.get("field_key"))
        if key in seen:
            continue
        seen.add(key)
        merged_conflicts.append(c)
    result["conflicts"] = merged_conflicts
    result["held_events"] = sorted(held | set(result.get("held_events") or []))
    result["summary"] = _merge_summary(package, events, result.get("applied") or [], merged_conflicts,
                                       result["held_events"])
    result["touched_all"] = touched_all
    result["new_objects"] = sum(a.get("objects") or 0 for a in result.get("applied") or [])
    return result


def _event_touched(event) -> set:
    keys = set()
    for obj in event.get("objects") or []:
        keys.add((obj.get("obj_type"), obj.get("obj_id")))
        state = obj.get("state") or {}
        if state.get("participant_id"):
            keys.add(("participant", state["participant_id"]))
        if state.get("room_id"):
            keys.add(("room", state["room_id"]))
        if obj.get("obj_type") == "participant":
            keys.add(("participant", obj.get("obj_id")))
    return keys


def _relation_index(conn, package) -> dict:
    """对象关联索引：同一人员/房间/安排/合住请求的变更视为同一业务组。"""
    parent: dict[tuple, tuple] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for obj in package["objects"]:
        st = obj.get("state") or {}
        key = (obj.get("obj_type"), obj.get("obj_id"))
        find(key)
        if st.get("participant_id"):
            union(key, ("participant", st["participant_id"]))
        if st.get("room_id"):
            union(key, ("room", st["room_id"]))
        if obj.get("obj_type") in ("lodging_pref", "roommate_request") and st.get("participant_id"):
            union(key, ("participant", st["participant_id"]))
        if obj.get("obj_type") == "roommate_request":
            for pid in (st.get("requester_id"), st.get("target_id")):
                if pid:
                    union(key, ("participant", pid))
        if obj.get("obj_type") == "stay_record" and st.get("participant_id"):
            union(key, ("participant", st["participant_id"]))
        if obj.get("obj_type") == "checkin_record" and st.get("participant_id"):
            union(key, ("participant", st["participant_id"]))
    return {"find": lambda k: find(k)}


def _hold_group(events, event, touched, relation) -> set:
    roots = {relation["find"](k) for k in touched}
    held = set()
    for other in events:
        other_touched = _event_touched(other)
        if event["event_id"] == other["event_id"]:
            held.add(other["event_id"])
            continue
        if {relation["find"](k) for k in other_touched} & roots:
            held.add(other["event_id"])
    return held


_UNKNOWN = object()


def _base_state_by_origin(conn, versions_created: dict, base_event: str, obj_type: str, obj_id: str):
    """跨实例按“产生基础版本的全局事件 ID”找回基础状态。

    版本 ID 只在本实例内有效，不同电脑对同一历史事件会生成不同版本 ID，因此不能仅凭
    base_version_id 判断基础版本；基础版本由哪个事件产生（origin_event_id）是全局唯一的。
    """
    if not base_event:
        return _UNKNOWN
    for item in versions_created.values():
        if (item.get("event_id") == base_event and item.get("obj_type") == obj_type
                and item.get("obj_id") == obj_id):
            return item.get("state")
    row = conn.execute(
        """SELECT state_json FROM obj_version WHERE origin_event_id=? AND obj_type=? AND obj_id=?
           ORDER BY valid_from_seq DESC LIMIT 1""", (base_event, obj_type, obj_id)).fetchone()
    if row:
        return json.loads(row["state_json"])
    return _UNKNOWN


def _merge_event(conn, event, versions_created: dict, bootstrap: bool) -> tuple[list[dict], list[dict]]:
    conflicts: list[dict] = []
    merged: list[dict] = []
    origin = event.get("origin_instance") or event.get("origin_device")
    for obj in event.get("objects") or []:
        obj_type = obj.get("obj_type")
        obj_id = obj.get("obj_id")
        if obj_type not in APPLIERS:
            conflicts.append(_field_conflict(event, obj, None, None, None, code="unsupported_object",
                                             message=f"不支持的对象类型：{obj_type}"))
            continue
        incoming = obj.get("state") or {}
        is_delete = bool(obj.get("is_delete"))
        local_row = latest_version(conn, obj_type, obj_id)
        local_state = json.loads(local_row["state_json"]) if local_row and not local_row["is_delete"] else None
        local_vid = local_row["version_id"] if local_row else None
        base_vid = obj.get("base_version_id")
        base_event = obj.get("base_origin_event_id") or ""
        base_state = None
        base_known = True
        if base_vid:
            if base_vid in versions_created:
                base_state = versions_created[base_vid]["state"]
            else:
                row = conn.execute("SELECT * FROM obj_version WHERE version_id=?", (base_vid,)).fetchone()
                if row:
                    base_state = json.loads(row["state_json"])
                else:
                    if "base_state" in obj and obj.get("base_state") is not None:
                        # 数据包自带基础状态快照：无需依赖本机是否保存同一版本
                        base_state = obj.get("base_state")
                    else:
                        base_state = _base_state_by_origin(conn, versions_created, base_event, obj_type, obj_id)
                        if base_state is _UNKNOWN:
                            base_state = None
                            base_known = False

        if base_vid and not base_known and not bootstrap:
            conflicts.append(_field_conflict(event, obj, local_state, incoming, base_state, code="missing_base",
                                             message="缺少基础版本，无法判断是新建还是变更，请先补齐缺失数据包或中间事件"))
            continue

        if is_delete:
            if local_state is None:
                continue
            if local_vid and base_vid and local_vid == base_vid:
                merged.append({"obj_type": obj_type, "obj_id": obj_id, "state": None, "is_delete": True,
                               "items": [], "base_version_id": local_vid, "direct": True})
                continue
            if base_state is not None and _canon(base_state) == _canon(local_state):
                merged.append({"obj_type": obj_type, "obj_id": obj_id, "state": None, "is_delete": True,
                               "items": [], "base_version_id": local_vid, "direct": True})
                continue
            conflicts.append(_field_conflict(event, obj, local_state, incoming, base_state, code="delete_vs_modify",
                                             message="一方删除对象，另一方已修改该对象，需人工确认"))
            continue

        if local_state is None:
            if base_vid and not base_known and not bootstrap:
                conflicts.append(_field_conflict(event, obj, None, incoming, None, code="missing_base",
                                                 message="缺少基础版本，无法判断是新建还是变更"))
                continue
            merged.append({"obj_type": obj_type, "obj_id": obj_id, "state": _strip_scope(incoming),
                           "is_delete": False, "items": _diff(None, incoming), "base_version_id": None,
                           "version_id": obj.get("version_id"), "direct": True})
            continue

        if base_vid and local_vid == base_vid and not _has_scope_gap(local_state, incoming):
            merged.append({"obj_type": obj_type, "obj_id": obj_id, "state": _strip_scope(incoming),
                           "is_delete": False, "items": _diff(local_state, incoming), "base_version_id": local_vid,
                           "direct": True})
            continue

        if base_state is not None and _canon(base_state) == _canon(local_state) \
                and not _has_scope_gap(local_state, incoming):
            # 本机自基础版本后未修改该对象：可直接采用导入值（跨实例版本 ID 不同，按状态判定）
            merged.append({"obj_type": obj_type, "obj_id": obj_id, "state": _strip_scope(incoming),
                           "is_delete": False, "items": _diff(local_state, incoming), "base_version_id": local_vid,
                           "direct": True})
            continue

        if base_state is None and base_vid is None:
            if _canon(local_state) == _canon(incoming):
                continue
            conflicts.append(_field_conflict(event, obj, local_state, incoming, None, code="create_on_existing",
                                             message="导入包把已存在的对象当作新建，内容不同，需人工确认"))
            continue

        state, field_conflicts, scope_notes = _three_way(base_state or {}, local_state, incoming)
        for item in field_conflicts:
            conflicts.append(_field_conflict(event, obj, local_state, incoming, base_state, field_key=item["field"],
                                             local=item["local"], incoming_value=item["incoming"],
                                             message=f"字段「{item['field']}」双方修改为不同值"))
        if field_conflicts:
            continue
        items = _diff(local_state, state)
        merged.append({"obj_type": obj_type, "obj_id": obj_id, "state": state, "is_delete": False,
                       "items": items,
                       "base_version_id": local_vid,
                       "direct": _canon(state) == _canon(incoming) and not scope_notes,
                       "scope_notes": scope_notes})
    return conflicts, merged


def _strip_scope(state: dict) -> dict:
    out = json.loads(json.dumps(state, ensure_ascii=False))
    out.pop("__scope__", None)
    return out


def _has_scope_gap(local_state: dict, incoming: dict) -> bool:
    """导入视图裁剪掉了本机已有字段时，不能整体采用导入状态，必须走三方合并保留本机值。"""
    scope = (incoming or {}).get("__scope__") or {}
    redacted = set(scope.get("redacted") or [])
    return bool(redacted) and any(key in local_state and key not in incoming for key in redacted)


def _three_way(base: dict, local: dict, incoming: dict) -> tuple[dict, list[dict], list[str]]:
    """三方合并；返回合并后状态、冲突字段、共享范围提示。"""
    result = {}
    conflicts = []
    notes = []
    scope_meta = incoming.get("__scope__") or {}
    redacted = set(scope_meta.get("redacted") or [])
    keys = set(base) | set(local) | set(incoming)
    for key in sorted(keys):
        if key == "__scope__":
            continue
        if key == "custom" and any(isinstance(x.get("custom"), dict) for x in (base, local, incoming)):
            merged_custom, custom_conflicts = _merge_custom(base.get("custom") or {}, local.get("custom") or {},
                                                            incoming.get("custom") or {})
            result["custom"] = merged_custom
            conflicts += custom_conflicts
            continue
        if key in LOCAL_ONLY_FIELDS:
            if key in local:
                result[key] = local[key]
            elif key in incoming:
                result[key] = incoming[key]
            continue
        in_base = key in base
        b = base.get(key)
        l = local.get(key)
        has_local = key in local
        has_incoming = key in incoming
        i = incoming.get(key)
        if not has_incoming:
            if key in redacted:
                notes.append(f"{key}（未授权共享，保留本机值）")
            else:
                notes.append(f"{key}（数据包未包含，保留本机值）")
            if has_local:
                result[key] = l
            continue
        if not has_local:
            result[key] = i
            continue
        if not in_base:
            if _canon(l) == _canon(i):
                result[key] = l
            elif _canon(b) == _canon(l):
                result[key] = i
            elif _canon(b) == _canon(i):
                result[key] = l
            else:
                conflicts.append({"field": key, "base": None, "local": l, "incoming": i})
            continue
        if _canon(b) == _canon(l):
            result[key] = i
        elif _canon(b) == _canon(i):
            result[key] = l
        elif _canon(l) == _canon(i):
            result[key] = l
        else:
            conflicts.append({"field": key, "base": b, "local": l, "incoming": i})
    return result, conflicts, notes


def _merge_custom(base: dict, local: dict, incoming: dict) -> tuple[dict, list[dict]]:
    result = {}
    conflicts = []
    for fid in set(base) | set(local) | set(incoming):
        b, l = base.get(fid), local.get(fid)
        has_local, has_in = fid in local, fid in incoming
        i = incoming.get(fid)
        if not has_in:
            if has_local:
                result[fid] = l
            continue
        if not has_local:
            result[fid] = i
            continue
        if _canon(b) == _canon(l):
            result[fid] = i
        elif _canon(b) == _canon(i) or _canon(l) == _canon(i):
            result[fid] = l
        else:
            conflicts.append({"field": f"custom.{fid}", "base": b, "local": l, "incoming": i})
    return result, conflicts


def _diff(before: dict | None, after: dict | None) -> list[tuple]:
    before = before or {}
    after = after or {}
    items = []
    for key in sorted(set(before) | set(after)):
        if key == "__scope__":
            continue
        old, new = before.get(key), after.get(key)
        if _canon(old) != _canon(new):
            items.append((key, old, new))
    return items


def _field_conflict(event, obj, local_state, incoming, base_state, *, field_key=None, local=None,
                    incoming_value=None, code="field_conflict", message="") -> dict:
    origin = event.get("origin_instance") or event.get("origin_device")
    return {
        "kind": "field" if code == "field_conflict" else "identity",
        "code": code,
        "conference_id": event.get("conference_id"),
        "obj_type": obj.get("obj_type"), "obj_id": obj.get("obj_id"),
        "field_key": field_key or "",
        "base": base_state if field_key is None else (base_state or {}).get(field_key) if isinstance(base_state, dict) else base_state,
        "local": local if field_key else local_state,
        "incoming": incoming_value if field_key else incoming,
        "local_event_id": None,
        "incoming_event_id": event.get("event_id"),
        "origin_instance": origin,
        "origin_operator": event.get("operator"),
        "origin_reason": event.get("reason_text") or event.get("description"),
        "origin_source": event.get("source_type"),
        "origin_changed_at": event.get("occurred_at") or event.get("recorded_at"),
        "message": message or code,
        "merge_group": event.get("batch_id") or event.get("event_id"),
    }


def _business_conflict(package, issue) -> dict:
    envelope = package["envelope"]
    cids = envelope.get("conference_ids") or []
    return {
        "kind": "business", "code": issue["code"], "message": issue["message"],
        "conference_id": cids[0] if len(cids) == 1 else None,
        "obj_type": issue.get("obj_type"), "obj_id": issue.get("obj_id"),
        "field_key": "", "base": None, "local": None, "incoming": None,
        "participant_ids": issue.get("participant_ids") or [],
        "room_ids": issue.get("room_ids") or [],
        "origin_instance": envelope.get("source_instance"),
        "incoming_event_id": None, "merge_group": None,
    }


def _sanitize_participant_refs(conn, state: dict) -> tuple[dict, list[str]]:
    """会议包/增量包不回写永久库：本机没有的专家/单位/部门引用置空并保留来源标识。"""
    notes = []
    for key, table, label in (("expert_id", "expert", "专家档案"), ("org_id", "org", "单位"),
                              ("dept_id", "dept", "部门")):
        value = state.get(key)
        if not value:
            continue
        row = conn.execute(f"SELECT 1 FROM {table} WHERE {table}_id=?", (value,)).fetchone()
        if row:
            continue
        if key == "expert_id":
            state["origin_expert_id"] = state.get("origin_expert_id") or value
        state[key] = None
        notes.append(label)
    return state, notes


def _insert_event(conn, event, merged, *, package_id, device_id, operator, mode, versions_created) -> dict:
    from ..core.invariants import run_validators

    missing_refs: list[str] = []
    for m in merged:
        if m.get("obj_type") == "participant" and m.get("state"):
            m["state"], notes = _sanitize_participant_refs(conn, m["state"])
            missing_refs += notes
    objects = [m for m in merged if m.get("items") or m.get("is_delete") or m.get("state") is not None]
    if not objects:
        return {"event_id": event.get("event_id"), "kind": "noop", "new_objects": 0, "missing_refs": missing_refs}
    seq_row = conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM change_event").fetchone()
    seq = int(seq_row["s"])
    direct = all(m.get("direct") for m in objects)
    local_id = event["event_id"] if direct else uuid7()
    now = now_iso()
    kind = "direct" if direct else "merged"
    conn.execute(
        """INSERT INTO change_event (event_id, seq, conference_id, event_type, category, occurred_at, recorded_at,
           device_id, operator, source_type, source_ref, reason_type, reason_text, requested_by, description,
           batch_id, rule_snapshot, parent_event_id, origin_device, origin_event_id, origin_seq,
           origin_recorded_at, received_at, import_package_id, merge_kind, merge_group, merge_note)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (local_id, seq, event.get("conference_id"), event.get("event_type"), event.get("category"),
         event.get("occurred_at") or event.get("recorded_at") or now,
         now, (event.get("origin_instance") or event.get("origin_device")) if direct else (device_id or ""),
         event.get("operator") or operator, event.get("source_type") or "数据包导入",
         event.get("source_ref"), event.get("reason_type"), event.get("reason_text"),
         event.get("requested_by"), event.get("description"),
         event.get("batch_id"), json.dumps(event.get("rule_snapshot"), ensure_ascii=False)
         if event.get("rule_snapshot") else None, event.get("parent_event_id"),
         event.get("origin_instance") or event.get("origin_device"), event.get("event_id"),
         int(event.get("origin_seq") or 0), event.get("recorded_at"), now, package_id, kind,
         event.get("batch_id") or event.get("event_id"),
         None if direct else f"由 {event.get('origin_instance')} 的 {event.get('event_id')} 合并生成"))
    new_objects = 0
    for m in objects:
        obj_type, obj_id = m["obj_type"], m["obj_id"]
        src_vid = m.get("version_id")
        vid = uuid7()
        if src_vid:
            taken = conn.execute("SELECT 1 FROM obj_version WHERE version_id=?", (src_vid,)).fetchone()
            if not taken:
                vid = src_vid
        before_exists = conn.execute(
            "SELECT 1 FROM obj_version WHERE obj_type=? AND obj_id=? AND is_delete=0", (obj_type, obj_id)).fetchone()
        if m.get("is_delete"):
            state_json = "{}"
        else:
            state_json = json.dumps(m["state"], ensure_ascii=False)
        conn.execute(
            """INSERT INTO obj_version (version_id, obj_type, obj_id, valid_from_seq, state_json, is_delete,
               base_version_id, origin_device, origin_event_id) VALUES (?,?,?,?,?,?,?,?,?)""",
            (vid, obj_type, obj_id, seq, state_json, int(bool(m.get("is_delete"))), m.get("base_version_id"),
             event.get("origin_instance") or event.get("origin_device") or "",
             event.get("event_id")))
        versions_created[vid] = {"state": None if m.get("is_delete") else m["state"], "event_id": event.get("event_id"),
                                 "obj_type": obj_type, "obj_id": obj_id}
        if src_vid and src_vid != vid:
            versions_created.setdefault(src_vid, {"state": None if m.get("is_delete") else m["state"],
                                                  "event_id": event.get("event_id"),
                                                  "obj_type": obj_type, "obj_id": obj_id})
        if not before_exists and not m.get("is_delete"):
            new_objects += 1
        if m.get("is_delete"):
            conn.execute(
                """INSERT INTO change_item (item_id, event_id, seq, object_type, object_id, field_key, before_json,
                   after_json) VALUES (?,?,?,?,?,?,?,?)""",
                (uuid7(), local_id, seq, obj_type, obj_id, "__deleted__", None, None))
        for key, old, new in m.get("items") or []:
            conn.execute(
                """INSERT INTO change_item (item_id, event_id, seq, object_type, object_id, field_key, before_json,
                   after_json) VALUES (?,?,?,?,?,?,?,?)""",
                (uuid7(), local_id, seq, obj_type, obj_id, key,
                 json.dumps(old, ensure_ascii=False) if old is not None else None,
                 json.dumps(new, ensure_ascii=False) if new is not None else None))
        applier = APPLIERS.get(obj_type)
        if applier:
            incoming_obj = next((o for o in (event.get("objects") or [])
                                 if o.get("obj_type") == obj_type and o.get("obj_id") == obj_id), {})
            token = CURRENT_SYNC_OBJECT.set({
                "event": event, "obj": m, "obj_type": obj_type, "obj_id": obj_id,
                "local_seq": seq, "base_origin_event_id": incoming_obj.get("base_origin_event_id"),
            })
            try:
                applier(conn, obj_id, None if m.get("is_delete") else m["state"], bool(m.get("is_delete")), seq)
            finally:
                CURRENT_SYNC_OBJECT.reset(token)
    for aid in event.get("attachment_ids") or []:
        conn.execute("INSERT OR IGNORE INTO event_attachment (event_id, attachment_id, note) VALUES (?,?,NULL)",
                     (local_id, aid))
    run_validators(conn)
    conn.execute(
        """INSERT INTO sync_event_seen (event_id, content_sha256, origin_instance, origin_seq, package_id,
           first_seen_at, apply_status, local_event_id) VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(event_id) DO UPDATE SET apply_status=excluded.apply_status,
             local_event_id=excluded.local_event_id, package_id=excluded.package_id""",
        (event.get("event_id"), event.get("content_sha256") or "", event.get("origin_instance") or
         event.get("origin_device"), int(event.get("origin_seq") or 0), package_id, now_iso(), kind, local_id))
    return {"event_id": local_id, "kind": kind, "new_objects": new_objects,
            "missing_refs": sorted(set(missing_refs))}


def _merge_summary(package, events, applied, conflicts, held) -> dict:
    total_events = len(events)
    return {
        "event_total": total_events,
        "event_applied": len(applied),
        "event_direct": sum(1 for a in applied if a["kind"] == "direct"),
        "event_merged": sum(1 for a in applied if a["kind"] == "merged"),
        "event_held": len(held),
        "duplicates": max(0, total_events - len(applied) - len(held)),
        "field_conflicts": sum(1 for c in conflicts if c.get("kind") == "field"),
        "business_conflicts": sum(1 for c in conflicts if c.get("kind") == "business"),
        "identity_conflicts": sum(1 for c in conflicts if c.get("kind") == "identity"),
        "conflict_total": len(conflicts),
        "new_objects": sum(a.get("objects") or 0 for a in applied),
        "attachments": len(package["manifest"].get("attachments") or []),
    }


def _count_new_participants(conn, conferences: list[str]) -> int:
    try:
        placeholders = ",".join("?" * len(conferences))
        return conn.execute(
            f"SELECT COUNT(*) c FROM participant WHERE conference_id IN ({placeholders})", conferences).fetchone()["c"]
    except sqlite3.OperationalError:
        return 0


def _save_conflicts(conn, conflicts: list[dict], package_id: str, plan_id: str | None) -> None:
    for c in conflicts:
        cid = "cf-" + uuid7()
        obj_type, obj_id = c.get("obj_type"), c.get("obj_id")
        pid = c.get("participant_id") or (c.get("participant_ids") or [None])[0]
        rid = c.get("room_id") or (c.get("room_ids") or [None])[0]
        aid = c.get("assignment_id")
        if obj_type == "participant":
            pid = pid or obj_id
        elif obj_type == "room":
            rid = rid or obj_id
        elif obj_type == "lodging_assignment":
            aid = aid or obj_id
        incoming_json = json.dumps(c.get("incoming"), ensure_ascii=False, sort_keys=True)
        # 同一对象、同一冲突、同一导入值只保留一条：已解决的冲突不会因重复导入反复重生，
        # 已存在的待处理冲突也不重复堆积，避免冲突列表无限增长。
        existing = conn.execute(
            """SELECT conflict_id, status, incoming_json FROM sync_conflict
               WHERE code=? AND COALESCE(obj_type,'')=? AND COALESCE(obj_id,'')=?
                 AND COALESCE(field_key,'')=?""",
            (c.get("code"), obj_type or "", obj_id or "", c.get("field_key") or "")).fetchall()
        for row in existing:
            try:
                same_incoming = json.dumps(json.loads(row["incoming_json"] or "null"),
                                           ensure_ascii=False, sort_keys=True) == incoming_json
            except Exception:  # noqa: BLE001
                same_incoming = False
            if same_incoming and row["status"] in ("open", "deferred", "resolved"):
                c["deduplicated_conflict_id"] = row["conflict_id"]
                break
        else:
            conn.execute(
            """INSERT INTO sync_conflict (conflict_id, package_id, plan_id, conference_id, kind, code, obj_type,
               obj_id, field_key, participant_id, room_id, assignment_id, base_json, local_json, incoming_json,
               local_event_id, incoming_event_id, origin_instance, origin_operator, origin_reason,
               origin_source, origin_changed_at, impact_json, status, created_at, merge_group)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'open', ?,?)""",
            (cid, package_id, plan_id, c.get("conference_id"), c.get("kind"), c.get("code"), obj_type,
             obj_id,
             c.get("field_key") or None,
             pid,
             rid,
             aid,
             json.dumps(c.get("base"), ensure_ascii=False), json.dumps(c.get("local"), ensure_ascii=False),
             json.dumps(c.get("incoming"), ensure_ascii=False), c.get("local_event_id"),
             c.get("incoming_event_id"), c.get("origin_instance"), c.get("origin_operator"),
             c.get("origin_reason"), c.get("origin_source"), c.get("origin_changed_at"),
             json.dumps({"message": c.get("message"),
                         "participant_ids": c.get("participant_ids") or [],
                         "room_ids": c.get("room_ids") or []}, ensure_ascii=False),
             now_iso(), c.get("merge_group")))

