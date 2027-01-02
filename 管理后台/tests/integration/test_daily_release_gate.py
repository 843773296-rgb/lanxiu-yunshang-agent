"""使用替身检查日报提交条件，不导入启用脚本。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from daily_release_gate import 发布中止, 提交一次, 读取生产修订


class DailyGateTest(unittest.TestCase):
    def test_production_binding(self):
        for rev, expected in ((None, 0), (3, (3, "current"))):
            call = Mock(return_value=(200, {"各环境": {"production": {"revision": rev, "绑定id": "current" if rev else None}}}))
            self.assertEqual(读取生产修订(call, "target"), expected)
            call.assert_called_once_with("GET", "target")

    def test_ambiguous_binding(self):
        for entry in (None, {}, {"revision": 3}, {"revision": None, "绑定id": "old"}, {"revision": False}, {"revision": -1}, {"revision": None, "版本id": "v"}):
            call = Mock(return_value=(200, {"各环境": {"production": entry}}))
            with self.assertRaises(发布中止):
                读取生产修订(call, "target")

    def test_no_auto_review_or_retry(self):
        for code in (409, 422, 500):
            call = Mock(return_value=(code, {"field_errors": {"清单id": "example"}}))
            with self.assertRaises(发布中止):
                提交一次(call, "target", "v", (4, "current"))
            self.assertEqual(call.call_args.kwargs["体"]["绑定id"], "current")
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.args, ("POST", "target"))
            self.assertEqual(call.call_args.kwargs["体"]["环境revision"], 4)

    def test_release_receipt(self):
        receipt = {"版本id": "v", "环境": "production", "清单id": "r"}
        call = Mock(return_value=(202, receipt))
        self.assertEqual(提交一次(call, "target", "v", 0), "r")
        self.assertEqual(call.call_args.kwargs["体"]["环境revision"], 0)
        for key in receipt:
            with self.assertRaises(发布中止):
                提交一次(Mock(return_value=(202, dict(receipt, **{key: ""}))), "target", "v", 0)


if __name__ == "__main__":
    unittest.main()
