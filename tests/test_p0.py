"""P0 自检：事件链、强制变更校验、历史时点、迁移升级与回滚、版本保护。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.server.core import settings as app_settings  # noqa: E402
from app.server.core.events import ChangeValidationError, state_at, write_event  # noqa: E402
from app.server.core.ids import uuid7  # noqa: E402
from app.server.db import (  # noqa: E402
    MigrationError,
    SchemaTooNewError,
    connect,
    current_version,
    init_and_migrate,
)

MIGRATIONS = ROOT / "app" / "server" / "migrations"

DEMO_002 = """
CREATE TABLE demo_upgrade (id TEXT PRIMARY KEY, name TEXT NOT NULL);
INSERT INTO demo_upgrade (id, name) VALUES ('x', '升级验证');
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="stay-p0-"))
        self.db = self.tmp / "app.db"
        self.backups = self.tmp / "backups"
        self.mig = self.tmp / "migrations"
        self.mig.mkdir()
        shutil.copy2(MIGRATIONS / "001_init.sql", self.mig / "001_init.sql")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def migrate(self, target=1, fail_after=None):
        return init_and_migrate(self.db, self.mig, self.backups, target_version=target, fail_after=fail_after)


class TestEventChain(Base):
    def test_event_items_versions_and_noop(self):
        self.migrate()
        conn = connect(self.db)
        try:
            r1 = write_event(
                conn, event_type="setting_update",
                mutations=[{"obj_type": "app_setting", "obj_id": "k1", "state": {"value": "v1"}}],
                device_id="dev-test", operator="测试员", source_type="单元测试", description="首次写入",
            )
            self.assertFalse(r1["noop"])
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM change_event").fetchone()["c"], 1)
            self.assertGreaterEqual(conn.execute("SELECT COUNT(*) c FROM change_item").fetchone()["c"], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM obj_version").fetchone()["c"], 1)

            r2 = write_event(
                conn, event_type="setting_update",
                mutations=[{"obj_type": "app_setting", "obj_id": "k1", "state": {"value": "v1"}}],
                device_id="dev-test",
            )
            self.assertTrue(r2["noop"])
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM change_event").fetchone()["c"], 1)

            r3 = write_event(
                conn, event_type="setting_update",
                mutations=[{"obj_type": "app_setting", "obj_id": "k1", "state": {"value": "v2"}}],
                device_id="dev-test",
            )
            self.assertFalse(r3["noop"])
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM change_event").fetchone()["c"], 2)
            self.assertEqual(app_settings.get(conn, "k1"), "v2")
            self.assertEqual(state_at(conn, "app_setting", "k1", r1["seq"]), {"value": "v1"})
            self.assertEqual(state_at(conn, "app_setting", "k1", r3["seq"]), {"value": "v2"})
        finally:
            conn.close()

    def test_require_reason_rejects_without_audit(self):
        self.migrate()
        conn = connect(self.db)
        try:
            with self.assertRaises(ChangeValidationError):
                write_event(
                    conn, event_type="participant_update",
                    mutations=[{"obj_type": "app_setting", "obj_id": "k2", "state": {"value": 1}}],
                    device_id="dev-test", require_reason=True,
                )
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM change_event").fetchone()["c"], 0)
            write_event(
                conn, event_type="participant_update", require_reason=True,
                mutations=[{"obj_type": "app_setting", "obj_id": "k2", "state": {"value": 1}}],
                device_id="dev-test", reason_type="电话通知", reason_text="本人要求调整",
                requested_by="本人", source_type="电话", description="电话确认调整房间",
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM change_event").fetchone()["c"], 1)
        finally:
            conn.close()


class TestMigration(Base):
    def test_upgrade_creates_backup_and_applies(self):
        self.migrate(1)
        (self.mig / "002_demo.sql").write_text(DEMO_002, encoding="utf-8")
        result = self.migrate(2)
        self.assertEqual(result["applied"], [2])
        self.assertIsNotNone(result["backup"])
        self.assertTrue(Path(result["backup"]).is_file())
        self.assertGreater(Path(result["backup"]).stat().st_size, 0)
        conn = connect(self.db)
        try:
            self.assertEqual(current_version(conn), 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM demo_upgrade").fetchone()["c"], 1)
        finally:
            conn.close()

    def test_failed_migration_rolls_back(self):
        self.migrate(1)
        (self.mig / "002_demo.sql").write_text(DEMO_002, encoding="utf-8")
        conn = connect(self.db)
        conn.execute("SELECT 1").fetchone()
        conn.close()
        with self.assertRaises(MigrationError):
            self.migrate(2, fail_after="002_demo.sql")
        conn = connect(self.db)
        try:
            self.assertEqual(current_version(conn), 1)
            tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("demo_upgrade", tables)
        finally:
            conn.close()

    def test_schema_too_new_refuses(self):
        self.migrate(1)
        conn = connect(self.db)
        try:
            conn.execute(
                "INSERT INTO schema_migration (version, name, checksum, applied_at) VALUES (99, 'future.sql', 'x', '2026-01-01T00:00:00Z')"
            )
        finally:
            conn.close()
        with self.assertRaises(SchemaTooNewError):
            self.migrate(1)


class TestIds(unittest.TestCase):
    def test_uuid7_monotonic_and_unique(self):
        first = uuid7()
        time.sleep(0.002)
        second = uuid7()
        self.assertNotEqual(first, second)
        self.assertLess(first, second)
        self.assertEqual(len({uuid7() for _ in range(2000)}), 2000)


if __name__ == "__main__":
    unittest.main(verbosity=2)

