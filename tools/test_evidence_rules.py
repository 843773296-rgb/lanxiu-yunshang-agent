"""只核对装配后的文字规则，使用内存空工具清单。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
import prompts


class EvidenceRules(unittest.TestCase):
    @patch.dict(sys.modules, {"api": SimpleNamespace(WRITE_TOOLS=[])})
    def test_roles(self):
        for role, expected in (("all", {"TL112","TL113"}), ("task", {"TL113"}), ("kb", {"TL112"})):
            text, ids = prompts.assemble(role, set(), head="开头", foot="结尾")
            self.assertEqual(set(ids).intersection({"TL112","TL113"}), expected)
            self.assertTrue(text.startswith("开头") and text.endswith("结尾"))
            for rule in (prompts.WEARER_EVIDENCE_RULE, prompts.DELIVERY_EVIDENCE_RULE):
                self.assertEqual(text.count(rule.text), int(rule.id in expected))
