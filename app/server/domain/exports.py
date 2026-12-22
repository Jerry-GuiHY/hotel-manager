"""P5 导出引擎：标准 Excel（.xlsx）与离线中文 PDF。

Excel 与 PDF 使用同一份报表投影，导出前执行多表一致性检查。
导出只读数据，任何导出动作都不修改正式业务数据。
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ..config import APP_VERSION, AppPaths
from ..core.ids import uuid7
from ..db import now_iso

FONT_PATH = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "NotoSansSC-Regular.ttf"
FONT_NAME = "NotoSansSC"
FONT_REGISTERED = False
DEFAULT_STATUS_COLORS = {"green": "C6EFCE", "yellow": "FFEB9C", "red": "FFC7CE"}
DEFAULT_HEADER_FILL = "1F4E79"
DEFAULT_HEADER_FONT = "FFFFFF"


# ---------------- 通用 ----------------

def _safe_name(text: str, fallback: str = "报表") -> str:
    text = re.sub(r"[\\/:*?\"<>|\r\n\t]+", "_", str(text or "")).strip("_ ")
    return (text or fallback)[:80]


def _char_width(value) -> int:
    text = str(value or "")
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def _display(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def strip_internal(report: dict) -> dict:
    def clean(row: dict) -> dict:
        return {k: v for k, v in row.items() if not k.startswith("_") or k == "_status"}
    return {**report, "rows": [clean(r) for r in report.get("rows", [])],
            "sections": [{**s, "rows": [clean(r) for r in s.get("rows", [])]}
                          for s in report.get("sections", [])]}


CONTACT_KEYS = {"phone", "mobile", "telephone", "email", "id_card", "note"}


def scrub_contact(report: dict, *, include_contact: bool = False) -> dict:
    """对外报表默认不输出手机号、邮箱、身份证与备注；显式选择字段或勾选后才输出。"""
    if include_contact:
        return report

    def clean(row: dict) -> dict:
        return {k: v for k, v in row.items() if k not in CONTACT_KEYS}

    return {**report,
            "columns": [c for c in report.get("columns", []) if c.get("key") not in CONTACT_KEYS],
            "rows": [clean(r) for r in report.get("rows", [])],
            "sections": [{**s, "rows": [clean(r) for r in s.get("rows", [])]}
                         for s in report.get("sections", [])]}


def _asof_text(snap) -> str:
    if snap.is_history:
        return "历史时点（只读）：" + str(snap.as_of)
    return "当前数据"


def _status_colors(params: dict, config: dict) -> dict:
    colors = (config.get("report") or {}).get("status_colors") or DEFAULT_STATUS_COLORS
    mapping = params.get("status_map") or (config.get("report") or {}).get("status_map") or {
        "satisfied": "green", "coordinate": "yellow", "conflict": "red", "self": "green"}
    result = {}
    for state, color in mapping.items():
        hex_value = "#" + str(colors.get(color, DEFAULT_STATUS_COLORS.get(color, "FFFFFF"))).lstrip("#")
        result[state] = hex_value
        result[color] = hex_value
    return result


def _prepare_rows(report: dict, params: dict) -> dict:
    rows = report["rows"]
    scope = params.get("scope") or "all"
    ids = {str(x) for x in (params.get("participant_ids") or [])}
    if scope == "selected" and ids:
        rows = [r for r in rows if str((r.get("_raw") or {}).get("participant_id") or r.get("_pid") or "") in ids]
    fields = params.get("fields") or [c["key"] for c in report["columns"]]
    labels = params.get("labels") or {}
    widths = params.get("widths") or {}
    columns = []
    for key in fields:
        col = next((c for c in report["columns"] if c["key"] == key), None)
        if not col:
            continue
        columns.append({**col, "label": labels.get(key) or col["label"], "width": int(widths.get(key) or col.get("width") or 12)})
    sort_by = params.get("sort_by") or []
    for spec in reversed(sort_by):
        key = spec.get("key")
        if not key:
            continue
        reverse = spec.get("direction") == "desc"
        rows = sorted(rows, key=lambda r: (r.get(key) in (None, ""), _display(r.get(key))), reverse=reverse)
    group_by = params.get("group_by") or []
    sections = []
    if group_by:
        keys = group_by if isinstance(group_by, list) else [group_by]
        groups: dict[tuple, list] = {}
        for r in rows:
            groups.setdefault(tuple(_display(r.get(k)) or "未填写" for k in keys), []).append(r)
        for gvals, sub in groups.items():
            sections.append({"title": " / ".join(gvals) + f"（{len(sub)} 人）", "count": len(sub), "rows": sub})
    elif report.get("sections"):
        sections = [s for s in report["sections"] if s.get("rows")]
    if not sections:
        sections = [{"title": report["title"], "count": len(rows), "rows": rows}]
    return {**report, "columns": columns, "rows": rows, "sections": [
        {"title": s["title"], "count": s.get("count", len(s["rows"])),
         "rows": [{k: r.get(k, "") for k in fields} | {"_status": r.get("_status", "")} for r in s["rows"]]}
        for s in sections]}


def _totals_lines(report: dict, rows: list[dict]) -> list[tuple[str, str]]:
    totals = report.get("totals") or {}
    lines = [(str(k), _display(v)) for k, v in totals.items()]
    if any(c["key"] == "room_no" for c in report["columns"]) and not any(k == "房间数" for k, _ in lines):
        rooms = {(r.get("hotel"), r.get("building"), r.get("room_no")) for r in rows if r.get("room_no")}
        lines.append(("房间数量", str(len(rooms))))
    if any(c["key"] == "name" for c in report["columns"]) and not any("人员" in k for k, _ in lines):
        lines.append(("人员合计", str(len(rows))))
    return lines


# ---------------- Excel ----------------

def _sheet_title(name: str, used: set) -> str:
    base = re.sub(r"[\\/*?:\[\]]", "_", str(name or "数据"))[:31] or "数据"
    title, i = base, 2
    while title in used:
        suffix = f"_{i}"
        title = (base[:31 - len(suffix)] + suffix)
        i += 1
    used.add(title)
    return title


def _write_sheet(ws, report: dict, section: dict, params: dict, config: dict, *,
                 group_mode: bool = False, show_title: bool = True) -> None:
    columns = report["columns"]
    ncols = max(1, len(columns))
    header_fill = (params.get("header_fill") or (config.get("report") or {}).get("header_fill") or DEFAULT_HEADER_FILL)
    header_font = (params.get("header_font") or (config.get("report") or {}).get("header_font") or DEFAULT_HEADER_FONT)
    colors = _status_colors(params, config)
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    row_index = 1
    if show_title:
        ws.merge_cells(start_row=row_index, start_column=1, end_row=row_index, end_column=ncols)
        cell = ws.cell(row=row_index, column=1, value=params.get("title") or report["title"])
        cell.font = Font(name="微软雅黑", size=15, bold=True, color="1F2937")
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[row_index].height = 26
        row_index += 1
        meta = [("所属会议", report.get("meta", {}).get("conference_name") or ""),
                ("数据时点", report.get("asof_text") or ""),
                ("导出时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                ("导出人", params.get("operator") or "")]
        text = "　".join(f"{k}：{v}" for k, v in meta if v)
        ws.merge_cells(start_row=row_index, start_column=1, end_row=row_index, end_column=ncols)
        c = ws.cell(row=row_index, column=1, value=text)
        c.font = Font(name="微软雅黑", size=9, color="666666")
        c.alignment = Alignment(horizontal="left", vertical="center")
        row_index += 1

    header_row = row_index
    for j, col in enumerate(columns, start=1):
        cell = ws.cell(row=header_row, column=j, value=col["label"])
        cell.fill = PatternFill("solid", fgColor=header_fill)
        cell.font = Font(name="微软雅黑", size=10, bold=True, color=header_font)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[header_row].height = 24
    row_index += 1

    all_rows: list[dict] = []
    if group_mode:
        for sec in report["sections"]:
            ws.merge_cells(start_row=row_index, start_column=1, end_row=row_index, end_column=ncols)
            tcell = ws.cell(row=row_index, column=1, value=sec["title"])
            tcell.font = Font(name="微软雅黑", size=10, bold=True, color="1F2937")
            tcell.fill = PatternFill("solid", fgColor="E8EEF7")
            tcell.alignment = Alignment(horizontal="left", vertical="center")
            row_index += 1
            for r in sec["rows"]:
                row_index = _write_data_row(ws, row_index, r, columns, border, colors, params)
            all_rows.extend(sec["rows"])
    else:
        if section.get("title") and section["title"] != (params.get("title") or report["title"]) \
                and params.get("show_group_title", True):
            ws.merge_cells(start_row=row_index, start_column=1, end_row=row_index, end_column=ncols)
            tcell = ws.cell(row=row_index, column=1, value=section["title"])
            tcell.font = Font(name="微软雅黑", size=10, bold=True, color="1F2937")
            tcell.fill = PatternFill("solid", fgColor="E8EEF7")
            row_index += 1
        for r in section["rows"]:
            row_index = _write_data_row(ws, row_index, r, columns, border, colors, params)
        all_rows = section["rows"]

    totals = _totals_lines(report, all_rows)
    if totals and params.get("show_totals", True):
        ws.merge_cells(start_row=row_index, start_column=1, end_row=row_index, end_column=ncols)
        ws.cell(row=row_index, column=1, value="　".join(f"{k}：{v}" for k, v in totals))
        ws.cell(row=row_index, column=1).font = Font(name="微软雅黑", size=10, bold=True)
        ws.cell(row=row_index, column=1).fill = PatternFill("solid", fgColor="F2F2F2")
        ws.cell(row=row_index, column=1).alignment = Alignment(horizontal="left", vertical="center")

    for j, col in enumerate(columns, start=1):
        maxlen = _char_width(col["label"])
        for r in all_rows[:2000]:
            maxlen = max(maxlen, _char_width(r.get(col["key"])))
        width = max(6, min(60, max(maxlen + 2, int(col.get("width") or 12))))
        ws.column_dimensions[get_column_letter(j)].width = width

    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    if section["rows"]:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(ncols)}{header_row + len(section['rows'])}"
    ws.sheet_view.showGridLines = False


def _write_data_row(ws, row_index: int, row: dict, columns: list[dict], border, colors: dict, params: dict) -> int:
    status = row.get("_status") or ""
    fill = PatternFill("solid", fgColor=colors[status].lstrip("#")) if status and status in colors else None
    for j, col in enumerate(columns, start=1):
        value = row.get(col["key"], "")
        if value is None:
            value = ""
        cell = ws.cell(row=row_index, column=j, value=value)
        if col.get("type") == "phone" and value not in ("", None):
            cell.value = str(value)
            cell.number_format = "@"
        cell.font = Font(name="微软雅黑", size=9)
        cell.border = border
        wrap = int(col.get("width") or 12) >= 18 or _char_width(value) > int(col.get("width") or 12)
        cell.alignment = Alignment(horizontal="left" if col.get("type") in ("text", "phone", "date") else "center",
                                   vertical="top", wrap_text=wrap)
        if fill:
            cell.fill = fill
    ws.row_dimensions[row_index].height = None
    return row_index + 1


def write_multi_report_xlsx(reports: list[dict], params: dict, config: dict, snap) -> tuple[bytes, list[str]]:
    """多个报表写入同一个 Excel 的多个 Sheet（如工作汇报 + 明细）。"""
    wb = Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    for report in reports:
        report = {**report, "asof_text": _asof_text(snap),
                  "meta": {**report.get("meta", {}), "conference_name": snap.conference.get("name")}}
        ws = wb.create_sheet(_sheet_title(report["title"], used))
        _write_sheet(ws, report, {"title": report["title"], "rows": report["rows"]}, params, config)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), [f"已生成 {len(reports)} 个工作表"]


def write_excel(report: dict, params: dict, config: dict, snap) -> tuple[bytes, list[str]]:
    report = {**report, "asof_text": _asof_text(snap)}
    wb = Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    notes = []
    multi = params.get("sheet_mode") == "multi" and len(report["sections"]) > 1
    if multi:
        for sec in report["sections"]:
            ws = wb.create_sheet(_sheet_title(sec["title"], used))
            _write_sheet(ws, report, sec, params, config)
        notes.append(f"按分类生成 {len(report['sections'])} 个工作表")
    else:
        ws = wb.create_sheet(_sheet_title(params.get("title") or report["title"], used))
        group_mode = len(report["sections"]) > 1
        sec = {"title": report["title"], "rows": report["rows"]}
        _write_sheet(ws, report, sec, params, config, group_mode=group_mode)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), notes


def write_excel_separate(report: dict, params: dict, config: dict, snap) -> tuple[bytes, list[str]]:
    """每个分类生成独立 .xlsx，再打包为 zip。"""
    report = {**report, "asof_text": _asof_text(snap)}
    files = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for sec in report["sections"]:
            wb = Workbook()
            ws = wb.active
            ws.title = _sheet_title(sec["title"], set())
            _write_sheet(ws, report, sec, params, config)
            data = io.BytesIO()
            wb.save(data)
            name = _safe_name(sec["title"]).replace("（", "(").replace("）", ")") + ".xlsx"
            zf.writestr(name, data.getvalue())
            files.append(name)
    return buf.getvalue(), [f"已分别生成 {len(files)} 个独立 Excel 文件并打包"]


# ---------------- PDF ----------------

def _ensure_font() -> str:
    global FONT_REGISTERED
    if FONT_REGISTERED:
        return FONT_NAME
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    candidates = [FONT_PATH]
    if not FONT_PATH.exists():
        for path in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf",
                     "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                     "/System/Library/Fonts/PingFang.ttc"):
            if Path(path).exists():
                candidates.append(Path(path))
    last = None
    for path in candidates:
        try:
            kwargs = {}
            if str(path).lower().endswith(".ttc"):
                kwargs["subfontIndex"] = 0
            pdfmetrics.registerFont(TTFont(FONT_NAME, str(path), **kwargs))
            FONT_REGISTERED = True
            return FONT_NAME
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError("未找到可嵌入的中文字体，无法离线导出 PDF。请确认程序 assets/fonts 目录完整。"
                       + (f"（{last}）" if last else ""))


def _hex(value: str, default: str) -> str:
    text = str(value or default).lstrip("#")
    return "#" + text if len(text) in (6, 8) else default


def _pdf_table(report: dict, rows: list[dict], params: dict, width: float, config: dict):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import LongTable, Paragraph, TableStyle

    columns = report["columns"]
    if not params.get("show_phone", True):
        columns = [c for c in columns if c.get("type") != "phone" and "手机" not in c["label"] and "电话" not in c["label"]]
    font = _ensure_font()
    # 超宽报表按列分片，每片最多 7 列，并在续片重复姓名列；
    # 避免把所有列硬压在一页导致字号过小或内容截断。
    chunks = []
    if len(columns) > 9:
        name_col = next((c for c in columns if c["label"] in ("姓名", "人员")), columns[0])
        rest = [c for c in columns if c is not name_col]
        step = 6
        for i in range(0, len(rest), step):
            part = [name_col] + rest[i:i + step]
            chunks.append((part, i > 0))
    else:
        chunks.append((columns, False))
    tables = []
    for idx, (cols, continued) in enumerate(chunks):
        tables.append(_pdf_table_chunk(cols, rows, params, width, config, font, continued,
                                      ParagraphStyle, LongTable, Paragraph, TableStyle, colors, idx))
    return tables


def _pdf_table_chunk(columns, rows, params, width, config, font, continued,
                     ParagraphStyle, LongTable, Paragraph, TableStyle, colors, idx):
    body = ParagraphStyle(f"cell{idx}", fontName=font, fontSize=8.0, leading=10.5, wordWrap="CJK")
    head = ParagraphStyle(f"head{idx}", fontName=font, fontSize=8.0, leading=10.5, textColor=colors.white,
                          wordWrap="CJK", alignment=1)
    data = [[Paragraph(str(c["label"]), head) for c in columns]]
    for r in rows:
        data.append([Paragraph(_display(r.get(c["key"])), body) for c in columns])
    if not rows:
        data.append([Paragraph("无数据", body)] + [Paragraph("", body) for _ in columns[1:]])
    base = [max(6.0, float(c.get("width") or 12)) for c in columns]
    total = sum(base)
    col_widths = [w / total * width for w in base]
    table = LongTable(data, colWidths=col_widths, repeatRows=1)
    styles = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(_hex(params.get("header_fill") or DEFAULT_HEADER_FILL,
                                                             "#" + DEFAULT_HEADER_FILL))),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor(_hex(params.get("header_font") or DEFAULT_HEADER_FONT, "#FFFFFF"))),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#BFBFBF")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2.5),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7F9FC")]),
    ]
    status_colors = _status_colors(params, config)
    for i, r in enumerate(rows, start=1):
        st = r.get("_status")
        if st and st in status_colors:
            styles.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor(status_colors[st])))
    table.setStyle(TableStyle(styles))
    return table


class _NumberedCanvas:
    pass


def write_pdf(report: dict, params: dict, snap, config: dict) -> tuple[bytes, list[str]]:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape, portrait
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as pdfcanvas
    from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate, Paragraph, Spacer

    font = _ensure_font()
    paper = (params.get("paper") or (config.get("report", {}).get("pdf", {}) or {}).get("orientation") or "landscape")
    pagesize = landscape(A4) if paper == "landscape" else portrait(A4)
    buf = io.BytesIO()
    title = params.get("title") or report["title"]
    operator = params.get("operator") or ""
    asof = _asof_text(snap)
    exported = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    class NumberedCanvas(pdfcanvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved = []

        def showPage(self):
            self._saved.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved)
            for state in self._saved:
                self.__dict__.update(state)
                self._draw_footer(total)
                super().showPage()
            super().save()

        def _draw_footer(self, total):
            w, h = pagesize
            self.setFont(font, 7.5)
            self.setFillColor(colors.HexColor("#666666"))
            self.drawString(12 * mm, 8 * mm, f"导出时间：{exported}　数据时点：{asof}　导出人：{operator}")
            self.drawRightString(w - 12 * mm, 8 * mm, f"第 {self._pageNumber} 页 / 共 {total} 页")
            self.setStrokeColor(colors.HexColor("#D0D7E2"))
            self.setLineWidth(0.4)
            self.line(12 * mm, 11 * mm, w - 12 * mm, 11 * mm)

    doc = BaseDocTemplate(buf, pagesize=pagesize, leftMargin=10 * mm, rightMargin=10 * mm,
                          topMargin=14 * mm, bottomMargin=14 * mm,
                          title=title, author=operator or APP_VERSION, subject="会议住宿管理报表")

    def header_footer(canv, doc_):
        canv.saveState()
        canv.setFont(font, 8)
        canv.setFillColor(colors.HexColor("#555555"))
        canv.drawString(10 * mm, doc_.pagesize[1] - 9 * mm, title)
        canv.drawRightString(doc_.pagesize[0] - 10 * mm, doc_.pagesize[1] - 9 * mm,
                             report.get("meta", {}).get("conference_name") or "")
        canv.restoreState()

    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="main")
    doc.addPageTemplates([PageTemplate(id="all", frames=[frame], onPage=header_footer)],
                         )

    styles = {
        "title": ParagraphStyle("title", fontName=font, fontSize=15, leading=20, alignment=1,
                                textColor=colors.HexColor("#1F2937"), spaceAfter=4),
        "meta": ParagraphStyle("meta", fontName=font, fontSize=8, leading=11, alignment=1,
                               textColor=colors.HexColor("#666666"), spaceAfter=6),
        "group": ParagraphStyle("group", fontName=font, fontSize=9, leading=13,
                                textColor=colors.HexColor("#1F2937"), spaceBefore=5, spaceAfter=2),
    }
    story = [Paragraph(title, styles["title"]),
             Paragraph(f"会议：{report.get('meta', {}).get('conference_name') or snap.conference.get('name') or ''}　"
                       f"数据时点：{asof}　导出时间：{exported}　导出人：{operator}", styles["meta"])]
    frame_width = doc.width
    for sec in report["sections"]:
        if len(report["sections"]) > 1:
            story.append(Paragraph(f"{sec['title']}　小计 {sec.get('count', len(sec['rows']))} 人", styles["group"]))
        story.extend(_pdf_table(report, sec["rows"], params, frame_width, config))
        story.append(Spacer(1, 4))
    totals = _totals_lines(report, report["rows"])
    if totals:
        story.append(Paragraph("　".join(f"{k}：{v}" for k, v in totals),
                               ParagraphStyle("tot", fontName=font, fontSize=8, leading=11,
                                              textColor=colors.HexColor("#333333"), spaceBefore=4)))
    doc.build(story, canvasmaker=NumberedCanvas)
    return buf.getvalue(), []


# ---------------- 导出入口 ----------------

def run_export(conn, paths: AppPaths, snap, report: dict, params: dict, *, operator: str,
               device_id: str = "") -> dict:
    """生成文件并登记；返回导出记录与下载信息。"""
    from ..config import read_config
    from ..db import transaction
    config = read_config(paths.root)
    fmt = (params.get("format") or "xlsx").lower()
    if fmt not in ("xlsx", "pdf"):
        raise ValueError("导出格式只支持 Excel（.xlsx）或 PDF")
    report = _prepare_rows(report, params)
    report["meta"]["conference_name"] = snap.conference.get("name")
    separate = bool(params.get("sheet_mode") == "separate" and len(report["sections"]) > 1)
    if fmt == "xlsx" and separate:
        content, notes = write_excel_separate(report, params, config, snap)
        ext = "zip"
    elif fmt == "xlsx":
        content, notes = write_excel(report, params, config, snap)
        ext = "xlsx"
    else:
        content, notes = write_pdf(report, params, snap, config)
        ext = "pdf"
    export_id = uuid7()
    folder = paths.data / "exports" / export_id
    folder.mkdir(parents=True, exist_ok=True)
    name = _safe_name((params.get("title") or report["title"])) + "_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    path = folder / f"{name}.{ext}"
    path.write_bytes(content)
    sha = hashlib.sha256(content).hexdigest()
    with transaction(conn):
        conn.execute(
            """INSERT INTO report_export (export_id, conference_id, template_id, template_code, name, format,
               scope_kind, as_of, seq, params_json, row_count, file_rel, file_size, sha256, status, warnings_json,
               created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (export_id, snap.conference_id, (report.get("template") or {}).get("template_id"),
             report["code"], report["title"], ext, "history" if snap.is_history else "current",
             snap.as_of, snap.seq, json.dumps({k: v for k, v in params.items() if k != "operator"}, ensure_ascii=False),
             len(report["rows"]), str(path.relative_to(paths.data)), len(content), sha, "exported",
             json.dumps(notes, ensure_ascii=False), operator, now_iso()))
    return {"export_id": export_id, "file": str(path), "file_rel": str(path.relative_to(paths.data)),
            "filename": path.name, "format": ext, "size": len(content), "sha256": sha, "notes": notes,
            "row_count": len(report["rows"]), "as_of": snap.as_of, "seq": snap.seq,
            "scope": "history" if snap.is_history else "current", "separate": separate}


def preview(conn, paths: AppPaths, snap, report: dict, params: dict, problems: list[dict] | None = None) -> dict:
    prepared = _prepare_rows(report, params)
    sample = prepared["rows"][:int(params.get("preview_rows") or 30)]
    warnings = []
    for col in prepared["columns"]:
        if col.get("type") == "phone":
            warnings.append("手机号列将按文本格式保存，避免科学计数法。")
            break
    if problems:
        warnings.extend([p["message"] for p in problems])
    return {"columns": prepared["columns"], "rows": strip_internal({"rows": sample})["rows"],
            "total": len(prepared["rows"]), "sections": [
                {"title": s["title"], "count": s.get("count", len(s["rows"]))} for s in prepared["sections"]],
            "totals": prepared.get("totals") or {}, "problems": problems or [], "warnings": list(dict.fromkeys(warnings)),
            "as_of": snap.as_of, "seq": snap.seq, "is_history": snap.is_history,
            "title": params.get("title") or report["title"]}


def save_preview_file(paths: AppPaths, content: bytes, filename: str) -> str:
    folder = paths.data / "exports" / "preview"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_bytes(content)
    return str(path)

