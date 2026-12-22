"""P6 审查反馈专项核验：共享范围留白、授权视图去重、解密后隐私、
冲突详情要素、业务冲突绕行、暂缓冲突的边界拦截。

这些用例针对 P6 审查意见第 2.1—2.4 节，与 test_p6.py 的 29 项主验收互补。
"""

from __future__ import annotations

import json
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from test_p6 import AUDIT, PASSWORD
import test_p6 as p6
from app.server.db import connect
from app.server.pkg import container


class P6ReviewTests(unittest.TestCase):
    def setUp(self):
        self.h = p6.P6Base("runTest")
        self.h.setUp()
        self.a, self.b, self.base = self.h.a, self.h.b, self.h.base
        for name in ("make_conference", "export", "transfer", "preview", "commit", "patch_person",
                     "assign", "participant", "upload", "shared_base", "strict_transfer", "checkin"):
            setattr(self, name, getattr(self.h, name))

    def tearDown(self):
        self.h.tearDown()    # ---------------------------------------------------------- 2.2 未共享字段
    def test_31_unshared_field_keeps_local_value(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        # 第一次授权共享联系方式，乙实例获得手机号
        pkg = self.export(self.a, "meeting", ctx["cid"], allow_contact=True, include_attachments=False)
        self.strict_transfer(self.a, self.b, pkg)
        phone = self.participant(self.b, ctx["cid"], ctx["pids"][0])["phone"]
        self.assertEqual(phone, "13900000001")

        # 第二次不授权联系方式，只改职务
        self.patch_person(self.a, ctx["pids"][0], position="副院长")
        inc = self.export(self.a, "incremental", ctx["cid"], allow_contact=False,
                          include_attachments=False, include_raw=False)
        preview = self.preview(self.b, inc["path"])
        self.assertEqual(preview.status_code, 200, preview.text)
        plan = preview.json()
        commit = self.commit(self.b, plan)
        self.assertIn(commit.status_code, (200, 409), commit.text)
        person = self.participant(self.b, ctx["cid"], ctx["pids"][0])
        self.assertEqual(person["phone"], phone, "未共享字段不得被空值覆盖")
        self.assertEqual(person["position"], "副院长")
        notes = json.dumps(plan, ensure_ascii=False)
        self.assertIn("未授权共享", notes, "预览应说明该字段因未授权而保留本机值")

    # ---------------------------------------------------------- 2.2 授权视图
    def test_32_same_event_two_views_not_treated_as_tamper(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        self.patch_person(self.a, ctx["pids"][0], position="教授")
        full_view = self.export(self.a, "incremental", ctx["cid"], allow_contact=True)
        self.strict_transfer(self.a, self.b, full_view)
        redacted_view = self.export(self.a, "incremental", ctx["cid"], allow_contact=False,
                                    include_attachments=False, include_raw=False)
        preview = self.preview(self.b, redacted_view["path"])
        self.assertEqual(preview.status_code, 200, preview.text)
        plan = preview.json()
        dup = plan["duplicates"].get("same_content", 0)
        self.assertGreaterEqual(dup, 1, "同一事件的不同授权视图应按事件编号去重")
        self.assertEqual(plan["summary"].get("conflict_total", 0), 0,
                         "授权裁剪不得被判定为来源事件被篡改")
        self.assertEqual(plan["summary"].get("field_conflicts", 0), 0)
        checks = {c["code"] for c in plan.get("checks") or []}
        self.assertNotIn("event_content_mismatch", checks)

    # ---------------------------------------------------------- 2.2 解密后检查
    def test_33_decrypted_payload_has_no_unauthorized_contact(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        phone = "13900000001"
        self.patch_person(self.a, ctx["pids"][0], phone=phone,
                          note=f"备注里也写了{phone}", email="zhangsan@example.com")
        event_id = self.a.ok(self.a.client.get("/api/events", params={"page_size": 5}) )["items"][0]["event_id"]
        self.upload(self.a, f"张三_{phone}_签到证明.txt", b"attachment-body-without-phone", event_id=event_id)
        pkg = self.export(self.a, "meeting", ctx["cid"], allow_contact=False,
                          include_attachments=True, include_raw=False, include_history=True)
        with zipfile.ZipFile(pkg["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        files = container.read_payload(Path(pkg["path"]), envelope, PASSWORD)
        leaked = []
        for name, data in files.items():
            text = data.decode("utf-8", "ignore")
            if phone in text or "zhangsan@example.com" in text:
                leaked.append(name)
        self.assertFalse(leaked, f"解密后仍有未授权联系方式：{leaked}")
        # 事件前后值不得保留手机号字段
        events = [json.loads(l) for l in files["events.jsonl"].decode().splitlines() if l]
        for ev in events:
            for obj in ev.get("objects") or []:
                self.assertIsNone((obj.get("state") or {}).get("phone"))
                self.assertIsNone((obj.get("base_state") or {}).get("phone"))
            for item in ev.get("items") or []:
                self.assertNotIn(str(item.get("field_key") or "").lower(),
                                 {"phone", "mobile", "email", "id_card"})

    # ---------------------------------------------------------- 2.3 冲突详情
    def test_34_conflict_detail_shows_both_sides(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="副教授",
                          reason_text="甲实例根据任职文件更正")
        self.patch_person(self.b, ctx["pids"][0], position="研究员",
                          reason_text="乙实例根据单位公函更正")
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertEqual(commit.status_code, 200, commit.text)
        conflicts = self.a.ok(self.a.client.get("/api/conflicts"))["items"]
        self.assertTrue(conflicts)
        c = conflicts[0]
        self.assertEqual(c["participant_name"], "张三")
        self.assertEqual(c["field_label"], "职务")
        self.assertEqual(c["local_value"], "副教授")
        self.assertEqual(c["incoming_value"], "研究员")
        for key in ("local_operator", "local_reason", "local_source", "local_changed_at",
                    "origin_operator", "origin_reason", "origin_source", "origin_changed_at"):
            self.assertTrue(c.get(key), f"冲突详情缺少 {key}：{c}")

    # ---------------------------------------------------------- 2.3 业务冲突绕行
    def test_35_business_conflict_cannot_use_import_action(self):
        ctx = self.shared_base(rooms=("101",), persons=("张三", "李四", "王五"))
        self.assign(self.a, ctx["cid"], ctx["pids"][0], ctx["rooms"][0])
        self.assign(self.a, ctx["cid"], ctx["pids"][1], ctx["rooms"][0])
        self.assign(self.b, ctx["cid"], ctx["pids"][2], ctx["rooms"][0], mode="exclusive")
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertIn(commit.status_code, (200, 409))
        business = [c for c in self.a.ok(self.a.client.get("/api/conflicts"))["items"]
                    if c["kind"] == "business"]
        self.assertTrue(business, "应识别超容量业务冲突")
        resp = self.a.client.post(f"/api/conflicts/{business[0]['conflict_id']}/resolve",
                                  json={"action": "import", "note": "试图直接采用导入值"})
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn("业务冲突", resp.text)

    # ---------------------------------------------------------- 2.3 暂缓边界
    def test_36_deferred_conflict_blocks_related_only(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="副教授")
        self.patch_person(self.b, ctx["pids"][0], position="研究员")
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertEqual(commit.status_code, 200, commit.text)
        conflict = self.a.ok(self.a.client.get("/api/conflicts"))["items"][0]
        self.a.ok(self.a.client.post(f"/api/conflicts/{conflict['conflict_id']}/resolve",
                                     json={"action": "defer", "note": "等待单位确认"}))

        # 无关联人员仍可正常安排
        self.assign(self.a, ctx["cid"], ctx["pids"][1], ctx["rooms"][1])
        # 冲突涉及人员的新安排必须被拦截
        resp = self.a.client.post(f"/api/participants/{ctx['pids'][0]}/lodging/assign",
                                  json={"conference_id": ctx["cid"], "room_id": ctx["rooms"][0], **AUDIT})
        self.assertEqual(resp.status_code, 409, resp.text)
        self.assertIn("冲突", resp.text)


    # ---------------------------------------------------------- 2.4 本地接口
    def test_37_cross_site_and_foreign_host_rejected(self):
        payload = {"name": "跨站测试会议", "start_date": "2026-12-10", "end_date": "2026-12-11"}
        bad_origin = self.a.client.post("/api/conferences", json=payload,
                                        headers={"origin": "http://evil.example"})
        self.assertEqual(bad_origin.status_code, 403, bad_origin.text)
        self.assertIn("跨站", bad_origin.text)
        bad_host = self.a.client.post("/api/conferences", json=payload,
                                      headers={"host": "evil.example"})
        self.assertEqual(bad_host.status_code, 403, bad_host.text)
        ok = self.a.client.post("/api/conferences", json={**payload, "name": "同源测试会议"},
                                headers={"origin": "http://testserver"})
        self.assertEqual(ok.status_code, 200, ok.text)


    # ---------------------------------------------------------- 2.3 原始事件留存
    def test_38_conflict_resolution_keeps_raw_source_event(self):
        ctx = self.shared_base()
        self.patch_person(self.a, ctx["pids"][0], position="副教授")
        self.patch_person(self.b, ctx["pids"][0], position="研究员")
        inc = self.export(self.b, "incremental", ctx["cid"])
        plan, commit = self.transfer(self.b, self.a, inc)
        self.assertEqual(commit.status_code, 200, commit.text)
        conflict = self.a.ok(self.a.client.get("/api/conflicts"))["items"][0]
        incoming_event = conflict["incoming_event_id"]
        self.a.ok(self.a.client.post(f"/api/conflicts/{conflict['conflict_id']}/resolve",
                                     json={"action": "import", "note": "采用对方更正"}))
        with closing(connect(self.a.paths.db)) as conn:
            raw = conn.execute("SELECT * FROM sync_raw_event WHERE event_id=?", (incoming_event,)).fetchone()
            self.assertIsNotNone(raw, "冲突解决后原始来源事件必须仍可追溯")
            self.assertTrue(raw["payload_json"], "原始事件载荷不得被清空")
            saved = conn.execute("SELECT incoming_event_id FROM sync_conflict WHERE conflict_id=?",
                                 (conflict["conflict_id"],)).fetchone()
            self.assertEqual(saved["incoming_event_id"], incoming_event)


    # ---------------------------------------------------------- 完整备份完整性
    def test_39_full_backup_keeps_all_personal_data(self):
        ctx = self.make_conference(self.a, persons=("张三",))
        pkg = self.export(self.a, "full", allow_contact=False, include_raw=False,
                          include_attachments=False, include_templates=False)
        with zipfile.ZipFile(pkg["path"]) as outer:
            envelope = json.loads(outer.read("envelope.json"))
        self.assertTrue(envelope["scope"]["contains_contact"],
                        "完整备份必须如实标记包含联系方式")
        files = container.read_payload(Path(pkg["path"]), envelope, PASSWORD)
        text = "\n".join(data.decode("utf-8", "ignore") for data in files.values())
        self.assertIn("13900000001", text, "完整备份不得裁掉人员手机号，否则恢复后数据缺失")


if __name__ == "__main__":
    unittest.main()
