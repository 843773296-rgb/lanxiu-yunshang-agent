"""缺审核时仍核对环境条件。仅替身，不连接数据库。"""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
import workflows_api as workflow
import apps_api as apps
from fastapi import HTTPException


class BlockedRelease(unittest.IsolatedAsyncioTestCase):
    async def attempt(self, stale, same):
        conn = MagicMock()
        outcome = []

        @contextmanager
        def transaction():
            try:
                yield conn
            except Exception:
                outcome.append("rollback")
                raise
            else:
                outcome.append("commit")

        def execute(q, *args):
            response = MagicMock()
            if "select definition =" in str(q):
                response.first.return_value = (same,)
            else:
                response.mappings.return_value.first.return_value = {"name": "sample", "id": "wf"}
            return response

        conn.execute.side_effect = execute
        request = SimpleNamespace(json=AsyncMock(return_value={
            "版本id": "candidate", "环境": "production", "绑定id": "seen", "环境revision": 2}))
        with (patch.object(workflow, "事务", transaction),
              patch.object(workflow, "_工作流应用", return_value="app"),
              patch.object(workflow, "这一版跑通的模式", return_value=None),
              patch.object(apps, "_出清单", return_value={"id":"manifest"}),
              patch.object(apps, "_切指针", return_value=(["缺少审核"], None)),
              patch.object(apps, "_锁定环境指针") as lock):
            if stale:
                lock.side_effect = HTTPException(status_code=409)
            with self.assertRaises(HTTPException) as exc:
                await workflow.发布工作流("project", "wf", request, "retry", SimpleNamespace())
            lock.assert_called_once_with(conn, "project", "app", "production", 2, "seen")
        self.assertEqual(exc.exception.status_code, 409 if stale else 422)
        self.assertEqual(outcome, ["rollback" if stale else "commit"])
        writes = [call for call in conn.execute.call_args_list if "update application_drafts" in str(call.args[0])]
        self.assertEqual(len(writes), 0 if same else 1)

    async def test_stale_and_unreviewed(self):
        await self.attempt(True, False)

    async def test_valid_unreviewed_first_and_repeat(self):
        await self.attempt(False, False)
        await self.attempt(False, True)


if __name__ == "__main__":
    unittest.main()
