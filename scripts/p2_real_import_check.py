"""P2 真实 Excel 导入验证：生成 200 人名单，增量更新至 280 人并输出统计。

用法（服务已启动）：
    runtime\\python\\python.exe scripts\\p2_real_import_check.py
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import httpx
from openpyxl import Workbook

BASE = "http://127.0.0.1:8765"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "P2_真实导入验证结果.json"
HEADERS = ["姓名", "手机号", "单位", "部门", "职称", "职务", "省份"]


def people(count: int):
    orgs = ["扬州大学", "贵州大学", "南京体育学院", "上海体育大学", "武汉体育学院"]
    depts = ["体育学院", "运动人体科学学院", "教育学院"]
    rows = []
    for i in range(1, count + 1):
        rows.append([f"测试专家{i:03d}", f"138{i:08d}", orgs[i % 5], depts[i % 3],
                     "教授" if i % 4 == 0 else "副教授", "系主任" if i % 10 == 0 else "教师",
                     ["江苏省", "贵州省", "上海市", "湖北省"][i % 4]])
    return rows


def xlsx(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "参会名单"
    ws.append(HEADERS)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def main() -> int:
    c = httpx.Client(base_url=BASE, timeout=60)
    c.put("/api/system/operator", json={"name": "桂浩源", "role": "P2 验证"})
    confs = c.get("/api/conferences").json()["items"]
    conf = next((x for x in confs if x["name"] == "P2 真实导入验证会议"), None)
    if not conf:
        conf = c.post("/api/conferences", json={"name": "P2 真实导入验证会议", "start_date": "2026-12-10",
                                                "end_date": "2026-12-12"}).json()
    cid = conf["conference_id"]
    audit = {"reason_type": "名单更新", "reason_text": "P2 真实 Excel 导入验证", "requested_by": "桂浩源",
             "source_type": "真实 Excel 回执", "description": "200 人基线名单与 280 人增量名单验证"}
    results = {"conference_id": cid, "steps": []}

    for label, count in (("基线 200 人", 200), ("增量 280 人", 280)):
        rows = people(count)
        # 增量阶段制造一条已有人员信息变化，验证不覆盖永久档案
        if count == 280:
            rows[0][4] = "院士"
        data = xlsx(rows)
        up = c.post("/api/imports", data={"conference_id": cid},
                    files={"file": (f"P2_{count}人名单.xlsx", data,
                                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}).json()
        batch = up["batch_id"]
        mapping = {"name": "姓名", "phone": "手机号", "org": "单位", "dept": "部门", "title": "职称",
                   "position": "职务", "province": "省份"}
        pre = c.post(f"/api/imports/{batch}/preview",
                     json={"sheet": "参会名单", "header_row": 1, "mapping": mapping}).json()
        commit = c.post(f"/api/imports/{batch}/commit",
                        json={"sheet": "参会名单", "header_row": 1, "mapping": mapping,
                              "rows": pre["rows"], **audit}).json()
        participants = c.get(f"/api/conferences/{cid}/participants").json()["items"]
        active = [p for p in participants if not p["is_void"]]
        custom = next((p for p in active if p["name"] == "测试专家001"), {})
        step = {
            "label": label, "file": f"P2_{count}人名单.xlsx", "batch_id": batch,
            "preview_summary": pre["summary"], "commit_summary": commit["summary"],
            "participants_after": len(active),
            "expert_001_title_after": (c.get(f"/api/experts/{custom['expert_id']}").json().get("title")
                                       if custom.get("expert_id") else None),
            "review_rows": commit["summary"].get("needs_review", 0),
            "restore_point": (commit.get("restore_point") or {}).get("path"),
        }
        results["steps"].append(step)
        # 保存原始文件副本，便于复核
        (ROOT / "docs" / f"P2_{count}人名单.xlsx").write_bytes(data)

    results["ok"] = (results["steps"][0]["participants_after"] == 200
                     and results["steps"][1]["participants_after"] == 280
                     and results["steps"][1]["commit_summary"]["added"] == 80)
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if results["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
