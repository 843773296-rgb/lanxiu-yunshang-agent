"""合成来源及异常。不读系统凭据，不请求网络。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
import secretref as source


class ModelSource(unittest.TestCase):
    def test_kind_only(self):
        for locator, kind in (("env://FIXTURE_A", "env"), ("keychain://SIM_SERVICE/SIM_OWNER", "keychain")):
            with self.subTest(kind=kind), patch.object(source, "_取原值", return_value=("dummy", locator, kind)):
                headers, note = source.解析(locator)
                self.assertTrue(headers)
                self.assertIn(kind, note)
                for sample in ("FIXTURE_A", "SIM_SERVICE", "SIM_OWNER", "dummy"):
                    self.assertNotIn(sample, note)

    def test_failed_lookup(self):
        for locator, hint in (("env://FIXTURE_A", "环境变量"), ("keychain://SIM_SERVICE/SIM_OWNER", "钥匙串"),
                              (None, "引用格式"), (17, "引用格式"), ("bad", "引用格式")):
            with self.subTest(hint=hint), patch.object(source, "_取原值", side_effect=ValueError("private_fixture")):
                with self.assertRaises(source.解析不了) as info:
                    source.解析(locator)
                text = str(info.exception)
                self.assertIn(hint, text)
                self.assertIn("未发出", text)
                self.assertNotIn("private_fixture", text)
                self.assertTrue(info.exception.__suppress_context__)
                self.assertNotIn("FIXTURE_A", text)
                self.assertNotIn("SIM_SERVICE", text)

    def test_invalid_model_value(self):
        for value in ("", None, {}, "   ", "x\ny", "x\ry"):
            with patch.object(source, "_取原值", return_value=(value, "untrusted", "env")):
                with self.assertRaises(source.解析不了):
                    source.解析("env://FIXTURE_A")


if __name__ == "__main__":
    unittest.main()
