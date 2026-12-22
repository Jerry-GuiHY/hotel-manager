"""V2.0.0-RC2 界面简化与业务调整回归测试。

覆盖本轮改动的业务内核（界面本身由运行截图与验收清单验证）：
- 数据结构升级到 8，人员备注列落库；
- 备注可修改、可搜索、可筛选、可导入，默认不进入对外报表；
- 手动录入三种模式（仅本次会议 / 建立专家档案 / 关联专家档案）与判重；
- 人员总览带出住宿意愿、当前安排与合住人员；
- 实际入住日常业务停用后，核查默认不再产出入住类差异、释放不再以缺少入住记录阻断；
- 现场总览不再统计实际入住，并新增未接电话口径；
- 人工调整住宿后房源统计同步。
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.server.config import load_paths
from app.server.core.identity import ensure_identity
from app.server.db import connect, init_and_migrate
from app.server.main import create_app

ROOT = Path(__file__).resolve().parents[1]
AUDIT = {"reason_type": "RC2 测试", "reason_text": "RC2 自动化测试", "requested_by": "测试员",
         "source_type": "自动化测试", "description": "RC2 回归"}
STAY_FINDING_CODES = {"CHECKED_IN_NO_STAY", "CHECKED_IN_SELF", "STAY_NO_CHECKIN", "DECLINED_BUT_STAY",
                      "NOT_CHECKED_IN_NO_STAY", "STAY_ROOM_TYPE_MISMATCH", "STAY_UNREGISTERED"}


def xlsx(headers, rows, sheet="Sheet1"):
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class RC2Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="rc2_test_")
        self.paths = load_paths(root=ROOT, data_dir=str(Path(self.tmp.name) / "data"))
        init_and_migrate(self.paths.db, self.paths.migrations, self.paths.backups)
        with closing(connect(self.paths.db)) as conn:
            ensure_identity(conn, self.paths, operator="测试")
        self.app = create_app(self.paths, {"port": 0, "device_id": "t", "pid": 1})
        self.client = TestClient(self.app)
        self.ok(self.client.put("/api/system/operator", json={"name": "测试员", "role": "自动化"}))
        self.cid = self.ok(self.client.post("/api/conferences", json={
            "name": "RC2 会议", "start_date": "2026-12-10", "end_date": "2026-12-12",
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["conference_id"]
        self.std = self.ok(self.client.post(f"/api/conferences/{self.cid}/room-types", json={
            "code": "STD", "name": "普通标间", "max_occupancy": 2}))["room_type_id"]
        self.sgl = self.ok(self.client.post(f"/api/conferences/{self.cid}/room-types", json={
            "code": "SGL", "name": "普通单间", "max_occupancy": 1}))["room_type_id"]
        self.seq = 0

    def tearDown(self):
        self.tmp.cleanup()

    def ok(self, resp, code=200):
        self.assertEqual(resp.status_code, code, resp.text)
        return resp.json()

    def room(self, room_no, capacity=2, rt=None):
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/rooms", json={
            "room_type_id": rt or self.std, "hotel": "主酒店", "building": "A", "room_no": room_no,
            "max_occupancy": capacity, "status": "available",
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["room_id"]

    def person(self, name, phone=None, province="江苏", org="测试大学"):
        self.seq += 1
        expert = self.ok(self.client.post("/api/experts", json={
            "name": name, "gender": "male", "phone": phone or f"1390000{self.seq:04d}",
            "org_name": org, "position": "教授", "province": province}))["expert_id"]
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/participants",
                                        json={"expert_id": expert}))["participant_id"]

    def manual(self, data, expert_mode="none", **kw):
        return self.client.post(f"/api/conferences/{self.cid}/participants", json={
            "manual": True, "expert_mode": expert_mode, "data": data, **AUDIT, **kw})

    def patch(self, pid, changes, **kw):
        return self.client.patch(f"/api/participants/{pid}", json={"changes": changes, **AUDIT, **kw})

    def note(self, pid, text):
        return self.ok(self.patch(pid, {"note": text}))

    def pref(self, pid, **kw):
        payload = {"needs_lodging": True, "single_preference": "no_preference", "accept_share": True,
                   "priorities": [{"room_type_id": self.std, "occupancy": "shared"}], "rejects": [], **AUDIT}
        payload.update(kw)
        return self.ok(self.client.put(f"/api/participants/{pid}/lodging-preference", json=payload))

    def assign(self, pid, room_id, mode="shareable"):
        return self.ok(self.client.post(f"/api/participants/{pid}/lodging/assign", json={
            "conference_id": self.cid, "room_id": room_id, "mode": mode, **AUDIT}))

    def set_status(self, pid, dimension, code):
        return self.ok(self.client.post(f"/api/participants/{pid}/status",
                                        json={"dimension": dimension, "code": code, **AUDIT}))

    def checkin(self, pid):
        return self.ok(self.client.post(f"/api/participants/{pid}/checkin", json={**AUDIT}))

    def overview(self, **params):
        query = {"conference_id": self.cid, **params}
        return self.ok(self.client.get("/api/participants/overview", params=query))

    def stats(self):
        return self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/stats?date=2026-12-10"))

    def stay_records(self, name, phone, room_no="999", attendance="confirmed"):
        """保留的历史入住记录导入通道（RC2 已从界面移除，仅用于兼容与安全约束验证）。"""
        content = xlsx(["姓名", "手机号", "单位", "酒店", "楼栋", "房号", "实际房型", "容量",
                        "入住日期", "退房日期", "合住人员", "来源"],
                       [[name, phone, "测试大学", "主酒店", "A", room_no, "普通标间", 2,
                         "2026-12-10", "2026-12-12", "", "历史数据"]])
        batch = self.ok(self.client.post(f"/api/conferences/{self.cid}/stay/import",
                                         files={"file": ("history.xlsx", content,
                                                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
        mapping = {"name": "姓名", "phone": "手机号", "org": "单位", "hotel": "酒店", "building": "楼栋",
                   "room_no": "房号", "room_type": "实际房型", "capacity": "容量", "stay_start": "入住日期",
                   "stay_end": "退房日期", "roommates": "合住人员", "source": "来源"}
        preview = self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/preview",
                                           json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping}))
        return self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/commit",
                                        json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping,
                                              "rows": preview["rows"], **AUDIT}))


class SchemaAndNoteTests(RC2Base):
    def test_schema_is_8_and_note_column_exists(self):
        with closing(connect(self.paths.db)) as conn:
            ver = conn.execute("SELECT MAX(version) AS v FROM schema_migration").fetchone()["v"]
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(participant)").fetchall()]
        self.assertEqual(ver, 8)
        self.assertIn("note", cols)

    def test_note_is_multiline_traceable_and_searchable(self):
        pid = self.person("张备注")
        text = "需要无障碍房间\n已与酒店确认 A 楼 101，房间带扶手"
        self.note(pid, text)
        row = self.ok(self.client.get(f"/api/participants/{pid}"))
        self.assertEqual(row["note"], text)

        events = self.ok(self.client.get("/api/events", params={"conference_id": self.cid, "limit": 5}))["items"]
        detail = self.ok(self.client.get(f"/api/events/{events[0]['event_id']}"))
        joined = str(detail)
        self.assertIn("需要无障碍房间", joined)
        self.assertIn("RC2 自动化测试", joined)

        self.assertEqual(self.overview(q="无障碍")["total"], 1)
        self.assertEqual(self.overview(q="酒店确认")["total"], 1)

    def test_note_filter_and_blank_default(self):
        a = self.person("甲备注")
        self.person("乙无备注")
        self.note(a, "延迟退房至 14:00")
        rows = self.overview()["items"]
        self.assertEqual(len([r for r in rows if r["note"] == ""]), 1)
        with_note = self.overview(has_note="1")
        self.assertEqual(with_note["total"], 1)
        self.assertEqual(with_note["items"][0]["note"], "延迟退房至 14:00")

    def test_excel_import_carries_note_but_never_pollutes_expert_profile(self):
        content = xlsx(["姓名", "手机号", "单位", "备注"],
                       [["导入甲", "13811110001", "测试大学", "素食；需要靠近电梯"]])
        batch = self.ok(self.client.post("/api/imports", data={"conference_id": self.cid},
                                         files={"file": ("名单.xlsx", content,
                                                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
        mapping = {"name": "姓名", "phone": "手机号", "org": "单位", "note": "备注"}
        preview = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/preview",
                                           json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping}))
        self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/commit",
                                 json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping,
                                       "rows": preview["rows"], **AUDIT}))
        rows = self.overview(q="素食")["items"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["note"], "素食；需要靠近电梯")
        experts = self.ok(self.client.get("/api/experts", params={"q": "导入甲"}))["items"]
        self.assertTrue(all(not e.get("note") for e in experts), "备注不得写入永久专家档案")


class ManualEntryTests(RC2Base):
    def test_three_modes_and_duplicate_guard(self):
        only = self.ok(self.manual({"name": "仅会议", "phone": "13800001111", "province": "江苏"}))
        self.assertIsNone(only["expert_id"])
        dup = self.manual({"name": "仅会议", "phone": "13800001111", "province": "江苏"})
        self.assertEqual(dup.status_code, 400)
        self.assertIn("重复", dup.text)

        created = self.ok(self.manual({"name": "建档案", "phone": "13800002222",
                                       "org_name_snapshot": "新建大学"}, expert_mode="create"))
        self.assertTrue(created["expert_id"])
        experts = self.ok(self.client.get("/api/experts", params={"q": "建档案"}))["items"]
        self.assertEqual(len(experts), 1)

        linked_expert = self.ok(self.client.post("/api/experts", json={
            "name": "关联档案", "gender": "female", "phone": "13800003333", "province": "北京"}))["expert_id"]
        link = self.ok(self.manual({"name": "关联档案", "phone": "13800003333", "province": "北京",
                                    "expert_id": linked_expert}, expert_mode="link"))
        linked_row = self.ok(self.client.get(f"/api/participants/{link['participant_id']}"))
        self.assertEqual(linked_row["expert_id"], linked_expert)

    def test_manual_entry_writes_preference_note_and_custom_org(self):
        pid = self.ok(self.manual({
            "name": "完整录入", "phone": "13800004444", "province": "上海",
            "org_name_snapshot": "扬州大学附属自由填写单位", "position": "副教授",
            "note": "多行备注\n第二行：需靠近会场", "attendance_status": "confirmed",
            "preference": {"needs_lodging": True, "single_preference": "must_single", "accept_share": False,
                           "priorities": [{"room_type_id": self.sgl, "occupancy": "single"}],
                           "preferred_roommates": [], "special_needs": "安静楼层"},
        }))["participant_id"]
        row = self.ok(self.client.get(f"/api/participants/{pid}"))
        self.assertEqual(row["org_name_snapshot"], "扬州大学附属自由填写单位")
        self.assertEqual(row["note"], "多行备注\n第二行：需靠近会场")
        pref = self.ok(self.client.get(f"/api/participants/{pid}/lodging-preference"))["preference"]
        self.assertTrue(pref["needs_lodging"])
        self.assertEqual(pref["single_preference"], "must_single")
        self.assertFalse(pref["accept_share"])
        rows = self.overview()["items"]
        item = [r for r in rows if r["participant_id"] == pid][0]
        self.assertIn("必须单住", item["preference_text"])
        self.assertIn("安静楼层", item["preference_text"])

    def test_manual_entry_requires_name(self):
        resp = self.manual({"phone": "13800005555"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("姓名", resp.text)


class OverviewAndInventoryTests(RC2Base):
    def test_overview_exposes_assignment_and_roommates(self):
        a = self.person("合住甲")
        b = self.person("合住乙")
        room = self.room("301")
        self.pref(a), self.pref(b)
        self.assign(a, room)
        self.assign(b, room)
        rows = {r["participant_id"]: r for r in self.overview()["items"]}
        self.assertEqual(rows[a]["assignment"]["room_no"], "301")
        self.assertEqual(rows[a]["assignment"]["label"], "主酒店 A 301")
        self.assertEqual(rows[a]["roommate_names"], ["合住乙"])
        self.assertEqual(rows[b]["roommate_names"], ["合住甲"])
        self.assertIn("需要住宿", rows[a]["preference_text"])

    def test_manual_room_change_updates_inventory_stats(self):
        pid = self.person("统计甲")
        self.pref(pid)
        before = self.stats()
        self.assign(pid, self.room("302"))
        after = self.stats()
        self.assertEqual(after["occupied_beds"], before["occupied_beds"] + 1)
        self.assertEqual(after["unassigned"], before["unassigned"] - 1)
        self.assertEqual(after["occupied_rooms"], before["occupied_rooms"] + 1)
        self.ok(self.client.post(f"/api/participants/{pid}/lodging/unassign",
                                 json={"conference_id": self.cid, **AUDIT}))
        restored = self.stats()
        self.assertEqual(restored["occupied_beds"], before["occupied_beds"])
        self.assertEqual(restored["unassigned"], before["unassigned"])

    def test_room_without_room_no_is_allowed(self):
        rt = self.ok(self.client.post(f"/api/conferences/{self.cid}/rooms", json={
            "room_type_id": self.std, "hotel": "备用酒店", "max_occupancy": 2,
            "status": "available"}))["room_id"]
        room = self.ok(self.client.get(f"/api/conferences/{self.cid}/rooms"))["items"]
        target = [r for r in room if r["room_id"] == rt][0]
        self.assertIn(target["room_no"], (None, ""))


class RetiredActualStayTests(RC2Base):
    def test_reconcile_skips_actual_stay_findings_by_default(self):
        pid = self.person("历史入住甲", phone="13800006666")
        self.set_status(pid, "attendance", "declined")
        self.stay_records("历史入住甲", "13800006666")
        default = self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile", json={**AUDIT}))
        codes = {d["code"] for d in default["findings"]}
        self.assertFalse(codes & STAY_FINDING_CODES, codes)
        historic = self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile",
                                            json={**AUDIT, "include_actual_stay": True}))
        codes2 = {d["code"] for d in historic["findings"]}
        self.assertIn("DECLINED_BUT_STAY", codes2)
        # 历史入住数据仍保留，安全约束照常可查
        self.assertTrue(self.ok(self.client.get(f"/api/conferences/{self.cid}/stay/records"))["items"])
        discs = self.ok(self.client.get(f"/api/conferences/{self.cid}/discrepancies"))["items"]
        self.assertIn("DECLINED_BUT_STAY", [d["code"] for d in discs])

    def test_release_not_blocked_by_missing_stay_record(self):
        pid = self.person("无入住记录甲")
        room = self.room("401")
        self.pref(pid)
        self.assign(pid, room)
        self.set_status(pid, "attendance", "confirmed")
        self.set_status(pid, "lodging", "self")
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/preview",
                                           json={"participant_ids": [pid]}))
        candidate = preview["candidates"][0]
        self.assertTrue(candidate["eligible"], candidate["messages"])
        self.assertNotIn("stay_unknown", candidate["blockers"])
        self.ok(self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [pid], "reason": "确认外住", "verification": {"verified_no_actual_stay": True},
            **AUDIT}))
        self.assertEqual(self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/assignments",
                                                 params={"date": "2026-12-10"}))["items"], [])

    def test_release_blocks_person_still_staying(self):
        pid = self.person("仍在住甲")
        room = self.room("402")
        self.pref(pid)
        self.assign(pid, room)
        self.set_status(pid, "attendance", "confirmed")
        self.checkin(pid)
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/preview",
                                           json={"participant_ids": [pid]}))
        candidate = preview["candidates"][0]
        self.assertFalse(candidate["eligible"])
        self.assertIn("still_staying", candidate["blockers"])
        resp = self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [pid], "reason": "尝试释放", "verification": {"verified_no_actual_stay": True},
            **AUDIT})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("仍在计划住宿", resp.text)

    def test_onsite_overview_has_no_actual_stay_counters(self):
        a = self.person("现场甲")
        b = self.person("现场乙")
        self.set_status(a, "contact", "no_answer")
        self.set_status(b, "attendance", "declined")
        self.checkin(a)
        ov = self.ok(self.client.get(f"/api/conferences/{self.cid}/onsite/overview"))
        self.assertNotIn("stays", ov["people"])
        self.assertNotIn("stay_without_checkin", ov["people"])
        self.assertNotIn("actual_occupied_rooms", ov["rooms"])
        self.assertEqual(ov["people"]["no_answer"], 1)
        self.assertEqual(ov["people"]["checked_in"], 1)
        self.assertEqual(ov["people"]["declined"], 1)
        drill = self.ok(self.client.get(f"/api/conferences/{self.cid}/onsite/drill",
                                        params={"metric": "no_answer"}))
        self.assertEqual(drill["total"], 1)


class ReportNotePolicyTests(RC2Base):
    def test_note_excluded_by_default_and_included_on_request(self):
        pid = self.person("报表备注甲")
        self.note(pid, "对外不要外传的联系情况")
        templates = self.ok(self.client.get(f"/api/conferences/{self.cid}/reports/templates"))["items"]
        tpl = [t for t in templates if t["code"] == "participant_all"][0]["template_id"]
        fields = ["seq", "name", "org", "province", "position", "phone", "attendance", "lodging_status",
                  "hotel", "room_no", "room_type", "classification", "note"]
        default = self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/preview", json={
            "template_id": tpl, "params": {"scope": "all", "fields": fields}}))
        self.assertNotIn("note", [c["key"] for c in default["columns"]])
        explicit = self.ok(self.client.post(f"/api/conferences/{self.cid}/reports/preview", json={
            "template_id": tpl, "params": {"scope": "all", "fields": fields, "include_note": True}}))
        self.assertIn("note", [c["key"] for c in explicit["columns"]])
        row = [r for r in explicit["rows"] if r["name"] == "报表备注甲"][0]
        self.assertEqual(row["note"], "对外不要外传的联系情况")


if __name__ == "__main__":
    unittest.main()
