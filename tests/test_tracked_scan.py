"""只在临时 Git 目录使用无敏感含义的合成关键词。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import unittest
import os


class ScanTest(unittest.TestCase):
    def test_names_and_index(self):
        source = Path(__file__).resolve().parents[1] / "tools/scan_secrets.sh"
        with TemporaryDirectory() as temp:
            root = Path(temp)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

            def git(*args):
                subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)

            def check(ok):
                reply = subprocess.run(["bash", "tools/scan_secrets.sh"], cwd=root,
                                       env=env, capture_output=True, text=True)
                self.assertEqual(reply.returncode == 0, ok, reply)
                self.assertNotIn("FAKE_SCAN_ITEM_438", reply.stdout + reply.stderr)

            git("init", "-q")
            (root / "tools").mkdir()
            (root / "tools/scan_secrets.sh").write_bytes(source.read_bytes())
            rules = root / ".secretscan"
            rules.write_text("FAKE_SCAN_ITEM_[0-9]+")
            git("add", "--all")
            check(False)
            for i in range(500):
                (root / str(i)).touch()
            git("add", "--all")
            check(True)
            for name in ("门店 跟进.md", "两\n行", "-n", "John's", "名\\录"):
                file = root / name
                file.write_text("safe")
                git("add", "--", name)
                file.write_text("FAKE_SCAN_ITEM_438")
                check(False)
                git("add", "--", name)
                file.write_text("safe")
                check(False)
                git("add", "--", name)
                check(True)
            rules.write_text("OTHER_SAFE_PATTERN")
            check(False)
            rules.write_text("[")
            git("add", "--", ".secretscan")
            check(False)
            rules.write_text("")
            git("add", "--", ".secretscan")
            check(False)
            rules.write_text("FAKE_SCAN_ITEM_[0-9]+")
            git("add", "--", ".secretscan")
            check(True)
            (root / "3").unlink()
            check(False)


if __name__ == "__main__":
    unittest.main()
