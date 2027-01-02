"""使用合成金额验证正文和待确认项的每笔净额。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
import workflow_per_order as per


class PerOrder(unittest.TestCase):
    def check(self, text, orders=6, revenue=None):
        source = {"期内": {"订单": {"值": {"下单": orders}},
                         "营收": {"值": {"实收": 190, "退款": 10} if revenue is None else revenue}}}
        for draft in ({"正文": text}, {"正文": "初稿", "待确认项": [text]}):
            per.check_report(draft, source)

    def test_correct(self):
        for text in ("每笔30元", "均摊净额为30元/笔", "按下单笔数均摊的净营收为 30 元/笔",
                     "每笔下单均摊净额=180元÷6笔=30元/笔", "每笔30元，每笔30元", "不提供每笔金额"):
            self.check(text)
        self.check("每笔-1.5元", revenue={"实收": 1, "退款": 10})

    def test_invalid(self):
        for text in ("每笔31元", "按下单笔数均摊的净营收为 31 元/笔", "均摊净额为 31 元/笔",
                     "每笔30元/件", "每笔30万元", "每笔30.1元", "每笔30元并且每笔32元",
                     "每笔下单均摊净额=90元÷3笔=30元/笔", "每笔30元/笔=32元", "每笔30元÷3笔",
                     "每笔31元，退款10元", "每笔30元/笔+1元", "每笔三十一元"):
            for field in ("正文", "待确认项"):
                with self.subTest(text=text, field=field), self.assertRaises(ValueError):
                    per.check_report({field: [text] if field == "待确认项" else text},
                                     {"期内": {"订单": {"下单": 6}, "营收": {"实收": 190, "退款": 10}}})

    def test_basis(self):
        for orders in (0, None, 1.5, -6, True, "NaN"):
            with self.assertRaises(ValueError):
                self.check("每笔30元", orders)
        for rev in ({"实收":180}, {"实收":190, "退款":10, "营收":179}, {"实收":190, "退款":10, "总收入":200}):
            with self.assertRaises(ValueError):
                self.check("每笔30元", revenue=rev)

    def test_net_per_order_alternate_labels(self):
        for label in ("笔均净营收", "净营收均摊", "笔均净额", "净收入分摊"):
            self.check(label + "为180元÷6笔＝30元/笔")
            self.check(label + "30元")
            for bad in ("31元", "90元÷3笔＝30元/笔", "180元÷6笔＝30元/件", "180元÷6笔＝31元/笔"):
                with self.subTest(label=label, value=bad), self.assertRaises(ValueError):
                    self.check(label + bad)
            with self.assertRaises(ValueError):
                self.check(label + "为30元", revenue={"实收":180})
