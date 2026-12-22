"""数据包正式导入：完整备份包迁移、会议/增量包事务合并、恢复点与交换记录。

安全顺序（任何一步失败都不产生部分结果）：
    重新校验密码与完整性 → 校验预览指纹 → 创建完整恢复点 → 单事务写入
    （事件/对象/附件/冲突）→ 业务不变量校验 → 提交；失败则连同附件一起清理。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ..config import TARGET_SCHEMA_VERSION, AppPaths
from ..core import backups
from ..core.identity import machine_key
from ..core.ids import uuid7
from ..db import get_meta, now_iso, set_meta, transaction
from ..pkg import container
from . import sync_import, sync_meta, sync_rules

FULL_SKIP_TABLES = {"schema_migration", "sync_plan", "sync_conflict", "sync_package", "sync_event_seen",
                    "sync_peer", "sync_raw_event", "report_export", "backup_record", "sqlite_sequence"}


def _sha_bytes(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _count(conn, table: str) -> int:
    try:
        return int(conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"])
    except sqlite3.OperationalError:
        return 0


def _columns(conn, table: str) -> set[str]:
    try:
        return {r["name"] for r in conn.execute(f"PRAGMA table_info('{table}')").fetchall()}
    except sqlite3.OperationalError:
        return set()


def _fk_order(conn, tables: list[str]) -> list[str]:
    deps: dict[str, set[str]] = {t: set() for t in tables}
    for table in tables:
        try:
            for fk in conn.execute(f"PRAGMA foreign_key_list('{table}')").fetchall():
                if fk["table"] in deps and fk["table"] != table:
                    deps[table].add(fk["table"])
        except sqlite3.OperationalError:
            continue
    ordered: list[str] = []
    pending = dict(deps)
    while pending:
        ready = [t for t, d in pending.items() if not (d - set(ordered))]
        if not ready:
            ready = [sorted(pending)[0]]
        for t in sorted(ready):
            ordered.append(t)
            pending.pop(t, None)
    return ordered


# ---------------------------------------------------------------- 完整备份包


def plan_full(conn, paths: AppPaths, package, options) -> dict:
    envelope = package["envelope"]
    checks: list[dict] = []
    schema = int(envelope.get("schema_version") or 0)
    if schema < 6:
        checks.append({"code": "schema_too_old", "level": "blocker",
                       "message": f"数据包结构版本 {schema} 过旧，当前仅支持 6 及以上版本的完整迁移。"
                                  "请先用对应版本程序恢复，再升级到本版本导出"})
    tables = (package["meta"] or {}).get("tables") or {}
    missing = [t for t in ("conference", "participant", "change_event", "obj_version", "attachment")
               if t not in tables]
    if missing:
        checks.append({"code": "tables_missing", "level": "blocker",
                       "message": "完整备份包缺少必要数据表：" + "、".join(missing)})
    existing = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    unknown = [t for t in tables if t not in existing]
    if unknown:
        checks.append({"code": "tables_unknown", "level": "blocker",
                       "message": "数据包包含当前程序不认识的数据表：" + "、".join(unknown[:5])})
    non_empty = {t: _count(conn, t) for t in ("conference", "participant", "expert", "attachment",
                                              "room", "lodging_assignment", "checkin_record")}
    if any(non_empty.values()):
        checks.append({"code": "target_not_empty", "level": "blocker",
                       "message": "本机已有业务数据，完整备份包只允许导入全新实例。"
                                  "如需灾难恢复，请使用【备份管理】的完整备份恢复；如需合并，请使用单次会议包或增量包"})
    if envelope.get("package_type") == "full":
        checks.append({"code": "preserve_instance", "level": "warning",
                       "message": "完整迁移将保留原实例标识。请确认原电脑已停止使用该数据目录，"
                                  "否则两台电脑会产生重复实例身份"})

    attachments = package["manifest"].get("attachments") or []
    damaged = [a for a in attachments if a.get("missing") or a.get("damaged")]
    for item in damaged:
        checks.append({"code": "attachment_incomplete", "level": "warning",
                       "message": f"附件 {item.get('name')} 缺失或校验失败，恢复后需人工补齐"})
    counts = {t: len(rows) for t, rows in tables.items()}
    summary = {
        "mode": "full", "table_count": len(tables), "row_count": sum(counts.values()),
        "conferences": counts.get("conference", 0), "participants": counts.get("participant", 0),
        "events": counts.get("change_event", 0), "attachments": len(attachments),
        "raw_files": len(package["manifest"].get("raw_files") or []),
        "event_applied": 0, "event_merged": 0, "event_held": 0, "duplicates": 0,
        "conflict_total": 0, "new_objects": counts.get("obj_version", 0),
    }
    return {
        "mode": "full", "summary": summary, "conflicts": [], "held_events": [],
        "new_objects": counts.get("obj_version", 0), "duplicates": {},
        "attachments": {"new": len(attachments), "duplicate": 0, "damaged": len(damaged), "missing": 0, "conflict": 0},
        "attachment_items": {"new": attachments[:50], "damaged": damaged[:50]},
        "missing_dependencies": [], "business_issues": [], "checks": checks,
        "conference_state": {}, "tables": counts,
    }


def _insert_tables(conn, tables: dict, order: list[str]) -> dict:
    inserted = {}
    for table in order:
        rows = tables.get(table) or []
        cols = _columns(conn, table)
        if table in ("app_settings", "field_def", "status_def", "report_template", "sys_meta"):
            conn.execute(f"DELETE FROM {table}")
        done = 0
        for row in rows:
            usable = [c for c in row.keys() if c in cols]
            if not usable:
                continue
            conn.execute(
                f"INSERT INTO {table} ({','.join(usable)}) VALUES ({','.join('?' * len(usable))})",
                [row[c] for c in usable])
            done += 1
        inserted[table] = done
    return inserted


def _write_full_files(paths: AppPaths, package, created: list[Path]) -> dict:
    written, missing, damaged = 0, 0, 0
    for item in package["manifest"].get("attachments") or []:
        blob = package["attachment_blobs"].get(item.get("sha256"))
        if blob is None:
            missing += 1
            continue
        if hashlib.sha256(blob).hexdigest() != item.get("sha256"):
            damaged += 1
            continue
        rel = container._safe_rel(item.get("rel_path") or f"attachments/{item['sha256'][:2]}/{item['sha256']}")
        target = (paths.data / rel).resolve()
        if not target.is_relative_to(paths.data.resolve()):
            raise ImportBlockedSafe("附件路径越界，拒绝恢复")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
            created.append(target)
            written += 1
    for item in package["manifest"].get("raw_files") or []:
        blob = package["raw_blobs"].get(item.get("path"))
        if blob is None:
            missing += 1
            continue
        rel = str(item.get("rel_path") or "")
        if not rel:
            continue
        target = (paths.imports / rel).resolve()
        if not target.is_relative_to(paths.imports.resolve()):
            raise ImportBlockedSafe("原始文件路径越界，拒绝恢复")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
            created.append(target)
            written += 1
    return {"written": written, "missing": missing, "damaged": damaged}


class ImportBlockedSafe(ValueError):
    pass


# ---------------------------------------------------------------- 提交入口


def commit(conn, paths: AppPaths, plan_id: str, *, password: str, operator: str, device_id: str,
           confirm: bool = False) -> dict:
    row = conn.execute("SELECT * FROM sync_plan WHERE plan_id=?", (plan_id,)).fetchone()
    if not row:
        raise sync_import.ImportBlocked("导入预览不存在或已失效，请重新生成预览", "plan_missing")
    if row["status"] != "preview":
        raise sync_import.ImportBlocked("该导入预览已处理过，不能重复写入", "plan_used")
    now = datetime.now(timezone.utc)
    try:
        expires = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        expires = now
    if now > expires:
        conn.execute("UPDATE sync_plan SET status='stale' WHERE plan_id=?", (plan_id,))
        conn.commit()
        raise sync_import.ImportBlocked("导入预览已超过 30 分钟，请重新预览", "plan_expired")
    plan = json.loads(row["plan_json"])
    if plan.get("can_commit") is False:
        reasons = "；".join(c["message"] for c in plan.get("checks") or [] if c.get("level") == "blocker")
        raise sync_import.ImportBlocked("导入预览存在未解决的前置问题：" + reasons, "plan_blocked")
    if sync_meta.fingerprint(conn) != row["fingerprint"]:
        conn.execute("UPDATE sync_plan SET status='stale' WHERE plan_id=?", (plan_id,))
        conn.commit()
        raise sync_import.ImportBlocked(
            "预览生成后本机数据已发生变化，旧预览不能直接写入，请重新预览", "plan_stale")
    path = Path(plan.get("file_path") or "")
    if not path.is_file():
        raise sync_import.ImportBlocked("数据包文件已不存在或已被移动，请重新选择", "file_missing")
    package = sync_import.load_package(path, password)
    package_sha = _sha_bytes(path)
    pkg_row = conn.execute("SELECT * FROM sync_package WHERE package_id=?", (row["package_id"],)).fetchone()
    if pkg_row and pkg_row["sha256"] and pkg_row["sha256"] != package_sha:
        raise sync_import.ImportBlocked("数据包在预览后被替换或修改，请重新预览", "file_changed")
    if package["envelope"]["package_id"] != row["package_id"]:
        raise sync_import.ImportBlocked("数据包编号与预览不一致，拒绝写入", "package_mismatch")

    recovery = backups.create_restore_point(
        conn, paths, reason=f"数据包正式合并前恢复点：{package['envelope']['package_id']}")
    created: list[Path] = []
    try:
        with transaction(conn):
            if package["envelope"]["package_type"] == "full":
                result = _apply_full(conn, paths, package, created=created, operator=operator,
                                     device_id=device_id, plan=plan)
            else:
                result = _apply_merge_commit(conn, paths, package, plan, created=created,
                                             operator=operator, device_id=device_id)
            conn.execute(
                """UPDATE sync_package SET status='merged', target_instance=?, counts_json=?, recovery_backup_id=?,
                   completed_at=?, operator=?, error=NULL WHERE package_id=?""",
                (sync_meta.instance_info(conn)["instance_id"],
                 json.dumps(result["summary"], ensure_ascii=False), recovery.get("backup_id"),
                 now_iso(), operator, package["envelope"]["package_id"]))
            conn.execute("UPDATE sync_plan SET status='committed', committed_at=? WHERE plan_id=?",
                         (now_iso(), plan_id))
        return {"ok": True, "recovery_backup_id": recovery.get("backup_id"),
                "package_id": package["envelope"]["package_id"], "summary": result["summary"],
                "conflicts": result.get("conflicts", []), "mode": plan.get("mode"),
                "attachments": result.get("attachments", {})}
    except Exception:
        for path_obj in created:
            try:
                path_obj.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        conn.execute("UPDATE sync_package SET status='failed', error=? WHERE package_id=?",
                     ("导入失败，已回滚；详见日志", package["envelope"]["package_id"]))
        conn.execute("UPDATE sync_plan SET status='preview' WHERE plan_id=?", (plan_id,))
        conn.commit()
        raise


# ---------------------------------------------------------------- 会议 / 增量


def _apply_merge_commit(conn, paths, package, plan, *, created, operator, device_id) -> dict:
    envelope = package["envelope"]
    package_id = envelope["package_id"]
    events, dedupe = sync_import._prepare_events(conn, package)
    held = set(plan.get("held_events") or [])
    applied = sync_import._apply_all(conn, package, events, held=held, package_id=package_id,
                                    device_id=device_id, operator=operator, mode="commit")
    conflicts = list(plan.get("conflicts") or [])
    sync_import._save_conflicts(conn, conflicts, package_id, plan.get("plan_id"))
    attachment_stats = _apply_attachments(conn, paths, package, created=created, operator=operator)
    _link_event_attachments(conn, package)
    _record_raw_events(conn, package)
    _update_peer(conn, package, len(applied["applied"]))
    touched = set().union(*applied["touched_by_event"].values()) if applied["touched_by_event"] else set()
    issues = sync_rules.business_issues(conn, envelope.get("conference_ids") or None)
    related = sync_rules.issues_for_objects(issues, touched)
    errors = [i for i in related if i["level"] == "error"]
    if errors:
        raise sync_import.ImportBlocked(
            "合并完成后业务不变量校验未通过：" + "；".join(i["message"] for i in errors[:5]), "invariant_after_merge")
    summary = sync_import._merge_summary(package, events, applied["applied"], conflicts,
                                         applied["held_events"])
    _record_missing_refs(conn, package, applied.get("missing_refs") or {})
    summary["attachments_new"] = attachment_stats["new"]
    summary["attachments_duplicate"] = attachment_stats["duplicate"]
    summary["attachments_missing"] = attachment_stats["missing"]
    summary["warnings"] = [i["message"] for i in related if i["level"] == "warning"][:10]
    return {"summary": summary, "conflicts": conflicts, "applied": applied["applied"],
            "attachments": attachment_stats}


def _record_missing_refs(conn, package, missing: dict) -> None:
    """会议包不回写永久库：与本机专家/单位/部门档案不一致时登记待核实事项。"""
    if not missing:
        return
    envelope = package["envelope"]
    cids = envelope.get("conference_ids") or []
    if not cids:
        return
    detail = json.dumps({"missing": missing, "package_id": envelope.get("package_id"),
                         "source_instance": envelope.get("source_instance")}, ensure_ascii=False)
    now = now_iso()
    for cid in cids:
        fingerprint = f"refmissing:{envelope.get('package_id')}:{cid}"
        existing = conn.execute("SELECT * FROM discrepancy WHERE fingerprint=?", (fingerprint,)).fetchone()
        if existing:
            conn.execute("UPDATE discrepancy SET last_detected_at=?, occurrence_count=occurrence_count+1 "
                         "WHERE discrepancy_id=?", (now, existing["discrepancy_id"]))
            continue
        conn.execute(
            """INSERT INTO discrepancy (discrepancy_id, conference_id, code, severity, participant_id, room_id,
               detail_json, fingerprint, status, task_id, detected_at, last_detected_at, occurrence_count)
               VALUES (?,?,?,?,NULL,NULL,?,?, 'open', NULL,?,?,1)""",
            (uuid7(), cid, "imported_reference_missing", "info", detail, fingerprint, now, now))


def _apply_attachments(conn, paths: AppPaths, package, *, created: list[Path], operator: str) -> dict:
    stats = {"new": 0, "duplicate": 0, "missing": 0, "damaged": 0, "reused_file": 0}
    for item in package["manifest"].get("attachments") or []:
        sha = item.get("sha256")
        aid = item.get("attachment_id")
        if not sha or not aid:
            stats["damaged"] += 1
            continue
        blob = package["attachment_blobs"].get(sha)
        if blob is None:
            stats["missing"] += 1
            continue
        if hashlib.sha256(blob).hexdigest() != sha:
            stats["damaged"] += 1
            continue
        row = conn.execute("SELECT * FROM attachment WHERE attachment_id=?", (aid,)).fetchone()
        if row:
            if row["sha256"] != sha:
                raise sync_import.ImportBlocked(f"附件 {item.get('name')} 编号冲突且内容不同，拒绝写入",
                                                "attachment_conflict")
            stats["duplicate"] += 1
            continue
        existing = conn.execute("SELECT * FROM attachment WHERE sha256=? LIMIT 1", (sha,)).fetchone()
        if existing:
            rel = existing["rel_path"]
            stats["reused_file"] += 1
        else:
            ext = Path(str(item.get("name") or "")).suffix.lower()
            rel = f"attachments/{sha[:2]}/{sha}{ext}"
        target = (paths.data / rel).resolve()
        if not target.is_relative_to(paths.data.resolve()):
            raise sync_import.ImportBlocked("附件路径越界，拒绝写入", "attachment_path")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
            created.append(target)
        conn.execute(
            """INSERT INTO attachment (attachment_id, sha256, original_name, mime, size, rel_path, source,
               created_at, created_by) VALUES (?,?,?,?,?,?,'数据包导入',?,?)""",
            (aid, sha, str(item.get("name") or "附件"), item.get("mime"), int(item.get("size") or len(blob)),
             rel, now_iso(), operator))
        stats["new"] += 1
    return stats


def _link_event_attachments(conn, package) -> None:
    for event in package["events"]:
        row = conn.execute("SELECT local_event_id FROM sync_event_seen WHERE event_id=?",
                           (event.get("event_id"),)).fetchone()
        if not row or not row["local_event_id"]:
            continue
        for aid in event.get("attachment_ids") or []:
            if conn.execute("SELECT 1 FROM attachment WHERE attachment_id=?", (aid,)).fetchone():
                conn.execute("INSERT OR IGNORE INTO event_attachment (event_id, attachment_id, note) VALUES (?,?,NULL)",
                             (row["local_event_id"], aid))


def _record_raw_events(conn, package) -> None:
    for event in package["events"]:
        payload = json.dumps({k: v for k, v in event.items() if k not in ("attachment_ids",)},
                             ensure_ascii=False)
        seen = conn.execute("SELECT local_event_id, apply_status FROM sync_event_seen WHERE event_id=?",
                            (event.get("event_id"),)).fetchone()
        conn.execute(
            """INSERT OR REPLACE INTO sync_raw_event (package_id, event_id, origin_instance, origin_seq,
               event_type, recorded_at, payload_json, content_sha256, apply_status, local_event_id)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (package["envelope"]["package_id"], event.get("event_id"),
             event.get("origin_instance") or event.get("origin_device"), int(event.get("origin_seq") or 0),
             event.get("event_type"), event.get("recorded_at"), payload, event.get("content_sha256") or "",
             (seen["apply_status"] if seen else "held"),
             (seen["local_event_id"] if seen else None)))


def _update_peer(conn, package, applied_count: int) -> None:
    envelope = package["envelope"]
    source = envelope.get("source_instance") or ""
    if not source:
        return
    seqs = [int(e.get("origin_seq") or 0) for e in package["events"] if e.get("origin_seq")]
    existing = conn.execute("SELECT * FROM sync_peer WHERE instance_id=?", (source,)).fetchone()
    received = (int(existing["received_events"] or 0) if existing else 0) + applied_count
    peer = {"instance_id": source, "label": envelope.get("source_label") or "",
            "first_seen_at": existing["first_seen_at"] if existing else now_iso(),
            "last_seen_at": now_iso(), "last_package_at": now_iso(),
            "received_events": received, "last_origin_seq": max(seqs) if seqs else (existing["last_origin_seq"] if existing else None),
            "outbound_seq": existing["outbound_seq"] if existing else None,
            "missing_json": None, "note": None}
    conn.execute(
        """INSERT INTO sync_peer (instance_id, label, first_seen_at, last_seen_at, last_package_at,
           received_events, last_origin_seq, outbound_seq, missing_json, note)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(instance_id) DO UPDATE SET label=excluded.label, last_seen_at=excluded.last_seen_at,
             last_package_at=excluded.last_package_at, received_events=excluded.received_events,
             last_origin_seq=excluded.last_origin_seq""",
        (peer["instance_id"], peer["label"], peer["first_seen_at"], peer["last_seen_at"], peer["last_package_at"],
         peer["received_events"], peer["last_origin_seq"], peer["outbound_seq"], None, None))
    missing = sync_meta.missing_ranges(conn, source)
    conn.execute("UPDATE sync_peer SET missing_json=? WHERE instance_id=?",
                 (json.dumps(missing, ensure_ascii=False), source))


# ---------------------------------------------------------------- 完整备份写入


def _apply_full(conn, paths, package, *, created, operator, device_id, plan) -> dict:
    envelope = package["envelope"]
    tables = (package["meta"] or {}).get("tables") or {}
    names = [t for t in tables if t not in FULL_SKIP_TABLES and t in _all_tables(conn)]
    order = _fk_order(conn, names)
    files = _write_full_files(paths, package, created)
    base_seq = int(conn.execute("SELECT COALESCE(MAX(seq),0) s FROM change_event").fetchone()["s"])
    _shift_seq(tables, base_seq)
    inserted = _insert_tables(conn, tables, order)
    _ensure_attachment_files(conn, paths, package, created)
    source = envelope.get("source_instance") or ""
    if source:
        set_meta(conn, "device_id", source)
        row = conn.execute("SELECT * FROM device_identity WHERE device_id=?", (source,)).fetchone()
        if row:
            conn.execute(
                """UPDATE device_identity SET machine_key=?, pending_change=0, label=?, updated_at=?
                   WHERE device_id=?""",
                (machine_key(), (row["label"] or "完整迁移实例"), now_iso(), source))
        else:
            conn.execute(
                """INSERT INTO device_identity (device_id, label, machine_key, program_root, origin_device_id,
                   pending_change, created_at, updated_at) VALUES (?,?,?,?,NULL,0,?,?)""",
                (source, "完整迁移实例", machine_key(), str(paths.root), now_iso(), now_iso()))
    seq = int(conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM change_event").fetchone()["s"])
    conn.execute(
        """INSERT INTO change_event (event_id, seq, conference_id, event_type, category, occurred_at,
           recorded_at, device_id, operator, source_type, description, origin_device, origin_event_id,
           origin_seq, origin_recorded_at, received_at, import_package_id, merge_kind, merge_note)
           VALUES (?,?,NULL,'package_full_restore','sync',?,?,?,?,?,?,?,?,0,?,?,?,'full_restore',?)""",
        (uuid7(), seq, now_iso(), now_iso(), source or device_id, operator, "数据包导入",
         f"从完整备份包恢复：{envelope.get('package_id')}（来源 {envelope.get('source_label') or source}）",
         source, envelope.get("package_id"), now_iso(), now_iso(), envelope.get("package_id"),
         "完整迁移保留原实例身份"))
    if package["meta"].get("report_templates"):
        conn.execute("DELETE FROM report_template")
        for tpl in package["meta"]["report_templates"]:
            cols = [c for c in tpl if c in _columns(conn, "report_template")]
            conn.execute(f"INSERT OR REPLACE INTO report_template ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                         [tpl[c] for c in cols])
    if package["meta"].get("config"):
        target = paths.packages / f"{envelope['package_id']}_config.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(package["meta"]["config"], ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "mode": "full", "table_count": len(inserted), "row_count": sum(inserted.values()),
        "conferences": inserted.get("conference", 0), "participants": inserted.get("participant", 0),
        "events": inserted.get("change_event", 0), "attachments": files["written"],
        "raw_files": len(package["manifest"].get("raw_files") or []),
        "event_applied": 0, "event_merged": 0, "event_held": 0, "duplicates": 0,
        "conflict_total": 0, "new_objects": inserted.get("obj_version", 0),
    }
    return {"summary": summary, "conflicts": [],
            "attachments": {"new": files["written"], "missing": files["missing"],
                            "damaged": files["damaged"]}}


def _ensure_attachment_files(conn, paths: AppPaths, package, created: list[Path]) -> int:
    """按附件记录的实际相对路径补齐物理文件，避免出现“有记录无文件”。"""
    data_root = paths.data.resolve()
    written = 0
    for row in conn.execute("SELECT attachment_id, sha256, rel_path FROM attachment").fetchall():
        rel = str(row["rel_path"] or "")
        if not rel:
            continue
        target = (paths.data / rel).resolve()
        if not target.is_relative_to(data_root):
            raise ImportBlockedSafe("附件路径越界，拒绝恢复")
        if target.exists():
            continue
        blob = package["attachment_blobs"].get(row["sha256"])
        if blob is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
        created.append(target)
        written += 1
    return written


def _shift_seq(tables: dict, offset: int) -> None:
    """完整迁移写入全新实例时，历史序号整体后移，避免与本机引导事件冲突。"""
    if offset <= 0:
        return
    for row in tables.get("change_event") or []:
        if row.get("seq") is not None:
            row["seq"] = int(row["seq"]) + offset
    for row in tables.get("change_item") or []:
        if row.get("seq") is not None:
            row["seq"] = int(row["seq"]) + offset
    for row in tables.get("obj_version") or []:
        if row.get("valid_from_seq") is not None:
            row["valid_from_seq"] = int(row["valid_from_seq"]) + offset


def _all_tables(conn) -> set[str]:
    return {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
