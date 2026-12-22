"""P2 Excel 增量导入、总览、批量修改与专家合并测试。"""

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
AUDIT = {"reason_type": "名单更新", "reason_text": "P2 自动化测试", "requested_by": "测试员",
         "source_type": "自动化测试", "description": "P2 回归"}


def make_xlsx(headers, rows, sheet="名单") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class P2Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p2_test_")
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

    def conference(self, name="P2 会议"):
        return self.ok(self.client.post("/api/conferences", json={"name": name}))["conference_id"]

    def participants(self, cid):
        return self.ok(self.client.get(f"/api/conferences/{cid}/participants"))["items"]

    def import_file(self, cid, content, name="名单.xlsx"):
        return self.ok(self.client.post("/api/imports", data={"conference_id": cid},
                                        files={"file": (name, content,
                                                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))

    def mapping(self):
        return {"name": "姓名", "phone": "手机号", "org": "单位", "dept": "部门", "title": "职称"}


class ImportTests(P2Base):
    def test_import_is_incremental_and_traceable(self):
        cid = self.conference()
        content = make_xlsx(["姓名", "手机号", "单位", "部门", "职称"],
                            [["张三", "13800000001", "测试大学", "体育学院", "教授"],
                             ["李四", "13800000002", "测试大学", "体育学院", "副教授"]])
        batch = self.import_file(cid, content)
        preview = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/preview",
                                           json={"sheet": "名单", "header_row": 1, "mapping": self.mapping()}))
        self.assertEqual(preview["summary"]["total"], 2)
        res = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/commit",
                                      json={"sheet": "名单", "header_row": 1, "mapping": self.mapping(),
                                            "rows": preview["rows"], **AUDIT}))
        self.assertEqual(res["summary"]["added"], 2)
        conf = self.participants(cid)
        self.assertEqual(len([p for p in conf if not p["is_void"]]), 2)
        rows = self.ok(self.client.get(f"/api/imports/{batch['batch_id']}"))
        self.assertEqual(len(rows["rows"]), 2)
        trace = rows["rows"][0]
        self.assertEqual(trace["sheet"], "名单")
        self.assertGreaterEqual(trace["row_no"], 2)
        self.assertEqual(rows["sha256"], batch["sha256"])

        # 同一文件再次导入：不重复增加
        batch2 = self.import_file(cid, content, name="名单_再次.xlsx")
        preview2 = self.ok(self.client.post(f"/api/imports/{batch2['batch_id']}/preview",
                                            json={"sheet": "名单", "header_row": 1, "mapping": self.mapping()}))
        self.assertEqual(preview2["summary"]["duplicate"], 2)
        res2 = self.ok(self.client.post(f"/api/imports/{batch2['batch_id']}/commit",
                                        json={"sheet": "名单", "header_row": 1, "mapping": self.mapping(),
                                              "rows": preview2["rows"], **AUDIT}))
        self.assertEqual(res2["summary"]["duplicate_skip"], 2)
        conf = self.participants(cid)
        self.assertEqual(len([p for p in conf if not p["is_void"]]), 2)

    def test_multi_person_receipt_and_shared_phone(self):
        cid = self.conference()
        content = make_xlsx(["姓名", "手机号", "单位", "部门", "职称"],
                            [["王五、赵六", "13900000001", "测试大学", "体育学院", ""],
                             ["孙七", "13900000001", "测试大学", "体育学院", ""]])
        batch = self.import_file(cid, content)
        preview = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/preview",
                                           json={"sheet": "名单", "header_row": 1, "mapping": self.mapping()}))
        self.assertEqual(preview["summary"]["total"], 3)
        self.assertEqual({r["row_key"] for r in preview["rows"]}, {"2:0", "2:1", "3:0"})
        self.assertTrue(all(r["needs_review"] for r in preview["rows"]))
        res = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/commit",
                                      json={"sheet": "名单", "header_row": 1, "mapping": self.mapping(),
                                            "rows": preview["rows"], **AUDIT}))
        self.assertEqual(res["summary"]["needs_review"], 3)
        conf = self.participants(cid)
        self.assertEqual(len([p for p in conf if not p["is_void"]]), 3)
        self.assertEqual(len({p["expert_id"] for p in conf if p["expert_id"]}), 3)

    def test_changed_expert_info_not_overwritten(self):
        cid = self.conference()
        eid = self.ok(self.client.post("/api/experts", json={"name": "周八", "phone": "13700000001",
                                                             "org_id": None, "title": "讲师"}))["expert_id"]
        content = make_xlsx(["姓名", "手机号", "单位", "部门", "职称"], [["周八", "13700000001", "", "", "教授"]])
        batch = self.import_file(cid, content)
        preview = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/preview",
                                           json={"sheet": "名单", "header_row": 1, "mapping": self.mapping()}))
        row = preview["rows"][0]
        self.assertEqual(row["decision"], "review")
        self.assertIn("职称", row["reason"])
        res = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/commit",
                                      json={"sheet": "名单", "header_row": 1, "mapping": self.mapping(),
                                            "rows": preview["rows"], **AUDIT}))
        self.assertEqual(res["summary"]["needs_review"], 1)
        self.assertEqual(self.ok(self.client.get(f"/api/experts/{eid}"))["title"], "讲师")
        conf = self.participants(cid)
        self.assertEqual(len(conf), 1)
        self.assertEqual(conf[0]["needs_verification"], 1)


class OverviewTests(P2Base):
    def test_overview_group_filter_and_batch_update(self):
        cid = self.conference()
        ids = []
        for i, (name, province, org, title) in enumerate([
            ("甲一", "江苏省", "扬州大学", "教授"), ("乙二", "江苏省", "扬州大学", "副教授"),
            ("丙三", "贵州省", "贵州大学", "讲师")]):
            eid = self.ok(self.client.post("/api/experts", json={"name": name, "province": province,
                                                                 "org_id": None, "title": title}))["expert_id"]
            ids.append(self.ok(self.client.post(f"/api/conferences/{cid}/participants",
                                                json={"expert_id": eid}))["participant_id"])
        overview = self.ok(self.client.get("/api/participants/overview?conference_id=" + cid))
        self.assertEqual(overview["total"], 3)
        self.assertEqual(len(overview["groups"]), 2)
        self.assertEqual(overview["groups"][0]["key"], "江苏省")
        filtered = self.ok(self.client.get("/api/participants/overview?conference_id=" + cid + "&province=贵州省"))
        self.assertEqual(filtered["total"], 1)
        search = self.ok(self.client.get("/api/participants/overview?conference_id=" + cid + "&q=丙三"))
        self.assertEqual(search["total"], 1)
        pre = self.ok(self.client.post("/api/participants/batch-preview", json={"ids": ids[:2],
                                                                                "changes": {"title": "特聘教授"}}))
        self.assertEqual(len(pre["items"]), 2)
        self.assertEqual(pre["items"][0]["diffs"][0]["after"], "特聘教授")
        res = self.ok(self.client.post("/api/participants/batch-update",
                                       json={"ids": ids[:2], "changes": {"title": "特聘教授"}, **AUDIT}))
        self.assertEqual(res["updated"], 2)
        for pid in ids[:2]:
            events = self.ok(self.client.get(f"/api/events?object_type=participant&object_id={pid}&event_type=participant_update&field_key=title"))
            self.assertEqual(events["total"], 1, pid)
            self.assertEqual(self.ok(self.client.get(f"/api/participants/{pid}"))["title"], "特聘教授")
        self.assertEqual(self.ok(self.client.get(f"/api/participants/{ids[2]}"))["title"], "讲师")


class ImportEdgeTests(P2Base):
    def test_mapping_template_roundtrip(self):
        cid = self.conference()
        mapping = {"name": "姓名", "phone": "手机号", "org": "单位"}
        saved = self.ok(self.client.post("/api/import-mappings", json={"name": "标准回执", "conference_id": cid, "mapping": mapping}))
        listed = self.ok(self.client.get(f"/api/import-mappings?conference_id={cid}"))
        self.assertEqual(listed["items"][0]["mapping"], mapping)
        self.ok(self.client.delete(f"/api/import-mappings/{saved['mapping_id']}"))

    def test_same_org_same_name_not_merged(self):
        cid = self.conference()
        content = make_xlsx(["姓名", "手机号", "单位", "部门", "职称"],
                            [["同名甲", "13100000001", "同名大学", "体育学院", ""],
                             ["同名甲", "13100000002", "同名大学", "体育学院", ""]])
        batch = self.import_file(cid, content)
        preview = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/preview",
                                           json={"sheet": "名单", "header_row": 1, "mapping": self.mapping()}))
        self.assertTrue(all(r["needs_review"] for r in preview["rows"]))
        self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/commit",
                                 json={"sheet": "名单", "header_row": 1, "mapping": self.mapping(),
                                       "rows": preview["rows"], **AUDIT}))
        conf = self.participants(cid)
        self.assertEqual(len(conf), 2)
        self.assertEqual(len({p["expert_id"] for p in conf}), 2)

    def test_failed_import_rolls_back_all(self):
        cid = self.conference()
        content = make_xlsx(["姓名", "手机号", "单位", "部门", "职称"],
                            [["回滚甲", "13200000001", "回滚大学", "体育学院", ""],
                             ["回滚乙", "13200000002", "回滚大学", "体育学院", ""]])
        batch = self.import_file(cid, content)
        preview = self.ok(self.client.post(f"/api/imports/{batch['batch_id']}/preview",
                                           json={"sheet": "名单", "header_row": 1, "mapping": self.mapping()}))
        with closing(connect(self.paths.db)) as conn:
            conn.execute("""CREATE TRIGGER p2_block BEFORE INSERT ON participant
                            BEGIN SELECT RAISE(ABORT, '模拟导入异常'); END;""")
            conn.commit()
        resp = TestClient(self.app, raise_server_exceptions=False).post(
            f"/api/imports/{batch['batch_id']}/commit",
            json={"sheet": "名单", "header_row": 1, "mapping": self.mapping(),
                  "rows": preview["rows"], **AUDIT})
        with closing(connect(self.paths.db)) as conn:
            conn.execute("DROP TRIGGER IF EXISTS p2_block")
            conn.commit()
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM participant").fetchone()["c"], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM expert").fetchone()["c"], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM import_row").fetchone()["c"], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM org").fetchone()["c"], 0)
        self.assertGreaterEqual(resp.status_code, 400)


class FieldIsolationTests(P2Base):
    def test_conference_fields_do_not_leak(self):
        c1, c2 = self.conference("字段甲"), self.conference("字段乙")
        self.ok(self.client.post("/api/fields", json={
            "key": "room_type", "label": "房型", "data_type": "text", "scope": "participant",
            "conference_id": c1, **AUDIT,
        }))
        f1 = self.ok(self.client.get(f"/api/fields?scope=participant&conference_id={c1}&conference_only=true"))
        f2 = self.ok(self.client.get(f"/api/fields?scope=participant&conference_id={c2}&conference_only=true"))
        self.assertEqual(len(f1["items"]), 1)
        self.assertEqual(len(f2["items"]), 0)


class MergeTests(P2Base):
    def test_merge_moves_records_and_split_restores(self):
        c1, c2 = self.conference("会议甲"), self.conference("会议乙")
        a = self.ok(self.client.post("/api/experts", json={"name": "陈一", "phone": "13600000001"}))["expert_id"]
        b = self.ok(self.client.post("/api/experts", json={"name": "陈一", "phone": "13600000002"}))["expert_id"]
        pa = self.ok(self.client.post(f"/api/conferences/{c1}/participants", json={"expert_id": a}))["participant_id"]
        pb = self.ok(self.client.post(f"/api/conferences/{c2}/participants", json={"expert_id": b}))["participant_id"]
        pre = self.ok(self.client.get(f"/api/experts/merge-preview?source_id={a}&target_id={b}"))
        self.assertTrue(pre["source"]["name"])
        merged = self.ok(self.client.post("/api/experts/merge",
                                          json={"source_id": a, "target_id": b, **AUDIT}))
        self.assertTrue(merged["merge_id"])
        self.assertTrue((Path(merged["restore_point"]["path"]) / "manifest.json").exists())
        self.assertEqual(self.ok(self.client.get(f"/api/participants/{pb}"))["expert_id"], b)
        self.assertEqual(self.ok(self.client.get(f"/api/participants/{pa}"))["expert_id"], b)
        self.assertEqual(self.ok(self.client.get(f"/api/experts/{a}"))["is_active"], 0)
        split = self.ok(self.client.post(f"/api/experts/merges/{merged['merge_id']}/split", json={**AUDIT}))
        self.assertEqual(split["moved_back"], 1)
        self.assertEqual(self.ok(self.client.get(f"/api/participants/{pa}"))["expert_id"], a)
        self.assertEqual(self.ok(self.client.get(f"/api/experts/{a}"))["is_active"], 1)

    def test_merge_conflict_in_same_conference_flags_verification(self):
        cid = self.conference()
        a = self.ok(self.client.post("/api/experts", json={"name": "林二", "phone": "13500000001"}))["expert_id"]
        b = self.ok(self.client.post("/api/experts", json={"name": "林二", "phone": "13500000002"}))["expert_id"]
        pa = self.ok(self.client.post(f"/api/conferences/{cid}/participants", json={"expert_id": a}))["participant_id"]
        pb = self.ok(self.client.post(f"/api/conferences/{cid}/participants", json={"expert_id": b}))["participant_id"]
        merged = self.ok(self.client.post("/api/experts/merge", json={"source_id": a, "target_id": b, **AUDIT}))
        self.assertEqual(merged["conflicts"], 1)
        self.assertEqual(self.ok(self.client.get(f"/api/participants/{pa}"))["needs_verification"], 1)


if __name__ == "__main__":
    unittest.main()
