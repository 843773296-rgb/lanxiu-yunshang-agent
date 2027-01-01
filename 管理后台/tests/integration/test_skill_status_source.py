"""Isolated skill governance view. Never load installed skill contents or call a model."""
from pathlib import Path
import sqlite3
import sys
from contextlib import ExitStack, closing
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]/"backend"))
import skill_registry as sr


class SkillStatusSource(unittest.TestCase):
    def setUp(self):
        ctx=ExitStack()
        self.addCleanup(ctx.close)
        self.path=Path(ctx.enter_context(TemporaryDirectory()))/"local.sqlite"
        ctx.enter_context(patch.dict(sys.modules, {"skill_scenarios":SimpleNamespace(场景=lambda _:None)}))
        ctx.enter_context(patch.multiple(sr, _ours=lambda:{"native"}, _说明=lambda name:("",""),
            装了哪些=lambda:["native","plugin"], 分类=lambda *a:("","",""), _审查=lambda:{},
            依赖=lambda n:{"缺的脚本":[],"外部能力":[],"就绪":True},
            使用=lambda name=None:{} if name else ({},{},{})))

    def create(self, status=None):
        with closing(sqlite3.connect(self.path)) as c:
            if status is not None:
                sr.确保表(c)
                c.execute("insert into skill_cfg(name,status,version) values ('native',?,2)",(status,))
            c.commit()

    def compare(self, skill, state, origin):
        listing = {x["名称"]:x for x in sr.清单(self.path)}
        detail = sr.详情(skill,self.path)
        for row in (listing[skill], detail):
            self.assertEqual(row["状态来源"],origin)
            self.assertEqual(row["状态"],state)
            self.assertEqual(sr.状态(skill,self.path), state)
        return detail

    def test_explicit_state(self):
        self.create("试运行")
        self.assertEqual(self.compare("native","试运行","后台登记")["版本"],2)
        self.compare("plugin","已安装待审查","默认配置")

    def test_empty_file_no_schema_changes(self):
        self.create()
        self.compare("native","已发布","默认配置")
        with closing(sqlite3.connect(self.path)) as c:
            self.assertEqual(c.execute("select count(*) from sqlite_master").fetchone()[0],0)

    def test_missing_file(self):
        x=self.compare("plugin","待核对","登记不可读")
        self.assertFalse(self.path.exists())
        self.assertFalse(x["日志可读"])
        self.assertEqual(x["可走到"],[])

    def test_invalid_status(self):
        self.create("unknown")
        x=self.compare("native","待核对","登记异常")
        self.assertEqual(x["可走到"],[])

    def test_missing_file_then_recovery(self):
        self.assertFalse(sr.放行吗("native", self.path))
        self.assertEqual(self.compare("native","待核对","登记不可读")["执行闸"],"拦下")
        self.assertFalse(self.path.exists())
        self.create("试运行")
        self.assertTrue(sr.放行吗("native", self.path))

    def test_damaged_file(self):
        self.path.write_bytes(b"not sqlite")
        self.assertEqual(self.compare("native","待核对","登记不可读")["执行闸"],"拦下")
        self.assertEqual(self.path.read_bytes(), b"not sqlite")

    def test_orphan_log_does_not_restore_access(self):
        self.create("已停用")
        with closing(sqlite3.connect(self.path)) as c:
            c.execute("drop table skill_cfg")
        self.assertFalse(sr.放行吗("native", self.path))
        self.compare("native","待核对","登记不可读")

    def test_guard_unavailable(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[3]/"agentsite"))
        self.addCleanup(sys.path.pop,0)
        import guards
        with patch.object(guards,"接管查询",return_value=None), patch.dict(
            sys.modules,{"skills_own":SimpleNamespace(OURS={"native"})}
        ), patch.object(guards,"_skill_registry",side_effect=ImportError("offline")):
            self.assertIn("已拦下",guards.pre_tool_verdict("Skill",{"skill":"native"}))

    def test_missing_history(self):
        self.create("已停用")
        with closing(sqlite3.connect(self.path)) as c:
            c.execute("drop table skill_cfg_log")
        x=self.compare("native","已停用","后台登记")
        self.assertFalse(x["日志可读"])
        self.assertEqual(x["执行闸"],"拦下")


if __name__=="__main__":
    unittest.main()
