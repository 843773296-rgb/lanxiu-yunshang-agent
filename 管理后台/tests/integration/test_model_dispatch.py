"""仅验证调用前的登记与去重，不接入模型或实际数据库。"""
from contextlib import contextmanager
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
import model_dispatch as guard


class Ledger:
    def __init__(self):
        self.keys = set()
        self.active = True

    @contextmanager
    def begin(self):
        yield self

    def execute(self, sql, params=None):
        self.params = params
        return self

    def first(self):
        return self.active

    def scalar(self):
        k = self.params["key"]
        if k not in self.keys:
            self.keys.add(k)
            return k


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger()
        self.job = dict(project_id="p", organization_id="o", attempts=1, id="j")

    def reserve(self, iteration="/", connection="c", version="v"):
        return guard.reserve(self.ledger,self.job,"worker",run="r",node="a",
                             iteration=iteration,version=version,connection=connection)

    def test_no_replay_after_restart(self):
        self.reserve()
        self.job.update(id="new",attempts=2)
        with self.assertRaises(guard.DispatchBlocked):
            self.reserve(connection="fallback",version="next")

    def test_separate_iterations(self):
        self.assertNotEqual(self.reserve("/loop[0]"),self.reserve("/loop[1]"))

    def test_rejected_lease(self):
        self.ledger.active = False
        with self.assertRaises(guard.DispatchBlocked):
            self.reserve()
        self.assertFalse(self.ledger.keys)

    def test_scope(self):
        self.assertNotEqual(guard.marker("a","b","c","/"),guard.marker("ab","c","d","/"))
        self.assertNotEqual(guard.marker("x","r","a","/"),guard.marker("y","r","a","/"))
        with self.assertRaises(guard.DispatchBlocked):
            guard.marker("p","r","a","")

    def test_no_details(self):
        def unavailable():
            raise RuntimeError("internal details")
        self.ledger.begin = unavailable
        with self.assertRaises(guard.DispatchBlocked) as raised:
            self.reserve()
        self.assertNotIn("internal details",str(raised.exception))


if __name__ == "__main__":
    unittest.main()
