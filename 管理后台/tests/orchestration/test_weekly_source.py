"""合成来源与延期理由，不访问门店数据。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
import workflow_weekly_source as source


class WeeklySource(unittest.TestCase):
    def test_unlabelled(self):
        unknown = {"列表一": [], "列表二": []}
        self.assertTrue(source.needs_check(source.WEEKLY, unknown))
        self.assertFalse(source.needs_check("other", unknown))
        with self.assertRaisesRegex(ValueError, "原承诺日"):
            source.check_sources(unknown)

    def test_inconsistent(self):
        data = {"该催": {"该催": {"明细": []}}, "延期未告知": {"明细": []}}
        source.check_sources(data)
        self.assertTrue(source.needs_check(None, data))
        for change in ({"风险类别": "该催"}, {"工具名": "factory_chase"}, {"明细": None}):
            with self.assertRaises(ValueError):
                source.check_sources({**data, "延期未告知": {"明细": [], **change}})

    def test_no_default_reason(self):
        for val in (None, "", " ", "—", "待核实"):
            self.assertIsNone(source.delay_reason({"reason": val, "通知状态": "未签收"}))
        self.assertEqual(source.delay_reason({"reason": "辅料待验"}), "辅料待验")
        for val in (False, 0, [], {}):
            with self.assertRaises(ValueError):
                source.delay_reason({"reason": val})
