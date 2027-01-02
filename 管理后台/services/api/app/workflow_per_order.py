"""经营报告每笔净额核对。金额使用本期实收减退款，笔数使用本期下单数。"""
import re
import unicodedata
from decimal import Decimal, InvalidOperation, localcontext


_NUMBER = r"[+负−-]?(?:\d+(?:,\d{3})+|\d+)(?:\.\d+)?"
_AMOUNT = "(" + _NUMBER + r")(万|亿)?(?:元)?"
_METRIC = r"(?:净营收|净额|净收入)"
_LABEL = (r"(?:(?:每笔(?:下单|订单)?(?:均摊|平均|分摊)?(?:的)?" + _METRIC + r"?)"
          r"|(?:按下单笔数)?(?:均摊|分摊)(?:的)?" + _METRIC
          + r"|笔均(?:的)?" + _METRIC + r"|" + _METRIC + r"(?:均摊|分摊))")
_START = _LABEL + r"(?:约为|合计|为|是|约|:|=){0,2}"
_END = r"(?:/笔)?(?![\d.%万亿元=+×÷*/−-]|,\d)"
_FORMULA = re.compile(_START + _AMOUNT + r"(?:÷|/)(\d+)笔?=" + _AMOUNT + _END)
_SHORT = re.compile(_START + _AMOUNT + _END)
_UNCHECKED = re.compile(_START + r"(?=[+负−\d零〇一二两三四五六七八九十百千万亿￥¥-])")


def _decimal(v):
    if type(v) not in (int, float, str, Decimal):
        raise ValueError("均摊须提供净额与本期下单笔数")
    text = str(v).strip().replace("负", "-").replace("−", "-")
    if "," in text:
        if not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
            raise ValueError("请核实均摊数字分隔符")
        text = text.replace(",", "")
    try:
        n = Decimal(text)
    except InvalidOperation:
        raise ValueError("均摊请使用可核对的金额和下单数") from None
    if not n.is_finite() or not -24 <= n.as_tuple().exponent <= 16 or len(n.as_tuple().digits) > 24:
        raise ValueError("均摊数值超出核对范围")
    return n


def _amount(num, unit):
    return _decimal(num) * {"万": 10000, "亿": 100000000}.get(unit, 1)


def _value(item):
    if isinstance(item, dict):
        if item.get("error") or item.get("已失效"):
            raise ValueError("均摊依据失效，请重新取数")
        return item.get("值", item)
    return item


def _basis(source):
    period = source.get("期内")
    if not isinstance(period, dict):
        raise ValueError("均摊计算缺少本期数据")
    orders = _value(period.get("订单"))
    revenue = _value(period["营收"]) if "营收" in period else source
    if not isinstance(orders, dict) or not isinstance(revenue, dict):
        raise ValueError("均摊计算缺少本期下单笔数或营收")
    count = _decimal(orders.get("下单"))
    if count <= 0 or count != count.to_integral_value():
        raise ValueError("均摊须使用本期正整数下单笔数")
    gross = _decimal(revenue.get("实收", revenue.get("总收入")))
    net = gross - _decimal(revenue.get("退款"))
    if any(key in revenue and _decimal(revenue[key]) != ref
           for key, ref in (("总收入", gross), ("营收", net), ("净额", net), ("净营收", net))):
        raise ValueError("均摊的净额与实收减退款不符")
    return net, count


def checked_line(line, source):
    """仅替换已逐笔核实的表达式，原行其他数字仍须接受其他规则核对。"""
    if not any(s in line for s in ("每笔", "均摊", "分摊", "笔均")):
        return line

    def verify(match):
        net, count = _basis(source)
        if match.re is _FORMULA:
            if _amount(match[1], match[2]) != net or _decimal(match[3]) != count:
                raise ValueError("均摊算式须使用本期净额和下单笔数")
            value = _amount(match[4], match[5])
        else:
            value = _amount(match[1], match[2])
        if value * count != net:
            raise ValueError("每笔金额与本期净额除以下单笔数不符")
        return "已核均摊"

    with localcontext() as ctx:
        ctx.prec = 128
        line = _FORMULA.sub(verify, line)
        line = _SHORT.sub(verify, line)
    if _UNCHECKED.search(line):
        raise ValueError("请核实均摊的金额、单位与下单笔数")
    return line


def check_report(result, source):
    questions = result.get("待确认项")
    for text in [result.get("正文")] + (questions if isinstance(questions, list) else []):
        if not isinstance(text, str):
            continue
        text = re.sub(r"[\s*`_﹎\u200b-\u200f\ufeff]", "", unicodedata.normalize("NFKC", text))
        checked_line(text, source)
