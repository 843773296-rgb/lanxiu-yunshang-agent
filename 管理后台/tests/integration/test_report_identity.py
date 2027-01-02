"""本机专用身份文件与路由认证。临时合成配置，不连接数据库或模型。"""
import json
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
from starlette.requests import Request
import report_identity as identity


class ReportIdentityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve() / "pair"
        self.args = dict(project="fixture", store="T1", principal="guide", version="v1", hours=1, port=18971)
        identity.create(self.directory, **self.args)
        env = patch.dict(os.environ, {identity.SERVER: str(self.directory / "service.json"),
                                      identity.CLIENT: str(self.directory / "client.json")})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = SimpleNamespace(APP_ENV="test", AUTH_MODE="dev")
        modules = patch.dict(sys.modules, {"runtime_cfg": self.cfg})
        modules.start()
        self.addCleanup(modules.stop)

    def request(self, headers=(), client="127.0.0.1", port=18971):
        token = identity.load_profile(server=False)["token"]
        return Request({"type": "http", "method": "GET", "server": ("127.0.0.1", port),
                        "client": (client, 1234), "headers": [(b"authorization", b"Bearer " + token.encode()), *headers]})

    def test_matching(self):
        doc = identity.authorize("fixture", self.request())
        self.assertEqual(doc["store"], "T1")
        self.assertNotIn("token", doc)
        self.assertNotIn("digest", doc)
        with self.assertRaises(FileExistsError):
            identity.create(self.directory, **self.args)
        with self.assertRaises(identity.Denied):
            identity.authorize("another", self.request())

    def test_reject(self):
        for options in (dict(client="192.0.2.1"), dict(port=18972), dict(headers=[(b"x-dev-user", b"editor")]),
                        dict(headers=[(b"authorization", b"bad")]), dict(headers=[(b"forwarded", b"localhost")])):
            with self.assertRaises(identity.Denied):
                identity.authorize("fixture", self.request(**options))
        self.cfg.APP_ENV = "production"
        with self.assertRaises(identity.Denied):
            identity.authorize("fixture", self.request())

    def test_expiry_and_scope(self):
        r = self.request()
        path = self.directory / "service.json"
        policy = json.loads(path.read_text())
        with patch.object(identity.time, "time", return_value=policy["expires"]):
            with self.assertRaises(identity.Denied):
                identity.authorize("fixture", r)
        path.write_text(json.dumps(dict(policy, store="T2")))
        with self.assertRaises(identity.Denied):
            identity.authorize("fixture", r)
        path.unlink()
        with self.assertRaises(identity.Denied):
            identity.authorize("fixture", r)

    def test_private_only(self):
        path = self.directory / "client.json"
        path.chmod(0o644)
        with self.assertRaises(identity.Denied):
            identity.load_profile(server=False)
        path.chmod(0o600)
        src = path.rename(self.directory / "old")
        path.symlink_to(src)
        with self.assertRaises(identity.Denied):
            identity.load_profile(server=False)


if __name__ == "__main__":
    unittest.main()
