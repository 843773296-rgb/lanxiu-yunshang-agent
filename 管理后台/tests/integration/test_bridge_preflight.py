"""只使用内存假传输。不得触碰业务队列或拨号。"""
import json
from pathlib import Path
import runpy
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import http.client as http_client

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "管理后台/services/api/app"
sys.path[:0] = [str(APP), str(APP / "contract")]
import bridge_readiness


def flow(members):
    c = Mock()
    c.execute.return_value.mappings.return_value = members
    return c


class PermissionCheck(unittest.TestCase):
    def test_only_named_grants(self):
        for role in ("viewer", "editor", "trainer", "approver", "annotator", "admin"):
            for grants in ([], {}, None, ["运行评测"], "查看敏感输入/独立测试答案", ["查看敏感输入/独立测试答案"]):
                row = dict(role=role, special_grants=grants, store_id=" shop-A ")
                ok = role in ("annotator", "admin") and grants == ["查看敏感输入/独立测试答案"]
                for store, expected in ((None, ok), ("SHOP-A", ok), ("shop-b", False)):
                    self.assertEqual(bridge_readiness.find_scope(flow([row]), "test", store=store),
                                     "store" if expected else None)
        self.assertIsNone(bridge_readiness.find_scope(flow([]), "test"))

    def test_unrestricted(self):
        row = dict(role="admin", special_grants=["查看敏感输入/独立测试答案"], store_id="S1")
        c = flow([row, dict(row, store_id=None)])
        self.assertEqual(bridge_readiness.find_scope(c, "test", store="S1"), "project")
        self.assertIsNone(bridge_readiness.find_scope(c, "test", operator=""))

    def query(self, reply, *, user="operator", project="test", http=200, root="http://127.0.0.1:9999"):
        cfg = {"项目": "other", "工号": "base", "地址": root}
        env = {"LANXIU_BRIDGE_PROJECT": project, "LANXIU_BRIDGE_USER": user}
        modules = {"artifact_report": SimpleNamespace(), "usage_report": SimpleNamespace(配置=lambda: cfg)}
        with patch.dict(sys.modules, modules), patch.object(sys, "path", sys.path.copy()), patch.dict(os.environ, env), \
                patch.object(http_client, "HTTPConnection") as conn:
            http_reply = conn.return_value.getresponse.return_value
            http_reply.status = http
            http_reply.read.return_value = json.dumps(reply).encode()
            mod = runpy.run_path(str(ROOT / "tools/supervise_sync.py"))
            code, message = mod["桥同步预检"]()
            self.assertNotIn("operator", message)
            self.assertEqual(cfg["项目"], "other")
            if code == 2:
                conn.assert_not_called()
            else:
                conn.return_value.request.assert_called_once_with("GET", "/api/v1/projects/test/bridge-sync/permission",
                    headers={"X-Dev-User": "operator", "Accept": "application/json"})
                conn.return_value.close.assert_called_once()
            return code

    def test_no_dispatch(self):
        card = {"协议": "bridge-permission-v1", "具备权限": True, "项目": "test", "范围": "store"}
        self.assertEqual(self.query(card), 0)
        self.assertEqual(self.query(dict(card, 范围="project")), 0)
        for bad in ({}, [], dict(card, 具备权限=1), dict(card, 范围="other"), dict(card, 项目="other")):
            self.assertEqual(self.query(bad), 1)
        for status in (301, 403, 404, 502):
            self.assertEqual(self.query(card, http=status), 1)
        for override in (dict(project=""), dict(user="  "), dict(root="https://example.invalid"),
                         dict(project="../other"), dict(root="http://name@127.0.0.1/")):
            self.assertEqual(self.query(card, **override), 2)


if __name__ == "__main__":
    unittest.main()
