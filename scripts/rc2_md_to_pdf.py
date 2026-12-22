"""把 RC2 交付 Markdown 转成带中文字体、表格和截图的 PDF。"""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
FONT = "C:/Windows/Fonts/msyh.ttc"
FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"

pdfmetrics.registerFont(TTFont("MSYH", FONT, subfontIndex=0))
pdfmetrics.registerFont(TTFont("MSYHBD", FONT_BOLD, subfontIndex=0))
pdfmetrics.registerFontFamily("MSYH", normal="MSYH", bold="MSYHBD", italic="MSYH", boldItalic="MSYHBD")

BLUE = colors.HexColor("#1F4E79")
GRAY = colors.HexColor("#666666")
LIGHT = colors.HexColor("#EAF1F8")
BORDER = colors.HexColor("#B8C7D9")


def inline(text: str) -> str:
    text = escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    text = re.sub(r"`(.+?)`", r"<font name='MSYH' color='#334455'>\1</font>", text)
    text = re.sub(r"\[(.+?)\]\((.+?)\)", r"\1", text)
    return text


def styles():
    return {
        "title": ParagraphStyle("title", fontName="MSYHBD", fontSize=23, leading=32, textColor=BLUE,
                                spaceAfter=10, alignment=TA_CENTER),
        "subtitle": ParagraphStyle("subtitle", fontName="MSYH", fontSize=11, leading=18, textColor=GRAY,
                                   alignment=TA_CENTER, spaceAfter=3),
        "h1": ParagraphStyle("h1", fontName="MSYHBD", fontSize=16, leading=24, textColor=BLUE,
                            spaceBefore=14, spaceAfter=8, keepWithNext=True),
        "h2": ParagraphStyle("h2", fontName="MSYHBD", fontSize=12, leading=19, textColor=colors.HexColor("#24476B"),
                            spaceBefore=9, spaceAfter=5, keepWithNext=True),
        "body": ParagraphStyle("body", fontName="MSYH", fontSize=10, leading=16.8, wordWrap="CJK",
                              spaceAfter=5, firstLineIndent=0),
        "bullet": ParagraphStyle("bullet", fontName="MSYH", fontSize=10, leading=16.2, wordWrap="CJK",
                                leftIndent=16, bulletIndent=4, spaceAfter=3),
        "quote": ParagraphStyle("quote", fontName="MSYH", fontSize=9.2, leading=15, textColor=GRAY,
                               leftIndent=12, borderPadding=6, backColor=colors.HexColor("#F6F8FA"),
                               spaceBefore=4, spaceAfter=8),
        "code": ParagraphStyle("code", fontName="MSYH", fontSize=8, leading=12, textColor=colors.HexColor("#334455"),
                              backColor=colors.HexColor("#F4F6F8"), leftIndent=8, spaceAfter=6),
        "cell": ParagraphStyle("cell", fontName="MSYH", fontSize=8, leading=12, wordWrap="CJK"),
        "cellh": ParagraphStyle("cellh", fontName="MSYHBD", fontSize=8, leading=12, textColor=colors.white,
                               wordWrap="CJK"),
        "caption": ParagraphStyle("caption", fontName="MSYH", fontSize=8, leading=12, textColor=GRAY,
                                 alignment=TA_CENTER, spaceAfter=10),
    }


def footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("MSYH", 7.5)
    canvas.setFillColor(GRAY)
    canvas.drawString(2 * cm, 1.15 * cm, "会议嘉宾与住宿管理系统 · V2.0.0-RC2")
    canvas.drawRightString(19 * cm, 1.15 * cm, f"第 {doc.page} 页")
    canvas.restoreState()


def parse_table(lines, st):
    rows = [ln.strip().strip("|").split("|") for ln in lines]
    if len(rows) >= 2 and all(re.fullmatch(r"\s*:?-{2,}:?\s*", c or "---") for c in rows[1]):
        rows.pop(1)
    clean = [[inline(c.strip()) for c in row] for row in rows]
    cols = max(len(r) for r in clean)
    for r in clean:
        r.extend([""] * (cols - len(r)))
    available = 17.2 * cm
    widths = []
    for c in range(cols):
        widest = max((len(re.sub("<[^>]+>", "", r[c])) for r in clean), default=4)
        widths.append(max(1.1, min(5.8, widest * 0.30 + 1.0)))
    scale = available / (sum(widths) * cm)
    widths = [w * cm * scale for w in widths]
    data = [[Paragraph(c, st["cellh"]) for c in clean[0]]]
    for r in clean[1:]:
        data.append([Paragraph(c, st["cell"]) for c in r])
    table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BLUE),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.35, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return table


def convert(md_path: Path, pdf_path: Path):
    st = styles()
    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    story = []
    title = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), md_path.stem)
    story.append(Spacer(1, 0.8 * cm))
    story.append(Paragraph(inline(title), st["title"]))
    story.append(Paragraph("V2.0.0-RC2 · 界面简化与业务调整版 · 2026-12-04", st["subtitle"]))
    story.append(Spacer(1, 0.25 * cm))
    story.append(Table([[""]], colWidths=[6 * cm], rowHeights=[0.06 * cm],
                       style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), BLUE)], hAlign="CENTER")))
    story.append(Spacer(1, 0.55 * cm))

    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
            continue
        if line.startswith("```"):
            i += 1
            code = []
            while i < len(lines) and not lines[i].startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            for row in code:
                story.append(Paragraph(escape(row).replace(" ", "\u00a0"), st["code"]))
            story.append(Spacer(1, 4))
            continue
        if line.startswith("# "):
            i += 1
            continue
        if line.startswith("## "):
            story.append(Paragraph(inline(line[3:]), st["h1"]))
            i += 1
            continue
        if line.startswith("### "):
            story.append(Paragraph(inline(line[4:]), st["h2"]))
            i += 1
            continue
        if line.startswith("|") and i + 1 < len(lines) and lines[i + 1].startswith("|"):
            block = []
            while i < len(lines) and lines[i].startswith("|"):
                block.append(lines[i])
                i += 1
            story.append(parse_table(block, st))
            story.append(Spacer(1, 6))
            continue
        m = re.match(r"!\[(.*?)\]\((.+?)\)", line.strip())
        if m:
            alt, rel = m.group(1), m.group(2)
            path = (md_path.parent / rel).resolve()
            if path.exists():
                from PIL import Image as PILImage
                with PILImage.open(path) as img:
                    w, h = img.size
                width = 16.6 * cm
                height = width * h / w
                if height > 10.8 * cm:
                    height = 10.8 * cm
                    width = height * w / h
                story.append(Image(str(path), width=width, height=height))
                if alt:
                    story.append(Spacer(1, 3))
            i += 1
            continue
        if line.startswith("*") and line.endswith("*") and len(line) > 2:
            story.append(Paragraph(inline(line.strip("*")), st["caption"]))
            i += 1
            continue
        if line.startswith("> "):
            para = [line[2:].strip()]
            i += 1
            while i < len(lines) and lines[i].startswith("> "):
                para.append(lines[i][2:].strip())
                i += 1
            story.append(Paragraph(inline(" ".join(para)), st["quote"]))
            continue
        if re.match(r"^[-*] ", line):
            story.append(Paragraph(inline(line[2:].strip()), st["bullet"], bulletText="•"))
            i += 1
            continue
        if re.match(r"^\d+\.\s", line):
            text = re.sub(r"^\d+\.\s", "", line)
            story.append(Paragraph(inline(text), st["bullet"], bulletText="•"))
            i += 1
            continue
        para = [line.strip()]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"^(#|\||>|!\[|```|[-*] |\d+\.\s)", lines[i].strip()):
            para.append(lines[i].strip())
            i += 1
        story.append(Paragraph(inline(" ".join(para)), st["body"]))

    doc = SimpleDocTemplate(str(pdf_path), pagesize=A4,
                            leftMargin=1.9 * cm, rightMargin=1.9 * cm,
                            topMargin=1.7 * cm, bottomMargin=1.7 * cm,
                            title=title, author="会议嘉宾与住宿管理系统")
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    print(f"OK {pdf_path} {pdf_path.stat().st_size} bytes")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        raise SystemExit("用法：python scripts\\rc2_md_to_pdf.py <markdown 文件> [更多文件…]")
    for a in args:
        md = Path(a)
        if not md.is_absolute():
            md = (ROOT / a) if (ROOT / a).exists() else (DOCS / a)
        if md.suffix.lower() != ".md":
            md = md.with_suffix(".md")
        if not md.exists():
            print(f"跳过（未找到）：{md}")
            continue
        convert(md, md.with_suffix(".pdf"))

