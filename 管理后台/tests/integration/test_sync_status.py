"""运行就绪页只读附加项，故障隔离与查看权限。"""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / "services/api/app"))
import sync_status as status


class DiagnosticTest(unittest.TestCase):
    def setUp(self):
        self.me = SimpleNamespace(role="admin",project_id="p",store_id=None,能=lambda _: (True,""))
        self.cfg = patch.object(status,"runtime_cfg",SimpleNamespace(APP_ENV="test",AUTH_MODE="dev"))
        self.cfg.start()
        self.addCleanup(self.cfg.stop)

    def test_no_read_when_hidden(self):
        for field, other in (("store_id","T1"),("role","editor"),("project_id","other"),
                             ("能",lambda _: (False,""))):
            with patch.object(self.me,field,other):
                self.assertIsNone(status.diagnose(None,"p",self.me))
        status.runtime_cfg.APP_ENV="production"
        self.assertIsNone(status.diagnose(None,"p",self.me))

    def test_isolation(self):
        c = Mock()
        c.begin_nested = nullcontext
        with patch.object(status,"_identity",return_value=("未启用","检查配置")), \
             patch.object(status,"_model",side_effect=RuntimeError("PRIVATE")), \
             patch.object(status,"_waiting",return_value=("无待签收","无需操作")), \
             patch.object(status,"_recent",return_value=("未核实","检查记录")):
            rows = status.diagnose(c,"p",self.me)
        self.assertEqual(len(rows),4)
        self.assertEqual(rows[2]["状态"],"暂时无法核实")
        self.assertEqual(rows[3]["状态"],"未核实")
        self.assertNotIn("PRIVATE",str(rows))


if __name__ == "__main__":
    unittest.main()
