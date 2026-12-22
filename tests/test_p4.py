"""P4 现场会务：状态、签到、实际入住、三方核查、释放与任务中心回归测试。"""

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
AUDIT = {"reason_type": "现场会务", "reason_text": "P4 自动化测试", "requested_by": "测试员",
         "source_type": "自动化测试", "description": "P4 回归"}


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


class P4Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p4_test_")
        self.paths = load_paths(root=ROOT, data_dir=str(Path(self.tmp.name) / "data"))
        init_and_migrate(self.paths.db, self.paths.migrations, self.paths.backups)
        with closing(connect(self.paths.db)) as conn:
            ensure_identity(conn, self.paths, operator="测试")
        self.app = create_app(self.paths, {"port": 0, "device_id": "t", "pid": 1})
        self.client = TestClient(self.app)
        self.ok(self.client.put("/api/system/operator", json={"name": "测试员", "role": "自动化"}))
        self.cid = self.ok(self.client.post("/api/conferences", json={
            "name": "P4 会议", "start_date": "2026-12-10", "end_date": "2026-12-12",
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["conference_id"]
        self.rt = self.ok(self.client.post(f"/api/conferences/{self.cid}/room-types", json={
            "code": "STD", "name": "普通标间", "max_occupancy": 2}))["room_type_id"]
        self.seq = 0

    def tearDown(self):
        self.tmp.cleanup()

    def ok(self, resp, code=200):
        self.assertEqual(resp.status_code, code, resp.text)
        return resp.json()

    def room(self, room_no=None, capacity=2, status="available", rt=None):
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/rooms", json={
            "room_type_id": rt or self.rt, "hotel": "主酒店", "building": "A", "floor": "2",
            "room_no": room_no, "max_occupancy": capacity, "status": status,
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["room_id"]

    def person(self, name, gender="male", org="测试大学", phone=None):
        self.seq += 1
        expert = self.ok(self.client.post("/api/experts", json={
            "name": name, "gender": gender, "phone": phone or f"1390000{self.seq:04d}",
            "org_name": org, "position": "教授", "province": "江苏"}))["expert_id"]
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/participants",
                                        json={"expert_id": expert}))["participant_id"]

    def pref(self, pid, **kw):
        payload = {"needs_lodging": True, "single_preference": "no_preference", "accept_share": True,
                   "priorities": [{"room_type_id": self.rt, "occupancy": "shared"}], "rejects": [], **AUDIT}
        payload.update(kw)
        return self.ok(self.client.put(f"/api/participants/{pid}/lodging-preference", json=payload))

    def assign(self, pid, room_id, mode="shareable"):
        return self.ok(self.client.post(f"/api/participants/{pid}/lodging/assign", json={
            "conference_id": self.cid, "room_id": room_id, "mode": mode, **AUDIT}))

    def status(self, pid, dimension, code, **kw):
        return self.client.post(f"/api/participants/{pid}/status",
                                json={"dimension": dimension, "code": code, **AUDIT, **kw})

    def set_status(self, pid, dimension, code, **kw):
        return self.ok(self.status(pid, dimension, code, **kw))

    def checkin(self, pid, **kw):
        return self.ok(self.client.post(f"/api/participants/{pid}/checkin", json={**AUDIT, **kw}))

    def stay_import(self, rows, headers=None):
        headers = headers or ["姓名", "手机号", "单位", "酒店", "楼栋", "房号", "实际房型", "容量",
                              "入住日期", "退房日期", "合住人员", "来源"]
        content = xlsx(headers, rows)
        batch = self.ok(self.client.post(f"/api/conferences/{self.cid}/stay/import",
                                         files={"file": ("入住表.xlsx", content,
                                                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
        mapping = {"name": "姓名", "phone": "手机号", "org": "单位", "hotel": "酒店", "building": "楼栋",
                   "room_no": "房号", "room_type": "实际房型", "capacity": "容量", "stay_start": "入住日期",
                   "stay_end": "退房日期", "roommates": "合住人员", "source": "来源"}
        preview = self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/preview",
                                           json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping}))
        return batch, preview, mapping

    def stay_commit(self, batch, mapping, rows=None):
        return self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/commit",
                                        json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping,
                                              "rows": rows or [], **AUDIT}))

    def assignments(self):
        return self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/assignments"))["items"]

    def overview(self):
        return self.ok(self.client.get(f"/api/conferences/{self.cid}/checkin/overview"))


class StatusDimensionTests(P4Base):
    def test_dimensions_are_independent(self):
        pid = self.person("张三")
        self.set_status(pid, "attendance", "confirmed")
        self.set_status(pid, "contact", "no_answer")
        self.set_status(pid, "lodging", "arranged")
        p = self.ok(self.client.get(f"/api/participants/{pid}"))
        self.assertEqual(p["attendance_status"], "confirmed")
        self.assertEqual(p["contact_status"], "no_answer")
        self.assertEqual(p["lodging_status"], "arranged")
        self.assertEqual(p["checkin_status"], "not_checked_in")

    def test_custom_status_requires_business_semantic(self):
        bad = self.client.post(f"/api/conferences/{self.cid}/statuses", json={
            "dimension": "room", "code": "room_hold", "label": "暂缓"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("语义", bad.text)
        good = self.ok(self.client.post(f"/api/conferences/{self.cid}/statuses", json={
            "dimension": "room", "code": "room_hold", "label": "暂缓",
            "semantic": "room_pending_release", "description": "待核实释放的暂缓状态"}))
        self.assertTrue(good["status"]["is_custom"])
        items = self.ok(self.client.get(f"/api/conferences/{self.cid}/statuses?dimension=room"))["items"]
        self.assertIn("room_hold", [x["code"] for x in items])

    def test_checkin_status_cannot_bypass_checkin_record(self):
        pid = self.person("李四")
        resp = self.status(pid, "checkin", "checked_in")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("签到", resp.text)


class CheckinTests(P4Base):
    def test_checkin_and_revoke_keep_record(self):
        pid = self.person("王五")
        self.set_status(pid, "attendance", "confirmed")
        res = self.checkin(pid)
        self.assertTrue(res["checkin_id"])
        self.assertEqual(self.overview()["checked_in"], 1)
        rev = self.ok(self.client.post(f"/api/checkin/{res['checkin_id']}/revoke",
                                       json={"reason": "误操作", **AUDIT}))
        self.assertTrue(rev["event"]["event_id"])
        records = self.ok(self.client.get(f"/api/conferences/{self.cid}/checkin/records"))["items"]
        self.assertEqual(records[0]["status"], "revoked")
        p = self.ok(self.client.get(f"/api/participants/{pid}"))
        self.assertEqual(p["checkin_status"], "not_checked_in")

    def test_delayed_still_counts_as_not_checked_in(self):
        pid = self.person("赵六")
        self.set_status(pid, "attendance", "confirmed")
        self.ok(self.client.post(f"/api/participants/{pid}/arrival-plan",
                                 json={"expected_at": "2026-12-10T20:30", "delayed": True,
                                       "delay_reason": "航班延误", **AUDIT}))
        ov = self.overview()
        self.assertEqual(ov["delayed_not_checked_in"], 1)
        self.assertEqual(ov["not_checked_in_current"], 1)
        self.assertEqual(ov["checked_in"], 0)

    def test_declined_not_in_current_not_checked_in(self):
        pid = self.person("孙七")
        self.set_status(pid, "attendance", "declined")
        ov = self.overview()
        self.assertEqual(ov["declined"], 1)
        self.assertEqual(ov["not_checked_in_current"], 0)

    def test_batch_checkin_rolls_back_all_on_failure(self):
        a = self.person("甲")
        b = self.person("乙")
        self.set_status(a, "attendance", "confirmed")
        self.set_status(b, "attendance", "declined")
        resp = self.client.post(f"/api/conferences/{self.cid}/checkin/batch",
                                json={"participant_ids": [a, b], **AUDIT})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("整批回滚", resp.text)
        records = self.ok(self.client.get(f"/api/conferences/{self.cid}/checkin/records"))["items"]
        self.assertEqual(records, [])

    def test_checkin_import_requires_admin_code_map(self):
        pid = self.person("周八", phone="13800000008")
        self.set_status(pid, "attendance", "confirmed")
        content = xlsx(["姓名", "手机号", "签到编码", "签到时间"], [["周八", "13800000008", "1", "2026-12-10 09:00"]])
        batch = self.ok(self.client.post(f"/api/conferences/{self.cid}/checkin/import",
                                         files={"file": ("签到表.xlsx", content,
                                                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
        mapping = {"name": "姓名", "phone": "手机号", "checkin_code": "签到编码", "checkin_time": "签到时间"}
        preview = self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/preview",
                                           json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping}))
        self.assertTrue(preview["summary"]["needs_code_map"])
        preview2 = self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/preview",
                                            json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping,
                                                  "code_map": {"1": "checked_in", "0": "not_checked_in"}}))
        self.assertEqual(preview2["rows"][0]["action"], "checkin")
        commit = self.ok(self.client.post(f"/api/ops-imports/{batch['batch_id']}/commit",
                                          json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping,
                                                "code_map": {"1": "checked_in", "0": "not_checked_in"}, **AUDIT}))
        self.assertEqual(commit["summary"]["checked_in"], 1)
        # 同一批次不能重复提交
        repeat = self.client.post(f"/api/ops-imports/{batch['batch_id']}/commit",
                                  json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping,
                                        "code_map": {"1": "checked_in"}, **AUDIT})
        self.assertEqual(repeat.status_code, 400)
        # 重新上传同一文件，已签到人员不再产生重复记录
        batch2 = self.ok(self.client.post(f"/api/conferences/{self.cid}/checkin/import",
                                          files={"file": ("签到表.xlsx", content,
                                                          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
        self.assertTrue(batch2["duplicate_of"])
        commit2 = self.ok(self.client.post(f"/api/ops-imports/{batch2['batch_id']}/commit",
                                           json={"sheet": "Sheet1", "header_row": 1, "mapping": mapping,
                                                 "code_map": {"1": "checked_in"}, **AUDIT}))
        self.assertEqual(commit2["summary"]["checked_in"], 0)
        records = self.ok(self.client.get(f"/api/conferences/{self.cid}/checkin/records"))["items"]
        self.assertEqual(len(records), 1)


class StayTests(P4Base):
    def test_stay_import_does_not_overwrite_plan_or_preference(self):
        pid = self.person("吴九", phone="13800000009")
        room = self.room("201")
        self.pref(pid, special_needs="靠窗", priorities=[{"room_type_id": self.rt, "occupancy": "shared"}])
        self.assign(pid, room, "shareable")
        batch, preview, mapping = self.stay_import([["吴九", "13800000009", "测试大学", "主酒店", "B", "305",
                                                     "豪华单间", "1", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.assertEqual(preview["rows"][0]["match_state"], "matched")
        self.stay_commit(batch, mapping)
        pref = self.ok(self.client.get(f"/api/participants/{pid}/lodging-preference"))["preference"]
        self.assertEqual(pref["current"]["special_needs"], "靠窗")
        assigns = self.assignments()
        self.assertEqual(assigns[0]["room_id"], room)
        stays = self.ok(self.client.get(f"/api/conferences/{self.cid}/stay/records"))["items"]
        self.assertEqual(stays[0]["room_no"], "305")
        self.assertEqual(stays[0]["physical_room_type"], "豪华单间")

    def test_unregistered_guest_creates_finding(self):
        self.person("登记人")
        batch, preview, mapping = self.stay_import([["未登记人员", "", "", "主酒店", "A", "101", "普通标间",
                                                     "2", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.assertEqual(preview["rows"][0]["match_state"], "unmatched")
        self.stay_commit(batch, mapping)
        self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile", json={**AUDIT, "include_actual_stay": True}))
        items = self.ok(self.client.get(f"/api/conferences/{self.cid}/discrepancies"))["items"]
        self.assertIn("UNREGISTERED_GUEST", [x["code"] for x in items])

    def test_same_name_is_not_wrongly_matched(self):
        self.person("张伟", org="甲大学", phone="13800000011")
        self.person("张伟", org="乙大学", phone="13800000012")
        batch, preview, mapping = self.stay_import([["张伟", "", "", "主酒店", "A", "101", "普通标间",
                                                     "2", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.assertEqual(preview["rows"][0]["match_state"], "ambiguous")
        self.assertIsNone(preview["rows"][0]["participant_id"])
        self.stay_commit(batch, mapping)
        stays = self.ok(self.client.get(f"/api/conferences/{self.cid}/stay/records"))["items"]
        self.assertIsNone(stays[0]["participant_id"])

    def test_single_record_does_not_imply_exclusive(self):
        self.person("钱十", phone="13800000013")
        batch, preview, mapping = self.stay_import([["钱十", "13800000013", "测试大学", "主酒店", "A", "202",
                                                     "普通标间", "2", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.stay_commit(batch, mapping)
        state = self.ok(self.client.get(
            f"/api/conferences/{self.cid}/stay/room-state?hotel=主酒店&building=A&room_no=202&day=2026-12-10"))
        self.assertEqual(state["share_mode"], "single_not_exclusive")
        self.assertIn("不能", state["explanation"])

    def test_duplicate_stay_import_skips(self):
        pid = self.person("郑十一", phone="13800000014")
        batch, preview, mapping = self.stay_import([["郑十一", "13800000014", "测试大学", "主酒店", "A", "203",
                                                     "普通标间", "2", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.stay_commit(batch, mapping)
        batch2, preview2, mapping2 = self.stay_import([["郑十一", "13800000014", "测试大学", "主酒店", "A", "203",
                                                      "普通标间", "2", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.assertEqual(preview2["rows"][0]["action"], "duplicate")
        self.stay_commit(batch2, mapping2)
        stays = self.ok(self.client.get(f"/api/conferences/{self.cid}/stay/records"))["items"]
        self.assertEqual(len(stays), 1)


class ReconcileTests(P4Base):
    def test_checked_in_without_stay_creates_finding(self):
        pid = self.person("签到无入住")
        self.set_status(pid, "attendance", "confirmed")
        self.checkin(pid)
        self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile", json={**AUDIT, "include_actual_stay": True}))
        discs = self.ok(self.client.get(f"/api/conferences/{self.cid}/discrepancies"))["items"]
        self.assertIn("CHECKED_IN_NO_STAY", [d["code"] for d in discs])

    def test_actual_stay_without_checkin_creates_one_task(self):
        pid = self.person("核查甲", phone="13800000015")
        self.set_status(pid, "attendance", "confirmed")
        batch, preview, mapping = self.stay_import([["核查甲", "13800000015", "测试大学", "主酒店", "A", "301",
                                                     "普通标间", "2", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.stay_commit(batch, mapping)
        first = self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile", json={**AUDIT, "include_actual_stay": True}))
        second = self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile", json={**AUDIT, "include_actual_stay": True}))
        self.assertGreaterEqual(first["open"], 1)
        tasks = self.ok(self.client.get(f"/api/conferences/{self.cid}/tasks"))["items"]
        matching = [t for t in tasks if t["category"] == "reconcile" and "尚未签到" in t["title"]]
        self.assertEqual(len(matching), 1)
        self.assertEqual(second["tasks_created"], 0)
        discs = self.ok(self.client.get(f"/api/conferences/{self.cid}/discrepancies"))["items"]
        target = next(d for d in discs if d["code"] == "STAY_NO_CHECKIN")
        self.assertEqual(target["occurrence_count"], 2)

    def test_room_type_mismatch_keeps_both_values(self):
        pid = self.person("核查乙", phone="13800000016")
        room = self.room("401")
        self.pref(pid)
        self.assign(pid, room)
        batch, preview, mapping = self.stay_import([["核查乙", "13800000016", "测试大学", "主酒店", "A", "501",
                                                     "豪华单间", "1", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.stay_commit(batch, mapping)
        self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile", json={**AUDIT, "include_actual_stay": True}))
        discs = self.ok(self.client.get(f"/api/conferences/{self.cid}/discrepancies"))["items"]
        mismatch = next(d for d in discs if d["code"] == "ROOM_TYPE_MISMATCH")
        self.assertEqual(mismatch["detail"]["planned_type"], "普通标间")
        self.assertEqual(mismatch["detail"]["actual_type"], "豪华单间")
        assigns = self.assignments()
        self.assertEqual(assigns[0]["room_id"], room)


class ReleaseTests(P4Base):
    def _confirmed(self, pid):
        self.set_status(pid, "attendance", "confirmed")

    def test_confirmed_external_release(self):
        pid = self.person("释放甲")
        room = self.room("601")
        self.pref(pid)
        self.assign(pid, room)
        self._confirmed(pid)
        self.checkin(pid)
        self.set_status(pid, "lodging", "self")
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/preview",
                                           json={"participant_ids": [pid]}))
        self.assertTrue(preview["candidates"][0]["eligible"])
        no_verify = self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [pid], "reason": "确认外住", "verification": {}, **AUDIT})
        self.assertEqual(no_verify.status_code, 400)
        res = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [pid], "reason": "确认外住", "verification": {"verified_no_actual_stay": True},
            **AUDIT}))
        self.assertEqual(self.assignments(), [])
        rel = self.ok(self.client.get(f"/api/conferences/{self.cid}/release/stats?day=2026-12-10"))
        self.assertGreaterEqual(rel["counts"]["confirmed_release"]["people"], 1)

    def test_unchecked_no_answer_delayed_blocked(self):
        pid = self.person("释放乙")
        room = self.room("602")
        self.pref(pid)
        self.assign(pid, room)
        self._confirmed(pid)
        self.set_status(pid, "lodging", "self")
        self.set_status(pid, "contact", "no_answer")
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/preview",
                                           json={"participant_ids": [pid]}))
        self.assertFalse(preview["candidates"][0]["eligible"])
        self.assertIn("no_answer", preview["candidates"][0]["blockers"])

    def test_one_roommate_cancel_does_not_release_whole_room(self):
        a = self.person("合住甲")
        b = self.person("合住乙")
        room = self.room("603")
        for pid in (a, b):
            self.pref(pid, priorities=[{"room_type_id": self.rt, "occupancy": "shared"}])
            self.assign(pid, room, "shareable")
            self._confirmed(pid)
            self.checkin(pid)
        self.set_status(a, "lodging", "self")
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/preview",
                                           json={"room_id": room}))
        self.assertFalse(preview["eligible_whole_room"])
        res = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [a], "reason": "合住人确认外住", "verification": {"verified_no_actual_stay": True},
            **AUDIT}))
        self.assertFalse(res["whole_room"])
        remaining = [x for x in self.assignments() if x["participant_id"] == b]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["room_id"], room)

    def test_remaining_refuses_roommate_bed_not_allocatable(self):
        a = self.person("独占甲")
        b = self.person("独占乙")
        room = self.room("604")
        for pid in (a, b):
            self.pref(pid, priorities=[{"room_type_id": self.rt, "occupancy": "shared"}])
            self.assign(pid, room, "shareable")
            self._confirmed(pid)
            self.checkin(pid)
        self.set_status(a, "lodging", "self")
        self.ok(self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [a], "reason": "确认外住", "verification": {"verified_no_actual_stay": True},
            **AUDIT}))
        self.ok(self.client.post(f"/api/participants/{b}/lodging/mode",
                                 json={"conference_id": self.cid, "mode": "exclusive", **AUDIT}))
        stats = self.ok(self.client.get(f"/api/conferences/{self.cid}/release/stats?day=2026-12-10"))
        self.assertEqual(stats["releasable_beds"], 0)

    def test_all_roommates_cancel_releases_room(self):
        a = self.person("全退甲")
        b = self.person("全退乙")
        room = self.room("605")
        for pid in (a, b):
            self.pref(pid)
            self.assign(pid, room, "shareable")
            self._confirmed(pid)
            self.checkin(pid)
            self.set_status(pid, "lodging", "self")
        res = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "room_id": room, "reason": "双方均确认外住", "verification": {"verified_no_actual_stay": True},
            **AUDIT}))
        self.assertTrue(res["whole_room"])
        self.assertEqual(self.assignments(), [])
        stats = self.ok(self.client.get(f"/api/conferences/{self.cid}/release/stats?day=2026-12-10"))
        self.assertEqual(stats["counts"]["planned_occupied_rooms"]["rooms"], 0)

    def test_early_checkout_only_releases_unused_days(self):
        pid = self.person("早退甲", phone="13800000020")
        room = self.room("606")
        self.pref(pid)
        self.assign(pid, room)
        self._confirmed(pid)
        self.checkin(pid)
        batch, preview, mapping = self.stay_import([["早退甲", "13800000020", "测试大学", "主酒店", "A", "606",
                                                     "普通标间", "1", "2026-12-10", "2026-12-11", "", "酒店名单"]])
        self.stay_commit(batch, mapping)
        stays = self.ok(self.client.get(f"/api/conferences/{self.cid}/stay/records"))["items"]
        self.ok(self.client.post(f"/api/stay/{stays[0]['stay_id']}/verify",
                                 json={"verify_status": "verified", **AUDIT}))
        self.set_status(pid, "lodging", "checked_out")
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/preview",
                                           json={"participant_ids": [pid]}))
        c = preview["candidates"][0]
        self.assertEqual(c["days"], ["2026-12-12"])
        self.assertTrue(c["eligible"])
        self.ok(self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [pid], "reason": "提前退房", "verification": {"verified_no_actual_stay": True},
            **AUDIT}))
        assign = self.assignments()[0]
        self.assertEqual(assign["stay_end"], "2026-12-11")

    def test_release_then_local_reallocation(self):
        a = self.person("腾房甲")
        b = self.person("入住乙")
        room = self.room("607")
        self.pref(a)
        self.assign(a, room)
        self._confirmed(a)
        self.checkin(a)
        self.set_status(a, "lodging", "self")
        self.ok(self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [a], "reason": "确认外住", "verification": {"verified_no_actual_stay": True},
            **AUDIT}))
        self.pref(b)
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/lodging/allocation/preview",
                                           json={"scope": "unassigned"}))
        self.assertIn(b, [x["participant_id"] for x in preview["result"]["assignments"]])

    def test_locked_release_requires_explicit_confirmation(self):
        pid = self.person("锁定甲")
        room = self.room("608")
        self.pref(pid)
        self.assign(pid, room, mode="exclusive")
        self.ok(self.client.post(f"/api/participants/{pid}/lodging/lock",
                                 json={"conference_id": self.cid, "locked": True, **AUDIT}))
        self._confirmed(pid)
        self.checkin(pid)
        self.set_status(pid, "lodging", "self")
        resp = self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [pid], "reason": "确认外住", "verification": {"verified_no_actual_stay": True},
            **AUDIT})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("锁定", resp.text)

    def test_same_room_multiple_statuses_not_double_counted(self):
        a = self.person("多态甲")
        b = self.person("多态乙")
        room = self.room("609")
        for pid in (a, b):
            self.pref(pid)
            self.assign(pid, room)
            self._confirmed(pid)
        self.checkin(a)
        self.set_status(b, "contact", "no_answer")
        stats = self.ok(self.client.get(f"/api/conferences/{self.cid}/release/stats?day=2026-12-10"))
        self.assertEqual(sum(stats["primary_counts"].values()), stats["room_total"])
        self.assertEqual(stats["counts"]["no_answer"]["rooms"], 1)
        self.assertEqual(stats["counts"]["must_retain_rooms"]["rooms"], 1)

    def test_actual_stay_person_not_modified_by_auto_allocation(self):
        pid = self.person("实际住甲", phone="13800000021")
        room = self.room("610")
        self.pref(pid)
        self.assign(pid, room)
        batch, preview, mapping = self.stay_import([["实际住甲", "13800000021", "测试大学", "主酒店", "A", "610",
                                                     "普通标间", "2", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.stay_commit(batch, mapping)
        preview2 = self.ok(self.client.post(f"/api/conferences/{self.cid}/lodging/allocation/preview",
                                            json={"scope": "all"}))
        self.assertNotIn(pid, [x["participant_id"] for x in preview2["result"]["assignments"]])
        self.assertEqual(self.assignments()[0]["room_id"], room)

    def test_release_is_traceable(self):
        pid = self.person("追溯甲")
        room = self.room("611")
        self.pref(pid)
        self.assign(pid, room)
        self._confirmed(pid)
        self.checkin(pid)
        self.set_status(pid, "lodging", "self")
        self.ok(self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [pid], "reason": "确认外住", "verification": {"verified_no_actual_stay": True},
            **AUDIT}))
        with closing(connect(self.paths.db)) as conn:
            rel = conn.execute("SELECT * FROM release_record WHERE participant_id=?", (pid,)).fetchone()
            event = conn.execute("SELECT * FROM change_event WHERE event_id=?", (rel["created_event_id"],)).fetchone()
            items = conn.execute("SELECT * FROM change_item WHERE event_id=?", (rel["created_event_id"],)).fetchall()
        self.assertTrue(event["reason_text"])
        self.assertTrue(any(i["field_key"] == "status" for i in items))
        self.assertIn("2026-12-10", rel["days_json"])


class DeclineStayReleaseTests(P4Base):
    def test_declined_but_hotel_actual_stay_blocks_release(self):
        pid = self.person("不来但入住", phone="13800000022")
        room = self.room("701")
        self.pref(pid)
        self.assign(pid, room)
        self.set_status(pid, "attendance", "declined")
        batch, preview, mapping = self.stay_import([["不来但入住", "13800000022", "测试大学", "主酒店", "A", "701",
                                                     "普通标间", "1", "2026-12-10", "2026-12-12", "", "酒店名单"]])
        self.stay_commit(batch, mapping)
        self.ok(self.client.post(f"/api/conferences/{self.cid}/reconcile", json={**AUDIT, "include_actual_stay": True}))
        discs = self.ok(self.client.get(f"/api/conferences/{self.cid}/discrepancies"))["items"]
        self.assertIn("DECLINED_BUT_STAY", [d["code"] for d in discs])
        preview = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/preview",
                                           json={"participant_ids": [pid]}))
        self.assertFalse(preview["candidates"][0]["eligible"])
        resp = self.client.post(f"/api/conferences/{self.cid}/release/confirm", json={
            "participant_ids": [pid], "reason": "确认不来", "verification": {"verified_no_actual_stay": True},
            **AUDIT})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("实际入住", resp.text)


class TaskTests(P4Base):
    def test_task_dedupe_and_completion_does_not_change_business_data(self):
        pid = self.person("任务甲")
        self.set_status(pid, "contact", "no_answer")
        t1 = self.ok(self.client.post(f"/api/conferences/{self.cid}/tasks", json={
            "title": "联系任务甲", "category": "manual", "dedupe_key": "manual:task-a", **AUDIT}))
        t2 = self.ok(self.client.post(f"/api/conferences/{self.cid}/tasks", json={
            "title": "联系任务甲（重复）", "category": "manual", "dedupe_key": "manual:task-a", **AUDIT}))
        self.assertEqual(t1["task"]["task_id"], t2["task"]["task_id"])
        done = self.ok(self.client.patch(f"/api/tasks/{t1['task']['task_id']}", json={
            "status": "done", "result": "已联系上", "note": "电话确认", **AUDIT}))
        self.assertEqual(done["task"]["status"], "done")
        p = self.ok(self.client.get(f"/api/participants/{pid}"))
        self.assertEqual(p["contact_status"], "no_answer")

    def test_task_links_change_event(self):
        pid = self.person("任务乙")
        task = self.ok(self.client.post(f"/api/conferences/{self.cid}/tasks", json={
            "title": "核实任务乙", "category": "manual", **AUDIT}))
        self.set_status(pid, "attendance", "confirmed")
        with closing(connect(self.paths.db)) as conn:
            event = conn.execute("SELECT event_id FROM change_event ORDER BY seq DESC LIMIT 1").fetchone()
        link = self.ok(self.client.post(f"/api/tasks/{task['task']['task_id']}/link-event",
                                        json={"event_id": event["event_id"]}))
        tasks = self.ok(self.client.get(f"/api/conferences/{self.cid}/tasks"))["items"]
        self.assertTrue(any(l["event_id"] == event["event_id"] for l in tasks[0]["event_links"]))


class OnsiteOverviewTests(P4Base):
    def test_overview_numbers_match_details(self):
        a = self.person("总览甲")
        b = self.person("总览乙")
        self.set_status(a, "attendance", "confirmed")
        self.set_status(b, "attendance", "declined")
        self.checkin(a)
        ov = self.ok(self.client.get(f"/api/conferences/{self.cid}/onsite/overview"))
        self.assertEqual(ov["people"]["checked_in"], 1)
        self.assertEqual(ov["people"]["declined"], 1)
        drill = self.ok(self.client.get(f"/api/conferences/{self.cid}/onsite/drill?metric=checked_in"))
        self.assertEqual(drill["total"], ov["people"]["checked_in"])
        rooms = self.ok(self.client.get(f"/api/conferences/{self.cid}/onsite/drill?metric=rooms_vacant"))
        self.assertEqual(rooms["total"], ov["rooms"]["vacant"]["rooms"])

    def test_room_drill_matches_must_retain_count(self):
        pid = self.person("保留甲")
        room = self.room("810")
        self.pref(pid)
        self.assign(pid, room)
        ov = self.ok(self.client.get(f"/api/conferences/{self.cid}/onsite/overview"))
        drill = self.ok(self.client.get(f"/api/conferences/{self.cid}/onsite/drill?metric=rooms_must_retain"))
        self.assertEqual(drill["total"], ov["rooms"]["must_retain_rooms"]["rooms"])
        self.assertGreaterEqual(drill["total"], 1)

    def test_overview_dedupes_person_with_multiple_stay_records(self):
        pid = self.person("多住甲", phone="13800000031")
        self.set_status(pid, "attendance", "confirmed")
        batch, preview, mapping = self.stay_import([
            ["多住甲", "13800000031", "测试大学", "主酒店", "A", "801", "普通标间", "2",
             "2026-12-10", "2026-12-11", "", "酒店名单"],
            ["多住甲", "13800000031", "测试大学", "主酒店", "A", "802", "普通标间", "2",
             "2026-12-11", "2026-12-12", "", "酒店名单"],
        ])
        self.stay_commit(batch, mapping, [{"row_no": x["row_no"], "include": True} for x in preview["rows"]])
        ov = self.overview()
        self.assertEqual(ov["total"], 1)
        self.assertEqual(len(ov["items"]), 1)
        self.assertEqual(ov["stay_without_checkin"], 1)


class AllocationDateRegressionTests(P4Base):
    def test_auto_apply_persists_stay_dates_and_release_is_limited(self):
        pid = self.person("自动分房甲")
        room = self.room("901")
        self.pref(pid)
        run = self.ok(self.client.post(f"/api/conferences/{self.cid}/lodging/allocation/preview",
                                       json={"scope": "all", "params": {"time_limit": 5}}))
        self.ok(self.client.post(f"/api/lodging/allocation/runs/{run['run_id']}/apply", json=AUDIT))
        a = self.assignments()[0]
        self.assertEqual(a["stay_start"], "2026-12-10")
        self.assertEqual(a["stay_end"], "2026-12-12")
        self.set_status(pid, "lodging", "self")
        pv = self.ok(self.client.post(f"/api/conferences/{self.cid}/release/preview",
                                      json={"participant_ids": [pid]}))
        self.assertEqual(sorted(pv["candidates"][0]["days"]), ["2026-12-10", "2026-12-11", "2026-12-12"])
        self.assertTrue(pv["candidates"][0]["eligible"])
