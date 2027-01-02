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

    def test_notice_without_receipt(self):
        for text in ("尚不能据此认定已告知顾客", "无法判定已经通知"):
            self.assertTrue(source.unconfirmed_notice(text))
        for text in ("不是不能认定已告知", "不能认定已通知但已经退款", "确认已通知", "已告知"):
            self.assertFalse(source.unconfirmed_notice(text))

    def test_pending_history(self):
        earlier = dict(id=2, order_id="M4", new_promise="2033-01-04", is_latest_delay=0)
        latest = dict(id=3, order_id="M4", new_promise="2033-01-04", is_latest_delay=1)
        for entries in ([earlier, latest], [latest, earlier], [latest], []):
            source.verify_pending(entries)
        changed = dict(order_id="M8", id=4, new_promise="2033-01-06", latest_promise="2033-01-08")
        for entries in ([earlier], [changed], [earlier, dict(latest, order_id="M9")],
                        [latest, dict(earlier, is_latest_delay=1)], [dict(latest, is_latest_delay="1")]):
            with self.assertRaises(ValueError):
                source.verify_pending(entries)
