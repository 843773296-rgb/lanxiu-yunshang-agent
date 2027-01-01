"""Local synthetic checks. The read path is real, model and service calls are disabled."""
import ast
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, text, JSON

APP = Path(__file__).resolve().parents[2] / "services/api/app"


def load_checks():
    # Only the pure release module and read-only query functions. No server startup.
    import importlib.util
    spec = importlib.util.spec_from_file_location("review_rules", APP/"release.py")
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    file = APP / "apps_api.py"
    nodes = [n for n in ast.parse(file.read_text(encoding="utf-8")).body
             if isinstance(n, ast.FunctionDef) and n.name in {"_审核体", "发布前检查", "_检查清单", "_清单节点"}]
    def statement(sql):
        stmt = text(sql)
        if sql.strip().startswith(("select nodes from", "select v.nodes from")):
            # Decode SQLite's JSON column in the same way as PostgreSQL's JSONB.
            return stmt.columns(nodes=JSON)
        return stmt
    ns = {"text": statement, "_json": json, "RL": rules}
    exec(compile(ast.Module(body=nodes,type_ignores=[]), str(file), "exec"), ns)
    return SimpleNamespace(**{k:v for k,v in ns.items() if k!="__builtins__"})


class ReviewProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = load_checks()

    def test_missing_or_different_frozen_reference(self):
        for actual, approved in [(None,None), ("",""), ("  ","  "), ("later","previous"), (1,1)]:
            with self.subTest(current=actual, previous=approved):
                ok, _ = self.app.RL.审核还算数吗(审核={"审核人":"fixture","审的哈希":approved,"结论":"通过"},清单内容哈希=actual)
                self.assertFalse(ok)

    def test_review_needs_an_actor(self):
        for reviewer in (None,"","  ",["unknown"]):
            with self.subTest(reviewer=reviewer):
                self.assertTrue(self.app.RL.可以发布吗(环境="production",清单={"content_hash":"snap"},
                    审核={"结论":"通过","审的哈希":"snap","审核人":reviewer}))

    def test_malformed_review(self):
        for raw in (True, ["a"], '["a"]', '"yes"', '1', 'false', '{'):
            with self.subTest(raw=raw):
                self.assertIsNone(self.app._审核体(raw))
                self.assertFalse(self.app.RL.审核还算数吗(审核=raw,清单内容哈希="snap")[0])

    def test_approved_and_rejected(self):
        proof = {"结论":"通过","审的哈希":"snap","审核人":"fixture"}
        self.assertEqual(self.app._审核体(json.dumps(proof)), proof)
        for verdict, expected in (("通过",True),("驳回",False)):
            record = {**proof,"结论":verdict}
            self.assertEqual(self.app.RL.审核还算数吗(审核=record,清单内容哈希="snap")[0],expected)
        self.assertFalse(self.app.RL.可以发布吗(环境="production",清单={"content_hash":"snap"},
                                                  审核=proof,连接探过吗=True))
        self.assertFalse(self.app.RL.可以发布吗(环境="test",清单={"content_hash":"snap"},审核=None))

    def test_precheck_confirms_workflow_ownership(self):
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        no_model = SimpleNamespace(_用的连接=lambda nodes:[],_Agent步骤的连接=lambda *a:[])
        with engine.begin() as db, patch.dict(sys.modules, {"workflows_api":no_model,"connections":SimpleNamespace()}):
            for sql in (
                "create table applications(project_id text,id text,workflow_id text,archived_at text)",
                "create table workflows(project_id text,id text,archived_at text)",
                "create table workflow_versions(project_id text,id text,workflow_id text,nodes text,archived_at text)",
                "create table release_manifests(project_id text,id text,application_id text,workflow_version_id text,archived_at text,approval text)",
                "insert into applications values ('p','a','w',null), ('p','b','different',null)",
                "insert into workflows values ('p','w',null), ('p','different',null)",
                "insert into workflow_versions values ('p','v','w','[]',null)",
                "insert into release_manifests values ('p','r','a','v',null,null)",
            ):
                db.execute(text(sql))
            def precheck():
                return self.app.发布前检查(db,"p","r","test")[1]
            self.assertEqual(precheck(), [])
            mutations = ["update release_manifests set application_id='b'",
                         "update workflow_versions set workflow_id='different'",
                         "update workflow_versions set project_id='other'"]
            mutations += ["update "+t+" set archived_at='old'" for t in
                          ("workflows","applications","release_manifests","workflow_versions")]
            for sql in mutations:
                with self.subTest(change=sql):
                    with db.begin_nested() as tx:
                        db.execute(text(sql))
                        self.assertTrue(precheck())
                        tx.rollback()
            self.assertEqual(precheck(), [])


if __name__ == "__main__":
    unittest.main()
