"""P1 业务与底层机制自动化测试。"""

from __future__ import annotations

import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.server.config import load_paths
from app.server.core import attachments as attachment_core
from app.server.core.identity import ensure_identity
from app.server.db import connect, init_and_migrate
from app.server.main import create_app

ROOT = Path(__file__).resolve().parents[1]
AUDIT = {
    "reason_type": "补充信息", "reason_text": "测试变更", "requested_by": "测试员",
    "source_type": "自动化测试", "description": "自动化测试变更",
}


class P1Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p1_test_")
        self.paths = load_paths(root=ROOT, data_dir=str(Path(self.tmp.name) / "data"))
        init_and_migrate(self.paths.db, self.paths.migrations, self.paths.backups)
        with closing(connect(self.paths.db)) as conn:
            ensure_identity(conn, self.paths, operator="测试")
        self.app = create_app(self.paths, {"port": 0, "device_id": "t", "pid": 1})
        self.client = TestClient(self.app)
        self.client.put("/api/system/operator", json={"name": "测试员", "role": "自动化"})

    def tearDown(self):
        self.tmp.cleanup()

    def ok(self, resp, code=200):
        self.assertEqual(resp.status_code, code, resp.text)
        return resp.json()

    def conference(self, name="测试会议"):
        return self.ok(self.client.post("/api/conferences", json={"name": name}))["conference_id"]

    def org(self):
        return self.ok(self.client.post("/api/orgs", json={"standard_name": "测试大学", "province": "江苏省"}))["org_id"]

    def expert(self, name="张三", phone="13800000001"):
        return self.ok(self.client.post("/api/experts", json={"name": name, "phone": phone}))["expert_id"]


class ConferenceTests(P1Base):
    def test_update_requires_reason_and_archive(self):
        cid = self.conference()
        self.assertEqual(self.client.patch(f"/api/conferences/{cid}", json={"note": "x"}).status_code, 422)
        self.ok(self.client.patch(f"/api/conferences/{cid}", json={"note": "x", **AUDIT}))
        self.ok(self.client.post(f"/api/conferences/{cid}/archive", json=AUDIT))
        detail = self.ok(self.client.get(f"/api/conferences/{cid}"))
        self.assertEqual(detail["status"], "archived")

    def test_conference_field_copy_and_scope(self):
        c1 = self.conference("源会议")
        c2 = self.conference("目标会议")
        self.ok(self.client.post("/api/fields", json={
            "key": "room_pref", "label": "房型", "data_type": "select", "scope": "participant",
            "conference_id": c1, "options": [{"code": "single", "label": "单人间"}], **AUDIT,
        }))
        res = self.ok(self.client.post(f"/api/conferences/{c2}/copy-fields",
                                       json={"source_conference_id": c1, **AUDIT}))
        self.assertEqual(res["copied"], 1)
        fields = self.ok(self.client.get(f"/api/fields?scope=participant&conference_id={c2}&conference_only=true"))
        self.assertEqual(fields["items"][0]["key"], "room_pref")
        self.assertEqual(fields["items"][0]["conference_id"], c2)


class FieldTests(P1Base):
    def test_locked_field_key_immutable(self):
        fields = self.ok(self.client.get("/api/fields?scope=expert"))
        name = next(f for f in fields["items"] if f["key"] == "name")
        self.assertTrue(name["is_locked"])
        resp = self.client.patch(f"/api/fields/{name['field_id']}", json={"key": "new_name", **AUDIT})
        self.assertEqual(resp.status_code, 400, resp.text)
        self.ok(self.client.patch(f"/api/fields/{name['field_id']}", json={"label": "专家姓名", **AUDIT}))

    def test_select_requires_options(self):
        resp = self.client.post("/api/fields", json={
            "key": "bad_select", "label": "错误字段", "data_type": "select", "scope": "expert", **AUDIT,
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn("选项", resp.json()["detail"])


class ParticipantTests(P1Base):
    def test_snapshot_separate_and_optional_sync(self):
        cid = self.conference()
        eid = self.expert()
        pid = self.ok(self.client.post(f"/api/conferences/{cid}/participants", json={"expert_id": eid}))["participant_id"]
        self.ok(self.client.patch(f"/api/participants/{pid}", json={
            "changes": {"title": "教授"}, "sync_to_expert": False, **AUDIT,
        }))
        expert = self.ok(self.client.get(f"/api/experts/{eid}"))
        self.assertIsNone(expert.get("title"))
        self.ok(self.client.patch(f"/api/participants/{pid}", json={
            "changes": {"title": "副教授"}, "sync_to_expert": True, **AUDIT,
        }))
        self.assertEqual(self.ok(self.client.get(f"/api/experts/{eid}"))["title"], "副教授")

    def test_duplicate_participant_rejected(self):
        cid = self.conference()
        eid = self.expert()
        self.ok(self.client.post(f"/api/conferences/{cid}/participants", json={"expert_id": eid}))
        resp = self.client.post(f"/api/conferences/{cid}/participants", json={"expert_id": eid})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("已在本次会议", resp.json()["detail"])

    def test_void_keeps_history_and_frees_slot(self):
        cid = self.conference()
        eid = self.expert()
        pid = self.ok(self.client.post(f"/api/conferences/{cid}/participants", json={"expert_id": eid}))["participant_id"]
        self.ok(self.client.post(f"/api/participants/{pid}/void", json=AUDIT))
        self.ok(self.client.post(f"/api/conferences/{cid}/participants", json={"expert_id": eid}))
        items = self.ok(self.client.get(f"/api/conferences/{cid}/participants"))["items"]
        self.assertEqual(len([p for p in items if p["is_void"] == 0]), 1)
        self.assertEqual(len([p for p in items if p["is_void"] == 1]), 1)


class IdentityTests(P1Base):
    def test_copy_generates_new_id_and_preserves_history(self):
        cid = self.conference()
        event1 = self.ok(self.client.get("/api/events?page_size=1"))["items"][0]
        old_device = event1["device_id"]
        res = self.ok(self.client.post("/api/system/identity/rotate", json={"label": "副本"}))
        self.assertNotEqual(res["device_id"], old_device)
        self.assertEqual(res["origin_device_id"], old_device)
        self.conference("副本会议")
        latest = self.ok(self.client.get("/api/events?page_size=1"))["items"][0]
        self.assertEqual(latest["device_id"], res["device_id"])
        old_events = [e for e in self.ok(self.client.get("/api/events?page_size=100"))["items"] if e["seq"] == event1["seq"]]
        self.assertEqual(old_events[0]["device_id"], old_device)

    def test_pending_identity_blocks_business_write(self):
        from app.server.core.events import current_state, write_event
        with closing(connect(self.paths.db)) as conn:
            device_id = conn.execute("SELECT device_id FROM device_identity WHERE pending_change=0").fetchone()["device_id"]
            state = current_state(conn, "device", device_id) or {}
            write_event(conn, event_type="device_relocated", category="identity",
                        mutations=[{"obj_type": "device", "obj_id": device_id,
                                    "state": {**state, "pending_change": 1}}],
                        device_id=device_id, operator="测试", description="模拟换机待确认")
        resp = self.client.post("/api/conferences", json={"name": "被拦截的会议"})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], "identity_pending")
        self.ok(self.client.post("/api/system/identity/resolve", json={"mode": "migrate"}))
        self.conference("恢复后的会议")

    def test_operator_required(self):
        client = TestClient(create_app(load_paths(root=ROOT, data_dir=str(Path(self.tmp.name) / "data2")), {"port": 0}))
        init_and_migrate(Path(self.tmp.name) / "data2" / "app.db", self.paths.migrations, self.paths.backups)
        resp = client.post("/api/conferences", json={"name": "无操作人"})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], "operator_required")


class AuditTests(P1Base):
    def test_change_event_immutable(self):
        self.conference()
        with closing(connect(self.paths.db)) as conn:
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE change_event SET description='篡改' WHERE seq=1")

    def test_field_level_before_after_in_event(self):
        cid = self.conference()
        self.ok(self.client.patch(f"/api/conferences/{cid}", json={"note": "新备注", **AUDIT}))
        event = self.ok(self.client.get("/api/events?object_type=conference&object_id={cid}".format(cid=cid)))["items"][0]
        detail = self.ok(self.client.get(f"/api/events/{event['event_id']}"))
        note = next(i for i in detail["items"] if i["field_key"] == "note")
        self.assertIsNone(note["before"])
        self.assertEqual(note["after"], "新备注")

    def test_atomic_rollback_on_invariant_failure(self):
        """直接制造无归属人员字段值，写入必须回滚。"""
        cid = self.conference()
        before = self.ok(self.client.get("/api/events?page_size=1"))["total"]
        with closing(connect(self.paths.db)) as conn:
            conn.execute("INSERT INTO field_value (owner_type, owner_id, field_id, value_json, updated_seq) VALUES ('participant','ghost','fld_x','1',1)")
            conn.commit()
        resp = self.client.post("/api/conferences", json={"name": "触发不变量"})
        self.assertEqual(resp.status_code, 409)
        after = self.ok(self.client.get("/api/events?page_size=1"))["total"]
        self.assertEqual(before, after)


class AttachmentTests(P1Base):
    def test_upload_link_and_integrity(self):
        cid = self.conference()
        event = self.ok(self.client.get("/api/events?page_size=1"))["items"][0]
        res = self.ok(self.client.post("/api/attachments", files={"file": ("证据.pdf", io.BytesIO(b"%PDF-1.4 demo"), "application/pdf")},
                                       data={"event_id": event["event_id"], "source": "测试"}))
        verifying = self.ok(self.client.post("/api/attachments/verify"))
        self.assertTrue(verifying["ok"])
        path = attachment_core.absolute_path(self.paths, res["rel_path"])
        path.unlink()
        broken = self.ok(self.client.post("/api/attachments/verify"))
        self.assertFalse(broken["ok"])
        self.assertTrue(broken["missing"])
        self.assertEqual(self.client.get(f"/api/attachments/{res['attachment_id']}/file").status_code, 404)

    def test_orphan_and_path_escape(self):
        with self.assertRaises(ValueError):
            attachment_core.absolute_path(self.paths, "../../outside.txt")
        resp = self.client.post("/api/attachments", files={"file": ("x.exe", io.BytesIO(b"MZ"), "application/octet-stream")})
        self.assertEqual(resp.status_code, 400)


class ExpertDedupTests(P1Base):
    def test_same_phone_creates_suspicion_not_merge(self):
        self.expert("李四", "13900000009")
        self.expert("李四（同名）", "13900000009")
        groups = self.ok(self.client.get("/api/experts/duplicates"))["groups"]
        self.assertTrue(any(g["reason"] == "手机号相同" for g in groups))
        experts = self.ok(self.client.get("/api/experts"))["items"]
        self.assertEqual(len(experts), 2)

    def test_identity_decision_persisted_and_excluded(self):
        a = self.ok(self.client.post("/api/experts", json={"name": "王五", "province": "江苏省"}))["expert_id"]
        b = self.ok(self.client.post("/api/experts", json={"name": "王五", "province": "江苏省"}))["expert_id"]
        groups = self.ok(self.client.get("/api/experts/duplicates"))["groups"]
        self.assertTrue(any("王五" in g["key"] for g in groups))
        self.ok(self.client.post("/api/experts/identity-pair", json={
            "a_expert_id": a, "b_expert_id": b, "decision": "different", **AUDIT,
        }))
        groups2 = self.ok(self.client.get("/api/experts/duplicates"))["groups"]
        self.assertFalse(any(g["key"].startswith("王五|") for g in groups2))


class OrgTests(P1Base):
    def test_alias_conflict_requires_confirmation(self):
        o1 = self.ok(self.client.post("/api/orgs", json={"standard_name": "甲大学"}))["org_id"]
        o2 = self.ok(self.client.post("/api/orgs", json={"standard_name": "乙大学"}))["org_id"]
        self.ok(self.client.post(f"/api/orgs/{o1}/aliases", json={"alias": "甲大", **AUDIT}))
        conflict = self.ok(self.client.post(f"/api/orgs/{o2}/aliases", json={"alias": "甲大", **AUDIT}))
        self.assertFalse(conflict["added"])
        self.assertTrue(conflict["conflict"])
        confirmed = self.ok(self.client.post(f"/api/orgs/{o2}/aliases", json={"alias": "甲大", "confirm": True, **AUDIT}))
        self.assertTrue(confirmed["added"])


if __name__ == "__main__":
    unittest.main()
