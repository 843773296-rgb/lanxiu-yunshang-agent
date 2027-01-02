"""合成报告与缺项核对，不调模型。"""
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
import workflow_balance as balance
from workflow_daily import _require_missing


class Breakdown(unittest.TestCase):
    def test_partitions(self):
        source = {"存量": {"待结": 9, "待结中标异常": {"值": 3}}}
        for text in ("共9笔待结事项，其中3笔已标为异常，其余6笔未明确分类",
                     "待结9笔，其中3笔异常，其余6笔未分类", "另计，9笔待结", "待结中标异常3笔", "请确认其余6笔待结事项的分类",
                     "3笔待结异常", "待结9笔", "待结中3项标异常"):
            balance.verify(text, source)
        for text in ("3笔待结", "其余9笔待结", "另计，8笔待结", "待结中标异常8笔",
                     "待结9笔，其中8笔异常", "待结9笔。核对月底明确标为异常的5笔", "其余6笔待结，但8笔待结", "9笔待结异常",
                     "9笔待结，其中2笔标为异常", "9笔待结，其中3笔标为异常，其余7笔未分类"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                balance.verify(text, source)
        balance.verify("1,205笔待结", {"待结": 1205})
        for extra in ({}, {"待结异常": 10}, {"待结异常": True}, {"待结异常": 3, "待结中标异常": 2}):
            with self.assertRaises(ValueError):
                balance.verify("其余6笔待结", {"待结": 9, **extra})

    def test_missing_revenue(self):
        missing = "实收、退款、净额分别待补数据"
        qs = ["实收待补数据", "退款待补数据", "净额待补数据"]
        _require_missing(["营收"], missing, qs, missing, daily=True)
        for m, q, body in [(missing, qs[:-1], missing), ("净额待补数据", qs, missing),
                           (missing, qs, missing + "。营收为0"), (missing, qs, missing + "。退款为0")]:
            with self.assertRaises(ValueError):
                _require_missing(["营收"], m, q, body, daily=True)
