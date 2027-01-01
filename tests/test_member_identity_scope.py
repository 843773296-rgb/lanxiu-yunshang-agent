"""仅装入纯逻辑和查询入口，禁止打开业务库。"""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import re
import sqlite3


def bind():
    location = Path(__file__).resolve().parents[1] / "backend/api_member.py"
    methods = {"_会员范围异常", "_单客范围", "_名单范围", "_通话身份核对", "call_opportunity",
               "deal_credit", "get_member", "conversion_rate", "revive_list", "churn_watch", "customer_history", "ownerless_list"}
    nodes = [n for n in ast.parse(location.read_text()).body if isinstance(n, ast.FunctionDef) and n.name in methods]
    ns = {"api": SimpleNamespace(MANAGER_ROLES=("店长", "总部运营")), "re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(location), "exec"), ns)
    return ns


class ScopeChecks(unittest.TestCase):
    def test_incomplete(self):
        funcs = bind()
        for role, key in (("店长", "shop"), ("顾问", "no")):
            for val in (None, "", " ", "?", "*", "全公司", "全部门店", [], 42):
                me = {"role": role, key: val}
                funcs["api"].whoami = lambda: me
                with patch.object(sqlite3, "connect", side_effect=AssertionError("must not connect")):
                    for name in ("call_opportunity", "deal_credit", "get_member", "conversion_rate", "revive_list",
                                 "churn_watch", "customer_history", "ownerless_list"):
                        with self.subTest(role=role, field=val, method=name):
                            self.assertIn("error", funcs[name]())
                    self.assertIn("error", funcs["_单客范围"](me, {}))
                    self.assertEqual(funcs["_名单范围"](me)[0], "1=0")

    def test_owner(self):
        methods = bind()
        check = methods["_单客范围"]
        contact = dict(shop="A", id="C0", advisor_no="R")
        for user in (dict(role="店长", shop="A"), dict(role="总部运营"), dict(role="顾问", no="R")):
            self.assertIsNone(check(user, contact))
        for user in (dict(role="店长", shop="B"), dict(role="顾问", no="U")):
            self.assertIn("error", check(user, contact))
        for user, requested in [(dict(role="店长", shop="A"), "B"), (dict(role="顾问", no="U"), None)]:
            methods["api"].whoami = lambda: user
            self.assertIn("error", methods["conversion_rate"](shop=requested))

    def test_role_is_uncertain(self):
        check = bind()["_通话身份核对"]
        rows = [{"行": 1, "是客户": False, "话": "您是替家人问吗"},
                {"行": 2, "是客户": True, "话": "新娘试衣"},
                {"行": 3, "是客户": True, "话": "我帮朋友问一下"},
                {"行": 4, "是客户": True, "话": "我是替弟弟问毕业礼的外套"}]
        self.assertEqual(check(rows)["代问线索行"], [3, 4])
        for subset in ([], rows[:2], rows):
            note = check(subset)
            self.assertEqual(note["穿着人"], "待核实")
            self.assertIn("权限", note["下一步"])
            self.assertIn("询问本人", note["下一步"])


if __name__ == "__main__":
    unittest.main()
