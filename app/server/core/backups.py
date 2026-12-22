"""P5 备份与恢复：完整备份、完整性校验、保留策略与灾难恢复。

规则：
- 完整备份包含数据库、原始导入文件、证据附件、报表模板和必要配置；
- SQLite 使用在线备份 API，保证事务一致，不直接复制运行中的数据库文件；
- 自动备份按保留数量轮换，手动备份与重要操作前恢复点不自动删除；
- 恢复前自动备份当前数据，恢复失败不破坏现有系统。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import uuid
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from ..config import APP_VERSION, TARGET_SCHEMA_VERSION, AppPaths
from ..db import now_iso, transaction


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _retention(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key='backup'").fetchone()
    except sqlite3.OperationalError:
        return 30
    try:
        return max(1, int(json.loads(row["value"] if row else "{}").get("keep_auto", 30)))
    except Exception:  # noqa: BLE001
        return 30


def _schema_version(conn) -> int:
    try:
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migration").fetchone()
        return int(row["v"] or 0)
    except Exception:  # noqa: BLE001
        return 0


def _backup_id(kind: str) -> str:
    return kind + "_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]


def _file_list(root: Path) -> list[dict]:
    items = []
    if not root.exists():
        return items
    for path in sorted(root.rglob("*")):
        if path.is_file():
            items.append({"path": str(path.relative_to(root)).replace("\\", "/"),
                          "size": path.stat().st_size, "sha256": _sha(path)})
    return items


def _db_copy(src_conn: sqlite3.Connection, db_path: Path, target: Path) -> None:
    # 当前连接若正处在写事务中，直接用它做 backup 会在 Windows 上等待自身持有的
    # 写锁，导致批量签到等“先建恢复点、再写业务”的操作永久卡住。
    # 此时另开只读连接，复制最近一次已提交状态即可；恢复点本就不应包含尚未提交的变更。
    source = src_conn
    extra = None
    if src_conn.in_transaction:
        extra = sqlite3.connect(str(db_path), timeout=15.0)
        extra.row_factory = sqlite3.Row
        source = extra
    else:
        try:
            src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.OperationalError:
            pass
    dest = sqlite3.connect(str(target))
    try:
        source.backup(dest)
        dest.commit()
    finally:
        dest.close()
        if extra is not None:
            extra.close()


def scan_legacy_backups(conn: sqlite3.Connection, paths: AppPaths, *, operator: str = "") -> dict:
    """扫描备份目录中未登记的旧备份，按实际内容标记完整性、版本与可恢复能力。

    只有同时包含数据库、附件目录、原始文件目录、报表模板与配置的备份才算“完整”；
    仅包含数据库的旧备份标记为“仅数据库”，不得当作完整备份使用。
    """
    paths.backups.mkdir(parents=True, exist_ok=True)
    known = {r["backup_id"] for r in conn.execute("SELECT backup_id FROM backup_record").fetchall()}
    scanned, registered = [], 0
    for folder in sorted(p for p in paths.backups.iterdir() if p.is_dir()):
        if folder.name in known:
            continue
        if folder.name.startswith("_"):
            continue
        item = _inspect_backup_dir(folder)
        item["backup_id"] = folder.name
        scanned.append(item)
        if item["content_kind"] == "unknown" and not item["db_exists"]:
            continue
        rel = str(folder.relative_to(paths.data))
        size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
        manifest = {"scanned": True, **item, "files": item.pop("files", [])}
        try:
            with transaction(conn):
                conn.execute(
                    """INSERT INTO backup_record (backup_id, kind, reason, path_rel, size, sha256, app_version,
                       schema_version, manifest_json, status, created_by, created_at, verified_at, verified_note,
                       content_kind, completeness, restorable, discovered_path, scan_note)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(backup_id) DO UPDATE SET content_kind=excluded.content_kind,
                         completeness=excluded.completeness, restorable=excluded.restorable,
                         scan_note=excluded.scan_note, verified_at=excluded.verified_at""",
                    (folder.name, "legacy_scan", "扫描发现的旧备份", rel, size, item.get("db_sha256"),
                     item.get("app_version") or "", int(item.get("schema_version") or 0),
                     json.dumps(manifest, ensure_ascii=False), "ok" if item["restorable"] else "unusable",
                     operator, now_iso(), now_iso(), item["scan_note"], item["content_kind"],
                     item["completeness"], int(item["restorable"]), rel, item["scan_note"]))
            registered += 1
        except sqlite3.OperationalError:
            continue
    return {"scanned": scanned, "registered": registered,
            "note": "仅包含数据库的旧备份只标记为“仅数据库”，不能当作完整备份恢复"}


def _inspect_backup_dir(folder: Path) -> dict:
    db_path = folder / "app.db"
    db_exists = db_path.is_file()
    has_attachments = (folder / "attachments").is_dir()
    has_imports = (folder / "imports").is_dir()
    has_manifest = (folder / "manifest.json").is_file()
    has_templates = (folder / "report_templates.json").is_file()
    has_config = (folder / "config.json").is_file()
    manifest = {}
    if has_manifest:
        try:
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            manifest = {}
    schema_version, app_version, db_ok, db_sha, db_note, tables = 0, "", False, None, "", {}
    if db_exists:
        db_sha = _sha(db_path)
        try:
            with closing(sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)) as probe:
                integrity = probe.execute("PRAGMA integrity_check").fetchone()[0]
                db_ok = str(integrity).lower() == "ok"
                if not db_ok:
                    db_note = f"数据库完整性校验未通过：{integrity}"
                try:
                    schema_version = int(probe.execute("SELECT MAX(version) FROM schema_migration")
                                         .fetchone()[0] or 0)
                except Exception:  # noqa: BLE001
                    schema_version = 0
                for name in ("conference", "participant", "change_event", "obj_version"):
                    try:
                        tables[name] = int(probe.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                    except Exception:  # noqa: BLE001
                        tables[name] = -1
        except Exception as exc:  # noqa: BLE001
            db_ok = False
            db_note = f"数据库无法打开：{exc}"
    else:
        db_note = "缺少数据库文件"
    if has_attachments and has_imports and has_manifest:
        content_kind = "full"
    elif db_exists:
        content_kind = "db_only"
    else:
        content_kind = "unknown"
    complete = all((db_exists, has_attachments, has_imports, has_manifest, has_templates, has_config))
    if complete and db_ok and manifest.get("db_sha256") in (None, db_sha):
        completeness = "complete"
    elif db_exists and db_ok:
        completeness = "partial"
    else:
        completeness = "unusable"
    restorable = bool(db_ok and schema_version >= 1)
    notes = []
    if content_kind == "db_only":
        notes.append("仅含数据库，无附件/原始文件/清单，不能作为完整备份恢复")
    if completeness == "partial":
        notes.append("缺少部分组件（附件、原始文件、报表模板或配置）")
    if schema_version and schema_version < TARGET_SCHEMA_VERSION:
        notes.append(f"结构版本 {schema_version} 低于当前 {TARGET_SCHEMA_VERSION}，恢复后需升级")
    if not restorable and db_note:
        notes.append(db_note)
    if manifest and manifest.get("schema_version") and int(manifest["schema_version"]) != schema_version:
        notes.append("清单记录的结构版本与实际数据库不一致")
    return {"content_kind": content_kind, "completeness": completeness, "restorable": restorable,
            "db_exists": db_exists, "has_attachments": has_attachments, "has_imports": has_imports,
            "has_manifest": has_manifest, "has_templates": has_templates, "has_config": has_config,
            "db_ok": db_ok, "db_sha256": db_sha, "schema_version": schema_version,
            "app_version": str(manifest.get("app_version") or ""), "table_counts": tables,
            "scan_note": "；".join(notes) or "结构与组件齐全，可直接恢复"}


def _record(conn, *, backup_id: str, kind: str, reason: str, path_rel: str, size: int, sha: str,
            schema: int, manifest: dict, operator: str) -> None:
    try:
        with transaction(conn):
            conn.execute(
                """INSERT INTO backup_record (backup_id, kind, reason, path_rel, size, sha256, app_version,
                   schema_version, manifest_json, status, created_by, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,'ok',?,?)""",
                (backup_id, kind, reason, path_rel, size, sha, APP_VERSION, schema,
                 json.dumps(manifest, ensure_ascii=False), operator, now_iso()))
    except sqlite3.OperationalError:
        pass


def create_backup(conn: sqlite3.Connection, paths: AppPaths, *, kind: str = "auto", reason: str = "自动备份",
                  operator: str = "", note: str | None = None, allow_schema_missing: bool = False) -> dict:
    """创建完整备份；返回备份编号、目录、清单与校验值。"""
    paths.backups.mkdir(parents=True, exist_ok=True)
    backup_id = _backup_id(kind)
    target = paths.backups / backup_id
    target.mkdir(parents=True, exist_ok=False)
    try:
        db_copy = target / "app.db"
        _db_copy(conn, paths.db, db_copy)
        for name, src, dest in (("attachments", paths.attachments, target / "attachments"),
                                ("imports", paths.imports, target / "imports")):
            if src.exists():
                shutil.copytree(src, dest, dirs_exist_ok=True)
            else:
                dest.mkdir(parents=True, exist_ok=True)
        # 报表模板与必要配置
        templates = []
        try:
            templates = [dict(r) for r in conn.execute("SELECT * FROM report_template").fetchall()]
        except sqlite3.OperationalError:
            pass
        (target / "report_templates.json").write_text(
            json.dumps(templates, ensure_ascii=False, indent=2), encoding="utf-8")
        config_path = paths.root / "config.json"
        if config_path.is_file():
            shutil.copy2(config_path, target / "config.json")
        else:
            (target / "config.json").write_text(json.dumps(paths.config, ensure_ascii=False, indent=2),
                                                 encoding="utf-8")
        files = []
        for folder in ("attachments", "imports"):
            files.extend([{"folder": folder, **item} for item in _file_list(target / folder)])
        files.append({"folder": ".", "path": "app.db", "size": db_copy.stat().st_size,
                      "sha256": _sha(db_copy)})
        files.append({"folder": ".", "path": "report_templates.json",
                      "size": (target / "report_templates.json").stat().st_size,
                      "sha256": _sha(target / "report_templates.json")})
        files.append({"folder": ".", "path": "config.json", "size": (target / "config.json").stat().st_size,
                      "sha256": _sha(target / "config.json")})
        manifest = {
            "backup_id": backup_id, "kind": kind, "reason": reason, "note": note,
            "created_at": now_iso(), "app_version": APP_VERSION,
            "schema_version": _schema_version(conn), "db_sha256": _sha(db_copy),
            "db_size": db_copy.stat().st_size, "files": files,
            "attachment_count": sum(1 for f in files if f["folder"] == "attachments"),
            "import_count": sum(1 for f in files if f["folder"] == "imports"),
            "template_count": len(templates),
        }
        (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        size = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
        _record(conn, backup_id=backup_id, kind=kind, reason=reason, path_rel=str(target.relative_to(paths.data)),
                size=size, sha=manifest["db_sha256"], schema=manifest["schema_version"],
                manifest=manifest, operator=operator)
        rotate_backups(conn, paths)
        return {"backup_id": backup_id, "path": str(target),
                "path_rel": str(target.relative_to(paths.data)), "manifest": manifest, **manifest}
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise


def create_restore_point(conn: sqlite3.Connection, paths: AppPaths, *, reason: str, manual: bool = False,
                         keep: int | None = None) -> dict:
    """兼容既有调用：important 操作前自动备份，手动备份不参与轮换。"""
    operator = ""
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key='operator'").fetchone()
        if row and row["value"]:
            operator = json.loads(row["value"]).get("name") or ""
    except Exception:  # noqa: BLE001
        operator = ""
    result = create_backup(conn, paths, kind="manual" if manual else "pre_operation", reason=reason,
                           operator=operator)
    return {"path": result["path"], **result["manifest"]}


def rotate_backups(conn: sqlite3.Connection, paths: AppPaths, keep: int | None = None) -> int:
    limit = keep or _retention(conn)
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT backup_id, path_rel FROM backup_record WHERE kind='auto' ORDER BY created_at").fetchall()]
    except sqlite3.OperationalError:
        return 0
    removed = 0
    for row in rows[:-limit] if len(rows) > limit else []:
        target = paths.data / row["path_rel"]
        shutil.rmtree(target, ignore_errors=True)
        try:
            with transaction(conn):
                conn.execute("DELETE FROM backup_record WHERE backup_id=?", (row["backup_id"],))
        except sqlite3.OperationalError:
            pass
        removed += 1
    return removed


def verify_backup(conn: sqlite3.Connection, paths: AppPaths, backup_id: str) -> dict:
    row = conn.execute("SELECT * FROM backup_record WHERE backup_id=?", (backup_id,)).fetchone()
    if not row:
        target = paths.backups / backup_id
        if not target.exists():
            raise LookupError("备份不存在：" + backup_id)
        path = target
        record = {}
    else:
        path = paths.data / row["path_rel"]
        record = dict(row)
    problems = []
    manifest_path = path / "manifest.json"
    if not manifest_path.is_file():
        problems.append("缺少 manifest.json，无法确认备份完整性")
        return {"ok": False, "problems": problems, "backup_id": backup_id}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        problems.append("manifest.json 损坏：" + str(exc))
        return {"ok": False, "problems": problems, "backup_id": backup_id}
    db_path = path / "app.db"
    if not db_path.is_file():
        problems.append("数据库文件缺失")
    else:
        if _sha(db_path) != manifest.get("db_sha256"):
            problems.append("数据库校验值与清单不一致，文件可能已损坏")
        try:
            test = sqlite3.connect(str(db_path))
            try:
                integrity = test.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    problems.append("数据库完整性检查失败：" + str(integrity))
                version = test.execute("SELECT MAX(version) FROM schema_migration").fetchone()[0]
                manifest["_actual_schema"] = version
            finally:
                test.close()
        except Exception as exc:  # noqa: BLE001
            problems.append("数据库无法打开：" + str(exc))
    for item in manifest.get("files", []):
        file_path = path / item["folder"] / item["path"]
        if not file_path.is_file():
            problems.append(f"文件缺失：{item['folder']}/{item['path']}")
            continue
        if file_path.stat().st_size != item.get("size"):
            problems.append(f"文件大小不一致：{item['folder']}/{item['path']}")
        elif item.get("sha256") and _sha(file_path) != item["sha256"]:
            problems.append(f"文件校验不一致：{item['folder']}/{item['path']}")
    schema = manifest.get("schema_version")
    if schema is not None and int(schema) > TARGET_SCHEMA_VERSION:
        problems.append(f"备份数据库结构版本 {schema} 高于当前程序支持版本 {TARGET_SCHEMA_VERSION}，不能恢复")
    result = {"ok": not problems, "problems": problems, "backup_id": backup_id,
              "manifest": manifest, "schema_version": schema, "app_version": manifest.get("app_version"),
              "created_at": manifest.get("created_at")}
    try:
        with transaction(conn):
            conn.execute("UPDATE backup_record SET verified_at=?, verified_note=?, status=? WHERE backup_id=?",
                         (now_iso(), "通过" if not problems else "；".join(problems)[:500],
                          "ok" if not problems else "damaged", backup_id))
    except sqlite3.OperationalError:
        pass
    return result


def _backup_dir(conn, paths, backup_id) -> tuple[Path, dict]:
    row = conn.execute("SELECT * FROM backup_record WHERE backup_id=?", (backup_id,)).fetchone()
    if row:
        return paths.data / row["path_rel"], dict(row)
    folder = paths.backups / backup_id
    if not folder.is_dir():
        raise LookupError("备份不存在：" + backup_id)
    return folder, {}


def compatibility_report(conn, paths, backup_id: str) -> dict:
    """检查旧备份的类别、完整性与可恢复路径（绝不修改原备份）。"""
    folder, record = _backup_dir(conn, paths, backup_id)
    info = _inspect_backup_dir(folder)
    manifest = {}
    try:
        if (folder / "manifest.json").is_file():
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        manifest = {}
    source_schema = int(info.get("schema_version") or 0)
    target = int(TARGET_SCHEMA_VERSION)
    manifest_schema = int(manifest.get("schema_version") or 0) if manifest else 0
    manifest_sha = str(manifest.get("db_sha256") or "") if manifest else ""
    sha_mismatch = bool(manifest_sha and info.get("db_sha256") and manifest_sha != info.get("db_sha256"))
    schema_conflict = bool(manifest_schema and source_schema and manifest_schema != source_schema)
    schema_too_new = bool((manifest_schema or source_schema) > target)
    can_restore = bool(info["db_ok"] and 0 < source_schema <= target and not sha_mismatch
                       and not schema_conflict and not schema_too_new)
    needs_migration = 0 < source_schema < target
    attachments_complete = bool(info["has_attachments"] and manifest.get("attachment_count") is not None
                                and not any(f.get("folder") == "attachments" and not (folder / f["folder"] / f["path"]).is_file()
                                            for f in (manifest.get("files") or [])))
    if info["content_kind"] == "full" and not manifest:
        attachments_complete = bool(info["has_attachments"])
    kind_label = {"full": "完整备份", "db_only": "仅数据库备份", "unknown": "内容未知"}.get(info["content_kind"],
                                                                                          info["content_kind"])
    limits = []
    if info["content_kind"] == "db_only":
        limits.append("该备份只含数据库，没有证据附件和原始导入文件；只能恢复业务数据，不能宣称附件完整")
    elif not attachments_complete:
        limits.append("该备份缺少部分附件或无法核对附件清单；恢复后附件可能不完整")
    if source_schema > target:
        limits.append(f"备份结构版本 {source_schema} 高于当前程序支持的 {target}，禁止用旧程序恢复")
    if manifest_schema > target:
        limits.append(f"备份清单声明结构版本 {manifest_schema} 高于当前程序支持的 {target}，禁止恢复")
    if sha_mismatch:
        limits.append("数据库校验值与备份清单不一致，文件可能已损坏或被修改，禁止恢复")
    if schema_conflict:
        limits.append(f"备份清单声明结构版本 {manifest_schema}，但数据库实际为 {source_schema}，无法确认备份可信，禁止恢复")
    if not info["db_ok"]:
        limits.append(info["scan_note"])
    if needs_migration:
        limits.append(f"备份结构版本 {source_schema} 较低，将在独立临时目录升级到 {target} 并做完整性检查后再恢复")
    mode = "blocked" if not can_restore else ("migrate_temp" if needs_migration else "direct")
    return {
        "backup_id": backup_id, "content_kind": info["content_kind"], "content_label": kind_label,
        "completeness": info["completeness"], "db_ok": info["db_ok"], "schema_version": source_schema,
        "target_schema": target, "needs_migration": needs_migration, "can_restore": can_restore,
        "restore_mode": mode, "attachments_complete": attachments_complete,
        "attachment_count": (manifest.get("attachment_count") if manifest else None),
        "has_attachments": info["has_attachments"], "has_imports": info["has_imports"],
        "has_manifest": info["has_manifest"], "table_counts": info["table_counts"],
        "app_version": info.get("app_version") or "", "created_at": record.get("created_at") or
        (manifest.get("created_at") if manifest else ""),
        "limits": limits, "scan_note": info["scan_note"],
    }


def _validate_db(db_path: Path) -> dict:
    """数据库完整性与关键业务不变量检查。"""
    problems, warnings, counts = [], [], {}
    with closing(sqlite3.connect(str(db_path))) as probe:
        integrity = str(probe.execute("PRAGMA integrity_check").fetchone()[0])
        if integrity.lower() != "ok":
            problems.append("数据库完整性检查失败：" + integrity)
        fk = probe.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            problems.append(f"外键检查发现 {len(fk)} 处不一致")
        required = ("conference", "participant", "room", "lodging_assignment", "change_event", "schema_migration")
        for table in required:
            if not probe.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                problems.append("缺少必要数据表：" + table)
        for table in ("conference", "participant", "room", "lodging_assignment", "change_event"):
            try:
                counts[table] = int(probe.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except sqlite3.OperationalError:
                counts[table] = -1
        # 同一人员不得同时存在两条日期重叠的有效正式安排（旧库若违反，先修复再恢复）
        try:
            from datetime import date as _date
            rows = probe.execute(
                """SELECT participant_id, stay_start, stay_end FROM lodging_assignment
                   WHERE status<>'cancelled'""").fetchall()
            by_person: dict[str, list[tuple]] = {}
            for pid, start, end in rows:
                try:
                    s = _date.fromisoformat(str(start)[:10]) if start else None
                    e = _date.fromisoformat(str(end)[:10]) if end else None
                except ValueError:
                    continue
                if s and e:
                    by_person.setdefault(pid, []).append((s, e))
            bad = 0
            for spans in by_person.values():
                spans.sort()
                for i in range(1, len(spans)):
                    if spans[i][0] <= spans[i - 1][1]:
                        bad += 1
                        break
            if bad:
                problems.append(f"存在 {bad} 名人员的有效住宿安排日期重叠，需先在原库修复")
        except sqlite3.OperationalError:
            warnings.append("旧库缺少住宿安排日期字段，未执行日期重叠检查")
        version = int(probe.execute("SELECT MAX(version) FROM schema_migration").fetchone()[0] or 0)
    if version != int(TARGET_SCHEMA_VERSION):
        problems.append(f"迁移后结构版本为 {version}，未达到当前 {TARGET_SCHEMA_VERSION}")
    return {"ok": not problems, "problems": problems, "warnings": warnings,
            "counts": counts, "schema_version": version}


def prepare_legacy_restore(paths: AppPaths, backup_dir: Path) -> dict:
    """在独立临时目录复制并迁移旧库，原备份只读；通过检查后返回临时库路径。"""
    work = paths.data / "_legacy_restore" / ("legacy_" + uuid.uuid4().hex[:12])
    work.mkdir(parents=True, exist_ok=False)
    temp_db = work / "app.db"
    shutil.copy2(backup_dir / "app.db", temp_db)
    temp_backups = work / "_backups"
    from ..db import init_and_migrate
    try:
        migration = init_and_migrate(temp_db, paths.migrations, temp_backups,
                                     target_version=TARGET_SCHEMA_VERSION)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"旧备份迁移失败，原备份未被修改：{exc}") from exc
    check = _validate_db(temp_db)
    return {"work_dir": work, "db_path": temp_db, "migration": migration, "check": check}


def _swap_in_database(src_db: Path, paths: AppPaths) -> None:
    src = sqlite3.connect(str(src_db))
    dest = sqlite3.connect(str(paths.db), isolation_level=None)
    try:
        src.backup(dest)
        dest.commit()
    finally:
        src.close()
        dest.close()


def _restore_folders(backup_dir: Path, paths: AppPaths, *, replace: bool) -> dict:
    result = {"attachments": False, "imports": False}
    for src_name, target in (("attachments", paths.attachments), ("imports", paths.imports)):
        src_dir = backup_dir / src_name
        if not src_dir.is_dir():
            continue
        if replace:
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_dir, target, dirs_exist_ok=True)
        result[src_name] = True
    return result


def _restore_backup_impl(conn, paths, backup_id, *, operator, reason) -> dict:
    report = compatibility_report(conn, paths, backup_id)
    if not report["can_restore"]:
        raise ValueError("该备份不能安全恢复：" + "；".join(report["limits"] or [report["scan_note"]]))
    backup_dir, _ = _backup_dir(conn, paths, backup_id)
    pre = create_backup(conn, paths, kind="pre_restore", reason="恢复前自动备份当前数据", operator=operator)
    pre_dir = paths.data / pre["path_rel"]
    work_dir = None
    try:
        if report["needs_migration"]:
            staged = prepare_legacy_restore(paths, backup_dir)
            work_dir = staged["work_dir"]
            if not staged["check"]["ok"]:
                raise ValueError("旧备份迁移后未通过业务不变量检查：" + "；".join(staged["check"]["problems"]))
            source_db = staged["db_path"]
        else:
            check = _validate_db(backup_dir / "app.db")
            if not check["ok"]:
                raise ValueError("备份数据库未通过检查：" + "；".join(check["problems"]))
            source_db = backup_dir / "app.db"
            staged = {"migration": {"applied": []}, "check": check}
        _swap_in_database(source_db, paths)
        # 附件：完整备份以备份为准；仅数据库/缺附件备份保留本机现有附件，避免二次丢失
        replace = bool(report["attachments_complete"])
        restored_files = _restore_folders(backup_dir, paths, replace=replace)
        fresh = sqlite3.connect(str(paths.db))
        try:
            integrity = fresh.execute("PRAGMA integrity_check").fetchone()[0]
            version = fresh.execute("SELECT MAX(version) FROM schema_migration").fetchone()[0]
            counts = {t: fresh.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("participant", "room", "change_event")}
        finally:
            fresh.close()
        if integrity != "ok":
            raise RuntimeError("恢复后数据库完整性检查失败：" + str(integrity))
        degraded = []
        if report["content_kind"] == "db_only":
            degraded.append("仅恢复了数据库；原备份不含附件与原始文件，不能视为完整恢复")
        elif not report["attachments_complete"]:
            degraded.append("备份缺少部分附件；已保留本机现有附件，原备份无法完整还原证据文件")
        return {"ok": True, "backup_id": backup_id, "pre_restore_backup": pre["backup_id"],
                "schema_version": int(version or 0), "counts": counts,
                "restore_mode": report["restore_mode"], "migration_applied": staged["migration"].get("applied", []),
                "attachments_restored": restored_files, "degraded": degraded,
                "fully_restored": not degraded, "report": report,
                "warning": "恢复后的数据库可能不包含备份时间之后的记录；恢复前数据已完整备份。"}
    except Exception as exc:  # noqa: BLE001
        try:
            _swap_in_database(pre_dir / "app.db", paths)
            for src_name, target in (("attachments", paths.attachments), ("imports", paths.imports)):
                src_dir = pre_dir / src_name
                if src_dir.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                    target.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(src_dir, target, dirs_exist_ok=True)
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"恢复失败，已尝试回滚到恢复前状态（恢复前备份：{pre['backup_id']}）。原始错误：{exc}") from exc
    finally:
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)


def list_backups(conn, paths: AppPaths) -> list[dict]:
    rows = conn.execute("SELECT * FROM backup_record ORDER BY created_at DESC").fetchall()
    items = []
    for r in rows:
        item = dict(r)
        item["exists"] = (paths.data / item["path_rel"]).exists()
        item["manifest"] = json.loads(item["manifest_json"]) if item.get("manifest_json") else {}
        items.append(item)
    return items


def restore_backup(conn: sqlite3.Connection, paths: AppPaths, backup_id: str, *, operator: str,
                   reason: str, allow_data_loss: bool = False) -> dict:
    """灾难恢复：先检查兼容性与业务不变量、再备份当前、再恢复；失败自动回滚。"""
    if not str(reason or "").strip():
        raise ValueError("恢复备份必须填写原因")
    return _restore_backup_impl(conn, paths, backup_id, operator=operator, reason=reason)