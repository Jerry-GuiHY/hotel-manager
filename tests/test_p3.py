"""P3 房源、住宿意愿、合住与全局分房回归测试。"""

from __future__ import annotations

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
AUDIT = {"reason_type": "信息更正", "reason_text": "P3 自动化测试", "requested_by": "测试员",
         "source_type": "自动化测试", "description": "P3 回归"}


class P3Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p3_test_")
        self.paths = load_paths(root=ROOT, data_dir=str(Path(self.tmp.name) / "data"))
        init_and_migrate(self.paths.db, self.paths.migrations, self.paths.backups)
        with closing(connect(self.paths.db)) as conn:
            ensure_identity(conn, self.paths, operator="测试")
        self.app = create_app(self.paths, {"port": 0, "device_id": "t", "pid": 1})
        self.client = TestClient(self.app)
        self.ok(self.client.put("/api/system/operator", json={"name": "测试员", "role": "自动化"}))
        self.cid = self.conference()
        self.rt = self.room_type("普通标间", "STD", 2)
        self.seq = 0

    def tearDown(self):
        self.tmp.cleanup()

    def ok(self, resp, code=200):
        self.assertEqual(resp.status_code, code, resp.text)
        return resp.json()

    def conference(self):
        return self.ok(self.client.post("/api/conferences", json={
            "name": "P3 会议", "start_date": "2026-12-10", "end_date": "2026-12-12",
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["conference_id"]

    def room_type(self, name, code, capacity, **kw):
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/room-types", json={
            "code": code, "name": name, "max_occupancy": capacity, **kw}))["room_type_id"]

    def room(self, rt=None, count=1, **kw):
        result = []
        for _ in range(count):
            result.append(self.ok(self.client.post(f"/api/conferences/{self.cid}/rooms", json={
                "room_type_id": rt or self.rt, "hotel": kw.get("hotel", "主酒店"),
                "building": "A", "floor": "2", "max_occupancy": kw.get("max_occupancy", 2),
                "stay_start": "2026-12-10", "stay_end": "2026-12-12",
                "status": kw.get("status", "available"), "reserved_beds": kw.get("reserved_beds", 0),
            }))["room_id"])
        return result

    def person(self, name, gender="male", org="测试大学", position="教授"):
        self.seq += 1
        expert = self.ok(self.client.post("/api/experts", json={
            "name": name, "gender": gender, "phone": f"1390000{self.seq:04d}", "org_name": org,
            "position": position, "province": "江苏"}))["expert_id"]
        pid = self.ok(self.client.post(f"/api/conferences/{self.cid}/participants", json={"expert_id": expert}))["participant_id"]
        return pid

    def pref(self, pid, **kw):
        payload = {"needs_lodging": True, "single_preference": "no_preference", "accept_share": True,
                   "priorities": [{"room_type_id": self.rt, "occupancy": "shared"}], "rejects": [], **AUDIT}
        payload.update(kw)
        return self.ok(self.client.put(f"/api/participants/{pid}/lodging-preference", json=payload))

    def preview(self, scope="all", selected=None):
        return self.ok(self.client.post(f"/api/conferences/{self.cid}/lodging/allocation/preview",
                                        json={"scope": scope, "selected": selected or []}))

    def assignments(self):
        return self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/assignments"))["items"]


class RoomConfigTests(P3Base):
    def test_custom_room_type_and_internal_codes(self):
        rt = self.room_type("豪华套间", "LUX", 3, price_single="1200", price_shared="800", sort_order=1)
        self.room(rt=rt, count=2)
        types = self.ok(self.client.get(f"/api/conferences/{self.cid}/room-types"))["items"]
        self.assertEqual([t["name"] for t in types if t["room_type_id"] == rt], ["豪华套间"])
        rooms = self.ok(self.client.get(f"/api/conferences/{self.cid}/rooms"))["items"]
        codes = [r["internal_code"] for r in rooms if r["room_type_id"] == rt]
        self.assertEqual(codes, ["LUX-001", "LUX-002"])

    def test_room_type_update_keeps_custom_fields(self):
        rt = self.room_type("普通单间", "SGL", 1)
        self.room(rt=rt, max_occupancy=1)
        self.ok(self.client.patch(f"/api/room-types/{rt}", json={"name": "普通单间（改）", "sort_order": 5, **AUDIT}))
        item = next(t for t in self.ok(self.client.get(f"/api/conferences/{self.cid}/room-types"))["items"] if t["room_type_id"] == rt)
        self.assertEqual(item["name"], "普通单间（改）")
        self.assertEqual(item["code"], "SGL")


class PreferenceTests(P3Base):
    def test_original_and_current_are_separate(self):
        pid = self.person("张三")
        self.pref(pid, special_needs="靠窗")
        self.pref(pid, special_needs="安静", single_preference="prefer_single")
        pref = self.ok(self.client.get(f"/api/participants/{pid}/lodging-preference"))["preference"]
        self.assertEqual(pref["original"]["special_needs"], "靠窗")
        self.assertEqual(pref["current"]["special_needs"], "安静")
        self.assertEqual(pref["current"]["single_preference"], "prefer_single")

    def test_unstated_room_type_not_treated_as_accepted(self):
        rt2 = self.room_type("豪华单间", "DLX", 1)
        pid = self.person("李四")
        self.pref(pid, priorities=[{"room_type_id": self.rt, "occupancy": "single"}])
        result = self.preview()
        # 仅配置了普通标间偏好，豪华单间不会被当作已接受
        self.assertNotIn(rt2, [a["room_type_id"] for a in result["result"]["assignments"]])

    def test_preference_batch_rolls_back_on_bad_id(self):
        pid = self.person("王五")
        resp = self.client.post("/api/lodging/preferences/batch", json={
            "ids": [pid, "not-exist"], "changes": {"single_preference": "must_single"}, **AUDIT})
        self.assertGreaterEqual(resp.status_code, 400)
        pref = self.ok(self.client.get(f"/api/participants/{pid}/lodging-preference"))
        self.assertIsNone(pref["preference"])


class InventoryTests(P3Base):
    def test_single_and_shared_use_same_physical_room(self):
        pid1, pid2 = self.person("甲"), self.person("乙")
        room = self.room(count=1)[0]
        self.pref(pid1)
        self.pref(pid2)
        self.ok(self.client.post(f"/api/participants/{pid1}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": room, "mode": "exclusive", **AUDIT}))
        stats = self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/stats?day=2026-12-10"))
        self.assertEqual(stats["exclusive_rooms"], 1)
        self.assertEqual(stats["allocatable_beds"], 0)
        self.ok(self.client.post(f"/api/participants/{pid1}/lodging/mode",
                                 json={"conference_id": self.cid, "mode": "shareable", **AUDIT}))
        self.ok(self.client.post(f"/api/participants/{pid2}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": room, "mode": "shareable", **AUDIT}))
        stats = self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/stats?day=2026-12-10"))
        self.assertEqual(stats["physical_beds"], 2)
        self.assertEqual(stats["arranged"], 2)
        self.assertEqual(stats["shared_rooms"], 1)

    def test_locked_exclusive_room_has_no_allocatable_bed(self):
        pid = self.person("甲")
        room = self.room(count=1)[0]
        self.pref(pid)
        self.ok(self.client.post(f"/api/participants/{pid}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": room, "mode": "exclusive", "locked": True, **AUDIT}))
        stats = self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/stats?day=2026-12-10"))
        self.assertEqual(stats["exclusive_rooms"], 1)
        self.assertEqual(stats["allocatable_beds"], 0)


class AllocationTests(P3Base):
    def test_gender_rules_prevent_auto_share(self):
        male, female, unknown = self.person("男甲"), self.person("女乙", "female"), self.person("未知丙", "unknown")
        self.room(count=1)
        for pid in (male, female, unknown):
            self.pref(pid)
        result = self.preview()["result"]
        self.assertEqual(len(result["assignments"]), 1)

    def test_unknown_gender_never_shares(self):
        a, b = self.person("未知甲", "unknown"), self.person("未知乙", "unknown")
        self.room(count=1)
        self.pref(a)
        self.pref(b)
        result = self.preview()["result"]
        self.assertEqual(len(result["assignments"]), 1)

    def test_rejected_room_type_not_assigned(self):
        pid = self.person("拒绝者")
        self.pref(pid, rejects=[{"room_type_id": self.rt, "occupancy": "single"}])
        self.room(count=2)
        result = self.preview()["result"]
        self.assertEqual(result["assignments"], [])

    def test_max_occupancy_not_sacrificed_for_priority(self):
        high = self.person("高职务", position="校长")
        low = self.person("低职务", position="讲师")
        self.room(count=1)
        self.pref(high)
        self.pref(low)
        result = self.preview()["result"]
        self.assertEqual(len(result["assignments"]), 2)

    def test_global_allocation_beats_naive_greedy_case(self):
        # 两间双人房、三人；若贪心按单人逐间放置会留下无法配对的性别，全局模型应安排 3 人
        a = self.person("甲", "male")
        b = self.person("乙", "male")
        c = self.person("丙", "male")
        self.room(count=2)
        for pid in (a, b, c):
            self.pref(pid)
        result = self.preview()["result"]
        self.assertEqual(len(result["assignments"]), 3)
        self.assertEqual(result["status"], "optimal")

    def test_locked_assignment_never_changed(self):
        a, b = self.person("锁定者"), self.person("新人")
        rooms = self.room(count=2)
        self.pref(a)
        self.pref(b)
        self.ok(self.client.post(f"/api/participants/{a}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": rooms[1], "mode": "exclusive", "locked": True, **AUDIT}))
        self.preview()
        self.assertEqual(len(self.assignments()), 1)
        self.assertEqual(self.assignments()[0]["room_id"], rooms[1])

    def test_local_scope_keeps_other_assignments(self):
        a, b, c = self.person("甲"), self.person("乙"), self.person("丙")
        rooms = self.room(count=3)
        for pid in (a, b, c):
            self.pref(pid)
        self.ok(self.client.post(f"/api/participants/{a}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": rooms[0], "mode": "exclusive", **AUDIT}))
        self.ok(self.client.post(f"/api/participants/{b}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": rooms[1], "mode": "exclusive", **AUDIT}))
        res = self.preview(scope="selected", selected=[c])
        self.assertEqual(res["assignment_count"], 1)
        current = {x["participant_id"]: x["room_id"] for x in self.assignments()}
        self.assertEqual(current[a], rooms[0])
        self.assertEqual(current[b], rooms[1])

    def test_apply_rejects_stale_version(self):
        a = self.person("甲")
        self.room(count=1)
        self.pref(a)
        res = self.preview()
        self.room(count=1)  # 计算后房源发生变化
        resp = self.client.post(f"/api/lodging/allocation/runs/{res['run_id']}/apply", json=AUDIT)
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn("重新计算", resp.text)

    def test_apply_writes_and_creates_restore_point(self):
        a = self.person("甲")
        self.room(count=1)
        self.pref(a)
        res = self.preview()
        self.ok(self.client.post(f"/api/lodging/allocation/runs/{res['run_id']}/apply", json=AUDIT))
        self.assertEqual(len(self.assignments()), 1)
        self.ok(self.client.post(f"/api/lodging/allocation/runs/{res['run_id']}/apply", json=AUDIT), 400)

    def test_roommate_confirmed_pair_is_forced_together(self):
        a, b = self.person("甲"), self.person("乙")
        rooms = self.room(count=2)
        self.pref(a)
        self.pref(b)
        req = self.ok(self.client.post(f"/api/conferences/{self.cid}/roommate-requests",
                                       json={"requester_id": a, "target_id": b}))
        self.assertEqual(req["status"], "pending")
        self.ok(self.client.post(f"/api/roommate-requests/{req['request_id']}/status",
                                 json={"status": "confirmed", **AUDIT}))
        res = self.preview()
        by_id = {x["participant_id"]: x for x in res["result"]["assignments"]}
        self.assertEqual(by_id[a]["room_id"], by_id[b]["room_id"])

    def test_single_sided_request_stays_pending(self):
        a, b = self.person("甲"), self.person("乙")
        req = self.ok(self.client.post(f"/api/conferences/{self.cid}/roommate-requests",
                                       json={"requester_id": a, "target_id": b}))
        items = self.ok(self.client.get(f"/api/conferences/{self.cid}/roommate-requests"))["items"]
        self.assertEqual(items[0]["status"], "pending")
        self.assertNotEqual(req["status"], "confirmed")

    def test_target_cancelled_does_not_auto_replace_roommate(self):
        a, b = self.person("甲"), self.person("乙")
        self.room(count=1)
        self.pref(a)
        self.pref(b)
        self.ok(self.client.post(f"/api/conferences/{self.cid}/roommate-requests",
                                 json={"requester_id": a, "target_id": b}))
        self.ok(self.client.patch(f"/api/participants/{b}", json={"attendance_status": "declined", **AUDIT}))
        res = self.preview()
        # 提出方可以单住，但不能把已取消的对象或第三人自动塞进同一间
        self.assertLessEqual(len(res["result"]["assignments"]), 1)

    def test_manual_swap_updates_both_records(self):
        a, b = self.person("甲"), self.person("乙")
        rooms = self.room(count=2)
        self.pref(a)
        self.pref(b)
        self.ok(self.client.post(f"/api/participants/{a}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": rooms[0], "mode": "exclusive", **AUDIT}))
        self.ok(self.client.post(f"/api/participants/{b}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": rooms[1], "mode": "exclusive", **AUDIT}))
        self.ok(self.client.post("/api/lodging/swap", json={"conference_id": self.cid, "a": a, "b": b, **AUDIT}))
        current = {x["participant_id"]: x["room_id"] for x in self.assignments()}
        self.assertEqual(current[a], rooms[1])
        self.assertEqual(current[b], rooms[0])

    def test_same_person_never_double_booked(self):
        pid = self.person("甲")
        rooms = self.room(count=2)
        self.pref(pid)
        self.ok(self.client.post(f"/api/participants/{pid}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": rooms[0], "mode": "exclusive", **AUDIT}))
        self.ok(self.client.post(f"/api/participants/{pid}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": rooms[1], "mode": "exclusive", **AUDIT}))
        self.assertEqual(len(self.assignments()), 1)

    def test_checked_in_assignment_is_frozen(self):
        pid = self.person("入住者")
        rooms = self.room(count=2)
        self.pref(pid)
        self.ok(self.client.post(f"/api/participants/{pid}/lodging/assign",
                                 json={"conference_id": self.cid, "room_id": rooms[0], "mode": "exclusive", **AUDIT}))
        self.ok(self.client.patch(f"/api/participants/{pid}", json={"checkin_status": "checked_in", **AUDIT}))
        self.preview()
        self.assertEqual(self.assignments()[0]["room_id"], rooms[0])

    def test_insufficient_rooms_lists_unassigned(self):
        a, b = self.person("甲"), self.person("乙")
        self.room(count=1)
        self.pref(a, single_preference="must_single")
        self.pref(b, single_preference="must_single")
        result = self.preview()["result"]
        self.assertEqual(len(result["assignments"]), 1)
        self.assertEqual(len(result["unassigned"]), 1)
        self.assertTrue(any(p["participant_id"] in (a, b) for p in result["unassigned"]))

    def test_multi_hotel_and_date_specific_inventory(self):
        rt2 = self.room_type("江景房", "RIV", 1)
        self.room(count=1)
        self.room(rt=rt2, count=1, hotel="第二酒店", max_occupancy=1)
        pid = self.person("甲")
        self.pref(pid)
        hotels = {r["hotel"] for r in self.ok(self.client.get(f"/api/conferences/{self.cid}/rooms"))["items"]}
        self.assertIn("第二酒店", hotels)
        # 会议住宿日期之外查询不到当前日期的占用
        stats_before = self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/stats?day=2026-12-09"))
        stats_during = self.ok(self.client.get(f"/api/conferences/{self.cid}/lodging/stats?day=2026-12-10"))
        self.assertEqual(stats_before["arranged"], 0)
        self.assertEqual(stats_during["room_total"], 2)

    def test_apply_failure_rolls_back_all_assignments(self):
        from unittest.mock import patch
        a, b = self.person("甲"), self.person("乙")
        self.room(count=1)
        self.pref(a)
        self.pref(b)
        res = self.preview()
        with patch("app.server.domain.lodging_allocation.write_event", side_effect=RuntimeError("模拟写入失败")):
            with self.assertRaises(RuntimeError):
                self.client.post(f"/api/lodging/allocation/runs/{res['run_id']}/apply", json=AUDIT)
        self.assertEqual(len(self.assignments()), 0)
        run = self.ok(self.client.get(f"/api/lodging/allocation/runs/{res['run_id']}"))
        self.assertIsNone(run["applied_at"])

    def test_lower_layer_order_is_configurable(self):
        default = self.ok(self.client.get("/api/lodging/layer-order"))
        self.assertEqual(default["order"], ["priority", "social"])
        self.ok(self.client.put("/api/lodging/layer-order", json={"order": ["social", "priority"], **AUDIT}))
        self.assertEqual(self.ok(self.client.get("/api/lodging/layer-order"))["order"], ["social", "priority"])
        a, b = self.person("甲"), self.person("乙")
        self.room(count=1)
        self.pref(a)
        self.pref(b)
        result = self.preview()["result"]
        self.assertEqual(len(result["assignments"]), 2)

    def test_duplicate_import_does_not_overwrite_preferences(self):
        pid = self.person("甲")
        self.pref(pid, special_needs="原始意愿")
        wb = Workbook()
        ws = wb.active
        ws.title = "名单"
        ws.append(["姓名", "手机号"])
        ws.append(["甲", "13900000001"])
        buf = __import__("io").BytesIO()
        wb.save(buf)
        batch = self.ok(self.client.post("/api/imports", data={"conference_id": self.cid},
                                         files={"file": ("名单.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
        # 重复导入同一条名单，不覆盖已填写的住宿意愿
        preview = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/preview", json={
            "sheet": "名单", "header_row": 1, "mapping": {"name": "姓名", "phone": "手机号"}}))
        self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/commit", json={
            "sheet": "名单", "header_row": 1, "mapping": {"name": "姓名", "phone": "手机号"},
            "rows": preview["rows"], **AUDIT}))
        pref = self.ok(self.client.get(f"/api/participants/{pid}/lodging-preference"))["preference"]
        self.assertEqual(pref["original"]["special_needs"], "原始意愿")


class ExplainTests(P3Base):
    def test_explain_reports_rank_and_roommates(self):
        a, b = self.person("甲"), self.person("乙")
        self.room(count=1)
        self.pref(a)
        self.pref(b)
        res = self.preview()
        self.ok(self.client.post(f"/api/lodging/allocation/runs/{res['run_id']}/apply", json=AUDIT))
        exp = self.ok(self.client.get(f"/api/participants/{a}/lodging/explain"))
        self.assertEqual(exp["preference_rank"], 1)
        self.assertEqual(len(exp["roommates"]), 1)
        self.assertIsNotNone(exp["assignment"])


if __name__ == "__main__":
    unittest.main()
