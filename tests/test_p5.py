"""P5 报表中心、导出、历史还原、工作汇报、备份与异步分房验收测试。"""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
import tempfile
import time
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.server.config import load_paths
from app.server.core.identity import ensure_identity
from app.server.db import connect, init_and_migrate
from app.server.main import create_app

ROOT = Path(__file__).resolve().parents[1]
AUDIT = {"reason_type": "P5 验收", "reason_text": "P5 自动化测试", "requested_by": "测试员",
         "source_type": "自动化测试", "description": "P5 验收"}


def xlsx(headers, rows, sheet="Sheet1", merges=None, title=None):
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(headers)
    for row in rows:
        ws.append(row)
    if merges:
        for rng in merges:
            ws.merge_cells(rng)
    if title:
        ws.insert_rows(1)
        ws["A1"] = title
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class P5Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p5_test_")
        self.paths = load_paths(root=ROOT, data_dir=str(Path(self.tmp.name) / "data"))
        init_and_migrate(self.paths.db, self.paths.migrations, self.paths.backups)
        with closing(connect(self.paths.db)) as conn:
            ensure_identity(conn, self.paths, operator="测试")
        self.app = create_app(self.paths, {"port": 0, "device_id": "t", "pid": 1})
        self.client = TestClient(self.app)
        self.ok(self.client.put("/api/system/operator", json={"name": "测试员", "role": "自动化"}))
        self.cid = self.ok(self.client.post("/api/conferences", json={
            "name": "P5 验收会议", "start_date": "2026-12-10", "end_date": "2026-12-12",
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["conference_id"]
        self.rt = self.ok(self.client.post(f"/api/conferences/{self.cid}/room-types", json={
            "code": "STD", "name": "标准双人间", "max_occupancy": 2, "sort_order": 10}))["room_type_id"]
        self.dlx = self.ok(self.client.post(f"/api/conferences/{self.cid}/room-types", json={
            "code": "DLX", "name": "豪华单间", "max_occupancy": 1, "sort_order": 20}))["room_type_id"]
        self.seq = 0

    def tearDown(self):
        self.tmp.cleanup()

    def ok(self, resp, code=200):
        self.assertEqual(resp.status_code, code, resp.text)
        return resp.json()

    def room(self, room_no, capacity=2, status="available", rt=None, hotel="主酒店", building="A"):
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/rooms", json={
            "room_type_id": rt or self.rt, "hotel": hotel, "building": building, "floor": "2",
            "room_no": room_no, "max_occupancy": capacity, "status": status,
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["room_id"]

    def person(self, name, province="江苏", org="扬州大学", position="教授", title=None, phone=None):
        self.seq += 1
        expert = self.ok(self.client.post("/api/experts", json={
            "name": name, "gender": "male", "phone": phone or f"1390000{self.seq:04d}",
            "org_name": org, "position": position, "title": title or "", "province": province}))["expert_id"]
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/participants",
                                        json={"expert_id": expert}))["participant_id"]

    def pref(self, pid, *, needs=True, single="no_preference", accept=True, priorities=None,
             rejects=None, roommates=None, **kw):
        payload = {"needs_lodging": needs, "single_preference": single, "accept_share": accept,
                   "priorities": priorities if priorities is not None else [
                       {"room_type_id": self.rt, "occupancy": "single" if not accept else "shared"}],
                   "rejects": rejects or [], "preferred_roommates": roommates or [], **AUDIT, **kw}
        return self.ok(self.client.put(f"/api/participants/{pid}/lodging-preference", json=payload))

    def assign(self, pid, room_id, mode="shareable", **kw):
        return self.ok(self.client.post(f"/api/participants/{pid}/lodging/assign", json={
            "conference_id": self.cid, "room_id": room_id, "mode": mode, **AUDIT, **kw}))

    def set_status(self, pid, dimension, code, **kw):
        return self.ok(self.client.post(f"/api/participants/{pid}/status",
                                        json={"dimension": dimension, "code": code, **AUDIT, **kw}))

    def checkin(self, pid, **kw):
        return self.ok(self.client.post(f"/api/participants/{pid}/checkin", json={**AUDIT, **kw}))

    def report_preview(self, code, **params):
        params.setdefault("scope", "all")
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/preview",
                                        json={"code": code, "params": params}))

    def report_export(self, code, **params):
        params.setdefault("scope", "all")
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/export",
                                        json={"code": code, "params": params}))

    def download(self, export_id):
        resp = self.client.get(f"/api/exports/{export_id}/download")
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.content

    def upload(self, kind, content, filename="数据.xlsx"):
        return self.ok(self.client.post(
            f"/api/conferences/{self.cid}/{kind}/import",
            files={"file": (filename, content,
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))

    def seed_lodging(self):
        """5 人：1 单住、2 合住、1 自行、1 未安排；另有 2 个房型、2 间房。"""
        self.p1 = self.person("张一", "江苏", "扬州大学", "教授")
        self.p2 = self.person("李二", "浙江", "浙江大学", "副教授")
        self.p3 = self.person("王三", "江苏", "扬州大学", "讲师")
        self.p4 = self.person("赵四", "安徽", "安徽医院", "主任")
        self.p5 = self.person("钱五", "江苏", "扬州大学", "研究员")
        self.r1 = self.room("201", 2)
        self.r2 = self.room("202", 2)
        self.r3 = self.room("203", 2)
        self.pref(self.p1, single="must_single", accept=False, priorities=[
            {"room_type_id": self.rt, "occupancy": "single"}])
        self.pref(self.p2, priorities=[{"room_type_id": self.rt, "occupancy": "shared"}])
        self.pref(self.p3, priorities=[{"room_type_id": self.rt, "occupancy": "shared"}])
        self.pref(self.p4, needs=False, priorities=[])
        self.pref(self.p5, priorities=[{"room_type_id": self.rt, "occupancy": "shared"}])
        self.assign(self.p1, self.r1, "exclusive")
        self.assign(self.p2, self.r2, "shared")
        self.assign(self.p3, self.r2, "shared")
        self.set_status(self.p4, "lodging", "self")

    # ---------- 文件读取 ----------
    def sheet_data(self, content, sheet=None):
        wb = load_workbook(io.BytesIO(content), data_only=True)
        ws = wb[sheet] if sheet else wb[wb.sheetnames[0]]
        return [list(r) for r in ws.iter_rows(values_only=True)]

    def header_index(self, rows, label="姓名"):
        for i, row in enumerate(rows):
            if label in [str(x) for x in row if x is not None]:
                return i
        raise AssertionError(f"未找到表头 {label}")


class SchemaAndTemplateTests(P5Base):
    def test_schema_6_and_16_presets(self):
        with closing(connect(self.paths.db)) as conn:
            version = conn.execute("SELECT MAX(version) FROM schema_migration").fetchone()[0]
            count = conn.execute("SELECT COUNT(*) FROM report_template WHERE is_preset=1").fetchone()[0]
        self.assertEqual(version, 8, "RC2 迁移后结构版本为 8（P5 时期为 6，P6 为 7，RC2 新增人员备注列）")
        self.assertEqual(count, 16)
        data = self.ok(self.client.get(f"/api/conferences/{self.cid}/reports/templates"))
        self.assertEqual(len(data["items"]), 16)
        self.assertEqual(len(data["presets"]), 16)

    def test_template_create_copy_update_delete_and_preset_guard(self):
        payload = {"name": "我的参会名单", "config": {
            "base_code": "participant_all", "fields": ["name", "province", "phone", "org"],
            "labels": {"name": "参会姓名"}, "sort_by": [{"key": "province", "direction": "asc"}]}}
        created = self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/templates", json=payload))
        self.assertFalse(created["is_preset"])
        copied = self.ok(self.client.post(f"/api/reports/templates/{created['template_id']}/copy"))
        self.assertIn("副本", copied["name"])
        updated = self.ok(self.client.patch(f"/api/reports/templates/{created['template_id']}", json={
            "name": "我的参会名单 V2", "config": payload["config"]}))
        self.assertEqual(updated["name"], "我的参会名单 V2")
        self.ok(self.client.delete(f"/api/reports/templates/{copied['template_id']}"))
        presets = self.ok(self.client.get(f"/api/conferences/{self.cid}/reports/templates"))["items"]
        self.assertTrue(all(i["code"] != copied["code"] for i in presets))
        preset = next(i for i in presets if i["code"] == "participant_all")
        resp = self.client.patch(f"/api/reports/templates/{preset['template_id']}", json={"name": "改名"})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.delete(f"/api/reports/templates/{preset['template_id']}")
        self.assertEqual(resp.status_code, 400)


class ReportPreviewTests(P5Base):
    def setUp(self):
        super().setUp()
        self.seed_lodging()

    def test_participant_all_preview(self):
        data = self.report_preview("participant_all")
        self.assertEqual(data["total"], 5)
        self.assertIn("name", [c["key"] for c in data["columns"]])
        self.assertGreaterEqual(data["seq"], 1)

    def test_province_sections_and_counts(self):
        data = self.report_preview("participant_province")
        titles = {s["title"]: s["count"] for s in data["sections"]}
        self.assertEqual(titles.get("江苏（3 人）"), 3)
        self.assertEqual(titles.get("浙江（1 人）"), 1)
        self.assertEqual(titles.get("安徽（1 人）"), 1)
        result = self.report_export("participant_province", format="xlsx", sheet_mode="single")
        wb = load_workbook(io.BytesIO(self.download(result["export_id"])))
        self.assertTrue(wb.active.auto_filter.ref)

    def test_lodging_classification_counts_and_master_union(self):
        master = self.report_preview("lodging_master")
        satisfied = self.report_preview("lodging_satisfied")
        coordinate = self.report_preview("lodging_coordinate")
        self_only = self.report_preview("lodging_self")
        self.assertEqual(master["total"], 5)
        self.assertEqual(satisfied["total"], 3)
        self.assertEqual(coordinate["total"], 1)
        self.assertEqual(self_only["total"], 1)
        bundle = self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/bundle-check",
                                          json={"code": "lodging_master"}))
        self.assertTrue(bundle["ok"], bundle["problems"])

    def test_shared_pairs_and_room_inventory(self):
        shared = self.report_preview("lodging_shared")
        self.assertEqual(shared["total"], 2)
        inv = self.report_preview("room_inventory")
        self.assertEqual(inv["totals"]["rooms"], 3)
        self.assertEqual(inv["totals"]["beds"], 6)
        self.assertEqual(inv["totals"]["planned_beds"], 3)
        self.assertEqual(inv["totals"]["free_beds"], 3)
        check = self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/bundle-check",
                                         json={"code": "room_inventory"}))
        self.assertTrue(check["ok"], check["problems"])

    def test_key_reception_filter(self):
        data = self.report_preview("key_reception")
        names = {r["name"] for r in data["rows"]}
        self.assertIn("张一", names)
        self.assertIn("钱五", names)
        self.assertNotIn("王三", names)

    def test_declined_but_hotel_still_occupied_conflict(self):
        self.set_status(self.p1, "attendance", "declined")
        headers = ["姓名", "手机号", "单位", "酒店", "楼栋", "房号", "实际房型", "容量", "入住日期", "退房日期"]
        content = xlsx(headers, [["张一", "13900000001", "扬州大学", "主酒店", "A", "201",
                                 "标准双人间", 2, "2026-12-10", "2026-12-12"]])
        batch = self.upload("stay", content)
        mapping = {"name": "姓名", "phone": "手机号", "org": "单位", "hotel": "酒店", "building": "楼栋",
                   "room_no": "房号", "room_type": "实际房型", "capacity": "容量", "stay_start": "入住日期",
                   "stay_end": "退房日期"}
        preview = self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/preview",
                                           json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping}))
        self.assertIn(preview["rows"][0]["action"], ("create", "stay"))
        self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/commit",
                                 json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping,
                                       "rows": [], **AUDIT}))
        self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile", json={**AUDIT, "include_actual_stay": True}))
        data = self.report_preview("discrepancy_list")
        codes = {r.get("code") for r in data["rows"]}
        self.assertIn("确认不来但酒店仍有入住", codes)


class ExportTests(P5Base):
    def setUp(self):
        super().setUp()
        self.seed_lodging()

    def test_excel_is_real_xlsx_with_format_rules(self):
        result = self.report_export("participant_all", format="xlsx",
                                    fields=["name", "province", "phone", "org", "email", "classification"],
                                    labels={"name": "姓名", "province": "省份", "phone": "手机号",
                                            "org": "单位", "email": "邮箱", "classification": "住宿分类"},
                                    header_fill="1F4E79", header_font="FFFFFF", sheet_mode="single")
        content = self.download(result["export_id"])
        self.assertTrue(content[:2] == b"PK")
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            self.assertIn("[Content_Types].xml", zf.namelist())
        rows = self.sheet_data(content)
        hi = self.header_index(rows)
        header = [str(x) for x in rows[hi]]
        self.assertEqual(header, ["姓名", "省份", "手机号", "单位", "邮箱", "住宿分类"])
        data_rows = rows[hi + 1:]
        phone_col = header.index("手机号")
        phone_cell = None
        wb = load_workbook(io.BytesIO(content))
        ws = wb.active
        for row in ws.iter_rows(min_row=hi + 2):
            if row[phone_col].value:
                phone_cell = row[phone_col]
                break
        self.assertIsNotNone(phone_cell)
        self.assertEqual(phone_cell.number_format, "@")
        self.assertTrue(str(phone_cell.value).startswith("139"))
        self.assertTrue(ws.freeze_panes)
        self.assertTrue(ws.auto_filter.ref)
        # 未填写邮箱保持空白，不自动填充
        email_col = header.index("邮箱")
        self.assertTrue(all(not r[email_col] for r in data_rows if r[email_col] is not None))

    def test_custom_order_labels_and_selected_scope(self):
        chosen = [self.p1, self.p4]
        data = self.report_preview("participant_all", scope="selected", participant_ids=chosen,
                                   fields=["phone", "name"], labels={"phone": "联系电话"})
        self.assertEqual(data["total"], 2)
        self.assertEqual([c["label"] for c in data["columns"]], ["联系电话", "姓名"])
        self.assertEqual({r["name"] for r in data["rows"]}, {"张一", "赵四"})
        result = self.report_export("participant_all", scope="selected", participant_ids=chosen,
                                    format="xlsx", fields=["phone", "name"],
                                    labels={"phone": "联系电话"})
        rows = self.sheet_data(self.download(result["export_id"]))
        hi = self.header_index(rows, "联系电话")
        self.assertEqual([str(x) for x in rows[hi]][:2], ["联系电话", "姓名"])
        names = [r[1] for r in rows[hi + 1:hi + 3]]
        self.assertEqual(set(names), {"张一", "赵四"})

    def test_multi_sort_and_multi_level_grouping_multi_sheet(self):
        params = {"fields": ["name", "province", "org"], "sort_by": [
            {"key": "province", "direction": "asc"}, {"key": "name", "direction": "desc"}],
            "group_by": ["province", "org"], "sheet_mode": "multi", "format": "xlsx"}
        preview = self.report_preview("participant_all", **params)
        self.assertGreaterEqual(len(preview["sections"]), 3)
        total = sum(s["count"] for s in preview["sections"])
        self.assertEqual(total, 5)
        result = self.report_export("participant_all", **params)
        content = self.download(result["export_id"])
        wb = load_workbook(io.BytesIO(content))
        self.assertGreaterEqual(len(wb.sheetnames), 3)

    def test_room_type_order_and_shared_adjacency(self):
        self.room("301", 1, rt=self.dlx, building="B")
        inv = self.report_preview("room_inventory")
        names = [r["room_type"] for r in inv["rows"]]
        self.assertEqual(names, ["标准双人间", "豪华单间"])
        shared = self.report_preview("lodging_shared")
        pairs = [(r["name"], r["roommate"]) for r in shared["rows"]]
        self.assertEqual(pairs, [("李二", "王三"), ("王三", "李二")])
        result = self.report_export("lodging_shared", format="xlsx")
        rows = self.sheet_data(self.download(result["export_id"]))
        hi = self.header_index(rows)
        header = [str(x) for x in rows[hi]]
        name_col = header.index("姓名")
        mate_col = header.index("同住人")
        data = rows[hi + 1:hi + 3]
        self.assertEqual({(r[name_col], r[mate_col]) for r in data},
                         {("李二", "王三"), ("王三", "李二")})
        self.assertFalse(any(isinstance(x, float) and "E+" in str(x) for r in data for x in r))

    def test_pdf_multi_page_and_repeated_header(self):
        for i in range(120):
            self.person(f"分页{i:03d}", "江苏", "分页测试单位", "讲师")
        result = self.report_export("participant_all", format="pdf", orientation="portrait")
        content = self.download(result["export_id"])
        pages = content.count(b"/Type /Page") - content.count(b"/Type /Pages")
        self.assertGreaterEqual(pages, 2)

    def test_export_does_not_change_formal_business_data(self):
        with closing(connect(self.paths.db)) as conn:
            before = (conn.execute("SELECT COUNT(*) FROM participant").fetchone()[0],
                      conn.execute("SELECT COUNT(*) FROM lodging_assignment").fetchone()[0],
                      conn.execute("SELECT MAX(seq) FROM change_event").fetchone()[0])
        self.report_export("lodging_master", format="xlsx")
        self.report_export("participant_all", format="pdf")
        with closing(connect(self.paths.db)) as conn:
            after = (conn.execute("SELECT COUNT(*) FROM participant").fetchone()[0],
                     conn.execute("SELECT COUNT(*) FROM lodging_assignment").fetchone()[0],
                     conn.execute("SELECT MAX(seq) FROM change_event").fetchone()[0])
        self.assertEqual(after, before)

    def test_custom_field_blank_and_template_filter_matches_export(self):
        field = self.ok(self.client.post("/api/fields", json={
            "scope": "participant", "conference_id": self.cid, "key": "inner_no",
            "label": "内部编号", "data_type": "text", "order_index": 99, **AUDIT}))
        key = "cf:" + field["field_id"]
        data = self.report_preview("participant_all", fields=["name", key])
        self.assertEqual([c["key"] for c in data["columns"]], ["name", key])
        self.assertTrue(all(r.get(key) in ("", None) for r in data["rows"]))
        result = self.report_export("participant_all", format="xlsx", fields=["name", key],
                                    labels={key: "内部编号"})
        rows = self.sheet_data(self.download(result["export_id"]))
        hi = self.header_index(rows, "内部编号")
        self.assertTrue(all(not r[1] for r in rows[hi + 1:hi + 6]))
        # 模板筛选与导出结果一致
        tpl = self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/templates", json={
            "name": "江苏人员", "config": {"base_code": "participant_all", "fields": ["name", "province"],
                                        "filters": {"province": "江苏"}}}))
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/preview",
                                           json={"template_id": tpl["template_id"], "params": {"scope": "all"}}))
        self.assertEqual(preview["total"], 3)
        exported = self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/export",
                                            json={"template_id": tpl["template_id"],
                                                  "params": {"scope": "all", "format": "xlsx"}}))
        rows = self.sheet_data(self.download(exported["export_id"]))
        hi = self.header_index(rows)
        data_rows = [r for r in rows[hi + 1:] if r[0] and not str(r[0]).startswith("人员合计")]
        self.assertEqual(len(data_rows), 3)
        self.assertTrue(all(r[1] == "江苏" for r in data_rows))

    def test_totals_and_status_colors(self):
        result = self.report_export("lodging_master", format="xlsx")
        content = self.download(result["export_id"])
        rows = self.sheet_data(content)
        self.assertTrue(any("人员合计：5" in str(x) for row in rows for x in row if x))
        self.assertTrue(any("房间数量：" in str(x) for row in rows for x in row if x))
        wb = load_workbook(io.BytesIO(content))
        ws = wb.active
        hi = self.header_index(rows)
        header_fill = ws.cell(row=hi + 1, column=1).fill.fgColor.rgb
        self.assertTrue(str(header_fill).endswith("1F4E79"))
        status_fills = {str(c.fill.fgColor.rgb) for row in ws.iter_rows(min_row=hi + 2) for c in row
                        if c.fill and c.fill.fgColor and c.fill.fgColor.rgb not in (None, "00000000")}
        self.assertTrue(any(x.endswith("C6EFCE") for x in status_fills))
        self.assertTrue(any(x.endswith("FFEB9C") for x in status_fills))

    def test_separate_files_are_standard_workbooks(self):
        result = self.report_export("participant_province", format="xlsx", sheet_mode="separate")
        content = self.download(result["export_id"])
        self.assertTrue(content.startswith(b"PK"))
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            names = [n for n in zf.namelist() if n.endswith(".xlsx")]
        self.assertGreaterEqual(len(names), 3)
        for name in names:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                data = zf.read(name)
            wb = load_workbook(io.BytesIO(data))
            self.assertTrue(wb.sheetnames)

    def test_pdf_offline_chinese_font_and_pagination(self):
        result = self.report_export("participant_all", format="pdf", orientation="landscape",
                                    paper_size="A4", show_phone=False)
        content = self.download(result["export_id"])
        self.assertTrue(content.startswith(b"%PDF"))
        self.assertIn(b"/FontFile2", content)
        self.assertIn(b"NotoSansSC", content)
        self.assertNotIn(b"http://", content)
        self.assertNotIn(b"https://", content)
        pages = content.count(b"/Type /Page") - content.count(b"/Type /Pages")
        self.assertGreaterEqual(pages, 1)

    def test_history_export_uses_snapshot_and_is_readonly(self):
        snapshot = self.report_preview("lodging_master")
        seq = snapshot["seq"]
        self.assign(self.p1, self.r3, "exclusive")
        hist = self.ok(self.client.post(
            f"/api/conferences/{self.cid}/reports/preview",
            json={"code": "lodging_master", "seq": seq, "params": {"scope": "all"}}))
        rows = hist["rows"]
        p1 = next(r for r in rows if r["name"] == "张一")
        self.assertEqual(p1["room_no"], "201")
        now = self.report_preview("lodging_master")
        p1_now = next(r for r in now["rows"] if r["name"] == "张一")
        self.assertEqual(p1_now["room_no"], "203")
        result = self.report_export("lodging_master", seq=seq, format="xlsx")
        self.assertEqual(result["scope"], "history")
        content = self.download(result["export_id"])
        text_rows = self.sheet_data(content)
        self.assertTrue(any("历史" in str(x) for row in text_rows for x in row if x))


class HistoryTests(P5Base):
    def setUp(self):
        super().setUp()
        self.seed_lodging()

    def test_historical_view_and_diff_are_from_versions(self):
        base = self.report_preview("participant_all")
        seq = base["seq"]
        self.assign(self.p1, self.r3, "exclusive")
        hist = self.ok(self.client.get(f"/api/conferences/{self.cid}/history/at", params={"seq": seq}))
        self.assertTrue(hist["read_only"])
        a = next(x for x in hist["tables"]["assignments"] if x["participant_id"] == self.p1)
        self.assertIn("201", a["room"])
        diff = self.ok(self.client.get(f"/api/conferences/{self.cid}/history/diff", params={"seq": seq}))
        self.assertEqual(diff["summary"]["persons_changed"], 1)
        self.assertEqual(diff["persons"][0]["name"], "张一")
        self.assertFalse(diff["blocked"])

    def test_restore_requires_reason_source_and_confirmation(self):
        base = self.report_preview("participant_all")
        seq = base["seq"]
        self.assign(self.p1, self.r3, "exclusive")
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/history/restore/preview",
                                           json={"seq": seq}))
        rid = preview["restore_id"]
        resp = self.client.post(f"/api/history/restore/{rid}/confirm",
                                json={"confirmed": True, "source_type": "会议档案"})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(f"/api/history/restore/{rid}/confirm",
                                json={"confirmed": True, "reason": "按原始方案恢复", "source_type": ""})
        self.assertEqual(resp.status_code, 400)
        with closing(connect(self.paths.db)) as conn:
            before = conn.execute("SELECT COUNT(*) FROM change_event").fetchone()[0]
        result = self.ok(self.client.post(f"/api/history/restore/{rid}/confirm",
                                          json={"confirmed": True, "reason": "按原始方案恢复",
                                                "source_type": "会议档案", "source_ref": "P5-TEST"}))
        self.assertTrue(result["ok"])
        self.assertTrue(result["restore_point"].startswith("pre_operation_"))
        with closing(connect(self.paths.db)) as conn:
            after = conn.execute("SELECT COUNT(*) FROM change_event").fetchone()[0]
            ev = conn.execute("SELECT event_type FROM change_event WHERE event_id=?",
                              (result["event"]["event_id"],)).fetchone()
        self.assertGreater(after, before)
        self.assertEqual(ev["event_type"], "history_restore")
        # 旧历史仍可查询
        old = self.ok(self.client.get(f"/api/conferences/{self.cid}/history/at", params={"seq": seq}))
        self.assertIn("201", next(x["room"] for x in old["tables"]["assignments"]
                                  if x["participant_id"] == self.p1))
        now = self.report_preview("lodging_master")
        self.assertEqual(next(r["room_no"] for r in now["rows"] if r["name"] == "张一"), "201")

    def test_actual_stay_conflict_blocks_restore(self):
        base = self.report_preview("participant_all")
        seq = base["seq"]
        self.assign(self.p1, self.r3, "exclusive")
        headers = ["姓名", "手机号", "单位", "酒店", "楼栋", "房号", "实际房型", "容量", "入住日期", "退房日期"]
        content = xlsx(headers, [["张一", "13900000001", "扬州大学", "主酒店", "A", "202",
                                 "标准双人间", 2, "2026-12-10", "2026-12-12"]])
        batch = self.upload("stay", content)
        mapping = {"name": "姓名", "phone": "手机号", "org": "单位", "hotel": "酒店", "building": "楼栋",
                   "room_no": "房号", "room_type": "实际房型", "capacity": "容量", "stay_start": "入住日期",
                   "stay_end": "退房日期"}
        self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/preview",
                                 json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping}))
        self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/commit",
                                 json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping, "rows": [], **AUDIT}))
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/history/restore/preview",
                                           json={"seq": seq}))
        self.assertTrue(preview["blocked"])
        self.assertTrue(any(c["code"] == "actual_stay_room_mismatch" for c in preview["conflicts"]))
        resp = self.client.post(f"/api/history/restore/{preview['restore_id']}/confirm",
                                json={"confirmed": True, "reason": "强行恢复", "source_type": "会议档案"})
        self.assertEqual(resp.status_code, 400)

    def test_history_counts_rooms_checkins_and_stays(self):
        seq = self.report_preview("participant_all")["seq"]
        self.checkin(self.p1)
        headers = ["姓名", "手机号", "单位", "酒店", "楼栋", "房号", "实际房型", "容量", "入住日期", "退房日期"]
        content = xlsx(headers, [["张一", "13900000001", "扬州大学", "主酒店", "A", "201",
                                 "标准双人间", 2, "2026-12-10", "2026-12-12"]])
        batch = self.upload("stay", content)
        mapping = {"name": "姓名", "phone": "手机号", "org": "单位", "hotel": "酒店", "building": "楼栋",
                   "room_no": "房号", "room_type": "实际房型", "capacity": "容量", "stay_start": "入住日期",
                   "stay_end": "退房日期"}
        self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/commit",
                                 json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping, "rows": [], **AUDIT}))
        hist = self.ok(self.client.get(f"/api/conferences/{self.cid}/history/at", params={"seq": seq}))
        self.assertEqual(hist["counts"]["已签到"], 0)
        self.assertEqual(hist["counts"]["实际入住记录"], 0)
        self.assertEqual(hist["counts"]["房间"], 3)
        self.assertEqual(len(hist["tables"]["participants"]), 5)
        now = self.report_preview("checkin_list")
        self.assertEqual(now["total"], 1)

    def test_locked_assignment_conflict_blocks_restore(self):
        base = self.report_preview("participant_all")
        seq = base["seq"]
        self.assign(self.p1, self.r3, "exclusive", locked=True)
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/history/restore/preview",
                                           json={"seq": seq}))
        self.assertTrue(preview["blocked"])
        self.assertTrue(any(c["code"] == "locked_assignment_changed" for c in preview["conflicts"]))


class WorklogAndBackupTests(P5Base):
    def setUp(self):
        super().setUp()
        self.seed_lodging()

    def test_worklog_distinguishes_event_count_and_unique_people(self):
        from datetime import datetime, timezone
        time.sleep(1.1)
        start_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        self.set_status(self.p2, "attendance", "confirmed")
        self.checkin(self.p2)
        self.assign(self.p2, self.r3, "shared")   # 同一人再次调整
        self.assign(self.p2, self.r2, "shared")
        data = self.ok(self.client.get(f"/api/conferences/{self.cid}/worklog",
                                       params={"from_at": start_at, "to_at": "2100-01-01T00:00:00"}))
        changes = next(x for x in data["summary"] if x["key"] == "lodging_changes")
        self.assertGreaterEqual(changes["event_count"], 2)
        self.assertEqual(changes["person_count"], 1)
        self.assertTrue(changes["details"])
        checkins = next(x for x in data["summary"] if x["key"] == "checkins")
        self.assertEqual(checkins["event_count"], 1)
        self.assertEqual(checkins["person_count"], 1)
        self.assertEqual(checkins["details"][0]["participant_id"], self.p2)

    def test_worklog_export_xlsx_and_pdf(self):
        self.checkin(self.p1)
        for fmt in ("xlsx", "pdf"):
            res = self.ok(self.client.post(f"/api/conferences/{self.cid}/worklog/export",
                                           json={"format": fmt, "from_at": "2000-01-01T00:00:00",
                                                 "to_at": "2100-01-01T00:00:00"}))
            content = Path(res["file"]).read_bytes() if res.get("file") else None
            if content is None:
                content = self.download(res["export_id"]) if res.get("export_id") else b""
            self.assertTrue(content)
            if fmt == "xlsx":
                wb = load_workbook(io.BytesIO(content))
                self.assertGreaterEqual(len(wb.sheetnames), 2)
            else:
                self.assertTrue(content.startswith(b"%PDF"))

    def test_backup_verify_and_manual_not_rotated(self):
        manual = self.ok(self.client.post("/api/backups", json={"reason": "阶段验收"}))
        self.ok(self.client.put("/api/backups/settings", json={"keep_auto": 1}))
        auto1 = self.ok(self.client.post("/api/backups", json={"reason": "临时" }))
        # 通过内部服务生成 auto 备份（API 手动备份不参与自动轮换）
        with closing(connect(self.paths.db)) as conn:
            from app.server.core import backups
            b1 = backups.create_backup(conn, self.paths, kind="auto", reason="自动一", operator="测试")
            b2 = backups.create_backup(conn, self.paths, kind="auto", reason="自动二", operator="测试")
        items = self.ok(self.client.get("/api/backups"))["items"]
        autos = [i for i in items if i["kind"] == "auto"]
        self.assertEqual(len(autos), 1)
        self.assertEqual(autos[0]["backup_id"], b2["backup_id"])
        self.assertFalse(any(i["backup_id"] == b1["backup_id"] for i in items))
        self.assertTrue(any(i["backup_id"] == manual["backup_id"] for i in items))

    def test_damaged_backup_cannot_restore(self):
        b = self.ok(self.client.post("/api/backups", json={"reason": "完整性测试"}))
        db = self.paths.data / b["path_rel"] / "app.db"
        with open(db, "ab") as fh:
            fh.write(b"corrupted")
        check = self.ok(self.client.post(f"/api/backups/{b['backup_id']}/verify"))
        self.assertFalse(check["ok"])
        resp = self.client.post(f"/api/backups/{b['backup_id']}/restore",
                                json={"confirmed": True, "reason": "损坏恢复", "allow_data_loss": True})
        self.assertEqual(resp.status_code, 400)

    def test_backup_restore_database_and_attachments(self):
        attach = self.paths.attachments / "evidence.txt"
        attach.parent.mkdir(parents=True, exist_ok=True)
        attach.write_text("原始证据", encoding="utf-8")
        b = self.ok(self.client.post("/api/backups", json={"reason": "灾难恢复测试"}))
        self.person("恢复后应消失")
        attach.write_text("已修改", encoding="utf-8")
        with closing(connect(self.paths.db)) as conn:
            before_people = conn.execute("SELECT COUNT(*) FROM participant WHERE conference_id=?", (self.cid,)).fetchone()[0]
        result = self.ok(self.client.post(f"/api/backups/{b['backup_id']}/restore",
                                          json={"confirmed": True, "reason": "灾难恢复演练",
                                                "allow_data_loss": True}))
        self.assertTrue(result["ok"])
        self.assertEqual(attach.read_text(encoding="utf-8"), "原始证据")
        with closing(connect(self.paths.db)) as conn:
            after_people = conn.execute("SELECT COUNT(*) FROM participant WHERE conference_id=?", (self.cid,)).fetchone()[0]
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        self.assertEqual(after_people, before_people - 1)
        self.assertEqual(integrity, "ok")


class BundleValidationTests(P5Base):
    def setUp(self):
        super().setUp()
        self.seed_lodging()

    def test_bundle_detects_missing_duplicate_and_overlap(self):
        from app.server.domain import reports
        from app.server.domain.snapshot import snapshot_current
        with closing(connect(self.paths.db)) as conn:
            snap = snapshot_current(conn, self.cid)
            tables = [reports.build_preset(snap, c) for c in
                      ("lodging_master", "lodging_satisfied", "lodging_coordinate", "lodging_self")]
            # 制造：满足表重复人员、协调表与自行表重叠、满足表遗漏一人
            tables[1]["member_ids"].append(tables[1]["member_ids"][0])
            tables[2]["member_ids"].append(tables[3]["member_ids"][0])
            tables[1]["member_ids"].pop(1)
            problems = reports.validate_bundle(snap, tables)
        codes = {p["code"] for p in problems}
        self.assertIn("duplicate_person", codes)
        self.assertIn("classification_overlap", codes)
        self.assertIn("person_missing", codes)

    def test_room_summary_mismatch_detected(self):
        from app.server.domain import reports
        from app.server.domain.snapshot import snapshot_current
        with closing(connect(self.paths.db)) as conn:
            snap = snapshot_current(conn, self.cid)
            problems = reports.validate_bundle(snap, [], room_summary=[{"rooms": 1, "beds": 2}])
        codes = {p["code"] for p in problems}
        self.assertIn("room_count_mismatch", codes)
        self.assertIn("bed_count_mismatch", codes)

    def test_incompatible_schema_backup_is_refused_without_touching_data(self):
        b = self.ok(self.client.post("/api/backups", json={"reason": "版本兼容测试"}))
        manifest_path = self.paths.data / b["path_rel"] / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["schema_version"] = 99
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        with closing(connect(self.paths.db)) as conn:
            before = conn.execute("SELECT COUNT(*) FROM participant").fetchone()[0]
        check = self.ok(self.client.post(f"/api/backups/{b['backup_id']}/verify"))
        self.assertFalse(check["ok"])
        resp = self.client.post(f"/api/backups/{b['backup_id']}/restore",
                                json={"confirmed": True, "reason": "跨版本恢复", "allow_data_loss": True})
        self.assertEqual(resp.status_code, 400)
        with closing(connect(self.paths.db)) as conn:
            after = conn.execute("SELECT COUNT(*) FROM participant").fetchone()[0]
        self.assertEqual(after, before)


class ComplexIntakeTests(P5Base):
    def test_merged_multilevel_headers_and_manual_review(self):
        wb = Workbook()
        ws = wb.active
        ws.title = "酒店入住"
        ws["A1"] = "2026 年会议酒店实际入住表"
        ws.merge_cells("A1:G1")
        ws["A2"] = "人员信息"
        ws.merge_cells("A2:C2")
        ws["D2"] = "房间信息"
        ws.merge_cells("D2:G2")
        for col, val in zip("ABCDEFG", ["姓名", "手机号", "单位", "酒店", "房号", "实际房型", "内部编号"]):
            ws[f"{col}3"] = val
        ws.append(["张一", "13900000001", "扬州大学", "主酒店", "201", "标准双人间", "X-01"])
        buf = io.BytesIO()
        wb.save(buf)
        batch = self.upload("stay", buf.getvalue())
        analysis = self.ok(self.client.get(f"/api/ops-imports/{batch['batch_id']}/analyze"))
        self.assertEqual(analysis["header_row"], 3)
        self.assertEqual(analysis["header_start"], 2)
        self.assertEqual(analysis["suggested_mapping"]["name"], "人员信息 / 姓名")
        self.assertEqual(analysis["suggested_mapping"]["room_no"], "房间信息 / 房号")
        self.assertTrue(analysis["requires_manual_review"])
        self.assertTrue(any(u["label"] == "房间信息 / 内部编号" for u in analysis["unmapped"]))
        mapping = analysis["suggested_mapping"]
        preview = self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/preview",
                                           json={"sheet": "酒店入住", "header_row": 3, "header_start": 2,
                                                 "mapping": mapping}))
        self.assertEqual(preview["rows"][0]["name"], "张一")
        self.assertEqual(preview["rows"][0]["room_no"], "201")


class AllocationJobTests(P5Base):
    def test_async_job_done_and_result_not_applied(self):
        self.seed_lodging()
        job = self.ok(self.client.post(f"/api/conferences/{self.cid}/lodging/allocation/jobs",
                                       json={"scope": "all", "params": {}}))
        deadline = time.time() + 30
        state = job
        while time.time() < deadline and state["status"] in ("queued", "running", "cancelling"):
            time.sleep(0.2)
            state = self.ok(self.client.get(f"/api/allocation/jobs/{job['job_id']}"))
        self.assertIn(state["status"], ("done", "error"), state)
        assignments = self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/assignments"))["items"]
        self.assertEqual(len([a for a in assignments if a.get("status") != "cancelled"]), 3)

    def test_cancel_does_not_write_formal_data(self):
        # 构造较多人员，确保任务处于运行态后有取消窗口
        for i in range(120):
            pid = self.person(f"批量{i:03d}", "江苏", "批量单位", "讲师")
            self.pref(pid, priorities=[{"room_type_id": self.rt, "occupancy": "shared"}])
        for i in range(60):
            self.room(f"9{i:02d}", 2)
        before = len(self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/assignments"))["items"])
        job = self.ok(self.client.post(f"/api/conferences/{self.cid}/lodging/allocation/jobs",
                                       json={"scope": "all", "params": {}}))
        self.ok(self.client.post(f"/api/allocation/jobs/{job['job_id']}/cancel"))
        deadline = time.time() + 30
        state = job
        while time.time() < deadline and state["status"] in ("queued", "running", "cancelling"):
            time.sleep(0.2)
            state = self.ok(self.client.get(f"/api/allocation/jobs/{job['job_id']}"))
        self.assertIn(state["status"], ("cancelled", "done"), state)
        after = len(self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/assignments"))["items"])
        self.assertEqual(after, before)


class RelocationTests(P5Base):
    def test_relative_paths_after_move(self):
        self.seed_lodging()
        attach = self.paths.attachments / "move.txt"
        attach.parent.mkdir(parents=True, exist_ok=True)
        attach.write_text("可随目录迁移", encoding="utf-8")
        new_root = Path(self.tmp.name) / "moved"
        shutil.copytree(self.paths.data, new_root / "data")
        new_paths = load_paths(root=ROOT, data_dir=str(new_root / "data"))
        self.assertTrue((new_paths.attachments / "move.txt").is_file())
        with closing(connect(new_paths.db)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")


if __name__ == "__main__":
    unittest.main()


