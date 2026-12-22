"""服务入口：路径解析 → 单实例检测 → 迁移/升级 → 选端口 → 启动 HTTP 服务。

启动链见方案 §2.13；本文件同时被 launcher.py 与诊断模式调用。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from app.server.config import APP_VERSION, TARGET_SCHEMA_VERSION, load_paths, pick_port  # noqa: E402
from app.server.core.identity import ensure_identity  # noqa: E402
from app.server.core.ids import new_device_id  # noqa: E402
from app.server.core.procs import is_our_process, pid_alive  # noqa: E402
from app.server.db import (  # noqa: E402
    MigrationError,
    SchemaTooNewError,
    connect,
    ensure_meta,
    get_meta,
    init_and_migrate,
    now_iso,
    set_meta,
    transaction,
)
from app.server.main import create_app  # noqa: E402

LOG = logging.getLogger("app")


def setup_logging(logs_dir: Path, foreground: bool) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    if LOG.handlers:
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    file_handler = RotatingFileHandler(logs_dir / "server.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    LOG.addHandler(file_handler)
    if foreground:
        stream = logging.StreamHandler(sys.stdout)
        stream.setFormatter(fmt)
        LOG.addHandler(stream)


def read_instance(paths) -> dict | None:
    if not paths.server_file.is_file():
        return None
    try:
        info = json.loads(paths.server_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return info if isinstance(info, dict) else None


def health_ok(port: int, timeout: float = 1.5) -> dict | None:
    url = f"http://127.0.0.1:{port}/api/system/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return None


def running_instance(paths) -> dict | None:
    info = read_instance(paths)
    if not info:
        return None
    pid = int(info.get("pid") or 0)
    if not pid_alive(pid) or not is_our_process(pid, paths.root / "runtime" / "python"):
        return None
    port = int(info.get("port") or 0)
    if port and health_ok(port):
        return info
    return info if pid else None


def write_startup_error(paths, message: str) -> None:
    marker = paths.logs / "startup_error.json"
    marker.write_text(
        json.dumps({"time": now_iso(), "message": message}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def clear_startup_error(paths) -> None:
    marker = paths.logs / "startup_error.json"
    if marker.exists():
        marker.unlink()


def prepare(paths) -> dict:
    """迁移数据库并返回运行时信息（不含端口）。"""
    upgrade = init_and_migrate(paths.db, paths.migrations, paths.backups)
    conn = connect(paths.db)
    try:
        device_id = get_meta(conn, "device_id") or new_device_id()
        ensure_meta(conn, device_id)
        with transaction(conn):
            set_meta(conn, "device_id", device_id)
            set_meta(conn, "schema_version", str(upgrade["version"]))
            set_meta(conn, "app_version", APP_VERSION)
        identity = ensure_identity(conn, paths, operator=(paths.operator.get("name") or None))
        return {
            "device_id": get_meta(conn, "device_id"),
            "schema_version": upgrade["version"],
            "upgrade": {"applied": upgrade["applied"], "backup": upgrade["backup"]},
            "identity": identity,
        }
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="会议嘉宾与住宿管理系统 - 本地服务")
    parser.add_argument("--root", default=None, help="程序根目录（默认按本文件位置推导）")
    parser.add_argument("--data-dir", default=None, help="数据目录（默认读取 config.json）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（默认读取 config.json）")
    parser.add_argument("--foreground", action="store_true", help="前台运行（诊断模式，输出到控制台）")
    parser.add_argument("--open-browser", action="store_true", help="就绪后打开浏览器（诊断模式）")
    parser.add_argument("--check-only", action="store_true", help="只做路径与实例检查，不启动服务")
    args = parser.parse_args(argv)

    paths = load_paths(args.root, args.data_dir)
    setup_logging(paths.logs, args.foreground)

    info = read_instance(paths)
    if info:
        pid = int(info.get("pid") or 0)
        if pid_alive(pid) and is_our_process(pid, paths.root / "runtime" / "python"):
            port = int(info.get("port") or 0)
            LOG.info("检测到已在运行的服务实例 pid=%s port=%s，本次不重复启动", pid, port)
            if args.check_only:
                print(json.dumps(info, ensure_ascii=False))
            return 0
        LOG.info("清理失效的实例记录 pid=%s", pid)
        paths.server_file.unlink(missing_ok=True)

    if args.check_only:
        print(json.dumps({"root": str(paths.root), "data": str(paths.data), "port": paths.config.get("port")}, ensure_ascii=False))
        return 0

    clear_startup_error(paths)
    try:
        prepared = prepare(paths)
    except SchemaTooNewError as exc:
        LOG.error("%s", exc)
        write_startup_error(paths, str(exc))
        return 39
    except MigrationError as exc:
        LOG.exception("数据库迁移失败")
        write_startup_error(paths, str(exc))
        return 38
    except Exception as exc:  # noqa: BLE001
        LOG.exception("数据库初始化失败")
        write_startup_error(paths, f"数据库初始化失败：{exc}")
        return 2

    port = pick_port(args.port or paths.config.get("port") or 8765)
    runtime = {
        "port": port,
        "pid": os.getpid(),
        "device_id": prepared["device_id"],
        "schema_version": prepared["schema_version"],
        "python_version": sys.version.split()[0],
        "started_at": now_iso(),
        "upgrade": prepared["upgrade"],
    }

    app = create_app(paths, runtime)
    config = uvicorn.Config(app=app, host="127.0.0.1", port=port, log_config=None, access_log=False, lifespan="on")
    server = uvicorn.Server(config)
    app.state.server = server

    paths.server_file.write_text(
        json.dumps({**runtime, "root": str(paths.root), "data": str(paths.data), "healthy": True}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    LOG.info("服务启动：http://127.0.0.1:%s 数据目录=%s 结构版本=%s", port, paths.data, prepared["schema_version"])

    if args.open_browser:
        def _open():
            time.sleep(1.0)
            try:
                os.startfile(f"http://127.0.0.1:{port}/")  # noqa: S606
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_open, daemon=True).start()

    try:
        server.run()
    except Exception as exc:  # noqa: BLE001
        LOG.exception("服务异常退出")
        write_startup_error(paths, f"服务异常退出：{exc}")
        return 3
    finally:
        current = read_instance(paths)
        if current and int(current.get("pid") or 0) == os.getpid():
            paths.server_file.unlink(missing_ok=True)
        LOG.info("服务已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
