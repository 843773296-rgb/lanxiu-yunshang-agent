"""Synthetic fixtures only. No model or service calls."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

from build import render, inside


def sample(root):
    with (root / "文字 记录.log").open("x", encoding="utf-8") as log:
        log.write("synthetic")
    rows = [{"id": str(i), "title": "对照项" + str(i), "group": "回放",
             "state": "review" if i == 0 else "pass", "call": "case",
             "label": "需复核" if i == 0 else "通过", "verdict": "核对证据",
             "related": ["40"] if i == 0 else [], "follow": i == 40}
            for i in range(41)]
    rows[1].update(sub=2, answer="N", text="本题陈述")
    rows[-1].update(group="补充场景", call="other")
    return {"title":"离线证据示例", "note":"只含合成样本", "time":"本地时间",
            "rows":rows, "files":{"log":"文字 记录.log"},
            "calls":{"case":{"answer":"</script><img src=x>待核对", "question":"已写入吗？",
                             "received":True, "files":{"原始回执":"log"}},
                     "other":{"answer":"未取得记录", "question":"是否有回执？","received":False}}}


class Evidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.m = sample(self.root)
        self.page = self.root / "output/report.html"

    def test_text_is_not_code(self):
        render(self.m, self.root, self.page)
        text = self.page.read_text(encoding="utf-8")
        self.assertNotIn("<img src=x>", text)
        self.assertNotIn("%%EVIDENCE%%", text)
        self.assertEqual(text.count("</script>"), 1)

    def test_no_links_outside_root(self):
        for val in ("/not-allowed", "../parent", "file:///elsewhere", "https://example.org", "", 1):
            with self.subTest(val=val), self.assertRaises(ValueError):
                inside(self.root, val)
        (self.root / "alias").symlink_to(self.root.parent)
        with self.assertRaises(ValueError):
            inside(self.root, "alias")

    def test_duplicate_or_missing_call_does_not_replace_page(self):
        render(self.m, self.root, self.page)
        old = self.page.read_bytes()
        self.m["rows"].append(self.m["rows"][0].copy())
        with self.assertRaises(ValueError):
            render(self.m, self.root, self.page)
        self.m["rows"][-1].update(id="new", call="unknown")
        with self.assertRaises(ValueError):
            render(self.m, self.root, self.page)
        self.assertEqual(self.page.read_bytes(), old)

    def test_output_scope(self):
        with self.assertRaises(ValueError):
            render(self.m, self.root, self.root.parent / "leak.html")
        with self.assertRaises(ValueError):
            render(self.m, self.root, self.root / "source.json")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fixture"]:
        tmp = Path(sys.argv[2]).resolve(strict=True)
        manifest = sample(tmp)
        with (tmp / "example.json").open("x", encoding="utf-8") as out:
            json.dump(manifest, out, ensure_ascii=False)
        render(manifest, tmp, tmp / "example.html")
    else:
        unittest.main()
