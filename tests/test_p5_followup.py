"""P5 遗留项复核：对外 Excel/PDF 报表默认控制联系方式，显式选择字段时才输出。"""

from __future__ import annotations

import io
import unittest

from openpyxl import load_workbook

import test_p5 as p5


class P5ReportSensitiveTests(unittest.TestCase):
    def setUp(self):
        self.h = p5.P5Base("runTest")
        self.h.setUp()
        self.client = self.h.client
        self.cid = self.h.cid
        for name in ("ok", "person", "report_export", "download"):
            setattr(self, name, getattr(self.h, name))

    def tearDown(self):
        self.h.tearDown()

    def _headers(self, content):
        wb = load_workbook(io.BytesIO(content))
        for row in wb.active.iter_rows(min_row=1, max_row=6, values_only=True):
            if row and any(v == "姓名" for v in row):
                return [v for v in row if v is not None]
        return [c.value for c in wb.active[1]]

    def test_default_exports_hide_contact_and_note(self):
        self.person("张三", phone="13912345678")
        result = self.report_export("participant_all", format="xlsx")
        headers = self._headers(self.download(result["export_id"]))
        for hidden in ("手机号", "邮箱", "备注"):
            self.assertNotIn(hidden, headers, f"默认导出不应包含{hidden}")

    def test_explicit_fields_can_include_contact(self):
        self.person("李四", phone="13987654321")
        result = self.report_export("participant_all", format="xlsx", fields=["name", "phone"])
        headers = self._headers(self.download(result["export_id"]))
        self.assertIn("手机号", headers, "显式选择字段时应按用户选择输出")


if __name__ == "__main__":
    unittest.main()
