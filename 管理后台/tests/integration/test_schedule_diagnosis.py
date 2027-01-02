"""合成时间与替身记录。无需连接数据库、业务服务或模型。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2] / "services/api/app"
sys.path[:0] = [str(APP), str(APP / "contract")]
import schedule_diagnosis as diag


class WaitEvidence(unittest.TestCase):
    def test_finished_and_invisible(self):
        c, me = Mock(), Mock()
        rows = [{"执行快照": None}, {"执行快照": {"运行": "old", "状态": "failed"}}]
        self.assertFalse(diag.waiting(c, "p", rows, None, me, None))
        c.execute.assert_not_called()

    @patch.object(diag, "find_scope")
    def test_scope_and_round(self, lookup):
        c, me = Mock(), Mock()
        now = datetime.now(timezone.utc)
        rows = [{"执行快照": {"运行": k, "状态": "waiting_external"}} for k in ("new", "stale")]
        c.execute.return_value.all.return_value = [("new", now - timedelta(seconds=179))]
        me.能.return_value = (False, "")
        result = diag.waiting(c, "p", rows, now, me, "A")
        self.assertEqual(result["new"], {"本轮待执行分钟": 2, "同步授权": "未检查"})
        self.assertEqual(result["stale"], {"需核实回执": True})
        lookup.assert_not_called()
        me.能.return_value = (True, "")
        for candidate, expected in ((None, "范围内无授权成员"), ("store", "待核实际账号")):
            lookup.return_value = candidate
            result = diag.waiting(c, "p", rows, now, me, "A")
            self.assertEqual(result["new"]["同步授权"], expected)
            lookup.assert_called_with(c, "p", store="A")
