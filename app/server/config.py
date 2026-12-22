"""路径与配置解析：全系统唯一的路径入口。

约束（需求补充 S1.6）：
- 一切路径以程序根目录为基准动态解析，禁止写死盘符、用户名、绝对路径；
- 程序目录与数据目录分离，数据目录可由 config.json 指定（相对或绝对）；
- 不读取系统 Python、用户 site-packages、PATH。
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass, field
from pathlib import Path

APP_VERSION = "2.0.0-RC2"
TARGET_SCHEMA_VERSION = 8
DEFAULT_PORT = 8765
PORT_SCAN_LIMIT = 20

DEFAULT_CONFIG: dict = {
    "port": DEFAULT_PORT,
    "data_dir": "data",
    "operator": {"name": "", "role": ""},
    "backup": {"keep_auto": 30, "keep_daily": 7},
    "ui": {"page_size": 50},
    "report": {
        "header_fill": "1F4E79",
        "header_font": "FFFFFF",
        "status_colors": {
            "green": "C6EFCE",
            "yellow": "FFEB9C",
            "red": "FFC7CE",
        },
        "status_map": {
            "satisfied": "green",
            "coordinate": "yellow",
            "conflict": "red",
            "self": "green",
            "unconfirmed": "yellow",
        },
        "pdf": {"page_size": "A4", "orientation": "landscape", "show_phone": True},
        "keep_exports": 60,
    },
}


def program_root() -> Path:
    """程序根目录：本文件位于 <root>/app/server/config.py。"""
    return Path(__file__).resolve().parents[2]


def read_config(root: Path) -> dict:
    path = root / "config.json"
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path.is_file():
        try:
            user_cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            user_cfg = {}
        if isinstance(user_cfg, dict):
            for key, value in user_cfg.items():
                if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                    cfg[key].update(value)
                else:
                    cfg[key] = value
    return cfg


@dataclass
class AppPaths:
    root: Path
    data: Path
    web: Path
    config: dict = field(default_factory=dict)

    @property
    def db(self) -> Path:
        return self.data / "app.db"

    @property
    def attachments(self) -> Path:
        return self.data / "attachments"

    @property
    def imports(self) -> Path:
        return self.data / "imports"

    @property
    def backups(self) -> Path:
        return self.data / "backups"

    @property
    def packages(self) -> Path:
        return self.data / "packages"

    @property
    def logs(self) -> Path:
        return self.data / "logs"

    @property
    def instance(self) -> Path:
        return self.data / "instance"

    @property
    def migrations(self) -> Path:
        return self.root / "app" / "server" / "migrations"

    @property
    def server_file(self) -> Path:
        return self.instance / "server.json"

    @property
    def operator(self) -> dict:
        op = self.config.get("operator") or {}
        return {"name": str(op.get("name") or ""), "role": str(op.get("role") or "")}

    def ensure(self) -> "AppPaths":
        for path in (
            self.data,
            self.attachments,
            self.imports,
            self.backups,
            self.packages,
            self.logs,
            self.instance,
        ):
            path.mkdir(parents=True, exist_ok=True)
        return self


def load_paths(root: str | Path | None = None, data_dir: str | None = None) -> AppPaths:
    root_path = Path(root).resolve() if root else program_root()
    cfg = read_config(root_path)
    raw = data_dir or cfg.get("data_dir") or "data"
    data_path = Path(raw)
    if not data_path.is_absolute():
        data_path = (root_path / data_path).resolve()
    paths = AppPaths(root=root_path, data=data_path, web=root_path / "app" / "web", config=cfg)
    return paths.ensure()


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return False
        except OSError:
            return True


def pick_port(preferred: int | None = None) -> int:
    start = int(preferred or DEFAULT_PORT)
    for offset in range(PORT_SCAN_LIMIT):
        candidate = start + offset
        if not port_in_use(candidate):
            return candidate
    raise RuntimeError(f"端口 {start}-{start + PORT_SCAN_LIMIT - 1} 均被占用，请修改 config.json 中的 port")


