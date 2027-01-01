"""只替换传输和业务执行器，确保签收失败不计入成功。"""
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


def sync(replies):
    transport = Mock(side_effect=replies)
    action = Mock(return_value=("已执行", {"确认": True}, None))
    adapters = {"artifact_report": SimpleNamespace(_curl=transport),
                "usage_report": SimpleNamespace(), "workflow_bridge": SimpleNamespace(执行=action)}
    program = Path(__file__).resolve().parents[3] / "tools/supervise_sync.py"
    with patch.dict(sys.modules, adapters), patch.object(sys, "path", sys.path.copy()):
        module = runpy.run_path(str(program))
        count, warning = module["跑桥"]({})
    return count, bool(warning), action.call_count, [c.args[0] for c in transport.call_args_list]


def response(**data):
    return "200", json.dumps(data)


class SyncPermission(unittest.TestCase):
    def setUp(self):
        self.row = dict(id="c", 运行="r", 步骤="s", 工具="写跟进", 幂等键="k", 参数={"合成": True})
        self.page = response(rows=[self.row])
        self.detail = response(**self.row, 状态="待执行", 还在等它吗=True, 运行状态="waiting_external")

    def test_separate_bridge_identity(self):
        import os
        cfg = {"项目": "default", "工号": "reporter"}
        transport = Mock(return_value=response(rows=[]))
        adapters = {"artifact_report": SimpleNamespace(_curl=transport),
                    "usage_report": SimpleNamespace(), "workflow_bridge": SimpleNamespace()}
        program = Path(__file__).resolve().parents[3] / "tools/supervise_sync.py"
        with patch.dict(sys.modules, adapters), patch.object(sys, "path", sys.path.copy()), patch.dict(os.environ):
            bridge = runpy.run_path(str(program))["以桥身份同步"]
            os.environ.pop("LANXIU_BRIDGE_USER", None)
            bridge(cfg, "second")
            self.assertEqual(transport.call_args.args[2], {"项目": "second", "工号": "reporter"})
            os.environ["LANXIU_BRIDGE_USER"] = "  receiver  "
            bridge(cfg, "second")
            self.assertEqual(transport.call_args.args[2], {"项目": "second", "工号": "receiver"})
            os.environ["LANXIU_BRIDGE_USER"] = "  "
            self.assertTrue(bridge(cfg, "second")[1])
            self.assertEqual(transport.call_count, 2)
            self.assertEqual(cfg, {"项目": "default", "工号": "reporter"})

    def test_revoked(self):
        hidden = dict(id="c", 原文受限=True, 参数=None)
        self.assertEqual(sync([response(rows=[hidden])]), (0, True, 0, ["GET"]))
        self.assertEqual(sync([self.page, response(**hidden)]), (0, True, 0, ["GET", "GET"]))
        self.assertEqual(sync([self.page, self.detail, ("403", ""), response(**hidden)]),
                         (0, True, 1, ["GET", "GET", "POST", "GET"]))

    def test_lost_response(self):
        for payload, confirmed in (({"确认": True}, 1), ({"确认": 1}, 0), ({}, 0)):
            history = response(**self.row, 状态="已执行", 结果=payload)
            result = sync([self.page, self.detail, (None, ""), history])
            self.assertEqual(result, (confirmed, not confirmed, 1, ["GET", "GET", "POST", "GET"]))


if __name__ == "__main__":
    unittest.main()
