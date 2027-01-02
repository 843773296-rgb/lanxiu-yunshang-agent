"""独立的日报草稿检查，仅使用合成数据。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"services"/"api"/"app"))
import workflow_daily as daily

SOURCE = {"种类":"日", "存量":{"待结":3}, "区间":"2032-06-10 ~ 2032-06-10", "必选缺了的":["进店客流"], "取数时间":"2032-06-11 07:00"}
DRAFT = """## 经营概况
当日统计，等待核对。
## 关键指标与口径
实收 12 元，退款 2 元，净额 10 元。
## 异常与待处理事项
### 当日新增
新增退货一笔。
### 存量（截至取数时）
待结 3 单。
## 建议动作（尚未执行）
建议复核。
## 缺失数据与限制
进店客流待补数据。
## 数据来源与执行证据
store_report，统计期 2032-06-10，取数时间 2032-06-11 07:00。"""


class DailyContract(unittest.TestCase):
    def verify(self, body, source=SOURCE):
        return daily.sections({"正文":body, "待确认项":["进店客流待核对"]},source)

    def test_partial_daily_revenue(self):
        for known, gap in (("实收","退款"), ("退款","实收")):
            data = {known: 0, gap:None, "营收":None}
            packet = {**SOURCE, "期内":{"营收":{"值":data}}, "必选指标":["营收"],
                      "必选缺了的":["营收"], "能不能确认":False}
            statement = f"{known}0元。{gap}与净额待补数据。"
            body = DRAFT.replace("实收 12 元，退款 2 元，净额 10 元。",statement).replace(
                "进店客流待补数据。",f"{gap}待补数据。净额待补数据。不能确认。")
            request = dict(正文=body,待确认项=[f"{gap}和净额待补数据，不能确认。"])
            daily.sections(request,packet)
            for invalid in (statement+"笔均净营收0元", statement+"已确认", statement+"净额为0元",
                            statement+f"{gap}金额0元", f"{known}1元"):
                with self.assertRaises(ValueError):
                    daily.sections({**request,"正文":body.replace(statement,invalid)},packet)
            for qs in ([f"{gap}另查","净额待补数据"], [f"净额待补数据，{gap}需核实"],
                       request["待确认项"]+[f"{known}为1万元"]):
                with self.assertRaises(ValueError):
                    daily.sections({**request,"待确认项":qs},packet)
            for flags in ({"必选指标":["订单"]},{"能不能确认":True},{"必选缺了的":[]},{"已失效":True}):
                with self.assertRaises(ValueError):
                    daily.sections(request,{**packet,**flags})
            with self.assertRaises(ValueError):
                daily.check_report(request, {"取数包":packet})

    def test_unverified_balance(self):
        with self.assertRaisesRegex(ValueError, "待结"):
            self.verify(DRAFT, {k: v for k, v in SOURCE.items() if k != "存量"})

    def test_sections_and_preservation(self):
        report = self.verify(DRAFT)
        self.assertEqual(report["存量"],"待结 3 单。")
        self.assertEqual(report["当日新增"],"新增退货一笔。")
        self.assertEqual(self.verify(DRAFT.replace("### 当日新增","- **当日新增**：")),report)

    def test_wrong_format(self):
        for body in (DRAFT.replace("经营概况","存量"),DRAFT.replace("当日新增","异常"),
                     DRAFT.replace("当日统计，等待核对。",""),DRAFT.split("## 数据来源")[0],
                     DRAFT+"\n## 数据来源与执行证据\n缺",DRAFT.replace("存量（截至取数时）","当日新增")):
            with self.subTest(body=body),self.assertRaises(ValueError):
                self.verify(body)

    def test_missing_evidence(self):
        for bad in (DRAFT.replace("2032-06-10","2032-06-09"),DRAFT.replace("待补数据","零"),
                    DRAFT.replace("建议复核","已派单")):
            with self.assertRaises(ValueError):
                self.verify(bad)
        with self.assertRaises(ValueError):
            daily.sections({"正文":DRAFT, "待确认项":[]},SOURCE)

    def test_as_of_date_is_not_a_timestamp(self):
        missing = {k:v for k,v in SOURCE.items() if k!="取数时间"}
        missing["截至"]="2032-06-11"
        self.verify(DRAFT.replace("2032-06-11 07:00","待补数据"),missing)
        with self.assertRaises(ValueError):
            self.verify(DRAFT,missing)
        with self.assertRaises(ValueError):
            self.verify(DRAFT.replace("复核","复核，顾问回访已完成"))

    def test_time_and_period_are_independent(self):
        for change in ("取数时间 2032-06-11 07:00", "统计期 2032-06-10",
                       "统计期 2032-06-10，取数时间 2032-06-11 08:00",
                       "统计起止 2032-06-10 至 2032-06-11，取数时间 2032-06-11 07:00"):
            with self.assertRaises(ValueError):
                self.verify(DRAFT.split("store_report")[0]+"store_report "+change)

    def test_time_provenance(self):
        for note in ("（导出资料提供）", "(系统记录)", "（取数包标注）"):
            self.verify(DRAFT.replace("07:00", "07:00"+note))
        for bad in ("07:01（取数包标注）", "07:00（另一个时间08:00）", "07:00（来源提供）改为08:00",
                    "07:00（系统记录）或08:00", "待补数据（取数包标注）"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.verify(DRAFT.replace("07:00",bad))
        with self.assertRaises(ValueError):
            self.verify(DRAFT.replace("07:00", "07:00（来源提供）"),dict(SOURCE,取数时间=None))

    def test_source_cannot_override_body(self):
        for tag in ("取数时间 2032-06-10 07:00", "取数于 13:20", "获取时间待补数据"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                self.verify(DRAFT.replace("实收", tag + "，实收"))
        missing = {k:v for k,v in SOURCE.items() if k!="取数时间"}
        draft = DRAFT.replace("2032-06-11 07:00","待补数据")
        self.verify(draft.replace("建议复核","建议 14:20 复核"), missing)
        with self.assertRaises(ValueError):
            self.verify(draft.replace("实收","取数于2032-06-11 07:00，实收"), missing)
        self.verify(DRAFT.replace("实收","取数于07:00，实收"))

    def test_ambiguous_times_require_correction(self):
        for tag in ("取数时间为上午九点", "取数于13时20分", "取数时间待补数据13:00", "取数时间为10:00:30"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                self.verify(DRAFT.replace("实收", tag + "，实收"))
        missing = {k:v for k,v in SOURCE.items() if k!="取数时间"}
        draft = DRAFT.replace("2032-06-11 07:00","待补数据")
        with self.assertRaises(ValueError):
            self.verify(draft.replace("实收","取数时间为13时20分，实收"), missing)

    def test_reminder_is_not_timestamp(self):
        self.verify(DRAFT.replace("建议复核", "请核实取数时间是否准确"))
        with self.assertRaises(ValueError):
            self.verify(DRAFT.replace("建议复核", "请核实取数时间是否准确，取数于20:01"))

    def test_report_missing(self):
        text = "期内：待补。\n存量：另列。\n取不到的：客单价缺失。\n原因判断：未知。\n下期建议：核实。"
        source = {"取数包":{"必选缺了的":["客单价"], "能不能确认":False}}
        result = {"正文":text, "待确认项":["核实客单价"]}
        daily.check_report(result, source)
        for change in ({"正文":text.replace("客单价","进店人数")}, {"待确认项":[]},
                       {"正文":text.replace("期内：待补","期内：客单价为0")}, {"正文":text.replace("缺失","为12")}):
            with self.assertRaises(ValueError):
                daily.check_report({**result, **change}, source)
        with self.assertRaises(ValueError):
            daily.check_report(result, {"取数包":{"必选缺了的":["客单价"], "能不能确认":True}})

    def test_required_orders_and_revenue(self):
        draft = "期内：指标待补。\n存量：待核。\n取不到的：下单数和营业收入待补数据。\n原因判断：未知。\n下期建议：核实。"
        daily.check_report({"正文":draft, "待确认项":["核实订单及营收"]},
                           {"取数包":{"必选缺了的":["订单","营收"], "能不能确认":False}})

    def test_value_and_gap_must_agree(self):
        source = {"取数包": {"必选缺了的": ["客单价"], "能不能确认": False}}
        text = "期内：待补。\n存量：另列。\n取不到的：客单价缺失。\n原因判断：未知。\n下期建议：核实。"

        def verify(body):
            daily.check_report({"正文": body, "待确认项": ["请核实客单价"]}, source)

        verify(text + "客单价待核实，不可按零算。")
        for bad in ("客单价已知，天气待补数据。", "客单价。天气待补数据。", "客单价不缺失。"):
            with self.assertRaises(ValueError):
                verify(text.replace("客单价缺失。", bad))
        for bad in ("客单价为一百元", "客单价暂按0元", "客单价（元）：０", "取数时间是21:00"):
            with self.assertRaises(ValueError):
                verify(text + bad)
        verify(text + "请确认取数时间是否准确？")
        source["取数包"]["取数时间"] = "2032-05-11 21:00"
        verify(text + "取数时间21:00")
        with self.assertRaises(ValueError):
            verify(text + "取数时间20:59")

    def test_explicit_missing_values(self):
        text = "期内：金额待补。\n存量：待核。\n取不到的：下单数和营收均待补数据。\n原因判断：未知。\n下期建议：核实。"
        output = {"正文": text, "待确认项": ["核对下单数及营收"]}
        packet = {"期内": {"营收": {"值": None}, "订单": {"值": {"下单": None}}},
                  "必选缺了的": ["订单", "营收"], "能不能确认": False}
        for blank in (None, {}):
            packet["期内"]["营收"]["值"] = blank
            daily.check_report(output, {"取数包": packet})
            for word, allowed in (("但按零计", False), ("不过按零计", False), ("仍记为０", False), ("不能按零计", True)):
                changed = dict(output, 正文=text.replace("待补数据", "待补数据，" + word))
                if allowed:
                    daily.check_report(changed, {"取数包": packet})
                else:
                    with self.assertRaises(ValueError):
                        daily.check_report(changed, {"取数包": packet})
        packet["期内"]["订单"]["值"] = {"下单": 0}
        with self.assertRaises(ValueError):
            daily.check_report(output, {"取数包": packet})

    def test_declared_required_fields(self):
        output = {"正文": "期内：待核。\n存量：待核。\n取不到的：下单数和营收均待补数据。\n原因判断：未知。\n下期建议：核实。",
                  "待确认项": ["核对下单数及营收"]}
        for record in ({}, {"订单": {}, "营收": {}}, {"订单": {"值": None}, "营收": {"值": {}}}):
            p = {"必选指标": ["订单", "营收"], "期内": record, "必选缺了的": [], "能不能确认": True}
            with self.assertRaises(ValueError):
                daily.check_report(output, {"取数包": p})
            p.update(必选缺了的=["订单", "营收"], 能不能确认=False)
            daily.check_report(output, {"取数包": p})

    def test_date_range_and_missing_clock_explanation(self):
        source = dict(SOURCE, 取数时间=None)
        text = (DRAFT.replace("建议复核。", "建议补齐当日下单笔数和具体取数时间，并核对新增异常及待结事项。")
                .replace("统计期 2032-06-10", "统计起止日期：2032-06-10 至 2032-06-10（含当日）")
                .replace("取数时间 2032-06-11 07:00", "取数时间待补数据：仅提供截至日期 2032-06-10，未提供具体时刻"))
        self.verify(text, source)
        following = text.replace("截至日期 2032-06-10", "截至日期 2032-06-11")
        self.verify(following, {**source, "截至": "2032-06-11"})
        with self.assertRaises(ValueError):
            self.verify(following, source)
        with self.assertRaises(ValueError):
            self.verify(text, {**source, "截至": "2032-06-11"})
        for bad in (text.replace("至 2032-06-10", "至 2032-06-11"),
                    text.replace("具体取数时间", "具体取数时间 16:00"),
                    text.replace("未提供具体时刻", "暂用昨天 16:00"),
                    text.replace("未提供具体时刻", "未提供具体时刻，暂填13时"),
                    text.replace("取数时间待补数据：", "取数时间待补数据：08:01。")):
            with self.assertRaises(ValueError):
                self.verify(bad, source)

    def test_non_daily(self):
        for item in (None,{},{"error":"未读到"},{**SOURCE,"种类":"月"}):
            with self.assertRaises(ValueError):
                self.verify(DRAFT,item)


if __name__=="__main__":
    unittest.main()
