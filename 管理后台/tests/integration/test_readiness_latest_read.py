"""运行就绪按同一次运行的最新读回执判断。"""
import datetime as dt
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import http.client

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "管理后台/services/api/app"
sys.path[:0] = [str(APP), str(APP / "contract")]
import readiness_flow as R


class LatestRead(TestCase):
    def test_bridge_preflight_options(self):
        path = str(ROOT / "tools/supervise_sync.py")
        mods = {"artifact_report": SimpleNamespace(), "usage_report": SimpleNamespace()}
        for args in (["--循环", "0"], ["--循环=0"], ["--循环", "-1"], ["--补"], ["--看"]):
            with self.subTest(args=args), patch.dict(sys.modules, mods), patch.object(sys, "path", sys.path.copy()), \
                    patch.object(sys, "argv", [path, "--桥预检", *args]), patch("sys.stderr"), \
                    patch.object(http.client, "HTTPConnection") as call:
                with self.assertRaises(SystemExit) as raised:
                    runpy.run_path(path, run_name="__main__")
                self.assertEqual(raised.exception.code, 2)
                call.assert_not_called()

    def test_required_reads(self):
        now = dt.datetime.now(dt.timezone.utc)
        current = {"运行": "latest", "状态": R.可用}
        success = ("a", "已执行", now)
        second = ("b", "已执行", now)
        for evidence, expect in [
                ([], R.未验证), ([success], R.未验证), ([success, second], R.可用),
                ([success, second, ("a", "待执行", now)], R.未验证),
                ([("a", "执行失败", now), second], R.受限),
                ([success, ("b", "未知", now)], R.未验证),
                ([success, ("b", "已执行", now + dt.timedelta(seconds=1))], R.未验证),
                ([success, ("b", "已执行", now - dt.timedelta(days=8))], R.未验证),
                ([success, ("写入", "已执行", now)], R.未验证)]:
            item = R.判_桥(current, {"a", "b"}, evidence, now)
            self.assertEqual((item["状态"], item["运行"]), (expect, "latest"))
        for invalid in ({"运行": "failed", "状态": R.受限}, {"状态": R.可用}, {}):
            self.assertEqual(R.判_桥(invalid, {"a"}, [success], now)["状态"], R.未验证)
