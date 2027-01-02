"""只核对同一取数包内的期末待结数及明确标记的子集，不从本期新增推断。"""
from decimal import Decimal, InvalidOperation
import re
import unicodedata

_UNIT = r"(?:个|件|笔|单|项|起)"
_N = r"([+-]?\d+(?:,\d{3})*(?:\.\d+)?)"
_MARK = r"(?:明确|已)?(?:标记为|标为|列为|确认为|标)?异常"
_REST = r"(?:其余|其餘|剩余|另外剩下)"


def _integer(x):
    if isinstance(x, dict) and (x.get("已失效") or x.get("error")):
        raise ValueError("待结读数已失效，请重新取数")
    value = x.get("值") if isinstance(x, dict) else x
    if type(value) not in (int, float, Decimal, str):
        raise ValueError("请核对待结数量")
    text = str(value).strip()
    if isinstance(value, str) and not re.fullmatch(r"[+]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", text):
        raise ValueError("请核对待结数量格式")
    try:
        num = Decimal(text.replace(",", ""))
    except InvalidOperation:
        raise ValueError("请核对待结数量格式") from None
    if not num.is_finite() or not 0 <= num < 10**24 or num != num.to_integral_value():
        raise ValueError("待结数量须为非负整数")
    return int(num)


def readings(source):
    packets = [source, source.get("存量(截至今天)"), source.get("存量")]

    def read(*keys):
        values = {_integer(p[k]) for p in packets if isinstance(p, dict) for k in keys if k in p}
        if len(values) > 1:
            raise ValueError("待结数量存在冲突，请重新取数")
        return next(iter(values), None)

    total = read("待结")
    marked = read("待结异常", "待结中标异常")
    if total is not None and marked is not None and total < marked:
        raise ValueError("标记异常的待结分项超过待结总数")
    return total, marked


def _check(value, expected):
    if expected is None or _integer(value) != expected:
        raise ValueError("请核对待结分项、已标异常数和待结总数")


def verify(text, source):
    """分项只能由已核对的总数与已标记数分解。省略主语仅限紧随待结总数的同句。"""
    if "待结" not in text:
        return
    total, marked = readings(source)
    remainder = total - marked if total is not None and marked is not None else None
    clean = re.sub(r"[ \t*\x60_\u200b-\u200f\ufeff]", "", unicodedata.normalize("NFKC", text))
    # 拆分小句前核验数字中的千分位。否则错误的分隔会让半个数字脱离主语。
    subject = r"待结(?:算)?(?:事项|订单|单据|账款|款项)?(?:共计|合计|共|为|有|的|:)?"
    grouped = r"(?<![\d.,])([+-]?\d+(?:,\d+)+(?:\.\d+)?)"
    for pattern in (subject + grouped + _UNIT, grouped + _UNIT + r"待结"):
        for item in re.finditer(pattern, clean):
            _integer(item[1])
    # 只归一化数字组内的千位分隔符。中文停顿后的数字必须进入核对。
    clean = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", clean)
    split = re.compile(r"[。;!?\n,]")
    before = re.compile(r"(?<![\d.])" + _N + _UNIT + r"?待结(?!算金额)")
    after = re.compile(subject + _N + _UNIT)
    marked_before = re.compile(_N + _UNIT + r"待结(?:事项)?(?:中)?" + _MARK)
    marked_after = re.compile(r"待结(?:事项)?中?" + _MARK + r"(?:共计|合计|共|为|有|:|的)?" + _N + _UNIT)
    inner = re.compile(r"待结(?:事项)?中(?:有)?" + _N + _UNIT + _MARK)
    part = re.compile(_REST + _N + _UNIT + r"待结(?!异常)")
    period_mark = re.compile(r"(?:月底|期末|月末|截至日)(?:明确|已)?(?:标记为|标为|列为)异常的" + _N + _UNIT)
    segment = re.compile(r"其中(?:有)?" + _N + _UNIT + _MARK)
    rest = re.compile(_REST + _N + _UNIT)
    unclassified = re.compile(r"(?<![\d.])" + _N + _UNIT + r"(?:尚)?未(?:明确)?分类(?:的)?待结")
    described = re.compile(_REST + _N + _UNIT + r"(?:尚)?未(?:明确)?分类")
    supplement = re.compile(r"(?:补齐|补全|补充)" + _N + _UNIT + r"待结(?:事项|订单|单据)?的?分类")
    # 只在明确列出余项未分类且有两项来源时识别省略的修饰语。「共几笔待结」始终核总数。
    has_remaining = remainder is not None and any(
        _integer(item[1]) == remainder for item in described.finditer(clean))
    for sentence in re.split(r"[。;!?\n]", clean):
        # 只有同句相邻的分项可以省略主语，不能把下一句新增异常混入期末。
        previous = None
        for clause in split.split(sentence):
            if marked is not None:
                for item in period_mark.finditer(clause):
                    _check(item[1], marked)
            if previous == "total" and (item := segment.match(clause)):
                _check(item[1], marked)
                previous = "marked"
                if "待结" not in clause:
                    continue
            if previous == "marked" and (item := rest.match(clause)):
                _check(item[1], remainder)
            previous = None
            if "待结" not in clause:
                continue
            for pattern in (marked_before, marked_after, inner):
                for item in pattern.finditer(clause):
                    _check(item[1], marked)
            for item in part.finditer(clause):
                _check(item[1], remainder)
            summary = marked_before.sub("", part.sub("", clause))
            for item in unclassified.finditer(clause):
                _check(item[1], remainder)
            if has_remaining:
                for item in supplement.finditer(summary):
                    _check(item[1], remainder)
                summary = supplement.sub("", summary)
            for pattern in (before, after):
                for item in pattern.finditer(summary):
                    _check(item[1], total)
                    previous = "total"
