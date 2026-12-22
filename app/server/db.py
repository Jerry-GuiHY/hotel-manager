"""数据库连接、迁移、升级前备份与失败回滚。

对应：需求说明 §12.4、需求补充 S1.3、验收 T37/T38/T39。
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import TARGET_SCHEMA_VERSION


class SchemaTooNewError(RuntimeError):
    """数据库结构版本高于当前程序支持版本（T39）。"""


class MigrationError(RuntimeError):
    """迁移失败，已回滚到升级前状态（T38）。"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=15.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def transaction(conn: sqlite3.Connection):
    """显式写事务（BEGIN IMMEDIATE）；嵌套调用自动使用 SAVEPOINT。"""

    class _Tx:
        def __enter__(self):
            self.sp = None
            if conn.in_transaction:
                self.sp = f"sp_{abs(hash(object()))}"
                conn.execute(f"SAVEPOINT {self.sp}")
            else:
                conn.execute("BEGIN IMMEDIATE")
            return conn

        def __exit__(self, exc_type, exc, tb):
            if self.sp:
                if exc_type is None:
                    conn.execute(f"RELEASE SAVEPOINT {self.sp}")
                else:
                    conn.execute(f"ROLLBACK TO SAVEPOINT {self.sp}")
                    conn.execute(f"RELEASE SAVEPOINT {self.sp}")
            elif exc_type is None:
                conn.execute("COMMIT")
            else:
                conn.execute("ROLLBACK")
            return False

    return _Tx()


def current_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migration").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row["v"] or 0)


def _migration_files(migrations_dir: Path) -> list[tuple[int, str, Path]]:
    items = []
    for path in sorted(migrations_dir.glob("*.sql")):
        prefix = path.name.split("_", 1)[0]
        if prefix.isdigit():
            items.append((int(prefix), path.name, path))
    return items


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _retry_remove(path: Path, times: int = 10, delay: float = 0.2) -> None:
    for _ in range(times):
        try:
            if path.exists():
                path.unlink()
            return
        except PermissionError:
            time.sleep(delay)


def _retry_copy(src: Path, dst: Path, times: int = 10, delay: float = 0.2) -> None:
    last: Exception | None = None
    for _ in range(times):
        try:
            shutil.copyfile(src, dst)
            return
        except PermissionError as exc:
            last = exc
            time.sleep(delay)
    if last:
        raise last


def _backup_db(conn: sqlite3.Connection, db_path: Path, backups_dir: Path, from_v: int, to_v: int) -> Path:
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = backups_dir / f"pre-upgrade_v{from_v}_to_v{to_v}_{stamp}.db"
    dest = sqlite3.connect(str(target))
    try:
        conn.backup(dest)
        dest.commit()
    finally:
        dest.close()
    # 留存校验值，便于确认备份可用（S1.3.2）
    target.with_suffix(".db.sha256").write_text(_file_sha256(target) + "  " + target.name + "\n", encoding="utf-8")
    return target


def init_and_migrate(
    db_path: Path,
    migrations_dir: Path,
    backups_dir: Path,
    target_version: int = TARGET_SCHEMA_VERSION,
    fail_after: str | None = None,
) -> dict:
    """初始化或升级数据库。

    返回 {"version": 当前版本, "applied": [...], "backup": 备份路径或 None}
    fail_after 仅用于测试 T38（注入迁移失败）。
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not db_path.exists() or db_path.stat().st_size == 0
    conn = connect(db_path)
    applied: list[int] = []
    backup_path: Path | None = None
    try:
        version = current_version(conn)
        if version > target_version:
            raise SchemaTooNewError(
                f"数据目录中的结构版本为 {version}，当前程序仅支持到 {target_version}。"
                "请使用更新版本的程序包，数据库未被修改。"
            )
        pending = [item for item in _migration_files(migrations_dir) if version < item[0] <= target_version]
        if pending and version > 0 and not fresh:
            backup_path = _backup_db(conn, db_path, backups_dir, version, target_version)
        for ver, name, path in pending:
            sql = path.read_text(encoding="utf-8")
            checksum = _file_sha256(path)
            try:
                conn.executescript(sql)
                conn.execute(
                    "INSERT INTO schema_migration (version, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
                    (ver, name, checksum, now_iso()),
                )
                applied.append(ver)
                if fail_after and name == fail_after:
                    raise RuntimeError("迁移失败（测试注入）")
            except Exception as exc:  # noqa: BLE001
                conn.close()
                if backup_path and backup_path.exists():
                    # 先清 WAL/SHM（避免旧日志覆盖回滚后的主库），再覆盖主库；
                    # Windows 下句柄释放有延迟，统一重试。
                    for suffix in ("-wal", "-shm"):
                        _retry_remove(Path(str(db_path) + suffix))
                    try:
                        _retry_copy(backup_path, db_path)
                    except Exception as restore_exc:  # noqa: BLE001
                        raise MigrationError(
                            f"迁移 {name} 失败，且自动回滚未能完成（{restore_exc}）。"
                            f"请手动用备份恢复：{backup_path}。原始错误：{exc}"
                        ) from exc
                    raise MigrationError(
                        f"迁移 {name} 失败，已回滚至升级前状态（备份：{backup_path}）。原始错误：{exc}"
                    ) from exc
                raise
        return {"version": current_version(conn), "applied": applied, "backup": str(backup_path) if backup_path else None}
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


_lock = threading.Lock()


def ensure_meta(conn: sqlite3.Connection, device_id: str) -> None:
    with _lock:
        with transaction(conn):
            for key, value in (
                ("device_id", device_id),
                ("created_at", now_iso()),
            ):
                conn.execute(
                    "INSERT INTO sys_meta (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO NOTHING",
                    (key, value, now_iso()),
                )


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM sys_meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO sys_meta (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )

