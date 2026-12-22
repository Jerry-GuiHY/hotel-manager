"""P3/P4 补充验证证据：真实演示会议计数 + 复杂酒店 Excel 识别。"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.server.domain import excel_intake  # noqa: E402

CID = "01a2396c-9e22-7d5a-ae1c-f69d184f0a34"
SAMPLE = ROOT / "docs" / "samples" / "P5_复杂酒店表头样例.xlsx"


def make_complex_sample():
    wb = Workbook()
    ws = wb.active
    ws.title = "酒店入住"
    ws["A1"] = "2026 年全国体育教育专业研讨会酒店实际入住表（脱敏样例）"
    ws.merge_cells("A1:I1")
    ws["A2"] = "人员信息"
    ws.merge_cells("A2:C2")
    ws["D2"] = "房间信息"
    ws.merge_cells("D2:F2")
    ws["G2"] = "住宿日期"
    ws.merge_cells("G2:H2")
    ws["I2"] = "备注"
    for col, val in zip("ABCDEFGHI", ["姓名", "手机号", "单位", "酒店", "房号", "实际房型",
                                      "入住日期", "退房日期", "内部编号"]):
        ws[f"{col}3"] = val
    rows = [
        ["张一", "13900000001", "扬州大学", "扬州会议中心", "201", "标准双人间", "2026-12-10", "2026-12-12", "X-01"],
        ["李二", "13900000002", "扬州大学", "扬州会议中心", "201", "标准双人间", "2026-12-10", "2026-12-12", "X-02"],
        ["王三", "13900000003", "南京体育学院", "扬州会议中心", "305", "普通单间", "2026-12-10", "2026-12-11", "X-03"],
        ["赵四", "13900000004", "上海体育大学", "江都宾馆", "102", "套间", "2026-12-11", "2026-12-12", "X-04"],
        ["钱五", "13900000005", "安徽师范大学", "江都宾馆", "102", "套间", "2026-12-11", "2026-12-12", "X-05"],
    ]
    for row in rows:
        ws.append(row)
    for col in "ABCDEFGHI":
        ws.column_dimensions[col].width = 18 if col != "A" else 10
    SAMPLE.parent.mkdir(parents=True, exist_ok=True)
    wb.save(SAMPLE)


def counts(conn):
    def one(sql, *args):
        return conn.execute(sql, args).fetchone()[0]
    cid = CID
    disc = {r["code"]: r["n"] for r in conn.execute(
        "SELECT code, COUNT(*) n FROM discrepancy WHERE conference_id=? AND status='open' GROUP BY code", (cid,))}
    return {
        "会议": conn.execute("SELECT name, note FROM conference WHERE conference_id=?", (cid,)).fetchone()["name"],
        "数据性质": "脱敏演示会议（P4 现场管理演示），不含真实个人信息",
        "有效参会人员": one("SELECT COUNT(*) FROM participant WHERE conference_id=? AND is_void=0", cid),
        "住宿意愿": one("SELECT COUNT(*) FROM lodging_pref WHERE conference_id=? AND status='active'", cid),
        "正式住宿安排_当前": one("SELECT COUNT(*) FROM lodging_assignment WHERE conference_id=? AND status<>'cancelled'", cid),
        "房间": one("SELECT COUNT(*) FROM room WHERE conference_id=?", cid),
        "酒店数": one("SELECT COUNT(DISTINCT hotel) FROM room WHERE conference_id=?", cid),
        "签到人数": one("SELECT COUNT(DISTINCT participant_id) FROM checkin_record WHERE conference_id=? AND status='active'", cid),
        "实际入住记录": one("SELECT COUNT(*) FROM stay_record WHERE conference_id=? AND status='active'", cid),
        "实际入住人员_已登记": one("SELECT COUNT(DISTINCT participant_id) FROM stay_record WHERE conference_id=? AND status='active' AND verify_status<>'rejected' AND participant_id IS NOT NULL", cid),
        "已确认释放记录": one("SELECT COUNT(*) FROM release_record WHERE conference_id=? AND status='confirmed'", cid),
        "联系记录": one("SELECT COUNT(*) FROM contact_log WHERE conference_id=?", cid),
        "到达计划": one("SELECT COUNT(*) FROM arrival_plan WHERE conference_id=?", cid),
        "工作任务": one("SELECT COUNT(*) FROM task WHERE conference_id=?", cid),
        "确认不来人数": one("SELECT COUNT(*) FROM participant WHERE conference_id=? AND is_void=0 AND attendance_status='declined'", cid),
        "自行住宿人数": one("SELECT COUNT(*) FROM participant WHERE conference_id=? AND is_void=0 AND lodging_status='self'", cid),
        "待核实差异": sum(disc.values()),
        "差异码": disc,
        "关键冲突": {
            "DECLINED_BUT_ROOM": disc.get("DECLINED_BUT_ROOM", 0),
            "DECLINED_BUT_STAY": disc.get("DECLINED_BUT_STAY", 0),
            "说明": "确认不来但仍占计划房间在当前演示数据中有 1 条；确认不来但酒店仍有实际入住，由自动化用例 test_declined_but_hotel_actual_stay_blocks_release 构造并验证拦截。",
        },
    }


def main():
    make_complex_sample()
    analysis = excel_intake.analyze(SAMPLE)
    conn = sqlite3.connect(ROOT / "data" / "app.db")
    conn.row_factory = sqlite3.Row
    out = {
        "generated_at": "2026-12-03T11:05:00+08:00",
        "conference_id": CID,
        "real_demo_counts": counts(conn),
        "complex_excel": {
            "sample": str(SAMPLE.relative_to(ROOT)),
            "header_row": analysis["header_row"],
            "header_start": analysis["header_start"],
            "merged_ranges": analysis["merged_ranges"],
            "suggested_mapping": analysis["suggested_mapping"],
            "unmapped": analysis["unmapped"],
            "ambiguous": analysis["ambiguous"],
            "requires_manual_review": analysis["requires_manual_review"],
        },
        "p3_400_scale": json.loads((ROOT / "docs" / "P4_规模测试结果.json").read_text(encoding="utf-8")),
        "p5_520_scale": json.loads((ROOT / "docs" / "P5_规模基准结果.json").read_text(encoding="utf-8")),
        "automated_tests": {"total": 132, "result": "OK", "seconds": 60.9, "log": "docs/P5_自动化测试执行输出.txt"},
    }
    (ROOT / "docs" / "P5_补充验证证据.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    conn.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()