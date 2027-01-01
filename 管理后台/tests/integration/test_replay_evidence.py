"""合成回放结论，不读取业务数据。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
import replay_api as api


class EvidenceTest(unittest.TestCase):
    def label(self, verdict="一致", pairs=(), changed=(), judged=None):
        return api._一致依据({"结论": verdict, "文字对": pairs,
                          "要判官的": changed, "判官们": judged})

    def test_without_semantic_call(self):
        self.assertEqual(self.label(), "无文本比对")
        self.assertEqual(self.label(pairs=["内容"]), "文字相同")

    def test_all_changed_pairs_must_have_a_positive_result(self):
        labels = ["标题", "正文"]
        for result in (None, {}, {"标题": (True, "")},
                       {"标题": (True, ""), "正文": (False, "")},
                       {"标题": (True, ""), "正文": (None, "")}):
            self.assertIsNone(self.label(pairs=labels, changed=labels, judged=result))
        ok = {key: (True, "不展示原因") for key in labels}
        self.assertEqual(self.label(pairs=labels, changed=labels, judged=ok), "语义一致")

    def test_without_verdict_no_basis(self):
        for state in ("有出入", "没法比", None):
            self.assertIsNone(self.label(verdict=state))


if __name__ == "__main__":
    unittest.main()
