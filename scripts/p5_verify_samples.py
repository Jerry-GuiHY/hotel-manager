"""检查 docs/samples 下的 P5 Excel/PDF 实际样本。"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "docs" / "samples"


def inspect_xlsx(path: Path) -> dict:
    wb = load_workbook(path)
    out = {"file": path.name, "sheets": wb.sheetnames, "valid_workbook": True}
    for ws in wb.worksheets:
        header_row = None
        header = []
        for r in range(1, min(ws.max_row, 20) + 1):
            vals = [ws.cell(row=r, column=c).value for c in range(1, min(ws.max_column, 30) + 1)]
            if "姓名" in vals:
                header_row = r
                header = [str(v).strip() if v is not None else "" for v in vals]
                break
        info = {
            "sheet": ws.title,
            "rows": ws.max_row,
            "columns": ws.max_column,
            "header_row": header_row,
            "freeze_panes": str(ws.freeze_panes) if ws.freeze_panes else None,
            "auto_filter": ws.auto_filter.ref,
        }
        if header_row:
            phone_cols = [i + 1 for i, h in enumerate(header) if "手机" in h or "电话" in h]
            if phone_cols:
                col = phone_cols[0]
                cell = None
                for r in range(header_row + 1, min(ws.max_row, header_row + 30) + 1):
                    first = ws.cell(row=r, column=1).value
                    if isinstance(first, (int, float)):
                        cell = ws.cell(row=r, column=col)
                        break
                if cell is None:
                    cell = ws.cell(row=header_row + 1, column=col)
                info["phone_cell"] = {"value": cell.value, "data_type": cell.data_type,
                                      "number_format": cell.number_format}
                info["phone_text"] = cell.data_type == "s" or cell.number_format == "@"
            fills = {str(ws.cell(row=r, column=c).fill.fgColor.rgb)
                     for r in range(header_row, min(ws.max_row, header_row + 8) + 1)
                     for c in range(1, min(ws.max_column, 20) + 1)
                     if ws.cell(row=r, column=c).fill and ws.cell(row=r, column=c).fill.fgColor}
            info["fills"] = sorted(x for x in fills if x not in ("00000000", "None"))
        out.setdefault("detail", []).append(info)
    return out


def inspect_pdf(path: Path) -> dict:
    data = path.read_bytes()
    pages = data.count(b"/Type /Page") - data.count(b"/Type /Pages")
    return {"file": path.name, "bytes": len(data), "pdf_header": data.startswith(b"%PDF"),
            "pages": pages, "embedded_font": b"/FontFile2" in data,
            "font_name": b"NotoSansSC" in data,
            "remote_dependency": b"http://" in data or b"https://" in data}


def inspect_zip(path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        xlsx = [n for n in names if n.endswith(".xlsx")]
        readable = []
        for name in xlsx:
            wb = load_workbook(io.BytesIO(zf.read(name)))
            readable.append({"name": name, "sheets": wb.sheetnames})
    return {"file": path.name, "entries": len(names), "xlsx_count": len(xlsx), "workbooks": readable}


def main():
    results = []
    for path in sorted(SAMPLES.glob("*.xlsx")):
        results.append(inspect_xlsx(path))
    for path in sorted(SAMPLES.glob("*.pdf")):
        results.append(inspect_pdf(path))
    for path in sorted(SAMPLES.glob("*.zip")):
        results.append(inspect_zip(path))
    out = {"generated_at": "2026-12-03T11:08:00+08:00", "samples": results}
    (ROOT / "docs" / "P5_导出样本校验.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()