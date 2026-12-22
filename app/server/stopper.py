"""安全停止：受控关闭接口 → 等待退出 → 兜底终止（仅限本包进程）。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.server.config import load_paths  # noqa: E402
from app.server.core.procs import is_our_process, pid_alive  # noqa: E402


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def request_shutdown(port: int) -> bool:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/system/shutdown",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=None)
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)
    paths = load_paths(args.root, args.data_dir)

    info = read_json(paths.server_file)
    if not info:
        print("系统未在运行（未找到实例记录）。")
        return 0

    pid = int(info.get("pid") or 0)
    port = int(info.get("port") or 0)
    if not pid_alive(pid):
        print("实例记录已失效，已清理。")
        paths.server_file.unlink(missing_ok=True)
        return 0
    if not is_our_process(pid, paths.root / "runtime" / "python"):
        print("实例记录指向的进程不属于本运行包，已拒绝操作并清理记录。")
        paths.server_file.unlink(missing_ok=True)
        return 1

    print(f"正在安全停止服务（pid={pid}, 端口={port}）…")
    request_shutdown(port)

    deadline = time.time() + 12
    while time.time() < deadline:
        if not pid_alive(pid):
            break
        time.sleep(0.4)

    if pid_alive(pid):
        print("受控关闭超时，执行兜底终止…")
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, check=False)
        time.sleep(0.5)

    current = read_json(paths.server_file)
    if current and int(current.get("pid") or 0) == pid:
        paths.server_file.unlink(missing_ok=True)
    print("已停止。数据库连接已释放，可直接备份数据目录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
