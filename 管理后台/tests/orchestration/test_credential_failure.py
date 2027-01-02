"""虚构输入。替身仅在内存里运行，不能访问系统钥匙串。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
import secretref as ref


class ModelFailure(unittest.TestCase):
    def check(self, source, expected):
        with self.assertRaises(ref.解析不了) as info:
            ref.解析(source)
        msg = ref.模型凭据提示(source, info.exception)
        self.assertEqual(str(info.exception), msg)
        self.assertIn("未发出", msg)
        self.assertIn(expected, msg)
        self.assertNotIn("PRIVATE", msg)

    @patch.object(ref.subprocess, "run")
    def test_before_process(self, run):
        with patch.dict(ref.os.environ, {}, clear=True):
            self.check("env://PRIVATE", "环境变量")
        for locator in ("keychain:///PRIVATE", "keychain://PRIVATE/%00", "keychain://PRIVATE/"):
            self.check(locator, "格式")
        run.assert_not_called()

    @patch.object(ref.subprocess, "run")
    def test_read(self, run):
        locator = "keychain://PRIVATE/PRIVATE"
        for status, data, expected in (
                (1, "PRIVATE", "读取未成功"), (0, "  ", "内容为空"),
                (0, "{PRIVATE", "结构不符"), (0, '{"claudeAiOauth":{"accessToken":3}}', "结构不符")):
            run.return_value = SimpleNamespace(returncode=status, stdout=data, stderr="PRIVATE")
            self.check(locator, expected)
        for exc, hint in ((FileNotFoundError("PRIVATE"), "工具不可用"),
                          (ref.subprocess.TimeoutExpired("PRIVATE", 1), "读取超时"),
                          (RuntimeError("PRIVATE"), "读取未成功")):
            run.side_effect = exc
            self.check(locator, hint)
        self.assertNotIn("PRIVATE", ref.模型凭据提示(locator, ValueError("PRIVATE")))
