"""独立的日报草稿检查，仅使用合成数据。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"services"/"api"/"app"))
import workflow_daily as daily

SOURCE = {"种类":"日", "区间":"2032-06-10 ~ 2032-06-10", "必选缺了的":["进店客流"], "取数时间":"2032-06-11 07:00"}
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

    def test_non_daily(self):
        for item in (None,{},{"error":"未读到"},{**SOURCE,"种类":"月"}):
            with self.assertRaises(ValueError):
                self.verify(DRAFT,item)


if __name__=="__main__":
    unittest.main()
