"""合成订单、库存及核实事项。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "api" / "app"))
import workflow_targets as targets

ORDER = {
    "订单号": "示例70", "今天": "2032-02-28", "承诺完工日": "2032-03-01",
    "风险": {"档": "需关注", "依据": ["临近"], "离承诺完工日天数": 2}, "要跟踪吗": True,
    "订单": {"工厂回传": {"进度": {"预计日": "2032-03-02"}}},
}
STOCK = {
    "SKU": "T-009", "库存": {"code": "T-009", "stock": 17, "locked": 14, "可用": 3},
    "依据": "可用量较低", "档": "快没了", "要派吗": True, "可派补货吗": True,
}


def check(src, text="建议跟踪并核实", question="请核对依据", *, key=targets.ORDER, selected=None):
    targets.check(key, {"建议": text, "需要核实": [question]}, {"取数包": src}, selected)


class TargetTests(unittest.TestCase):
    def test_order(self):
        check(ORDER, "单号：示例70，约定日2032-03-01。预计日2032-03-02。未付款，未改期。",
              "客户是否已同意改期？", selected={"order_id": "示例70"})
        check(dict(ORDER, 库存="待盘点"))
        with self.assertRaises(ValueError):
            check(ORDER, selected={"order_id": "示例71"})

    def test_order_source(self):
        for change in ({"风险": None}, {"风险": {"档": "待查"}}, {"订单号": ""},
                       {"今天": "2032-03-01"}, {"已失效": True}, {"要跟踪吗": False}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check({**ORDER, **change})

    def test_unsupported(self):
        for text in ("单号：示例701", "订单编号A4", "SKU:X2", "已通知客户", "客户已同意延期",
                     "约定日2032-03-02", "预计日为2032-03-01", "并未付款，但已成功改期"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                check(ORDER, text)
        with self.assertRaises(ValueError):
            check(ORDER, question="核查另一单号ZZ121")

    def test_stock(self):
        check(STOCK, "SKU T-009 可用3件，建议先核实", key=targets.STOCK, selected={"sku": "T-009"})
        with self.assertRaises(ValueError):
            check({k:v for k,v in STOCK.items() if k!="SKU"}, key=targets.STOCK)
        with self.assertRaises(ValueError):
            check(STOCK, key=targets.STOCK, selected={"sku": "T-002"})
        for text in ("可用17件", "SKU T-002", "品号T-002", "已付款", "单号A1已通知"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                check(STOCK, text, key=targets.STOCK)

    def test_stock_source(self):
        for change in ({"在途计入可用": True}, {"库存": {}}, {"已有未完成补货跟进": ["test"]},
                       {"可派补货吗": False}, {"库存": {**STOCK["库存"], "可用": 17}},
                       {"库存": {**STOCK["库存"], "stock": True}}, {"SKU": "T-990"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check({**STOCK, **change}, key=targets.STOCK)

    def test_proof_and_permission(self):
        for sentence in ("客户同意改期。", "顾客已收到延期通知。", "通知已完成。"):
            with self.subTest(sentence=sentence), self.assertRaises(ValueError):
                check(ORDER, question=sentence)
        for sentence in ("未见客户同意改期的记录", "客户已同意改期吗？", "是否已向供应商付款？"):
            check(ORDER, question=sentence)
        with self.assertRaises(ValueError):
            check(STOCK, "已向供应商下单。", key=targets.STOCK)
        with self.assertRaises(ValueError):
            check(dict(STOCK, 依据="   "), key=targets.STOCK)

    def test_separate_fields(self):
        with self.assertRaises(ValueError):
            check(ORDER, "请核实", "客户同意改期。")
        with self.assertRaises(ValueError):
            check(STOCK, "请核实", "已向供应商下单。", key=targets.STOCK)
        with self.assertRaises(ValueError):
            check(STOCK, "在途计入可用。", key=targets.STOCK)
        check(STOCK, "在途不能计入可用。", key=targets.STOCK)
        with self.assertRaises(ValueError):
            check(dict(ORDER, 批次="K-2"), "本批次K-3")
        check(dict(ORDER, 批次="K-2"), "本批次K-2")

    def test_transit(self):
        for msg in ("不得将在途数量计入可用库存。", "在途未核对，不计入可用。", "在途不能计入可用。"):
            check(STOCK, msg, key=targets.STOCK)
        for msg in ("在途数量，建议计入可用。", "在途不计入可用，但本次在途计入可用。"):
            with self.assertRaises(ValueError):
                check(STOCK, msg, key=targets.STOCK)

    def test_received_vs_transit(self):
        for line in ("在途数量，完成入库后再计入可用。", "在途另列，仅现货计入可用。"):
            check(STOCK, line, key=targets.STOCK)
        with self.assertRaises(ValueError):
            check(STOCK, "在途另列，仅现货计入可用，但在途也计入可用。", key=targets.STOCK)

    def test_only_received_goods(self):
        for ok in ("在途另列，只有已签收商品才计入库存。", "在途另列，验收入库后再纳入可用库存。"):
            check(STOCK, ok, key=targets.STOCK)
        for bad in ("在途直接纳入可用库存。", "已签收商品。", "只有已签收商品才计入库存，已入库。"):
            with self.assertRaises(ValueError):
                check(STOCK, bad, key=targets.STOCK)

    def test_batch_evidence(self):
        for stale in ("旧", "已过期", "已作废", "上个批次", "", "stale", [], False):
            with self.assertRaises(ValueError):
                check(dict(STOCK, 批次=stale), "请核实补货。", key=targets.STOCK)
        check(dict(STOCK, 批次="K-2"), "请核实补货。", key=targets.STOCK)

    def test_routing(self):
        for key in (targets.ORDER, targets.STOCK):
            with self.assertRaises(ValueError):
                targets.check(key, {}, {})
        targets.check(None, {}, None)
        targets.check("other", {}, None)


if __name__ == "__main__":
    unittest.main()
