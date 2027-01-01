"""只用合成快照的聊天助手配置契约。脚本不连接数据库，不启动服务。"""
import json
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
from fastapi import HTTPException
import chat_assistants_api as api

TOOL = "mcp__work__list_tasks"
ROUTE = {"规则": [{"去向": "提示先调工具", "工具": "list_tasks"}]}


class ToggleTest(unittest.TestCase):
    def test_keep_or_only_change_enabled(self):
        old = [{"名": TOOL, "写": False, "开": True}, {"名": "lookup", "写": False, "开": True}]
        self.assertEqual(api._合并开关(old, {}), old)
        updated = api._合并开关(old, {"工具": [{"名": TOOL, "开": False, "写": True}]})
        self.assertFalse(updated[0]["开"])
        self.assertFalse(updated[0]["写"])
        self.assertTrue(updated[1]["开"])
        self.assertTrue(old[0]["开"])

    def test_malformed_toggles_rejected(self):
        old = [{"名": TOOL, "开": True}]
        for change in (None, {}, ["bad"], [{}], [{"名": TOOL, "开": "false"}], old + old,
                       [{"名": "another", "开": True}], [{"名": [], "开": True}]):
            with self.subTest(change=change), self.assertRaises(HTTPException) as e:
                api._合并开关(old, {"工具": change})
            self.assertEqual(e.exception.status_code, 422)

    def test_reference_by_full_name_or_unique_short_name(self):
        c = MagicMock()
        for name in ("list_tasks", TOOL):
            c.execute.return_value.scalar.return_value = {"规则": [
                {"去向": "提示先调工具", "工具": name}, {"去向": "交给技能", "技能": "review"}]}
            api._核对路由(c, "p", "r", [TOOL], [{"名": "review"}])
            with self.assertRaises(HTTPException):
                api._核对路由(c, "p", "r", [TOOL], [])
        c.execute.return_value.scalar.return_value = ROUTE
        with self.assertRaises(HTTPException):
            api._核对路由(c, "p", "r", [TOOL, "mcp__other__list_tasks"], [])

    def test_missing_or_invalid_route(self):
        c = MagicMock()
        for val in (None, {}, {"规则": "错误"}, {"规则": [None]}):
            c.execute.return_value.scalar.return_value = val
            with self.assertRaises(HTTPException):
                api._核对路由(c, "p", "r", [TOOL], [])
        sql, params = c.execute.call_args.args
        self.assertIn("archived_at is null", str(sql))
        self.assertEqual(params, {"p": "p", "i": "r"})

    def test_freeze_rechecks_route(self):
        c = MagicMock()
        c.execute.return_value.scalar.side_effect = [1, ROUTE]
        with self.assertRaises(HTTPException):
            api._插版本(c, SimpleNamespace(org_id="o", user_id="u"), "p", "c",
                     {"路由版本": "r", "工具": []}, [], "后台编辑", "合成")
        self.assertFalse(any("insert into" in str(x.args[0]).lower() for x in c.execute.call_args_list))


class DraftTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.c = MagicMock()
        self.c.execute.return_value.scalar.return_value = ROUTE
        cfg = {"路由版本": "r", "工具": [{"名": TOOL, "开": True}], "可选模型": ["model"]}
        self.record = {"draft_revision": 7, "production_version_no": 2,
                       "definition": cfg, "role_key": "fixture"}
        for name, value in (("事务", nullcontext(self.c)), ("_取", self.record)):
            p = patch.object(api, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    async def save(self, changes):
        form = {"开头": "合成", "模型": "model", **changes}
        req = AsyncMock()
        req.json.return_value = {"配置": form}
        return await api.改聊天助手草稿("p", "c", req, "7", SimpleNamespace())

    async def test_omitted_or_explicit_route_both_recheck_after_switch(self):
        for extra in ({}, {"路由版本": "r"}):
            with self.assertRaises(HTTPException) as e:
                await self.save({"工具": [{"名": TOOL, "开": False}], **extra})
            self.assertEqual(e.exception.status_code, 422)
        self.assertFalse(any("update chat_assistants" in str(x.args[0]) for x in self.c.execute.call_args_list))

    async def test_remove_route_and_disable_together(self):
        result = await self.save({"工具": [{"名": TOOL, "开": False}], "路由版本": None})
        self.assertEqual(result["revision"], 8)
        cfg = json.loads(self.c.execute.call_args.args[1]["d"])
        self.assertIsNone(cfg["路由版本"])
        self.assertFalse(cfg["工具"][0]["开"])

    async def test_reenable_in_same_request(self):
        self.record["definition"]["工具"][0]["开"] = False
        result = await self.save({"工具": [{"名": TOOL, "开": True}], "路由版本": "r"})
        self.assertEqual(result["revision"], 8)

    async def test_target_version_is_checked_even_if_draft_looks_valid(self):
        self.c.execute.return_value.mappings.return_value.first.return_value = {
            "route_version_id": "r", "tools": [], "skill_snapshot": []}
        req = AsyncMock()
        req.json.return_value = {"版本号": 3}
        with self.assertRaises(HTTPException) as e:
            await api.聊天助手上生产("p", "c", req, SimpleNamespace())
        self.assertEqual(e.exception.status_code, 422)
        self.assertFalse(any("update chat_assistants" in str(x.args[0]) for x in self.c.execute.call_args_list))


if __name__ == "__main__":
    unittest.main()
