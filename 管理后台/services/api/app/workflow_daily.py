"""经营日报草稿按绑定的处理要求核对，正文保持原样。"""
import re
import unicodedata
import workflow_balance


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
    _daily_gaps(source, text, parts[TITLES[4]], checks)
    evidence=parts[TITLES[5]]
    _check_evidence(evidence, source, text)
    workflow_balance.verify("\n".join([text, *checks]), source)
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
    ranges = re.findall(r"(?:统计起止(?:日期)?|统计日期|统计区间|统计周期|统计期|区间|统计[日天]|统计起|统计止)[\s:*]*(?:从|自)?("
                        +day_token+r")(?:\s*(?:至|到|~|—|-)\s*("+day_token+r"))?", text)
    if not ranges or any(a!=day or (b and b!=day) for a,b in ranges):
        raise ValueError("请单列统计起止，日期须与本次取数包一致")
    # 截至日可以晚于统计日。例如翌日取前一天的日报，不能用后者覆盖已提供的截至日。
    as_of = str(source.get("截至") or source.get("截至日期") or day)
    for value in re.findall(r"截至(?:日(?:期)?)?[\s:*]*(?:为|是)?\s*(" + day_token + r")(?!\d)", text):
        try:
            matches = date.fromisoformat(value) == date.fromisoformat(as_of)
        except ValueError:
            matches = False
        if not matches:
            raise ValueError("来源中的截至日与取数包不一致，不能用其他日期代替")
    _check_clock(text, source, body, required=True)


def _clock_request(before, after):
    """只允许请求补录/核实的完整短句，后面接了数值仍要核验。"""
    if not re.match(r"\s*(?:[。;，,、!?]|\n|$)", after):
        return False
    return bool(re.search(
        r"(?:补齐|补录|补全|补充|提供|核实|核对|检查|确认)"
        r"(?:(?:当日|本日|本期)?(?:下单笔数|下单数|订单数|订单|营收|业务数据)(?:和|以及|与|及|、))?"
        r"(?:本次|实际|具体|准确|真实)?\s*$", before))


def _missing_clock_note(body, start, missing):
    """仅放行缺失标记后用冒号解释原因的情况，例如仅提供截至日期。"""
    marker = re.compile(missing).match(body, start)
    if not marker:
        return False
    note = re.match(r"\s*:\s*([^。;\n]+)", body[marker.end():])
    if not note:
        return False
    # 不允许在冒号后补填来源没有给出的时分或代用值。
    description = note[1].strip()
    return bool(re.fullmatch(
        r"(?:(?:来源|系统|取数包|题面|原始数据)?(?:仅|只)(?:提供|给出|记录)(?:了)?(?:截至日期|日期|统计日期)"
        r"(?:\s*\d{4}-\d{2}-\d{2})?(?:\s*,\s*)?)?"
        r"(?:(?:来源|系统|取数包|题面|原始数据)?(?:未提供|未给出|没有|未记录)(?:具体|明确)?(?:时间|时刻|时分))?",
        description) and description)


def _check_clock(text, source, body, *, required):
    from datetime import datetime

    day_token = r"\d{4}-\d{2}-\d{2}"
    stamp = str(source.get("取数时间") or "").strip()
    # 仅限带有取数标签的时间，不能将预约、交付、跟进时间误作取数时间。
    clock = r"(?:取数时间|取数于|取数时刻|获取时间|数据提取于|采集时间)[ \t:*]*(?:为|是(?!否))?[ \t:*]*"
    missing = clock + r"(?:待补数据|待补|缺失|未提供|未记录|未知|取不到)"
    time_token = r"\d{1,2}:\d{2}(?::\d{2})?(?![:\d])"
    full = clock + r"(" + day_token + r"[ T]" + time_token + r")"
    labelled = clock + r"(?:(" + day_token + r")[ T])?(" + time_token + r")"
    # 每个标签均须有可核对的值，模糊时刻或「待补」后补写钟点不得被跳过。
    boundary = r"(?=\s*(?:$|[。;，,、!?)\]】*\x60|\n]|的(?:统计|数据|读数|结果|存量)|统计起止))"
    # 明确时刻之后允许简短的来源说明。不能在注释中夹带第二个时刻或另一个结论。
    provenance = r"(?:[ \t]*\((?:题面|来源|原始资料|导出资料|取数包|系统)(?:提供|给出|标注|记录)\))?"
    token = re.compile(r"(?:" + labelled + provenance + r"|" + missing + r")" + boundary)
    reported = []
    for match in re.finditer(clock, body):
        value = token.match(body, match.start())
        if not value and _clock_request(body[:match.start()], body[match.end():]):
            continue
        if not value and _missing_clock_note(body, match.start(), missing):
            continue
        if (not value and re.search(r"(?:请|建议)?(?:核实|核对|检查|确认)\s*$", body[:match.start()])
                and re.match(r"是否(?:准确|正确|一致|无误|完整)(?=\s*(?:[。;，,、!?]|\n|$))", body[match.end():])):
            continue
        if not value:
            raise ValueError("请在取数时间后使用明确的日期和时分，未提供时写待补数据")
        if value[2]:
            reported.append(value.groups())
    if not required and not reported and not re.search(missing, body):
        return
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
    if re.search(missing, body) or (required and not re.search(full, text)):
        raise ValueError("请单独标明来源给出的取数时间，并与本次取数包核对")
    for day_value, time_value in reported:
        # 取数包按本地时刻展示。正文可以省略日期，来源段必须保留日期。
        hh, rest = time_value.split(":", 1)
        value = (day_value or expected.date().isoformat()) + "T" + hh.zfill(2) + ":" + rest
        if datetime.fromisoformat(value) != expected:
            raise ValueError("正文和数据来源中的取数时间都须与本次取数包一致")


REPORT_KEY = "store_report_write"


def _partial_revenue(source, data, metric, names):
    """仅支持本次必选营收中实收、退款恰有一项缺失的日报草稿。"""
    from decimal import Decimal

    if (source.get("已失效") or metric.get("已失效") or metric.get("error")
            or "营收" not in names or source.get("能不能确认") is not False):
        raise ValueError("营收分项缺失，请重新取数并核实不可确认标志")
    if any(data.get(k) is not None for k in ("营收", "净额", "净收入", "净营收", "总收入")):
        raise ValueError("营收分项缺失，不能沿用其他金额或净额")
    known, missing = ("实收", "退款") if data.get("实收") is not None else ("退款", "实收")
    value = str(data[known]).strip()
    if not re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,2})?", value):
        raise ValueError("请提供本期非负且精确到分的已知金额")
    return known, Decimal(value), missing


def _daily_gaps(source, body, missing, questions):
    """将显式不可确认的日报营收缺口拆到分项。不能复用到保存报告的流程。"""
    from decimal import Decimal

    partial = []
    names = _missing_names(source, daily_partial=partial)
    if partial:
        known, value, gap = partial[0]
        text = re.sub(r"[\s*\x60_\u200b-\u200f\ufeff]", "", unicodedata.normalize("NFKC", body))
        all_text = text + "\n" + "\n".join(
            re.sub(r"[\s*\x60_\u200b-\u200f\ufeff]", "", unicodedata.normalize("NFKC", q)) for q in questions)
        if ("不能确认" not in missing
                or re.search(r"(?:已确认|可以确认|可直接确认|确认无误|确认通过|允许确认)", all_text)):
            raise ValueError("营收不完整，请在缺失段明确写明不能确认")
        # 不接受把实收均摊、客单价等替代值当作已核实的笔均读数。
        if (re.search(r"(?:每笔|均摊|分摊|笔均|客单价|平均每单|每单平均)[^。\n,;]{0,18}[0-9零〇一二三四五六七八九十]", all_text)
                or re.search(r"\d(?:元)?(?:/笔|每笔|/单|÷|/\d)", all_text)):
            raise ValueError("实收或退款待补时，不计算任何均摊金额")
        prefix = known + r"(?:金额|额)?(?:为|:|=|是|合计|共|人民币|¥|仅|约|共计|约为){0,4}"
        amount = re.compile(prefix + r"([0-9]{1,20}(?:\.[0-9]{1,2})?)元(?![/\d])")
        if not amount.search(text) or any(Decimal(m[1]) != value for m in amount.finditer(all_text)):
            raise ValueError("日报已知分项请照录本期金额，使用元为单位")
        if re.search(prefix + r"[+负−\d零〇一二两三四五六七八九十百千万亿-]", amount.sub("", all_text)):
            raise ValueError("已知分项不得混用单位或另行估算，请照录本期金额和元")
        names = [k for k in names if k != "营收"] + [gap, "净额"]
    _require_missing(names, missing, questions, body, daily=True, each=bool(partial))


def _missing_names(source, *, daily_partial=None):
    names = source.get("必选缺了的", [])
    if not isinstance(names, list) or not all(isinstance(x, str) and x.strip() for x in names):
        raise ValueError("请核对缺失指标清单")
    names = [k.strip() for k in names]
    required = source.get("必选指标", [])
    if not isinstance(required, list) or not all(isinstance(k, str) and k.strip() for k in required):
        raise ValueError("请核对取数包必选指标清单")
    required = {k.strip() for k in required}
    period = source.get("期内", {})
    if required and not isinstance(period, dict):
        raise ValueError("请核对期内读数")
    if isinstance(period, dict):
        for key in ("订单", "营收"):
            metric = period.get(key)
            # 旧版简包可能没有必选清单，不能据此反推一整套必选项。
            if key not in required and (not isinstance(metric, dict) or "值" not in metric):
                continue
            if metric is not None and not isinstance(metric, dict):
                raise ValueError("请核对必选指标的取数结构")
            data = (metric or {}).get("值")
            if data is not None and not isinstance(data, dict):
                raise ValueError("请核对必选指标的读数格式")
            # 必选键缺失、值为空及下单数缺失均属于待补，零笔、零元保留原值。
            absent = not data or (key == "订单" and data.get("下单") is None)
            if key == "营收" and data and (data.get("实收") is None) != (data.get("退款") is None):
                if daily_partial is None or key not in required:
                    raise ValueError("经营报告须补齐实收与退款后重新取数")
                daily_partial.append(_partial_revenue(source, data, metric, names))
                absent = True
            if absent != (key in names):
                raise ValueError("必选缺失项与期内读数不一致，请重新取数")
    if "能不能确认" in source and source["能不能确认"] is not (not names):
        raise ValueError("本次取数的确认标志与必选缺口不一致，请重新取数")
    return names


def _indicator(k):
    return {
        "订单": r"(?:订单(?!号|金额|均价|退款)|下单数|下单量)",
        "营收": r"(?:营收|营业收入|营收净额)",
        "退款": r"(?:退款金额|退款额|退款)",
        "实收": r"(?:实收金额|实收额|实收)",
        "净额": r"(?:净额|净营收|净收入|营收)",
    }.get(k, re.escape(k))


def _require_missing(names, missing, questions, body, daily=False, *, each=False):
    if not isinstance(questions, list) or not all(isinstance(q, str) for q in questions):
        raise ValueError("请核对待确认项")
    if not names:
        return

    def clean(text):
        return re.sub(r"[ \t*]+", "", unicodedata.normalize("NFKC", text))

    # 可并列多个指标，但同句其他事情的「待补」不补足这个指标。
    missing = clean(missing)
    questions = [clean(q) for q in questions]
    statement = "\n".join([clean(body), *questions])
    # 日报可把缺失的营收完整拆为实收、退款和净额。三项都须单独或并列待补，
    # 且要在待确认项再次说明。保留对“营收”及其分量冒填数字的检查。
    components = ("实收", "退款", "净额")
    indicators = [_indicator(clean(k)) for k in names]
    revenue = _indicator("营收")
    split = daily and revenue in indicators and all(
        k in missing and any(k in q for q in questions) for k in components)
    if split:
        indicators.extend(components)
    group = "(?:" + "|".join(dict.fromkeys(indicators)) + ")"
    join = r"(?:及|和|与|、|,)"
    suffix = r"(?:量|数|笔数|净额|额|总计)?(?:\((?:元|笔|件|人|次|万元|%)\))?"
    following = "(?:" + join + group + suffix + ")*"
    preceding = "(?:" + group + suffix + join + ")*"
    phrase = "待补数据" if daily else r"(?:待补|取不到|暂无|缺失|未提供|待核实|无数据|未取到|缺少)"
    for key in indicators:
        after = key + suffix + following + r"[:,]?(?:分别|均|都|也|尚|暂时|暂|仍|目前|数据|为){0,3}" + phrase
        before = r"(?<![不未无])" + phrase + r"(?:的数据|数据|指标)?[:为]?" + preceding + key
        if not (split and key == revenue):
            confirmation = any(re.search(key, q) for q in questions)
            if each or (split and key in components):
                confirmation = any(re.search(after, q) or re.search(before, q) for q in questions)
            if not ((re.search(after, missing) or re.search(before, missing)) and confirmation):
                raise ValueError("请在缺失段和待确认项逐一说明缺少的必选指标，不可用零代替")
        # 连续匹配数值谓语，不能跨到下一句的日期或其他指标。保留「不可按零算」等提醒。
        verb = r"(?:总计|共计|合计|约为|为|是|共|人民币|￥|¥|:|=|约|仅|只有|本期|上报|暂按|按|暂记|暂估|记作|填作|计为|填|估算|设为|暂以|沿用|当作|填报|取值)"
        numeric = r"[+\-]?(?:\d|[零〇一二三四五六七八九十百千万亿两壹贰叁肆伍陆柒捌玖拾佰仟])"
        # 允许「暂不按零计」；「待补，但按零计」仍然在给缺失指标造数。
        fallback = (r"(?:数据)?[,;。]?(?:不过|然而|尽管如此|但是|但|可先|可是|所以|因此|故|则|照常|仍然|仍旧|目前|先行|暂时|暂|仍|也|先|建议|直接|统一|一律|默认){0,4}"
                    r"(?:暂按|按|计作|记作|当作|视为|填为|以|补为|算作|取|填|记为|计为|填写|设为|写成|填入|[:=])"
                    + numeric)
        if (re.search(key + suffix + following + verb + r"{0,6}" + numeric, statement)
                or re.search(after + fallback, statement)
                or re.search(before + suffix + fallback, statement)):
            raise ValueError("缺少必选读数，不能把缺口写成已知数字")
        if re.search(key + suffix + r"(?:已知|已获取|已取到|已提供|已齐全|不缺失|无需待补)", statement):
            raise ValueError("缺失指标不能标成已知或已获取")


def check_report(result, inputs):
    source = inputs.get("取数包") if isinstance(inputs, dict) else None
    if not isinstance(source, dict) or not source or source.get("error") or source.get("已失效"):
        raise ValueError("请提供有效的本次经营取数结果")
    names = _missing_names(source)
    body = result.get("正文")
    if not isinstance(body, str):
        raise ValueError("请在经营报告中单列取不到的指标")
    body = unicodedata.normalize("NFKC", body)
    _check_clock(body, source, body, required=False)
    items = result.get("待确认项", [])
    if not isinstance(items, list) or not all(isinstance(q, str) for q in items):
        raise ValueError("请核对待确认项")
    workflow_balance.verify("\n".join([body, *items]), source)
    import workflow_per_order
    workflow_per_order.check_report(result, source)
    if not names:
        return
    heading = r"(?m)^[ \t#*]*(?:\d+[.、)]\s*)?(期内|存量|取不到的|原因判断|下期建议)[* \t]*(?::|(?=\n|$))"
    marks = list(re.finditer(heading, body))
    if [m[1] for m in marks] != ["期内", "存量", "取不到的", "原因判断", "下期建议"]:
        raise ValueError("请核实五段报告结构，在取不到的段落补充指标缺口")
    missing = body[marks[2].end():marks[3].start()]
    _require_missing(names, missing, result.get("待确认项"), body)
