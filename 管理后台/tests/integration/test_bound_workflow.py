"""Verify workflow binding resolution with an in-memory synthetic database only."""
import ast
from pathlib import Path
import unittest

from sqlalchemy import create_engine, text


def lookup_function():
    path = Path(__file__).resolve().parents[2] / "services/api/app/workflows_api.py"
    node, = [n for n in ast.parse(path.read_text(encoding="utf-8")).body
             if isinstance(n, ast.FunctionDef) and n.name == "_生产版本"]
    ns = {"text": text}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
    return ns["_生产版本"]


class BoundWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lookup = staticmethod(lookup_function())

    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        self.db = engine.connect()
        self.addCleanup(self.db.close)
        for sql in (
            "create table workflows(project_id text, id text, archived_at text)",
            "create table applications(project_id text, id text, workflow_id text, archived_at text)",
            "create table environment_bindings(project_id text, application_id text, environment text, release_manifest_id text, archived_at text)",
            "create table release_manifests(project_id text, id text, application_id text, workflow_version_id text, archived_at text)",
            "create table workflow_versions(project_id text, id text, workflow_id text, version_no int, archived_at text)",
            "insert into workflows values ('p','w',null),('p','other',null)",
            "insert into applications values ('p','a','w',null),('p','b','other',null)",
            "insert into environment_bindings values ('p','a','production','r',null),('p','a','test','draft',null)",
            "insert into release_manifests values ('p','r','a','v',null),('p','draft','a','v2',null)",
            "insert into workflow_versions values ('p','v','w',1,null),('p','v2','w',2,null)",
        ):
            self.db.execute(text(sql))

    def test_environment_specific_binding(self):
        self.assertEqual(self.lookup(self.db, "p", "w")["版本号"], 1)
        self.assertEqual(self.lookup(self.db, "p", "w", "test")["版本号"], 2)
        self.assertIsNone(self.lookup(self.db, "other", "w"))
        self.assertIsNone(self.lookup(self.db, "p", "w", "staging"))

    def test_each_link_must_be_current(self):
        for table in ("workflows", "applications", "environment_bindings",
                      "release_manifests", "workflow_versions"):
            with self.subTest(table=table):
                with self.db.begin_nested() as tx:
                    self.db.execute(text(f"update {table} set archived_at='expired'"))
                    self.assertIsNone(self.lookup(self.db, "p", "w"))
                    tx.rollback()

    def test_other_application_in_same_project(self):
        self.db.execute(text("update release_manifests set application_id='b' where id='r'"))
        self.assertIsNone(self.lookup(self.db, "p", "w"))
        self.assertEqual(self.lookup(self.db, "p", "w", "test")["版本号"], 2)

    def test_other_workflow_in_same_project(self):
        self.db.execute(text("update workflow_versions set workflow_id='other' where id='v'"))
        self.assertIsNone(self.lookup(self.db, "p", "w"))
        self.assertEqual(self.lookup(self.db, "p", "w", "test")["版本号"], 2)


if __name__ == "__main__":
    unittest.main()
