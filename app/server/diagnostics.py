"""系统自检：运行时隔离、依赖、分房求解、中文 PDF、数据库与数据目录。

对应：P0-0 自检、P0-8 诊断页、T36 前置条件。
"""

from __future__ import annotations

import io
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from .config import TARGET_SCHEMA_VERSION, AppPaths
from .db import connect

_PDF_FONT_READY = False


def _check(name: str, fn) -> dict:
    try:
        detail = fn()
        return {"name": name, "ok": True, "detail": detail}
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def _runtime_isolation() -> str:
    prefix = Path(sys.prefix).resolve()
    expected = Path(__file__).resolve().parents[2] / "runtime" / "python"
    if not prefix == expected.resolve():
        raise AssertionError(f"解释器未运行在包内 runtime：{prefix}")
    outside = [p for p in sys.path if p and "site-packages" in p and "runtime" not in p.lower()]
    if outside:
        raise AssertionError("sys.path 混入包外 site-packages：" + "; ".join(outside))
    return f"{prefix} | Python {sys.version.split()[0]}"


def _imports() -> str:
    import cryptography
    import fastapi
    import openpyxl
    import ortools
    import pydantic
    import reportlab
    import uvicorn

    return (
        f"fastapi {fastapi.__version__} · pydantic {pydantic.VERSION} · uvicorn {uvicorn.__version__} · "
        f"ortools {ortools.__version__} · reportlab {reportlab.Version} · "
        f"openpyxl {openpyxl.__version__} · cryptography {cryptography.__version__}"
    )


def _cp_sat() -> str:
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    x = [[model.NewBoolVar(f"x{p}_{r}") for r in range(2)] for p in range(4)]
    for p in range(4):
        model.Add(sum(x[p]) <= 1)
    for r in range(2):
        model.Add(sum(x[p][r] for p in range(4)) <= 2)
    model.Maximize(sum(x[p][r] for p in range(4) for r in range(2)))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 2.0
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise AssertionError(f"CP-SAT 求解失败，状态 {status}")
    return f"4 人 2 间双人房 → 安排 {int(solver.ObjectiveValue())} 人（状态 {'OPTIMAL' if status == cp_model.OPTIMAL else 'FEASIBLE'}）"


def _font_path() -> Path:
    windir = os.environ.get("WINDIR") or r"C:\Windows"
    for name in ("msyh.ttc", "simsun.ttc", "simhei.ttf", "simkai.ttf"):
        candidate = Path(windir) / "Fonts" / name
        if candidate.is_file():
            return candidate
    raise AssertionError("未找到可用的中文字体（msyh/simsun/simhei/simkai）")


def _pdf() -> str:
    global _PDF_FONT_READY
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    from reportlab.lib.styles import ParagraphStyle

    font = _font_path()
    if not _PDF_FONT_READY:
        pdfmetrics.registerFont(TTFont("CN", str(font), subfontIndex=0))
        _PDF_FONT_READY = True
    style = ParagraphStyle("cn", fontName="CN", fontSize=10.5, leading=16, wordWrap="CJK")
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=20, rightMargin=20, topMargin=20, bottomMargin=20)
    doc.build([
        Paragraph("会议嘉宾与住宿管理系统 · 中文报表自检", style),
        Spacer(1, 8),
        Paragraph("省份分类、房型库存、合住关系与签到状态均需正常显示，避免文字截断。" * 6, style),
    ])
    data = buffer.getvalue()
    if len(data) < 1000:
        raise AssertionError("PDF 体积异常，可能未成功生成")
    return f"字体 {font.name} · {len(data) // 1024} KB"


def _sqlite(paths: AppPaths) -> str:
    with tempfile.TemporaryDirectory(dir=str(paths.data)) as tmp:
        probe = Path(tmp) / "probe.db"
        conn = sqlite3.connect(str(probe))
        try:
            conn.execute("CREATE TABLE t (v TEXT)")
            conn.execute("INSERT INTO t VALUES ('中文/空格 路径')")
            conn.commit()
        finally:
            conn.close()
    conn = connect(paths.db)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migration").fetchone()
    finally:
        conn.close()
    return f"SQLite {sqlite3.sqlite_version} · 结构版本 {row['v']} / 目标 {TARGET_SCHEMA_VERSION} · 外键 {fk} · user_version {version}"


def _data_dir(paths: AppPaths) -> str:
    probe = paths.logs / "write_probe.tmp"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()
    return str(paths.data)


def run(paths: AppPaths, extra: dict | None = None) -> dict:
    items = [
        _check("包内运行时隔离", _runtime_isolation),
        _check("依赖导入", _imports),
        _check("智能分房求解", _cp_sat),
        _check("中文 PDF 生成", _pdf),
        _check("SQLite 与结构版本", lambda: _sqlite(paths)),
        _check("数据目录可写", lambda: _data_dir(paths)),
    ]
    return {
        "ok": all(item["ok"] for item in items),
        "items": items,
        "paths": {
            "root": str(paths.root),
            "data": str(paths.data),
            "db": str(paths.db),
            "attachments": str(paths.attachments),
        },
        "extra": extra or {},
    }
