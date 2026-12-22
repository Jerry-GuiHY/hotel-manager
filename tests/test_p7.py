"""P7 最终验收专项：旧安排覆盖边界、冲突定向拦截、附件默认共享策略、
会议总览统计一致性、旧备份兼容检查与冲突去重。
"""

from __future__ import annotations

import json
import shutil
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

import test_p6 as p6
from app.server.core.backups import create_restore_point
from app.server.db import connect, transaction
from app.server.pkg import container


class P7SafetyTests(unittest.TestCase):
    def setUp(self):
        self.h = p6.P6Base("runTest")
        self.h.setUp()
        self.a, self.b, self.base = self.h.a, self.h.b, self.h.base
        for name in ("make_conference", "export", "transfer", "preview", "commit", "patch_person",
                     "assign", "participant", "upload", "shared_base", "checkin"):
            setattr(self, name, getattr(self.h, name))

    def tearDown(self):
        self.h.tearDown()

    # ---------------------------------------------------------------- helpers
    def assignments(self, inst, cid):
        data = inst.ok(inst.client.get(f"/api/conferences/{cid}/lodging/assignments"))
        return [x for x in data["items"] if x.get("status") != "cancelled"]

    def conflict_items(self, inst, cid, status="open"):
        return inst.ok(inst.client.get("/api/conflicts",
                                       params={"conference_id": cid, "status": status}))["items"]

    def unassign(self, inst, cid, pid):
        return inst.ok(inst.client.post(f"/api/participants/{pid}/lodging/unassign",
                                        json={"conference_id": cid, **p6.AUDIT}))

    def lock(self, inst, cid, pid, locked=True):
        return inst.ok(inst.client.post(f"/api/participants/{pid}/lodging/lock",
                                        json={"conference_id": cid, "locked": locked, **p6.AUDIT}))

    # ---------------------------------------------------------------- 旧包不得覆盖
    def test_01_old_package_does_not_override_newer_assignment(self):
        ctx = self.shared_base()
        cid, pid, rooms = ctx["cid"], ctx["pids"][0], ctx["rooms"]
        self.assign(self.a, cid, pid, rooms[0])
        old_pkg = self.export(self.a, "incremental", cid)
        self.assign(self.b, cid, pid, rooms[1])
        plan, commit = self.transfer(self.a, self.b, old_pkg)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertGreaterEqual(plan["summary"]["business_conflicts"], 1, plan)
        self.assertIn("assignment_newer_local", {c["code"] for c in plan["conflicts"]})
        active = self.assignments(self.b, cid)
        self.assertEqual(len(active), 1, "同一人员不得出现两条有效安排")
        self.assertEqual(active[0]["room_id"], rooms[1], "本机更新的正式安排不得被旧包覆盖")

    def test_02_checked_in_person_is_not_reassigned_by_old_package(self):
        ctx = self.shared_base()
        cid, pid, rooms = ctx["cid"], ctx["pids"][0], ctx["rooms"]
        self.assign(self.a, cid, pid, rooms[0])
        self.assign(self.b, cid, pid, rooms[1])
        self.checkin(self.b, pid)
        old_pkg = self.export(self.a, "incremental", cid)
        plan, commit = self.transfer(self.a, self.b, old_pkg)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertGreaterEqual(plan["summary"]["event_held"], 1, plan)
        active = self.assignments(self.b, cid)
        self.assertEqual(active[0]["room_id"], rooms[1], "已签到人员不得被旧计划改派")
        self.assertEqual(self.participant(self.b, cid, pid)["checkin_status"], "checked_in")

    def test_03_released_assignment_is_not_restored_by_old_package(self):
        ctx = self.shared_base()
        cid, pid, rooms = ctx["cid"], ctx["pids"][0], ctx["rooms"]
        self.assign(self.a, cid, pid, rooms[0])
        old_pkg = self.export(self.a, "incremental", cid)
        self.assign(self.b, cid, pid, rooms[0])
        self.unassign(self.b, cid, pid)
        plan, commit = self.transfer(self.a, self.b, old_pkg)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertEqual(plan["summary"]["event_held"], 1, plan)
        self.assertEqual(self.assignments(self.b, cid), [], "已解除的住宿不得因旧包恢复占用")

    def test_04_cancelled_participant_is_not_resurrected(self):
        ctx = self.shared_base()
        cid, pid = ctx["cid"], ctx["pids"][0]
        self.patch_person(self.a, pid, position="副院长")
        pkg = self.export(self.a, "incremental", cid)
        self.patch_person(self.b, pid, attendance_status="cancelled")
        self.transfer(self.a, self.b, pkg)
        person = self.participant(self.b, cid, pid)
        self.assertEqual(person["attendance_status"], "cancelled", "已确认取消人员不得被旧记录恢复")
        self.assertEqual(person["position"], "副院长", "无冲突的其他字段仍应正常合并")

    def test_05_old_package_cannot_unlock_locked_assignment(self):
        ctx = self.shared_base()
        cid, pid, rooms = ctx["cid"], ctx["pids"][0], ctx["rooms"]
        self.assign(self.a, cid, pid, rooms[0])
        first = self.export(self.a, "incremental", cid)
        self.transfer(self.a, self.b, first)
        self.lock(self.b, cid, pid, True)
        self.unassign(self.a, cid, pid)
        delete_pkg = self.export(self.a, "incremental", cid)
        plan, commit = self.transfer(self.a, self.b, delete_pkg)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertEqual(plan["summary"]["event_held"], 1, plan)
        active = self.assignments(self.b, cid)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["locked"], 1, "人工锁定状态不得被旧包解除")
        self.assertIn(self.conflict_items(self.b, cid)[0]["code"],
                      ("assignment_newer_local", "field_conflict"))

    def test_06_same_old_package_conflict_is_not_duplicated(self):
        ctx = self.shared_base()
        cid, pid, rooms = ctx["cid"], ctx["pids"][0], ctx["rooms"]
        self.assign(self.a, cid, pid, rooms[0])
        old_pkg = self.export(self.a, "incremental", cid)
        self.assign(self.b, cid, pid, rooms[1])
        self.transfer(self.a, self.b, old_pkg)
        first = len(self.conflict_items(self.b, cid))
        self.transfer(self.a, self.b, old_pkg)
        second = len(self.conflict_items(self.b, cid))
        self.assertEqual(first, 1)
        self.assertEqual(second, first, "同值冲突不得因重复导入无限生成")

    def test_07_open_conflict_blocks_related_checkin_only(self):
        ctx = self.shared_base()
        cid, p0, p1, rooms = ctx["cid"], ctx["pids"][0], ctx["pids"][1], ctx["rooms"]
        self.assign(self.a, cid, p0, rooms[0])
        old_pkg = self.export(self.a, "incremental", cid)
        self.assign(self.b, cid, p0, rooms[1])
        self.transfer(self.a, self.b, old_pkg)
        blocked = self.b.client.post(f"/api/participants/{p0}/checkin", json=p6.AUDIT)
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertIn("冲突", blocked.text)
        allowed = self.b.client.post(f"/api/participants/{p1}/checkin", json=p6.AUDIT)
        self.assertEqual(allowed.status_code, 200, allowed.text)

    # ---------------------------------------------------------------- 附件默认策略
    def test_08_attachments_default_off_and_selective_share(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        cid = ctx["cid"]
        event = self.a.ok(self.a.client.get("/api/events", params={"page_size": 3}))["items"][0]["event_id"]
        att = self.upload(self.a, "签到证明.txt", b"evidence", event_id=event)
        plain = self.export(self.a, "meeting", cid)
        with zipfile.ZipFile(plain["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        files = container.read_payload(Path(plain["path"]), envelope, p6.PASSWORD)
        self.assertFalse(envelope["attachment_scope"]["included"])
        self.assertGreaterEqual(len(envelope["attachment_scope"]["omitted_ids"]), 1)
        self.assertNotIn(att["attachment_id"], envelope["attachment_scope"]["selected_ids"])
        self.assertNotIn("attachments/", "\n".join(files.keys()))
        self.assertIn("未共享", envelope["attachment_scope"]["notice"])

        preview = self.a.ok(self.a.client.post("/api/packages/scope-preview", json={
            "package_type": "meeting", "conference_ids": [cid], "include_attachments": False}))
        catalog = preview["attachments"]["catalog"]
        self.assertTrue(catalog)
        self.assertIn("name", catalog[0])
        self.assertIn("event_label", catalog[0])
        self.assertIn("risk", catalog[0])
        self.assertEqual(preview["attachments"]["selected_count"], 0)

        chosen = self.export(self.a, "meeting", cid, include_attachments=True,
                             selected_attachment_ids=[att["attachment_id"]])
        with zipfile.ZipFile(chosen["path"]) as outer:
            env2 = json.loads(outer.read("envelope.json"))
        self.assertTrue(env2["attachment_scope"]["included"])
        self.assertEqual(env2["attachment_scope"]["selected_ids"], [att["attachment_id"]])

        plan, commit = self.transfer(self.a, self.b, plain)
        self.assertEqual(commit.status_code, 200, commit.text)
        checks = {c["code"] for c in plan.get("checks") or []}
        self.assertIn("attachment_not_shared", checks, "未共享附件应说明原因，不能判为损坏")

    # ---------------------------------------------------------------- 总览统计
    def test_09_insight_overview_and_drill_are_consistent(self):
        ctx = self.shared_base()
        cid, pids = ctx["cid"], ctx["pids"]
        self.patch_person(self.a, pids[1], province="上海")
        self.checkin(self.b, pids[0])
        self.checkin(self.a, pids[2])
        self.checkin(self.a, pids[0])
        pkg = self.export(self.a, "meeting", cid)
        self.transfer(self.a, self.b, pkg)
        ov = self.b.ok(self.b.client.get(f"/api/conferences/{cid}/insight/overview"))
        self.assertEqual(ov["total"]["registered"], len(ov["items"]))
        self.assertEqual(sum(p["stats"]["registered"] for p in ov["provinces"]), ov["total"]["registered"])
        self.assertEqual({p["key"] for p in ov["provinces"]}, {"江苏", "上海"})
        self.assertEqual(ov["total"]["checked_in"], 2)
        for metric in ("registered", "confirmed", "checked_in", "actual_stayed",
                       "pending_arrangement", "coordination"):
            drill = self.b.ok(self.b.client.get(f"/api/conferences/{cid}/insight/drill",
                                               params={"metric": metric}))
            self.assertEqual(drill["total"], ov["total"][metric], f"{metric} 总览与明细不一致")
            self.assertEqual(len(drill["items"]), drill["total"])
            for province in ov["provinces"]:
                d2 = self.b.ok(self.b.client.get(f"/api/conferences/{cid}/insight/drill",
                                                 params={"metric": metric, "province": province["key"]}))
                self.assertEqual(d2["total"], province["stats"][metric],
                                 f"{province['key']} {metric} 省份统计与明细不一致")

    # ---------------------------------------------------------------- 旧备份兼容
    def test_10_backup_compatibility_report_and_db_only_restore(self):
        self.make_conference(self.a, persons=("张三",))
        backup = self.a.ok(self.a.client.post("/api/backups", json={"reason": "P7 兼容性测试"}))
        report = self.a.ok(self.a.client.get(f"/api/backups/{backup['backup_id']}/compatibility"))
        self.assertEqual(report["restore_mode"], "direct")
        self.assertTrue(report["can_restore"])
        self.assertTrue(report["attachments_complete"])

        folder = self.a.paths.data / backup["path_rel"]
        shutil.rmtree(folder / "attachments", ignore_errors=True)
        shutil.rmtree(folder / "imports", ignore_errors=True)
        (folder / "manifest.json").unlink(missing_ok=True)
        db_only = self.a.ok(self.a.client.get(f"/api/backups/{backup['backup_id']}/compatibility"))
        self.assertFalse(db_only["attachments_complete"])
        self.assertTrue(db_only["can_restore"])
        self.assertIn("只含数据库", "；".join(db_only["limits"]))
        restored = self.a.ok(self.a.client.post(f"/api/backups/{backup['backup_id']}/restore",
                                                json={"confirmed": True, "reason": "仅数据库恢复",
                                                      "allow_data_loss": True}))
        self.assertTrue(restored["ok"])
        self.assertFalse(restored["fully_restored"])
        self.assertTrue(restored["degraded"])

    def test_11_restore_point_inside_write_transaction_does_not_block(self):
        """批量签到会在同一写事务中先建恢复点；备份不得等待该连接自身的写锁。"""
        self.make_conference(self.a, persons=("张三",))
        with closing(connect(self.a.paths.db)) as conn:
            with transaction(conn):
                point = create_restore_point(conn, self.a.paths, reason="事务内恢复点测试")
            self.assertTrue(point["backup_id"])
            self.assertTrue(Path(point["path"]).is_dir())


if __name__ == "__main__":
    unittest.main()
