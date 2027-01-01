"""核对派单建议与本次业务目标。不修改原文，不替代审批或写入前复查。"""
from datetime import date
import re
import unicodedata


ORDER = "order_risk_advise"
STOCK = "restock_advise"
_LABEL = r"(?:[ \t:*为是#「【\x60]*)"
_CODE = r"(?!(?:可用|在手|库存|已占|锁定)\d)([A-Za-z0-9][A-Za-z0-9_./-]*|[\u4e00-\u9fff]{1,12}[A-Za-z0-9][A-Za-z0-9_./-]*)"
_DONE = re.compile(
    r"(?:已(?:经)?|刚刚)(?:成功|为您|为你|替您|向客户|向顾客|向供应商|向供货商|向工厂|向厂家|通知并|直接|完成|安排){0,3}"
    r"(?:付款|支付|改期|修改交期|派单|发货|催单|催工厂|下单|扣款|采购|通知|联系|退款|赔付|入库|签收)"
    r"|(?:改期|支付|付款|退款|通知|派单|采购|下单|扣款|入库)(?:已(?:经)?)?(?:完毕|完成|成功|生效|到账)"
    r"|(?:客户|顾客)(?:已经|已|明确|电话|书面|口头|表示|回复|予以){0,3}(?:同意|确认|接受)(?:了)?(?:改期|延期|调整交期)"
    r"|(?:客户|顾客)?(?:已经|已)?(?:收到|接收|接到)(?:了)?(?:延期|交期|改期|变更|到货)?通知"
)
_DENIAL = re.compile(r"(?:是否|未|没|没有|无证据表明|未见|未取得|未获|尚无|无|没有证据证明|未确认|并非|待核实|请核实|不能确认|无法确认)$")


def _valid(value):
    return isinstance(value, str) and bool(value.strip())


def _norm(value):
    return unicodedata.normalize("NFKC", value).strip()


def _identity(source_id, selected, field):
    if not _valid(source_id):
        raise ValueError("取数缺少目标" + field)
    if selected is not None and (not _valid(selected) or selected.strip() != source_id.strip()):
        raise ValueError("本次选中的" + field + "与取数结果不一致")
    return _norm(source_id)


def _codes(text, label, expected):
    for item in re.findall(label + _LABEL + _CODE, text, re.I):
        if item.rstrip(".") != expected:
            raise ValueError("建议或待核实项引用了本次取数以外的业务编号")


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ValueError("订单日期无效，请重新取数") from None


def _order(source, selected, text):
    target = _identity(source.get("订单号"), selected.get("order_id"), "订单号")
    risk = source.get("风险")
    if not isinstance(risk, dict) or not _valid(risk.get("档")) or not any(
            isinstance(group, list) and group and all(_valid(item) for item in group)
            for group in (risk.get("依据"), risk.get("缺"))):
        raise ValueError("需要本次规则返回的风险档与判断依据或缺失项")
    if "要跟踪吗" in source and source["要跟踪吗"] is not (risk["档"] in ("已延期", "需关注")):
        raise ValueError("风险档与规则返回的跟踪标记不符")
    _codes(text, r"(?:订单编号|订单号|单号)", target)
    if re.search(r"(?i)(?<![A-Za-z])SKU" + _LABEL + r"[A-Za-z0-9]|(?:可用|锁定)\s*\d+\s*件", text):
        raise ValueError("交付跟踪不能引用未经核对的库存读数")
    order = source.get("订单") or {}
    if not isinstance(order, dict):
        raise ValueError("订单格式无效")
    factory = order.get("工厂回传") or {}
    detail = (factory.get("进度") or {}) if isinstance(factory, dict) else None
    if not isinstance(detail, dict):
        raise ValueError("订单进度格式无效")
    due = source.get("承诺完工日")
    planned = detail.get("预计日")
    if detail.get("承诺完工日") and detail["承诺完工日"] != due:
        raise ValueError("订单与工厂回传的承诺完工日不一致")
    remaining = risk.get("离承诺完工日天数")
    if due and source.get("今天") and remaining is not None:
        if (_day(due) - _day(source["今天"])).days != remaining:
            raise ValueError("临近天数与本次风险快照不一致，请重新取数")
    for label, expected in ((r"约定日|承诺完工日|约定交期", due),
                            (r"预计日|预计完工日|预计完成日", planned)):
        for value in re.findall("(?:" + label + ")" + _LABEL + r"(\d{4}-\d{2}-\d{2})", text):
            if not expected or _day(value) != _day(expected):
                raise ValueError("交付日期没有对应的订单或工厂回传依据")


def _inventory(source, selected, text):
    row = source.get("库存")
    if not isinstance(row, dict) or row.get("error"):
        raise ValueError("补货建议需使用本次库存明细")
    target = _identity(source.get("SKU"), selected.get("sku"), "SKU")
    if not _valid(row.get("code")) or _norm(row["code"]) != target:
        raise ValueError("取数包与库存明细的 SKU 不一致")
    if not _valid(source.get("档")) or not _valid(source.get("依据")):
        raise ValueError("补货建议缺少预警档或库存依据")
    if source.get("在途计入可用") or (source.get("要派吗") and (
            source.get("可派补货吗") is False or source.get("已有未完成补货跟进"))):
        raise ValueError("补货口径或派单条件冲突，请重新取数")
    physical, locked = row.get("stock"), row.get("locked")
    if type(physical) is not int or type(locked) is not int:
        raise ValueError("库存明细缺少在手量或锁定量")
    available = physical - locked
    if "可用" in row and (type(row["可用"]) is not int or row["可用"] != available):
        raise ValueError("库存可用数应为在手减去锁定")
    _codes(text, r"(?<![A-Za-z])(?:SKU(?:号)?|商品编号|品号)", target)
    _codes(text, r"(?:订单编号|订单号|单号)", None)
    check_transit(text)
    for tag, number in re.findall(r"(可用(?:数量|库存|量)?|实存|在手|锁定|已占用)" + _LABEL + r"(-?\d+)(?![\d.%])", text):
        expected = available if tag.startswith("可用") else physical if tag in ("实存", "在手") else locked
        if int(number) != expected:
            raise ValueError("建议与目标 SKU 的库存数量不一致")


def check(key, result, inputs, selected=None):
    """只有明确绑定的两种处理要求使用此契约。"""
    if key not in (ORDER, STOCK):
        return
    source = inputs.get("取数包") if isinstance(inputs, dict) else None
    if not isinstance(source, dict) or source.get("error") or source.get("已失效"):
        raise ValueError("请提供本次有效的业务取数包")
    if (not isinstance(result, dict) or set(result) != {"建议", "需要核实"}
            or not _valid(result["建议"]) or not isinstance(result["需要核实"], list)
            or not all(_valid(s) for s in result["需要核实"])):
        raise ValueError("须提供建议及文本列表形式的需要核实事项")
    if selected is not None and not isinstance(selected, dict):
        raise ValueError("无法核对本次选中的目标")
    text = "\n".join(_norm(s) for s in (result["建议"], *result["需要核实"]))
    batch = source.get("批次")
    chosen = (selected or {}).get("批次")
    if chosen is not None and (batch is None or str(batch).strip() != str(chosen).strip()):
        raise ValueError("所选批次与本次取数不符，请重新取数")
    if batch is not None:
        if (type(batch) not in (int, str)
                or _norm(str(batch)).lower() in {"", "旧", "旧批次", "上个批次", "上一批次", "上批次", "上一批",
                                                   "已过期", "已作废", "作废", "无效", "已失效", "失效",
                                                   "未知", "过期", "待核实", "stale", "expired"}):
            raise ValueError("当前取数批次不明确，请核对有效的批次号")
        _codes(text, r"(?:本批次|批次号|批次)", str(source["批次"]))
    # 不让上一段「请核实」或下一项的「吗」改变另一条声明的性质。
    for line in text.splitlines():
        _check_actions(action_text(line) if key == STOCK else line)
    if key == ORDER:
        _order(source, selected or {}, text)
    else:
        _inventory(source, selected or {}, text)


def action_text(text):
    """库存统计规则中的商品限定词不表示执行成功，其他位置仍须核对。"""
    text = re.sub(r"(^|[,，。;；])(?:等|待)?完成入库后(?=(?:再|才)(?:计入|算入|纳入|并入))",
                  r"\1入库后", text)
    return re.sub(r"(^|[,，。;；])((?:仅将|只有|仅|只))已(入库|签收)(?=(?:的)?(?:数量|商品|库存|货品|件数)?(?:才|可)?(?:计入|算入|纳入|并入)(?:现货|库存|可用))",
                  r"\1\2\3", text)


def _check_actions(text):
    for match in _DONE.finditer(text):
        if re.match(r"\s*(?:吗|么)\s*(?:[?。]|$)", text[match.end():]):
            continue
        if not _DENIAL.search(text[:match.start()].rstrip()):
            raise ValueError("请只写建议，不能代替执行回执或客户同意")


def check_transit(text):
    """核对在途口径，保留逗号后的动词，按每个动词单独判断否定。"""
    for sentence in re.split(r"[。;；!！?？\r\n]", re.sub(r"[ \t]", "", text)):
        for m in re.finditer(r"(?:计入|纳入|算入|加到|转为|算作|并入|计作|归入)(?:现货|库存|可用)", sentence):
            prefix = sentence[:m.start()]
            pos = prefix.rfind("在途")
            if pos < 0:
                continue
            if re.search(r"(?:尚未|未|不|不能|不可|严禁|不得|禁止|不应|不要|避免|勿)"
                         r"(?:将|把)?(?:在途(?:数量|商品|库存|件数)?)?(?:直接|提前|再次)?$", prefix):
                continue
            if re.search(r"[,，](?:仅|只|只有|仅将)?(?:实存|现货|已入库|在手|已签收)(?:的)?(?:数量|商品|库存|货品|件数)?(?:才|可)?$", prefix[pos:]):
                continue
            if re.search(r"(?:[,，]|^)(?:等|待)?(?:完成|验收)?入库后(?:再|才)$", prefix[pos:]):
                continue
            raise ValueError("在途数量不能计入可用库存")
