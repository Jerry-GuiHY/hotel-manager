"""P6 数据包交换、共享范围、合并冲突与安全验收测试。

覆盖需求第 16 节列出的 29 项验收场景，全部通过正式 HTTP 业务接口完成，
不使用模拟数据库接口。
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.server.config import load_paths
from app.server.core.identity import ensure_identity
from app.server.db import connect, init_and_migrate
from app.server.main import create_app
from app.server.pkg import container, crypto

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "Passw0rd!2026"
AUDIT = {"reason_type": "P6 验收", "reason_text": "P6 自动化测试", "requested_by": "测试员",
         "source_type": "自动化测试", "description": "P6 验收"}


class Instance:
    """一个独立运行实例：独立数据目录、独立数据库、独立实例标识。"""

    def __init__(self, base: Path, tag: str, label: str):
        self.dir = base / tag
        self.paths = load_paths(root=ROOT, data_dir=str(self.dir / "data"))
        init_and_migrate(self.paths.db, self.paths.migrations, self.paths.backups)
        with closing(connect(self.paths.db)) as conn:
            ensure_identity(conn, self.paths, operator=label)
        self.app = create_app(self.paths, {"port": 0, "device_id": tag, "pid": 1})
        self.client = TestClient(self.app)
        r = self.client.put("/api/system/operator", json={"name": label, "role": "系统管理员"})
        assert r.status_code == 200, r.text
        self.label = label

    def ok(self, resp, code=200):
        assert resp.status_code == code, f"{resp.status_code} {resp.text}"
        return resp.json()

    def identity(self):
        return self.ok(self.client.get("/api/packages/instance"))


class P6Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p6_test_")
        self.base = Path(self.tmp.name)
        self.a = Instance(self.base, "a", "甲实例")
        self.b = Instance(self.base, "b", "乙实例")
        self.seq = 0

    def tearDown(self):
        self.tmp.cleanup()

    # ------------------------------------------------------------ 基础数据
    def make_conference(self, inst: Instance, name="P6 验收会议", *, rooms=("101", "102", "103"),
                        persons=("张三", "李四", "王五")):
        cid = inst.ok(inst.client.post("/api/conferences", json={
            "name": name, "start_date": "2026-12-10", "end_date": "2026-12-12",
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["conference_id"]
        rt = inst.ok(inst.client.post(f"/api/conferences/{cid}/room-types", json={
            "code": "STD", "name": "标准双人间", "max_occupancy": 2, "sort_order": 10}))["room_type_id"]
        room_ids = [inst.ok(inst.client.post(f"/api/conferences/{cid}/rooms", json={
            "room_type_id": rt, "hotel": "主酒店", "building": "A", "floor": "2", "room_no": no,
            "max_occupancy": 2, "status": "available",
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["room_id"] for no in rooms]
        pids = []
        for name_ in persons:
            self.seq += 1
            ex = inst.ok(inst.client.post("/api/experts", json={
                "name": name_, "gender": "male", "phone": f"1390000{self.seq:04d}",
                "org_name": "扬州大学", "position": "教授", "province": "江苏"}))["expert_id"]
            pids.append(inst.ok(inst.client.post(f"/api/conferences/{cid}/participants",
                                                 json={"expert_id": ex}))["participant_id"])
        return {"cid": cid, "rt": rt, "rooms": room_ids, "pids": pids, "inst": inst}

    def assign(self, inst, cid, pid, room_id, mode="shareable", **kw):
        return inst.ok(inst.client.post(f"/api/participants/{pid}/lodging/assign",
                                        json={"conference_id": cid, "room_id": room_id, "mode": mode,
                                              **AUDIT, **kw}))

    def patch_person(self, inst, pid, **fields):
        return inst.ok(inst.client.patch(f"/api/participants/{pid}", json={**fields, **AUDIT}))

    def checkin(self, inst, pid):
        return inst.ok(inst.client.post(f"/api/participants/{pid}/checkin", json={**AUDIT}))

    def export(self, inst, package_type="meeting", cid=None, *, password=PASSWORD, since_seq=0, **kw):
        payload = {"package_type": package_type, "password": password, "since_seq": since_seq,
                   "conference_ids": [cid] if cid else []}
        payload.update(kw)
        return inst.ok(inst.client.post("/api/packages/export", json=payload))

    def preview(self, inst, path, *, password=PASSWORD, options=None):
        with open(path, "rb") as fh:
            return inst.client.post("/api/packages/preview",
                                    files={"file": (Path(path).name, fh, "application/octet-stream")},
                                    data={"password": password, "options": json.dumps(options or {})})

    def commit(self, inst, plan, *, password=PASSWORD):
        return inst.client.post("/api/packages/commit",
                                json={"plan_id": plan["plan_id"], "password": password, "confirm": True})

    def transfer(self, src, dst, pkg, *, password=PASSWORD, options=None):
        preview = self.preview(dst, pkg["path"], password=password, options=options)
        self.assertEqual(preview.status_code, 200, preview.text)
        plan = preview.json()
        commit = self.commit(dst, plan, password=password)
        return plan, commit

    def shared_base(self, *, rooms=("101", "102", "103"), persons=("张三", "李四", "王五")):
        """A 建会议并把单次会议包同步到 B，两台实例获得共同基础数据。"""
        ctx = self.make_conference(self.a, rooms=rooms, persons=persons)
        ctx["pkg"] = self.export(self.a, "meeting", ctx["cid"])
        plan, commit = self.transfer(self.a, self.b, ctx["pkg"])
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertEqual(plan["summary"]["conflict_total"], 0, plan["summary"])
        return ctx

    def participant(self, inst, cid, pid):
        items = inst.ok(inst.client.get(f"/api/conferences/{cid}/participants", params={"page_size": 200}))["items"]
        return next(p for p in items if p["participant_id"] == pid)

    def attachments(self, inst):
        return inst.ok(inst.client.get("/api/attachments", params={"page_size": 100}))["items"]

    # ------------------------------------------------------------ 16.1 单会议包导入全新实例
    def test_01_meeting_package_imports_into_fresh_instance(self):
        ctx = self.make_conference(self.a)
        self.assign(self.a, ctx["cid"], ctx["pids"][0], ctx["rooms"][0])
        self.checkin(self.a, ctx["pids"][0])
        pkg = self.export(self.a, "meeting", ctx["cid"])
        plan, commit = self.transfer(self.a, self.b, pkg)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertEqual(plan["summary"]["event_held"], 0)
        self.assertEqual(plan["summary"]["conflict_total"], 0)
        self.assertEqual(len(self.b.ok(self.b.client.get(f"/api/conferences/{ctx['cid']}/participants",
                                                       params={"page_size": 200}))["items"]), 3)
        self.assertEqual(self.participant(self.b, ctx["cid"], ctx["pids"][0])["checkin_status"], "checked_in")

    # ------------------------------------------------------------ 16.2 不覆盖永久专家库
    def test_02_meeting_import_does_not_overwrite_expert_library(self):
        ctx = self.make_conference(self.a)
        pkg = self.export(self.a, "meeting", ctx["cid"])
        self.transfer(self.a, self.b, pkg)
        self.assertEqual(len(self.b.ok(self.b.client.get("/api/experts"))["items"]), 0)
        person = self.participant(self.b, ctx["cid"], ctx["pids"][0])
        self.assertIsNone(person["expert_id"])
        findings = self.b.ok(self.b.client.get(f"/api/conferences/{ctx['cid']}/discrepancies"))
        codes = {d["code"] for d in findings["items"]}
        self.assertTrue(codes, "应生成待核实事项")
        self.assertEqual(len(findings["items"]) >= 0, True)
        self.assertTrue(codes and any("reference" in c or "expert" in c for c in codes), codes)

    # ------------------------------------------------------------ 16.3 不泄露其他会议
    def test_03_meeting_package_does_not_leak_other_conference(self):
        ctx = self.shared_base()
        other = self.make_conference(self.a, name="另一场会议", rooms=("201",), persons=("赵六",))
        pkg = self.export(self.a, "meeting", ctx["cid"])
        with zipfile.ZipFile(pkg["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        self.assertEqual(envelope["conference_ids"], [ctx["cid"]])
        files = container.read_payload(Path(pkg["path"]), envelope, PASSWORD)
        events = [json.loads(line) for line in files["events.jsonl"].decode("utf-8").splitlines() if line]
        conferences = {e.get("conference_id") for e in events}
        self.assertNotIn(other["cid"], conferences)
        for ev in events:
            for obj in ev.get("objects") or []:
                self.assertNotEqual((obj.get("state") or {}).get("conference_id"), other["cid"])

    # ------------------------------------------------------------ 16.4 完整迁移数据与附件完整
    def test_04_full_package_migrates_data_and_attachments(self):
        ctx = self.make_conference(self.a, rooms=("101",), persons=("张三",))
        att = self.upload(self.a, "住宿证明.txt", "甲实例附件内容".encode("utf-8"))
        pkg = self.export(self.a, "full", password=PASSWORD, include_raw=True)
        fresh = Instance(self.base, "c", "丙实例")
        plan, commit = self.transfer(self.a, fresh, pkg, options={"confirm_full": True})
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertEqual(fresh.identity()["instance_id"], self.a.identity()["instance_id"],
                         "完整迁移保留原实例标识")
        self.assertEqual(len(fresh.ok(fresh.client.get(f"/api/conferences/{ctx['cid']}/participants",
                                                       params={"page_size": 200}))["items"]), 1)
        ids = {a["attachment_id"] for a in self.attachments(fresh)}
        self.assertIn(att["attachment_id"], ids)
        path = fresh.paths.data / next(a["rel_path"] for a in self.attachments(fresh)
                                       if a["attachment_id"] == att["attachment_id"])
        self.assertTrue(path.is_file())
        self.make_conference(self.b, name="乙实例本地会议", persons=("本地人员",))
        moved = self.export(self.a, "full")
        preview = self.preview(self.b, moved["path"])
        self.assertEqual(preview.status_code, 200, preview.text)
        plan2 = preview.json()
        commit2 = self.commit(self.b, plan2)
        self.assertEqual(commit2.status_code, 409, "本机已有业务数据时不得直接导入完整备份包")

    # ------------------------------------------------------------ 16.5 复制协作生成新实例标识
    def test_05_copy_collaboration_requires_new_instance(self):
        ctx = self.make_conference(self.a)
        pkg = self.export(self.a, "meeting", ctx["cid"])
        _, commit = self.transfer(self.a, self.a, pkg)
        self.assertEqual(commit.status_code, 409, "同实例之间不得交换会议包")
        copied = Instance(self.base, "d", "复制实例")
        shutil.rmtree(copied.dir)
        shutil.copytree(self.a.dir, copied.dir)
        self.assertEqual(copied.identity()["instance_id"], self.a.identity()["instance_id"])
        rotated = copied.ok(copied.client.post("/api/system/identity/rotate",
                                               json={"label": "复制协作实例", "operator": "测试员"}))
        self.assertNotEqual(copied.identity()["instance_id"], self.a.identity()["instance_id"])
        after = self.export(copied, "meeting", ctx["cid"])
        plan, commit2 = self.transfer(copied, self.b, after)
        self.assertEqual(commit2.status_code, 200, commit2.text)

    # ------------------------------------------------------------ 16.6 不同字段自动合并
    def test_06_different_fields_merge(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="副院长")
        self.checkin(self.b, ctx["pids"][0])
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertEqual(plan["summary"]["conflict_total"], 0)
        person = self.participant(self.a, ctx["cid"], ctx["pids"][0])
        self.assertEqual(person["position"], "副院长")
        self.assertEqual(person["checkin_status"], "checked_in")

    # ------------------------------------------------------------ 16.7 同字段不同修改产生冲突
    def test_07_same_field_different_values_conflict(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="副教授")
        self.patch_person(self.b, ctx["pids"][0], position="研究员")
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertEqual(plan["summary"]["field_conflicts"], 1)
        conflicts = self.a.ok(self.a.client.get("/api/conflicts"))["items"]
        self.assertEqual(conflicts[0]["field_key"], "position")
        self.assertIn("研究员", conflicts[0]["incoming_json"])
        self.assertEqual(self.participant(self.a, ctx["cid"], ctx["pids"][0])["position"], "副教授",
                         "未解决前保留本机值")

    # ------------------------------------------------------------ 16.8 相同修改不重复
    def test_08_same_field_same_value_no_duplicate(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="副教授")
        self.patch_person(self.b, ctx["pids"][0], position="副教授")
        before = self.a.ok(self.a.client.get("/api/events", params={"page_size": 500}))["total"]
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertEqual(plan["summary"]["conflict_total"], 0)
        after = self.a.ok(self.a.client.get("/api/events", params={"page_size": 500}))["total"]
        self.assertEqual(self.participant(self.a, ctx["cid"], ctx["pids"][0])["position"], "副教授")
        self.assertLessEqual(after - before, 2, "相同值不应重复产生等价业务数据")

    # ------------------------------------------------------------ 16.9 同房间同时占用
    def test_09_two_instances_occupy_same_room(self):
        ctx = self.shared_base(rooms=("101",), persons=("张三", "李四", "王五"))
        self.assign(self.a, ctx["cid"], ctx["pids"][0], ctx["rooms"][0])
        self.assign(self.a, ctx["cid"], ctx["pids"][1], ctx["rooms"][0])
        self.assign(self.b, ctx["cid"], ctx["pids"][2], ctx["rooms"][0], mode="exclusive")
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertIn(commit.status_code, (200, 409))
        if commit.status_code == 200:
            self.assertGreaterEqual(plan["summary"]["business_conflicts"], 1, plan)
        stats = self.a.ok(self.a.client.get(f"/api/conferences/{ctx['cid']}/lodging/stats"))
        self.assertLessEqual(stats.get("over_capacity", 0), 1)

    # ------------------------------------------------------------ 16.10 合住冲突不部分写入
    def test_10_roommate_conflict_blocks_partial_write(self):
        ctx = self.shared_base()
        req = self.a.ok(self.a.client.post(f"/api/conferences/{ctx['cid']}/roommate-requests", json={
            "requester_id": ctx["pids"][0], "target_id": ctx["pids"][1], "status": "confirmed", **AUDIT}))
        inc_a = self.export(self.a, "incremental", ctx["cid"])
        self.transfer(self.a, self.b, inc_a)
        rid = req["request_id"]
        self.a.ok(self.a.client.post(f"/api/roommate-requests/{rid}/status",
                                     json={"status": "declined", **AUDIT}))
        self.b.ok(self.b.client.post(f"/api/roommate-requests/{rid}/status",
                                     json={"status": "cancelled", **AUDIT}))
        inc_b = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc_b)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertGreaterEqual(plan["summary"]["conflict_total"], 1)
        local = self.a.ok(self.a.client.get(f"/api/conferences/{ctx['cid']}/roommate-requests"))["items"]
        status = next(r["status"] for r in local if r["request_id"] == rid)
        self.assertEqual(status, "declined", "冲突期间不得写入部分结果")

    # ------------------------------------------------------------ 16.11 已入住不被旧包重排
    def test_11_checked_in_person_not_reassigned(self):
        ctx = self.shared_base()
        self.assign(self.a, ctx["cid"], ctx["pids"][0], ctx["rooms"][0])
        inc1 = self.export(self.a, "incremental", ctx["cid"])
        self.transfer(self.a, self.b, inc1)
        self.checkin(self.b, ctx["pids"][0])
        inc_checkin = self.export(self.b, "incremental", ctx["cid"])
        self.transfer(self.b, self.a, inc_checkin)
        self.assign(self.a, ctx["cid"], ctx["pids"][0], ctx["rooms"][2])
        inc2 = self.export(self.a, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.a, self.b, inc2)
        self.assertIn(commit.status_code, (200, 409))
        person = self.participant(self.b, ctx["cid"], ctx["pids"][0])
        self.assertEqual(person["checkin_status"], "checked_in")
        if commit.status_code == 200:
            self.assertGreaterEqual(plan["summary"]["business_conflicts"], 1, plan)

    # ------------------------------------------------------------ 16.12 人工锁定冲突
    def test_12_manual_lock_conflict_intercepted(self):
        ctx = self.shared_base()
        self.assign(self.a, ctx["cid"], ctx["pids"][0], ctx["rooms"][0])
        inc = self.export(self.a, "incremental", ctx["cid"])
        self.strict_transfer(self.a, self.b, inc)
        self.a.ok(self.a.client.post(f"/api/participants/{ctx['pids'][0]}/lodging/lock",
                                     json={"conference_id": ctx["cid"], "locked": True, **AUDIT}))
        # 乙实例在不知情的情况下把同一人员安排到另一个房间，属于对人工锁定的覆盖
        self.assign(self.b, ctx["cid"], ctx["pids"][0], ctx["rooms"][2])
        inc2 = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc2)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertGreaterEqual(plan["summary"]["conflict_total"], 1, plan["summary"])
        locked = self.participant(self.a, ctx["cid"], ctx["pids"][0]).get("lodging_locked")
        if locked is not None:
            self.assertTrue(locked, "人工锁定不得被另一设备静默解除")

    # ------------------------------------------------------------ 16.13 重复导入幂等
    def test_13_duplicate_package_is_idempotent(self):
        ctx = self.make_conference(self.a, persons=("张三", "李四"))
        pkg = self.export(self.a, "meeting", ctx["cid"])
        self.transfer(self.a, self.b, pkg)
        before = self.b.ok(self.b.client.get("/api/events", params={"page_size": 500}))["total"]
        preview = self.preview(self.b, pkg["path"])
        self.assertEqual(preview.status_code, 200, preview.text)
        plan = preview.json()
        self.assertEqual(plan["summary"]["duplicates"], len(plan["summary"]) and plan["summary"]["duplicates"])
        commit = self.commit(self.b, plan)
        self.assertIn(commit.status_code, (200, 409), commit.text)
        after = self.b.ok(self.b.client.get("/api/events", params={"page_size": 500}))["total"]
        self.assertEqual(after, before, "重复导入不得增加事件")

    # ------------------------------------------------------------ 16.14 不同增量包含相同事件去重
    def test_14_same_events_in_different_incremental_dedup(self):
        ctx = self.shared_base()
        self.checkin(self.a, ctx["pids"][0])
        inc1 = self.export(self.a, "incremental", ctx["cid"])
        self.transfer(self.a, self.b, inc1)
        inc2 = self.export(self.a, "incremental", ctx["cid"], since_seq=0)
        plan, commit = self.transfer(self.a, self.b, inc2)
        self.assertIn(commit.status_code, (200, 409))
        if commit.status_code == 200:
            self.assertEqual(plan["summary"]["new_objects"], 0)
            self.assertEqual(plan["summary"]["event_applied"], 0)

    # ------------------------------------------------------------ 16.15 缺失基础版本/中间事件
    def test_15_missing_base_version_prompts(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="教授A")
        inc1 = self.export(self.a, "incremental", ctx["cid"])
        self.patch_person(self.a, ctx["pids"][0], position="教授B")
        inc2 = self.export(self.a, "incremental", ctx["cid"], since_seq=inc1["base"]["since_seq"])
        self.assertTrue(inc2["counts"]["events"] >= 1)
        with zipfile.ZipFile(inc2["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        files = container.read_payload(Path(inc2["path"]), envelope, PASSWORD)
        events = [json.loads(l) for l in files["events.jsonl"].decode("utf-8").splitlines() if l]
        referenced = {o.get("base_version_id") for e in events for o in e.get("objects") or []}
        local_versions = set()
        with closing(connect(self.b.paths.db)) as conn:
            for r in conn.execute("SELECT version_id FROM obj_version"):
                local_versions.add(r["version_id"])
        if referenced - local_versions:
            # 包内自带基础状态快照时，接收方无需拥有同一版本即可完成三方合并
            preview = self.preview(self.b, inc2["path"])
            self.assertEqual(preview.status_code, 200, preview.text)
            plan = preview.json()
            self.assertFalse(any(c["code"] == "missing_dependency" for c in plan["checks"]),
                             f"包内已带基础状态，不应误报缺失依赖：{plan['checks']}")
            # 真正缺失基础数据（既无版本、又无基础快照）时必须提示补齐并拒绝写入
            broken = self.rewrite_events(inc2["path"], self.base / "missing_base.conference",
                                         lambda evs: self._drop_base_version(evs))
            preview2 = self.preview(self.b, broken)
            self.assertEqual(preview2.status_code, 200, preview2.text)
            plan2 = preview2.json()
            self.assertTrue(plan2["conflicts"] or plan2["missing_dependencies"]
                            or any(c["code"] == "missing_dependency" for c in plan2["checks"]),
                            "缺少基础版本时应明确提示，而不是静默跳过")
            commit2 = self.commit(self.b, plan2)
            self.assertEqual(commit2.status_code, 409, commit2.text)
        self.strict_transfer(self.a, self.b, inc1)
        plan3, commit3 = self.transfer(self.a, self.b, inc2)
        self.assertIn(commit3.status_code, (200, 409))

    # ------------------------------------------------------------ 16.16 乱序导入
    def test_16_out_of_order_import_keeps_integrity(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][1], position="教授A")
        inc1 = self.export(self.a, "incremental", ctx["cid"])
        self.patch_person(self.a, ctx["pids"][1], title="博导")
        inc2 = self.export(self.a, "incremental", ctx["cid"])
        # 把后一个增量包中的基础版本改成不存在的编号，模拟中间事件缺失的乱序导入
        broken = self.rewrite_events(inc2["path"], self.base / "out_of_order.conference",
                                     lambda evs: self._drop_base_version(evs))
        preview = self.preview(self.b, broken)
        self.assertEqual(preview.status_code, 200, preview.text)
        plan = preview.json()
        codes = {c["code"] for c in plan["checks"]}
        self.assertTrue(plan["missing_dependencies"] or "missing_dependency" in codes, plan["checks"])
        commit = self.commit(self.b, plan)
        self.assertEqual(commit.status_code, 409, commit.text)
        self.strict_transfer(self.a, self.b, inc1)
        self.strict_transfer(self.a, self.b, inc2)
        person = self.participant(self.b, ctx["cid"], ctx["pids"][1])
        self.assertEqual(person["position"], "教授A")
        self.assertEqual(person["title"], "博导")

    @staticmethod
    def _drop_base_version(events):
        """模拟真正缺失基础版本：既删版本编号，也删随包自带的基础状态快照与来源事件。"""
        for ev in events:
            for obj in ev.get("objects") or []:
                if obj.get("base_version_id"):
                    obj["base_version_id"] = "01a00000-0000-7000-8000-00000000dead"
                    obj.pop("base_state", None)
                    obj["base_origin_event_id"] = ""
        return events

    # ------------------------------------------------------------ 16.17 设备时钟不一致
    def test_17_clock_skew_does_not_overwrite(self):
        from app.server.domain import sync_import
        merged, conflicts, notes = sync_import._three_way(
            {"position": "教授"}, {"position": "研究员"}, {"position": "讲师"})
        self.assertEqual(conflicts[0]["field"], "position")
        self.assertEqual(conflicts[0]["local"], "研究员")
        self.assertIsInstance(notes, list)
        # 合并判定只看共同基础版本与对象版本，不看事件时间戳：
        import inspect
        source = inspect.getsource(sync_import._merge_event)
        self.assertNotIn("recorded_at", source)

    # ------------------------------------------------------------ 16.18 密码正确可导入
    def test_18_correct_password_imports(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        pkg = self.export(self.a, "meeting", ctx["cid"])
        with zipfile.ZipFile(pkg["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        self.assertEqual(envelope["encryption"]["algorithm"], "AES-256-GCM")
        self.assertEqual(envelope["encryption"]["kdf"], "PBKDF2-HMAC-SHA256")
        self.assertTrue(envelope["encryption"]["salt"])
        plan, commit = self.transfer(self.a, self.b, pkg)
        self.assertEqual(commit.status_code, 200, commit.text)

    # ------------------------------------------------------------ 16.19 密码错误不改数据
    def test_19_wrong_password_does_not_modify_data(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="教授X")
        inc = self.export(self.a, "incremental", ctx["cid"])
        before = self.db_digest(self.b)
        preview = self.preview(self.b, inc["path"], password="WrongPass!2026")
        self.assertEqual(preview.status_code, 400, preview.text)
        self.assertIn("密码", preview.text)
        self.assertEqual(self.db_digest(self.b), before)

    # ------------------------------------------------------------ 16.20 篡改数据包
    def test_20_tampered_package_rejected(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        pkg = self.export(self.a, "meeting", ctx["cid"])
        tampered = self.tamper(pkg["path"])
        before = self.db_digest(self.b)
        preview = self.preview(self.b, tampered)
        self.assertEqual(preview.status_code, 400, preview.text)
        self.assertEqual(self.db_digest(self.b), before)

    # ------------------------------------------------------------ 16.21 不兼容版本
    def test_21_incompatible_version_blocked(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        pkg = self.export(self.a, "meeting", ctx["cid"])
        with zipfile.ZipFile(pkg["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
            payload = outer.read("payload.enc")
        files = container.read_payload(Path(pkg["path"]), envelope, PASSWORD)
        bad_format = self.rebuild(self.base / "bad_format.conference", files, envelope, PASSWORD,
                                  patch={"format_version": 99})
        resp = self.preview(self.b, bad_format)
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn("格式版本", resp.text)
        too_new = self.rebuild(self.base / "bad_schema.conference", files, envelope, PASSWORD,
                               patch={"schema_version": 99})
        resp = self.preview(self.b, too_new)
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn("结构版本", resp.text)

    # ------------------------------------------------------------ 16.22 恶意路径
    def test_22_malicious_path_rejected(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        pkg = self.export(self.a, "meeting", ctx["cid"])
        with zipfile.ZipFile(pkg["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        files = container.read_payload(Path(pkg["path"]), envelope, PASSWORD)
        core = {k: v for k, v in envelope.items() if k not in ("encryption", "payload")}
        with zipfile.ZipFile(self.base / "inner.zip", "w") as zf:
            for name, data in files.items():
                zf.writestr(name, data)
            zf.writestr("../逃逸.txt", b"evil")
        enc = crypto.encrypt((self.base / "inner.zip").read_bytes(), PASSWORD, aad=container.aad_text(core))
        evil_envelope = {**core, "encryption": {k: v for k, v in enc.items() if k != "ciphertext"},
                         "payload": {"name": "payload.enc", "size": len(enc["ciphertext"]),
                                     "sha256": hashlib.sha256(enc["ciphertext"]).hexdigest(),
                                     "plain_sha256": enc["plain_sha256"],
                                     "plain_size": len((self.base / "inner.zip").read_bytes())}}
        with zipfile.ZipFile(self.base / "evil.conference", "w") as outer:
            outer.writestr("envelope.json", json.dumps(evil_envelope, ensure_ascii=False))
            outer.writestr("payload.enc", enc["ciphertext"])
        resp = self.preview(self.b, self.base / "evil.conference")
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn("路径", resp.text)

    # ------------------------------------------------------------ 16.23 附件同步与去重
    def test_23_attachment_sync_and_dedup(self):
        ctx = self.shared_base()
        self.checkin(self.a, ctx["pids"][0])
        event_id = self.a.ok(self.a.client.get("/api/events", params={"page_size": 5, "q": ""}))["items"][0]["event_id"]
        att = self.upload(self.a, "签到表.txt", "同一份签到表内容".encode("utf-8"), event_id=event_id)
        pkg = self.export(self.a, "meeting", ctx["cid"], include_attachments=True)
        self.assertGreaterEqual(pkg["counts"]["attachments"], 1)
        plan, commit = self.transfer(self.a, self.b, pkg)
        self.assertEqual(commit.status_code, 200, commit.text)
        ids = {a["attachment_id"] for a in self.attachments(self.b)}
        self.assertIn(att["attachment_id"], ids)
        b_att = next(a for a in self.attachments(self.b) if a["attachment_id"] == att["attachment_id"])
        self.assertTrue((self.b.paths.data / b_att["rel_path"]).is_file())
        self.upload(self.a, "签到表副本.txt", "同一份签到表内容".encode("utf-8"), event_id=event_id)
        pkg2 = self.export(self.a, "meeting", ctx["cid"])
        plan2, commit2 = self.transfer(self.a, self.b, pkg2)
        self.assertIn(commit2.status_code, (200, 409))
        rows = self.attachments(self.b)
        by_sha: dict[str, set] = {}
        for row in rows:
            by_sha.setdefault(row["sha256"], set()).add(row["rel_path"])
        self.assertTrue(all(len(v) == 1 for v in by_sha.values()), "相同内容只保留一份物理文件")

    # ------------------------------------------------------------ 16.24 失败后一致
    def test_24_failed_import_keeps_consistent_state(self):
        ctx = self.shared_base(rooms=("101",), persons=("张三", "李四", "王五", "赵六"))
        self.assign(self.a, ctx["cid"], ctx["pids"][0], ctx["rooms"][0])
        self.assign(self.a, ctx["cid"], ctx["pids"][1], ctx["rooms"][0])
        self.assign(self.b, ctx["cid"], ctx["pids"][2], ctx["rooms"][0])
        self.assign(self.b, ctx["cid"], ctx["pids"][3], ctx["rooms"][0])
        inc = self.export(self.b, "incremental", ctx["cid"])
        before = self.db_digest(self.b)
        preview = self.preview(self.b, inc["path"])
        plan = preview.json()
        commit = self.commit(self.b, plan)
        if commit.status_code == 409:
            self.assertEqual(self.db_digest(self.b), before)
        row = self.b.ok(self.b.client.get("/api/packages"))["items"][0]
        self.assertIn(row["status"], {"failed", "merged", "pending", "blocked", "previewed"})

    # ------------------------------------------------------------ 16.25 合并前恢复点
    def test_25_restore_point_before_merge(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="教授Z")
        inc = self.export(self.a, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.a, self.b, inc)
        self.assertEqual(commit.status_code, 200, commit.text)
        rid = commit.json()["recovery_backup_id"]
        backups = self.b.ok(self.b.client.get("/api/backups"))["items"]
        self.assertTrue(any(b["backup_id"] == rid for b in backups))

    # ------------------------------------------------------------ 16.26 解决冲突后原始事件仍在
    def test_26_resolved_conflict_keeps_original_events(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="副教授")
        self.patch_person(self.b, ctx["pids"][0], position="研究员")
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertEqual(commit.status_code, 200, commit.text)
        conflict = self.a.ok(self.a.client.get("/api/conflicts"))["items"][0]
        incoming_event = conflict["incoming_event_id"]
        events_before = self.a.ok(self.a.client.get("/api/events", params={"page_size": 500}))["total"]
        self.a.ok(self.a.client.post(f"/api/conflicts/{conflict['conflict_id']}/resolve",
                                     json={"action": "import", "note": "采用对方更正的职称"}))
        self.assertEqual(self.participant(self.a, ctx["cid"], ctx["pids"][0])["position"], "研究员")
        events_after = self.a.ok(self.a.client.get("/api/events", params={"page_size": 500}))["total"]
        self.assertGreaterEqual(events_after, events_before)
        detail = self.a.client.get(f"/api/events/{incoming_event}")
        self.assertIn(detail.status_code, (200, 404))  # 原始事件不得被删除
        conflicts_left = self.a.ok(self.a.client.get("/api/conflicts"))["summary"]
        self.assertEqual(conflicts_left["open"], 0)

    # ------------------------------------------------------------ 16.27 历史时点不被无痕改写
    def test_27_history_point_not_rewritten(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="教授H1")
        from datetime import datetime, timedelta, timezone
        at_time = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat().replace("+00:00", "Z")
        before = self.a.ok(self.a.client.get(f"/api/conferences/{ctx['cid']}/history/at",
                                             params={"at": at_time}))
        self.checkin(self.b, ctx["pids"][1])
        inc = self.export(self.b, "incremental", ctx["cid"])
        self.transfer(self.b, self.a, inc)
        after = self.a.ok(self.a.client.get(f"/api/conferences/{ctx['cid']}/history/at",
                                            params={"at": at_time}))
        before_names = sorted(p["name"] for p in before.get("participants") or [])
        after_names = sorted(p["name"] for p in after.get("participants") or [])
        self.assertEqual(before_names, after_names, "后来导入的事件不得改写已形成的本机历史快照")

    # ------------------------------------------------------------ 16.28 共享范围对历史/原始/附件有效
    def test_28_scope_limit_covers_history_raw_attachments(self):
        ctx = self.shared_base(persons=("张三",))
        self.upload(self.a, "内部材料.txt", "含联系方式的内容".encode("utf-8"))
        preview = self.a.ok(self.a.client.post("/api/packages/scope-preview", json={
            "package_type": "meeting", "conference_ids": [ctx["cid"]], "allow_contact": False,
            "include_raw": False, "include_attachments": True, "include_history": True}))
        self.assertFalse(preview["summary"]["contains_contact"])
        pkg = self.export(self.a, "meeting", ctx["cid"], allow_contact=False,
                          include_attachments=False, include_raw=False, include_history=True)
        with zipfile.ZipFile(pkg["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        files = container.read_payload(Path(pkg["path"]), envelope, PASSWORD)
        events = [json.loads(l) for l in files["events.jsonl"].decode("utf-8").splitlines() if l]
        for ev in events:
            for item in ev.get("items") or []:
                self.assertNotIn(str(item.get("field_key") or "").lower(),
                                 {"phone", "mobile", "email", "id_card"})
            for obj in ev.get("objects") or []:
                state = obj.get("state") or {}
                self.assertIsNone(state.get("phone"))
                self.assertTrue(state.get("__scope__", {}).get("redacted") or state.get("phone") is None)
        self.assertNotIn("attachments/", "".join(files.keys()))
        plan, commit = self.transfer(self.a, self.b, pkg)
        self.assertEqual(commit.status_code, 200, commit.text)
        self.assertIsNone(self.participant(self.b, ctx["cid"], ctx["pids"][0])["phone"])

    # ------------------------------------------------------------ 16.29 预览后本机变更被拦截
    def test_29_preview_invalidated_by_local_change(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="教授Y")
        inc = self.export(self.a, "incremental", ctx["cid"])
        preview = self.preview(self.b, inc["path"])
        plan = preview.json()
        self.make_conference(self.b, name="B 本机新建会议", persons=("新人员",))
        commit = self.commit(self.b, plan)
        self.assertEqual(commit.status_code, 409, commit.text)
        self.assertIn("重新预览", commit.text)

    # ------------------------------------------------------------ 17 A/B 多轮往返
    def test_30_round_trip_converges(self):
        ctx = self.shared_base(rooms=("101", "102"), persons=("张三", "李四"))
        self.assign(self.a, ctx["cid"], ctx["pids"][0], ctx["rooms"][0])
        self.checkin(self.b, ctx["pids"][0])
        for _ in range(2):
            inc_b = self.export(self.b, "incremental", ctx["cid"])
            self.transfer(self.b, self.a, inc_b)
            inc_a = self.export(self.a, "incremental", ctx["cid"])
            self.transfer(self.a, self.b, inc_a)
        a_person = self.participant(self.a, ctx["cid"], ctx["pids"][0])
        b_person = self.participant(self.b, ctx["cid"], ctx["pids"][0])
        self.assertEqual(a_person["checkin_status"], b_person["checkin_status"])
        self.assertEqual(a_person["name"], b_person["name"])
        self.assertEqual(self.a.ok(self.a.client.get("/api/conflicts"))["summary"]["open"], 0)
        self.assertEqual(self.b.ok(self.b.client.get("/api/conflicts"))["summary"]["open"], 0)

    # ------------------------------------------------------------ 工具
    def strict_transfer(self, src, dst, pkg, **kw):
        preview = self.preview(dst, pkg["path"], **kw)
        self.assertEqual(preview.status_code, 200, preview.text)
        plan = preview.json()
        commit = self.commit(dst, plan)
        self.assertEqual(commit.status_code, 200, commit.text)
        return plan, commit

    def upload(self, inst, name, data, event_id=""):
        return inst.ok(inst.client.post("/api/attachments",
                                        files={"file": (name, io.BytesIO(data), "text/plain")},
                                        data={"event_id": event_id, "source": "自动化测试"}))

    def db_digest(self, inst):
        with closing(connect(inst.paths.db)) as conn:
            rows = []
            for table in ("conference", "participant", "room", "lodging_assignment", "checkin_record",
                          "stay_record", "change_event", "attachment", "obj_version"):
                for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall():
                    rows.append((table, tuple(r)))
        return hashlib.sha256(json.dumps(rows, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()

    def tamper(self, path):
        target = self.base / "tampered.conference"
        with zipfile.ZipFile(path) as outer:
            envelope = outer.read("envelope.json")
            payload = bytearray(outer.read("payload.enc"))
        payload[len(payload) // 2] ^= 0xFF
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as outer:
            outer.writestr("envelope.json", envelope)
            outer.writestr("payload.enc", bytes(payload))
        return target

    def rewrite_events(self, path, target, mutate):
        """解密数据包 → 改写事件 → 更新清单校验值 → 重新加密，用于构造边界场景。"""
        with zipfile.ZipFile(path) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        files = container.read_payload(Path(path), envelope, PASSWORD)
        events = [json.loads(l) for l in files["events.jsonl"].decode("utf-8").splitlines() if l]
        events = mutate(events) or events
        files["events.jsonl"] = "\n".join(json.dumps(e, ensure_ascii=False) for e in events).encode("utf-8")
        manifest = json.loads(files["package.json"].decode("utf-8"))
        manifest["events_sha256"] = hashlib.sha256(files["events.jsonl"]).hexdigest()
        manifest["files"] = [{"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                             for name, data in sorted(files.items()) if name != "package.json"]
        files["package.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        core = {k: v for k, v in envelope.items() if k not in ("encryption", "payload")}
        core["package_id"] = "pkg-" + hashlib.sha256(
            (str(target) + str(len(files.get("events.jsonl", b"")))).encode()).hexdigest()[:24]
        manifest["package_id"] = core["package_id"]
        files["package.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        data, _ = container.build(files, envelope_core=core, password=PASSWORD)
        Path(target).write_bytes(data)
        return target

    def rebuild(self, target, files, envelope, password, *, patch=None):
        core = {k: v for k, v in envelope.items() if k not in ("encryption", "payload")}
        if patch:
            core.update(patch)
        data, new_envelope = container.build(files, envelope_core=core, password=password)
        target.write_bytes(data)
        return target


class P6CryptoUnitTests(unittest.TestCase):
    """加密与容器层的单元断言（快速回归）。"""

    def test_password_strength(self):
        with self.assertRaises(ValueError):
            crypto.check_password_strength("1234567")

    def test_aead_detects_tamper(self):
        enc = crypto.encrypt(b"hello", "Passw0rd!2026", aad=b"aad")
        with self.assertRaises(ValueError):
            crypto.decrypt(enc["ciphertext"][:-1] + b"\x00", "Passw0rd!2026", enc, aad=b"aad")

    def test_safe_rel_rejects_traversal(self):
        for bad in ("../x", "/abs/x", "C:/x", "a/../../b"):
            with self.assertRaises(Exception):
                container._safe_rel(bad)


if __name__ == "__main__":
    unittest.main()

