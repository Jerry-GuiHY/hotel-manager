"""启动器：单实例检查 → 拉起服务 → 等待就绪 → 打开浏览器。

以 pythonw.exe 运行（无控制台窗口），失败时用系统对话框提示，
保证"双击即用"且不暴露技术细节（S1.1 第 4、6 条）。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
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

CREATE_NO_WINDOW = 0x08000000


def msgbox(text: str, title: str = "会议嘉宾与住宿管理系统", error: bool = True) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10 if error else 0x40)
    except Exception:  # noqa: BLE001
        pass


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/health", timeout=2) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


def open_page(port: int) -> None:
    try:
        os.startfile(f"http://127.0.0.1:{port}/")  # noqa: S606
    except Exception:  # noqa: BLE001
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=None)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--no-browser", action="store_true", help="仅启动服务，不打开浏览器（测试用）")
    args = parser.parse_args(argv)

    paths = load_paths(args.root, args.data_dir)
    pythonw = paths.root / "runtime" / "python" / "pythonw.exe"
    if not pythonw.is_file():
        msgbox(f"运行环境不完整：缺少 {pythonw}\n请重新解压完整的运行包。")
        return 1

    info = read_json(paths.server_file)
    if info:
        pid = int(info.get("pid") or 0)
        port = int(info.get("port") or 0)
        if pid_alive(pid) and is_our_process(pid, paths.root / "runtime" / "python") and port:
            for _ in range(20):
                if healthy(port):
                    if not args.no_browser:
                        open_page(port)
                    return 0
                time.sleep(0.5)
            # 进程在但服务未就绪，继续等待启动完成
            if not args.no_browser:
                open_page(port)
            return 0
        paths.server_file.unlink(missing_ok=True)

    subprocess.Popen(
        [str(pythonw), "-m", "app.server.run_server", "--root", str(paths.root), "--data-dir", str(paths.data)],
        cwd=str(paths.root),
        creationflags=CREATE_NO_WINDOW,
        close_fds=True,
    )

    deadline = time.time() + 45
    while time.time() < deadline:
        marker = paths.logs / "startup_error.json"
        if marker.is_file():
            err = read_json(marker) or {}
            msgbox("程序未能启动：\n\n" + str(err.get("message", "未知错误")) + f"\n\n详细日志：{paths.logs / 'server.log'}")
            return 2
        info = read_json(paths.server_file)
        if info and info.get("port"):
            port = int(info["port"])
            if healthy(port):
                if not args.no_browser:
                    open_page(port)
                return 0
        time.sleep(0.5)

    msgbox(
        "程序启动超时。\n\n"
        f"日志目录：{paths.logs}\n"
        "可双击「诊断模式.bat」查看控制台输出以定位问题。"
    )
    return 3


if __name__ == "__main__":
    raise SystemExit(main())

