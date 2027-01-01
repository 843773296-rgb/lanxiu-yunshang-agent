"""离线检查桥请求的普通摘要及原文判据。"""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
from bridge_visibility import 有原文权限, 受限摘要


class BridgeVisibility(unittest.TestCase):
    def test_exact_grant(self):
        self.assertFalse(有原文权限(SimpleNamespace(role="admin")))
        for value in (False, "True", 1, None, (True, "")):
            self.assertFalse(有原文权限(SimpleNamespace(看得到原文吗=lambda: value)))
        self.assertTrue(有原文权限(SimpleNamespace(看得到原文吗=lambda: True)))

    def test_allowlist_no_nesting(self):
        marker = "synthetic-sensitive"
        for status in ("已执行", "执行失败", "待执行"):
            raw = {k: {marker: [marker]} for k in ("参数", "结果", "失败", "办事人", "办事人澜绣工号",
                "录音核对", "created_by", "幂等键", "预期客户", "扩展", "跑法")}
            raw.update(id="c", 状态=status, 还在等它吗=False, 业务结果={"结论": "写入待核实", "说明": marker})
            response = 受限摘要(raw)
            self.assertEqual(response["状态"], status)
            self.assertIs(response["还在等它吗"], False)
            self.assertIs(response["原文受限"], True)
            self.assertEqual(response["业务结果"], {"结论": "写入待核实"})
            self.assertNotIn(marker, json.dumps(response))
            self.assertIn(marker, raw["参数"])
            for result in (marker, [marker], {}, None):
                raw["业务结果"]["结论"] = result
                self.assertNotIn("业务结果", 受限摘要(raw))


if __name__ == "__main__":
    unittest.main()
