"""经营日报草稿按绑定的处理要求核对，正文保持原样。"""
import re
import unicodedata


DAILY_KEY = "store_daily_draft_write"
TITLES = ("经营概况", "关键指标与口径", "异常与待处理事项", "建议动作(尚未执行)", "缺失数据与限制", "数据来源与执行证据")
_SUB = re.compile(r"^[ \t]*(?:(?:#{3,6}|[-+*])[ \t]+)?\**(当日新增|存量(?:\(截至取数时\))?)\**[ \t]*(?:[:：][ \t]*\**|(?=\n|$))", re.M)


def _content(text):
    return bool(re.sub(r"[\s*#_:：\-\x60\u200b\ufeff]", "",text))


def sections(output, source):
    if not isinstance(source,dict) or not source or source.get("error"):
        raise ValueError("日报需使用本次取数结果")
    if source.get("种类",source.get("kind","日")) != "日":
        raise ValueError("请按日取数，不可混用周报或月报数据")
    body = output.get("正文")
    checks = output.get("待确认项")
    if not isinstance(body,str) or not isinstance(checks,list) or not all(isinstance(q,str) and q.strip() for q in checks):
        raise ValueError("请提供 Markdown 正文和文本列表形式的待确认项")
    text = unicodedata.normalize("NFKC",body).replace("\r\n","\n").strip()
    heads = list(re.finditer(r"^##[ \t]+(.+?)[ \t]*$",text,re.M))
    if tuple(h[1].strip("* :") for h in heads) != TITLES or heads[0].start():
        raise ValueError("日报草稿须按顺序保留六个二级标题，建议动作应标明尚未执行")
    parts={}
    for i,h in enumerate(heads):
        part=text[h.end():heads[i+1].start() if i+1<len(heads) else None].strip()
        if not _content(part):
            raise ValueError("日报缺少段落内容，请核实"+TITLES[i])
        parts[TITLES[i]]=part
    alerts=parts.pop("异常与待处理事项")
    marks=list(_SUB.finditer(alerts))
    if (len(marks)!=2 or marks[0][1]!="当日新增" or not marks[1][1].startswith("存量")
            or alerts[:marks[0].start()].strip()):
        raise ValueError("异常与待处理事项须分别列出当日新增、存量(截至取数时)")
    parts["当日新增"]=alerts[marks[0].end():marks[1].start()].strip()
    parts["存量"]=alerts[marks[1].end():].strip()
    if not all(_content(parts[k]) for k in ("当日新增","存量")):
        raise ValueError("请分别写明当日新增和存量，缺少数据时说明待补")
    if re.search(r"(?<!是否)已(?:经)?(?:经办|执行|安排|派单|下单|通知|联系|付款|发送|提交|发出|完成|办结|处理|落实|回访|解决)|(?:回访|联系|派单|发出|付款|提交)(?:完成|成功)",parts[TITLES[3]]):
        raise ValueError("日报中的建议不能当作已执行的动作")
    for key in source.get("必选缺了的") or []:
        if (not isinstance(key,str) or key not in parts[TITLES[4]] or "待补数据" not in parts[TITLES[4]]
                or not any(key in question for question in checks)):
            raise ValueError("请将缺少的必选指标标为待补数据，同时列入待确认项")
    evidence=parts[TITLES[5]]
    _check_evidence(evidence, source, text)
    return parts


def _check_evidence(text, source, body):
    from datetime import date, datetime

    if not re.search(r"store_report|门店经营报告|经营报告取数", text, re.I):
        raise ValueError("请在来源与执行证据中说明取数工具")
    span = " ".join(str(source.get(k,"")) for k in ("区间","统计起","统计止"))
    days = set(re.findall(r"\d{4}-\d{2}-\d{2}", span))
    if len(days) != 1:
        raise ValueError("日报需要同一统计日的起止信息，不能借用取数日期")
    try:
        day = date.fromisoformat(next(iter(days))).isoformat()
    except ValueError:
        raise ValueError("日报统计日无效，请核对取数范围") from None
    day_token = r"\d{4}-\d{2}-\d{2}"
    ranges = re.findall(r"(?:统计起止|统计日期|统计区间|统计周期|统计期|区间|统计[日天]|统计起|统计止)[\s:*]*(?:从|自)?("
                        +day_token+r")(?:\s*(?:至|到|~|—|-)\s*("+day_token+r"))?", text)
    if not ranges or any(a!=day or (b and b!=day) for a,b in ranges):
        raise ValueError("请单列统计起止，日期须与本次取数包一致")
    stamp = str(source.get("取数时间") or "").strip()
    # 仅限带有取数标签的时间，不能将预约、交付、跟进时间误作取数时间。
    clock = r"(?:取数时间|取数于|取数时刻|获取时间|数据提取于|采集时间)[ \t:*]*(?:为|是)?[ \t:*]*"
    missing = clock + r"(?:待补数据|待补|缺失|未提供|未记录|未知|取不到)"
    time_token = r"\d{1,2}:\d{2}(?::\d{2})?(?![:\d])"
    full = clock + r"(" + day_token + r"[ T]" + time_token + r")"
    labelled = clock + r"(?:(" + day_token + r")[ T])?(" + time_token + r")"
    # 每个标签均须有可核对的值，模糊时刻或「待补」后补写钟点不得被跳过。
    boundary = r"(?=\s*(?:$|[。;，,、!?)\]】*\x60|\n]|的(?:统计|数据|读数|结果|存量)|统计起止))"
    token = re.compile(r"(?:" + labelled + r"|" + missing + r")" + boundary)
    reported = []
    for match in re.finditer(clock, body):
        value = token.match(body, match.start())
        if not value:
            raise ValueError("请在取数时间后使用明确的日期和时分，未提供时写待补数据")
        if value[2]:
            reported.append(value.groups())
    if not stamp:
        if not re.search(missing, text) or reported:
            raise ValueError("取数包没有提供具体时刻，请明确写取数时间待补数据，不要自行补时刻")
        return
    try:
        expected = datetime.fromisoformat(stamp).replace(tzinfo=None)
        if not re.search(r"\d{1,2}:\d{2}", stamp):
            raise ValueError
    except ValueError:
        raise ValueError("请核对本次取数时间格式") from None
    if re.search(missing, body) or not re.search(full, text):
        raise ValueError("请单独标明来源给出的取数时间，并与本次取数包核对")
    for day_value, time_value in reported:
        # 取数包按本地时刻展示。正文可以省略日期，来源段必须保留日期。
        hh, rest = time_value.split(":", 1)
        value = (day_value or expected.date().isoformat()) + "T" + hh.zfill(2) + ":" + rest
        if datetime.fromisoformat(value) != expected:
            raise ValueError("正文和数据来源中的取数时间都须与本次取数包一致")
