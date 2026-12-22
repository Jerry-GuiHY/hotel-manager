"""复杂酒店/签到 Excel 识别：合并单元格、多级表头、非标准字段映射。

系统只自动识别高置信字段；无法准确识别的列进入人工核实流程，不猜测业务含义。
"""

from __future__ import annotations

import re
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

SYNONYMS = {
    "name": ["姓名", "客人姓名", "入住人", "参会人", "人员姓名", "房客姓名"],
    "phone": ["手机号", "手机", "电话", "联系电话", "联系方式", "手机号码"],
    "org": ["单位", "工作单位", "所在单位", "单位名称", "机构"],
    "dept": ["部门", "科室", "院系"],
    "province": ["省份", "省", "地区"],
    "hotel": ["酒店", "住宿酒店", "酒店名称", "住店酒店"],
    "building": ["楼栋", "楼", "楼号", "楼宇"],
    "room_no": ["房号", "房间号", "房间", "房号/房间"],
    "room_type": ["房型", "房间类型", "实际房型", "户型"],
    "capacity": ["容量", "人数", "可住人数", "床位数"],
    "stay_start": ["入住日期", "入住时间", "到店日期", "起住日期"],
    "stay_end": ["退房日期", "离店日期", "退房时间", "结束日期"],
    "checkin_at": ["签到时间", "签到日期", "办理入住时间"],
    "roommates": ["合住人", "同住人", "合住人员", "同住人员"],
    "source": ["来源", "数据来源", "登记来源"],
    "note": ["备注", "说明"],
}


def _s(value) -> str:
    return str(value).strip() if value is not None else ""


def _norm(text: str) -> str:
    return re.sub(r"[\s\-_/（）()：:]+", "", _s(text)).lower()


def _mapping_for(label: str) -> tuple[str | None, float]:
    parts = [p for p in re.split(r"[/|｜]+", _s(label)) if _s(p)]
    candidate = parts[-1] if parts else label
    norm = _norm(candidate)
    if not norm:
        return None, 0
    for field, words in SYNONYMS.items():
        for word in words:
            if norm == _norm(word):
                return field, 1.0
    for field, words in SYNONYMS.items():
        for word in words:
            if _norm(word) in norm or norm in _norm(word):
                return field, 0.65
    return None, 0


def _expanded_values(ws, max_row: int, max_col: int) -> list[list[str]]:
    grid = [[_s(ws.cell(row=r, column=c).value) for c in range(1, max_col + 1)] for r in range(1, max_row + 1)]
    for merged in ws.merged_cells.ranges:
        if merged.min_row > max_row or merged.max_col > max_col:
            continue
        value = _s(ws.cell(row=merged.min_row, column=merged.min_col).value)
        for r in range(merged.min_row, min(merged.max_row, max_row) + 1):
            for c in range(merged.min_col, min(merged.max_col, max_col) + 1):
                grid[r - 1][c - 1] = value
    return grid


def analyze(path: Path, sheet: str | None = None) -> dict:
    wb = load_workbook(path, data_only=True)
    try:
        ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb[wb.sheetnames[0]]
        max_row = min(ws.max_row, 40)
        max_col = min(ws.max_column, 40)
        grid = _expanded_values(ws, max_row, max_col)
        # 表头行：前 15 行中独立非空列最多、文本最多的一行；标题合并行因内容重复被压低
        best_row, best_score = 1, -1
        for idx, row in enumerate(grid[:15], start=1):
            filled = [v for v in row if v]
            unique = len(set(filled))
            score = unique + sum(1 for v in filled if not re.fullmatch(r"[0-9\-.]+", v)) * 0.5
            if score > best_score:
                best_row, best_score = idx, score
        header_row = best_row
        header_start = header_row
        while header_start > 1:
            prev = grid[header_start - 2]
            filled = sum(1 for v in prev if v)
            unique = len({v for v in prev if v})
            if unique >= 2 and filled >= max(2, int(max_col * 0.25)):
                header_start -= 1
            else:
                break
        merged = [{"range": str(m), "value": _s(ws.cell(row=m.min_row, column=m.min_col).value)}
                  for m in ws.merged_cells.ranges if m.min_row <= header_row and m.max_row >= header_start]
        headers = []
        for c in range(1, max_col + 1):
            parts = []
            for r in range(header_start, header_row + 1):
                text = grid[r - 1][c - 1] if c - 1 < len(grid[r - 1]) else ""
                if text and text not in parts:
                    parts.append(text)
            label = " / ".join(parts)
            headers.append({"column": c, "letter": get_column_letter(c), "label": label,
                            "raw_levels": parts})
        mapping, unknowns, ambiguous = {}, [], []
        for item in headers:
            if not item["label"]:
                continue
            field, confidence = _mapping_for(item["label"])
            if field and confidence >= 0.9 and field not in mapping:
                mapping[field] = item["label"]
            elif field:
                ambiguous.append({"field": field, "column": item["letter"], "label": item["label"],
                                  "confidence": confidence, "reason": "相似但不完全一致，需人工确认"})
            else:
                samples = []
                for r in range(header_row, min(header_row + 4, max_row)):
                    value = _s(ws.cell(row=r + 1, column=item["column"]).value)
                    if value and value not in samples:
                        samples.append(value)
                unknowns.append({"column": item["letter"], "label": item["label"], "samples": samples[:3],
                                  "reason": "未识别出标准字段，需人工指定用途或忽略"})
        data_rows = 0
        for r in range(header_row + 1, min(ws.max_row, 2000) + 1):
            if any(_s(ws.cell(row=r, column=c).value) for c in range(1, max_col + 1)):
                data_rows += 1
        return {"sheet": ws.title, "sheets": wb.sheetnames, "header_row": header_row,
                "header_start": header_start, "headers": headers, "suggested_mapping": mapping,
                "ambiguous": ambiguous, "unmapped": unknowns,
                "requires_manual_review": bool(unknowns or ambiguous),
                "merged_ranges": merged, "data_rows": data_rows,
                "review_message": ("存在未能准确识别的列，已进入人工核实；系统不会猜测其业务含义。"
                                   if unknowns or ambiguous else "全部列已按标准字段识别，请确认后预览。")}
    finally:
        wb.close()


def headers_at(path: Path, sheet: str, header_start: int, header_row: int) -> tuple[list[str], list[list[str]]]:
    """按多级表头合并列名，返回表头与原始行（供预览/提交统一使用）。"""
    wb = load_workbook(path, data_only=True)
    try:
        ws = wb[sheet] if sheet in wb.sheetnames else wb[wb.sheetnames[0]]
        max_col = min(ws.max_column, 80)
        grid = _expanded_values(ws, max(header_row + 1, 1), max_col)
        headers = []
        for c in range(1, max_col + 1):
            parts = []
            for r in range(header_start, header_row + 1):
                text = grid[r - 1][c - 1] if c - 1 < len(grid[r - 1]) else ""
                if text and text not in parts:
                    parts.append(text)
            headers.append(" / ".join(parts))
        rows = []
        for row_no in range(header_row + 1, ws.max_row + 1):
            values = [_s(ws.cell(row=row_no, column=c).value) for c in range(1, max_col + 1)]
            if any(values):
                rows.append({"row_no": row_no,
                             "values": {headers[i]: values[i] for i in range(len(headers))}})
        return headers, rows
    finally:
        wb.close()