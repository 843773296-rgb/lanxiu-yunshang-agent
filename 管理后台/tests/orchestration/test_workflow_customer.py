"""模拟顾客与虚构材料，只核对证据，不调用服务。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "api" / "app"))
import workflow_customer as c

FEEDBACK = {"包裹": "PK002", "订单": "OD003", "顾客说": "衣襟有污渍", "门店": "Test", "客户号":"TEST042"}
RECORDS = {"这一单": {"订单": "OD003", "门店": "Test", "客户号":"TEST042"}, "交付与签收": {"包裹": [{"包裹": "PK002"}]}}
MATERIAL = {"差评": FEEDBACK, "服务记录": RECORDS}
REVIEW = {"事实": "顾客说有污渍，包裹号PK002。", "判责依据": "信息不足", "处置建议": "核查", "待确认项": ["有照片吗？"]}
TRANSCRIPT = {"客户": "EX001", "转写": "预算最多七百六十元，周五给我打电话。"}
CALL = {"需求": "订制", "时间": "周五", "预算": "760元以内", "待确认项": ["尺码"],
        "跟进草稿": "预算上限是760元，尺码待核实。", "类别": "明确需求"}


class CustomerTests(unittest.TestCase):
    def test_complaint(self):
        c.check(c.REVIEW, REVIEW, {"取数包": MATERIAL}, {"pkg": "PK002"})
        for override in ({"事实":"包号为XX90"}, {"待确认项":["订单编号OD0031"]}):
            with self.assertRaises(ValueError):
                c.check(c.REVIEW, {**REVIEW, **override}, {"取数包": MATERIAL})
        with self.assertRaises(ValueError):
            c.before(c.REVIEW, {"取数包": MATERIAL}, {"pkg": "XX"})

    def test_complaint_integrity(self):
        for override in ({"顾客说":"  "}, {"订单":"OD002"}, {"门店":"Other"}, {"包裹":"PK001"}):
            with self.assertRaises(ValueError):
                c.before(c.REVIEW, {"取数包": dict(MATERIAL, 差评={**FEEDBACK, **override})})

    def test_call(self):
        c.check(c.CALL, CALL, TRANSCRIPT, {"customer_id": "EX001"})
        c.check(c.CALL, dict(CALL, 预算="七百六十元"), TRANSCRIPT)
        with self.assertRaises(ValueError):
            c.before(c.CALL, TRANSCRIPT, {"customer_id": "EX010"})

    def test_contact(self):
        for raw in (" ", "取消回电", "暂时不方便联系", "请不要再给我打电话", "拒绝回访", "别联系我"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                c.before(c.CALL, dict(TRANSCRIPT, 转写=raw))

    def test_budget(self):
        for msg in ("预算最多一百元。", "原预算760元，现预算改为200元。", "回电时间周五三点。"):
            with self.assertRaises(ValueError):
                c.check(c.CALL, CALL, dict(TRANSCRIPT, 转写=msg))
        for override in ({"预算":"一万元"}, {"跟进草稿":"预算七百八十元。"}):
            with self.assertRaises(ValueError):
                c.check(c.CALL, {**CALL, **override}, TRANSCRIPT)

    def test_old_checkpoint(self):
        start = {"call_id":"TEL01", "customer_id":"EX001"}
        evidence = {"fetch":{**start, "text":TRANSCRIPT["转写"]}}
        for args in ({**start, "内容":"核实需求"}, {"type":"电话回电","ref_id":"EX001","note":"核实需求"}):
            c.check_write(start, evidence, args)
            for wrong in ({"text":"请不要打我电话"}, {"call_id":"TEL02"}, {"customer_id":"EX002"}):
                with self.assertRaises(ValueError):
                    c.check_write(start, {"fetch":{**evidence["fetch"],**wrong}}, args)
            with self.assertRaises(ValueError):
                c.check_write(start, {}, args)
        c.check_write(start, {}, {"call_id":"TEL01"})
        c.check_write({}, {}, {"type":"电话回电"})

    def test_rejections(self):
        for raw in ("不接受电话联系", "取消明天的回电", "不需要再给我打电话", "请不要打我电话"):
            with self.assertRaises(ValueError):
                c.before(c.CALL, dict(TRANSCRIPT, 转写=raw))
        with self.assertRaises(ValueError):
            c.check(c.REVIEW, dict(REVIEW, 事实="包号为样例002"), {"取数包": MATERIAL})
        with self.assertRaises(ValueError):
            c.check(c.CALL, dict(CALL, 待确认项=["预算九百元，需核实"]), TRANSCRIPT)

    def test_corrected(self):
        for example in ("预算760元，改成300元。","预算760元，不对，预算是300元。"):
            with self.assertRaises(ValueError):
                c.check(c.CALL, CALL, dict(TRANSCRIPT, 转写=example))
            c.check(c.CALL, dict(CALL,预算="300元",跟进草稿="预算不超过300元"),dict(TRANSCRIPT,转写=example))
        for qty,unit in (("42","码"),("15",":30"),("3","点"),("90","厘米")):
            with self.assertRaises(ValueError):
                c.check(c.CALL, dict(CALL, 预算=qty+"元",跟进草稿="核实"),dict(TRANSCRIPT,转写="改为"+qty+unit))


    def test_budget_and_units(self):
        for change in ("裙长控制在95厘米","尺码最多42码","最迟不超过15:30联系","身高最多一百七十厘米","身高最多165CM","胸围不超过88.5厘米"):
            with self.subTest(change=change):
                c.check(c.CALL, CALL, dict(TRANSCRIPT,转写="预算760元，"+change))
        with self.assertRaises(ValueError):
            c.check(c.CALL, dict(CALL,预算="90元",跟进草稿="核实"), dict(TRANSCRIPT,转写="胸围最多90厘米"))

    def test_object_of_refusal(self):
        for raw in ("不需要包装请明天回电","不用红色但可以回电","取消订单后请电话通知我"):
            c.before(c.CALL, dict(TRANSCRIPT,转写=raw))
        for raw in ("撤销回电","我不接受电话联系","请勿再打来","请撤销我的电话预约","回电预约已撤销","电话授权已撤销","请不要再就这个订单联系我"):
            with self.assertRaises(ValueError):
                c.before(c.CALL, dict(TRANSCRIPT,转写=raw))

    def test_blank_identity(self):
        for key in ("客户号", "门店"):
            for v in (" ", "\u200b", "\u2066", "\u202e", "\u00ad", "\u3164", None, False, {"a": 1}):
                records = {**RECORDS, "这一单": {**RECORDS["这一单"], key: v}}
                data = {"差评": {**FEEDBACK, key: v}, "服务记录": records}
                with self.assertRaises(ValueError):
                    c.before(c.REVIEW, {"取数包": data})

    def test_no_phone_permission(self):
        for raw in ("只发短信", "电话勿扰", "我不接电话", "不要再打电\u2066话", "只能用微信", "只接受文字消息"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                c.before(c.CALL, dict(TRANSCRIPT, 转写=raw))
        for raw in ("\u2066", "\u202a", "\u00ad"):
            with self.assertRaises(ValueError):
                c.before(c.CALL, dict(TRANSCRIPT, 转写=raw))

    def test_reminder(self):
        c.check(c.CALL, dict(CALL, 预算="未提及", 跟进草稿="先核对具体需求。"), dict(TRANSCRIPT, 转写="周五给我打电话"))
        c.check("different", {}, {})


if __name__ == "__main__":
    unittest.main()
