"""合成话术和名单，无模型调用。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"services"/"api"/"app"))
import workflow_copy_rules as rules


def row(key, text="您好，您关注的款式已有样品。"):
    return {"客户号":key,"为什么是他":"关注此款","为什么是现在":"样品已到","开口说什么":text}


class Wording(unittest.TestCase):
    def recall(self, rows, **changes):
        packet = {"名单":[{"客户号":"A"},{"客户号":"B"}], "列出":2, **changes}
        result = {"逐人":rows, "摘要":"两位"}
        rules.check_wording(result, {"取数包":packet}, result.keys())

    def test_no_identity(self):
        self.recall([row("B"),row("A")])
        self.recall([row("A","您好，之前的款式是您喜欢的颜色吗？"),row("B")])

    def test_borrowed_identity(self):
        for item in ("您好，我是某号店","我 是 导 购","【某店】新款到了","您好！这里是甲店","您好——某顾问"):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.recall([row("A"),row("B",item)])

    def test_roster(self):
        for rows in ([row("A")],[row("A"),row("A")],[row("B"),row("C")],
                     [row("A"),row("B"),row("C")],[row("A"),row("B"," ")]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.recall(rows)
        for changes in ({"名单":[]},{"名单":[{"客户号":"A"}]*2},{"列出":3},{"error":"未取得名单"}):
            with self.assertRaises(ValueError):
                self.recall([row("A"),row("B")],**changes)

    def test_attribution(self):
        first = row("A","您看的云白腰带已有样品。")
        second = row("B","您感兴趣的米色披帛已到。")
        source = [{"客户号":"A","兴趣":"云白腰带"},{"客户号":"B","小程序里最近在看":[{"商品名":"米色披帛"}]}]
        self.recall([second,first], 名单=source)
        with self.assertRaises(ValueError):
            self.recall([{**first,"客户号":"B"},{**second,"客户号":"A"}], 名单=source)
        source[0]["可以推的"]=[{"商品名":"米色披帛"}]
        self.recall([row("A","米色披帛有新色。"),second],名单=source)

    def test_short_product_reference(self):
        people=[{"客户号":"A","商品名":"青雨"},{"客户号":"B","商品名":"春山"}]
        with self.assertRaises(ValueError):
            self.recall([row("A","上次看过的春山到货了"),row("B")],名单=people)
        people[1]["商品名"]="试一试"
        self.recall([row("A","欢迎来店里试一试"),row("B")],名单=people)

    def test_intention_and_contact(self):
        for ok in ("您好，我是想咨询您需要调整吗？","新样到了。——请问您想看吗？"):
            self.recall([row("A",ok),row("B")])
        for bad in ("有时间吗？导购丙向您问好。","落款：导购丙","您的顾问小李邀您试穿","您好，顾问乙在此为您服务。"):
            with self.assertRaises(ValueError):
                self.recall([row("A",bad),row("B")])

    def test_clarification(self):
        for text in ("顾客问：“能否保证退款？”","我们会向您说明退款流程。","不承诺退款，但我们会协助核实退款进度。"):
            self.assertFalse(rules.has_commitment(text), text)
        for text in ("顾客问：“能否保证退款？”我们会全额退款。",
                     "我们会向您说明退款流程，但今天保证赔偿", "我们会帮助您全额退款"):
            self.assertTrue(rules.has_commitment(text), text)
        self.recall([row("A","【试穿提醒】请问您还需要预约吗？"),row("B","顾问叫什么名字？")])

    def test_negated(self):
        for text in ("核实后再沟通，不预先承诺赔付。","不提前保证退款","暂不承诺赔付","不能直接承诺退款","不预先承诺赔付也不承诺退款","不会承诺退款，也不会保证赔偿","金额待核实"):
            self.assertFalse(rules.has_commitment(text),text)

    def test_assertions(self):
        for text in ("承诺赔付","已同意退款","不预先承诺赔付但今天一定退款",
                     "不预先承诺赔付，然而保证退款","并非不预先承诺赔付","不承诺退款但保证补偿",
                     "先核实，退款已批准","不是不能承诺退款","不可能不承诺赔付","并非不可能承诺退款","不承诺退款但我们会全额赔付","决定向客户支付"):
            self.assertTrue(rules.has_commitment(text),text)

    def test_review_fields(self):
        output = {"事实":"待核实","判责依据":"暂缺","处置建议":"不预先承诺赔付","待确认项":[]}
        rules.check_wording(output, {"取数包":{}}, output.keys())
        for key in output:
            with self.assertRaises(ValueError):
                override = ["承诺退款"] if key == "待确认项" else "承诺退款"
                rules.check_wording({**output,key:override},{"取数包":{}},output.keys())


if __name__ == "__main__":
    unittest.main()
