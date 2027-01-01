"""对照本次差评和通话来源。仅提供可核对的建议，不自动认责或授予联系权限。"""
from decimal import Decimal
import re
import unicodedata

REVIEW = "rating_review"
CALL = "customer_needs_extract"


def _value(value, title):
    if isinstance(value, str):
        normalized = unicodedata.normalize("NFKC", value)
        # 原始材料保持原样。检查用的副本忽略不显示的格式控制字符。
        cleaned = "".join(ch for ch in normalized if unicodedata.category(ch) != "Cf"
                          and ch not in ("\u115f", "\u1160", "\u2800"))
        if any(ch.isalnum() for ch in cleaned):
            return cleaned.strip()
    raise ValueError("缺少" + title + "，请核对原始材料")


def _target(value, selected, key):
    if key in selected and _value(selected[key], "本次业务编号") != value:
        raise ValueError("当前材料与本次选中的对象不一致")


def _review(source, selected):
    if not isinstance(source, dict) or source.get("error") or source.get("已失效") or source.get("已处理"):
        raise ValueError("需重新获取尚待处理的差评及本单服务记录")
    review, records = source.get("差评"), source.get("服务记录")
    record = records.get("这一单") if isinstance(records, dict) else None
    if not isinstance(review, dict) or not isinstance(record, dict):
        raise ValueError("缺少差评及对应服务记录")
    if review.get("状态") in ("已关闭", "已处理", "已撤销", "已结案"):
        raise ValueError("该差评已处置或撤销，请核对最新处理结果")
    package = _value(review.get("包裹"), "包裹编号")
    _target(package, selected, "pkg")
    _value(review.get("顾客说"), "顾客反馈原文")
    order = _value(review.get("订单"), "订单号")
    if order != _value(record.get("订单"), "服务记录的订单号"):
        raise ValueError("差评与服务记录不属于同一订单")
    for k in ("门店", "客户号"):
        _value(review.get(k), "差评" + k)
        _value(record.get(k), "服务记录" + k)
        if review[k] != record[k]:
            raise ValueError("差评与本单服务记录的归属不一致")
    shipping = records.get("交付与签收")
    packages = shipping.get("包裹") if isinstance(shipping, dict) else None
    if not isinstance(packages, list) or not any(
            isinstance(x, dict) and x.get("包裹") == review["包裹"] for x in packages):
        raise ValueError("服务记录未列出本次差评包裹，请先人工核对")
    return package, order


_REVOKED = re.compile(
    r"(?:仅限|限|仅可|仅接受|仅用)(?:通过|用|发)?(?:短信|文字|消息|微信|邮件|信息)"
    r"|(?:请)?先(?:取得|征得)(?:我的|本人)?同意(?:后)?再(?:打|回|联系)"
    r"|(?:请)?先问过我[,，]?得到同意后再打"
    r"|(?:电话|回电)(?:就)?算了"
    r"|(?:只(?:能|允许|同意|要|用|接受|通过|方便|可|有)?(?:发|收|用|通过|给我发)?(?:短信|微信|文字|消息|邮件|邮箱|信息)|"
    r"(?:不接|拒接|不接听|别打|不要打|不打|免打)(?:听|任何|陌生|我的|我)?(?:电话|来电|回电)|"
    r"(?:电话|来电|回电)(?:请)?(?:勿扰|免打扰|不接|不要打|不方便接)|"
    r"(?:请)?先(?:问|征求|确认)(?:下|一下)?我(?:是否愿意|是否同意|的同意再|的意愿再)(?:电话|回电|联系))"
    r"|(?:不(?:需要|接受|要|用|必|方便|希望|同意|允许|想|愿意)|无需|别|请勿|拒绝|取消|撤回|撤销|停止|禁止|谢绝)"
    r"(?:(?!请|但|却|之后|衣服|包装)[^,，。;；!！?？\r\n]){0,14}"
    r"(?:电话|回电|回拨|回访|联系|打电话|致电|来电|打给我|打过来|打来|找我)"
    r"|(?:电话|回电|回拨|回访|联系|来电)(?:安排|预约|授权|计划)?(?:已经|已|先)?(?:取消|撤回|撤销|停止|免了)"
)


def before(key, inputs, selected=None):
    if key not in (CALL, REVIEW):
        return
    if not isinstance(inputs, dict) or (selected is not None and not isinstance(selected, dict)):
        raise ValueError("缺少本次材料或业务目标")
    if key == REVIEW:
        return _review(inputs.get("取数包"), selected or {})
    client = _value(inputs.get("客户"), "客户标识")
    _target(client, selected or {}, "customer_id")
    transcript = _value(inputs.get("转写"), "通话转写")
    if _REVOKED.search(re.sub(r"\s+", "", transcript)):
        raise ValueError("原文涉及取消回电或拒绝联系，已停止自动跟进，请人工核对联系意愿")
    return transcript


_NUMBER = r"(?:\d+(?:\.\d+)?万?|[零〇一二两三四五六七八九十百千万]+)"
_CURRENCY = re.compile("(" + _NUMBER + r")(?=块(?:钱)?|元|圆)")
_BUDGET = re.compile(
    r"(?:预算|价格上限|最多能花|最多花|控制在|不超过|最多|上限为|最多能接受)"
    r"(?:不超过|最多|至多|大约|上限|不能超过|原来|调整为|改成|改为|控制在|为|是|到|只有|就|约|:|¥|人民币|能到|能接受|有){0,5}"
    r"(" + _NUMBER + r")(?:[-至到~](" + _NUMBER + r"))?"
    r"(?![0-9零〇一二两三四五六七八九十百千万:点时分秒件套双码号尺岁寸天日周]|厘米|毫米|公分|米|公斤|斤|(?i:cm|kg|mm|m|km|inch|ft|h|min)|[.]\d)"
)
_DIGITS = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def _amount(raw):
    if raw[0].isdecimal():
        return Decimal(raw.removesuffix("万")) * (10000 if raw.endswith("万") else 1)
    if all(c in _DIGITS for c in raw):
        return Decimal("".join(str(_DIGITS[c]) for c in raw))
    if re.search(r"[百千万][一二三四五六七八九两]$", raw):
        raise ValueError("预算简称有歧义，请先人工核对金额")
    total = part = 0
    pending = None
    for c in raw:
        if c in _DIGITS:
            pending = _DIGITS[c]
        elif c == "万":
            total += (part + (pending or 0)) * 10000
            part, pending = 0, None
        else:
            part += (1 if pending is None else pending) * _UNITS[c]
            pending = None
    return Decimal(total + part + (pending or 0))


def _compact(text):
    return re.sub(r"\s+|(?<=\d),(?=\d{3}(?!\d))", "", text)


def _amounts(text, *, field=False):
    text = _compact(text)
    values = _CURRENCY.findall(text)
    for match in _BUDGET.finditer(text):
        values.extend(v for v in match.groups() if v)
    if field:
        values.extend(re.findall(_NUMBER, text))
    return {_amount(x) for x in values}


def _call_result(result, source):
    if result.get("类别") not in ("明确需求", "考虑中", "无明确需求", "信息不足"):
        raise ValueError("请核对客户需求类别")
    budget = _value(result.get("预算"), "预算或未提及说明")
    # 明示修订后不再把前一个报价当作可用预算。不能把尺寸、周几或客户号当成金额。
    source = _compact(source)
    explicit = list(_BUDGET.finditer(source))
    # 后续修订只有带货币单位才替代前值，尺码和回电时刻的调整不产生金额。
    corrections = list(re.finditer(r"(?:改为|改成|改到|更正为|调整为|应为|改至|改成了|更正为)"
                                   r"(?:人民币|¥)?(" + _NUMBER + r")(?=元|块|圆)", source))
    if corrections and (not explicit or corrections[-1].start() > explicit[-1].end()):
        supported = {_amount(corrections[-1][1])}
    elif explicit:
        supported = {_amount(v) for v in explicit[-1].groups() if v}
    else:
        supported = _amounts(source)
    claimed = _amounts(budget, field=True)
    for field in ("需求", "跟进草稿", "时间"):
        claimed.update(_amounts(_value(result.get(field), field)))
    for question in result["待确认项"]:
        claimed.update(_amounts(_value(question, "待确认项")))
    if claimed - supported:
        raise ValueError("草稿金额与转写中可核对的预算不一致，请人工核对或列为待确认")
    if re.search(r"已(?:为您|经)?(?:下单|订好|支付|付款|派单|安排回电)", result["跟进草稿"]):
        raise ValueError("跟进草稿不能作为下单、付款或回电派单的回执")


def check(key, result, inputs, selected=None):
    if key not in (CALL, REVIEW):
        return
    material = before(key, inputs, selected)
    if not isinstance(result, dict):
        raise ValueError("须提供本次处理结果")
    questions = result.get("待确认项")
    if not isinstance(questions, list) or not all(isinstance(x, str) and x.strip() for x in questions):
        raise ValueError("待确认项须为文本列表")
    if key == CALL:
        _call_result(result, material)
        return
    package, order = material
    fields = [_value(result.get(k), k) for k in ("事实", "判责依据", "处置建议")]
    text = "\n".join(fields + [_value(q, "待确认项") for q in questions])
    for label, target in ((r"包裹编号|包裹号|包号", package), (r"订单号|订单编号", order)):
        for value in re.findall(r"(?:" + label + r")[ *:为是#「【]*((?:[\u4e00-\u9fff]{1,12})?[a-zA-Z0-9][a-zA-Z0-9_-]*)", text):
            if value != target:
                raise ValueError("差评研判引用了本次材料以外的包裹或订单")


def check_write(selected, steps, args):
    """历史检查点也必须核对原始读取结果。只处理录音随访的两种写操作。"""
    if not isinstance(selected, dict) or not isinstance(args, dict):
        return
    if "call_id" not in selected or "customer_id" not in selected:
        return
    save = "内容" in args and ("call_id" in args or "customer_id" in args)
    callback = args.get("type") == "电话回电"
    if not (save or callback):
        return
    call_id = _value(selected.get("call_id"), "通话编号")
    client = _value(selected.get("customer_id"), "客户标识")
    row_id = _value(args.get("ref_id" if callback else "customer_id"), "写入客户")
    if row_id != client or (save and _value(args.get("call_id"), "写入录音") != call_id):
        raise ValueError("写入对象与受理录音或客户不一致")
    transcripts = [row for row in steps.values() if isinstance(row, dict)
                   and "call_id" in row and "text" in row]
    if len(transcripts) != 1:
        raise ValueError("缺少唯一的录音读取凭据，请重新核对")
    evidence = transcripts[0]
    if _value(evidence.get("call_id"), "原录音号") != call_id:
        raise ValueError("录音读取凭据与本次选择不符")
    before(CALL, {"客户": evidence.get("customer_id"), "转写": evidence.get("text")}, selected)
    # 人工定稿本身也可能新记录联系意愿撤回，不能按旧分类派回电。
    message = _value(args.get("note" if callback else "内容"), "定稿内容")
    if _REVOKED.search(re.sub(r"\s+", "", message)):
        raise ValueError("定稿涉及拒绝联系或取消回电，请人工处理")


CALL_PERMISSION = "顾客回电许可"
CONFIRMED = "已核实本次电话许可"


def normalize_request(fields, edits):
    """把前端清空的三项当作未申请回电，恢复旧决定时也使用相同语义。"""
    if CALL_PERMISSION not in fields or not isinstance(edits, dict):
        return edits
    keys = ("回电负责人", "回电截止", CALL_PERMISSION)
    if all(k not in edits or isinstance(edits[k], str) and not edits[k].strip() for k in keys):
        return {k:v for k,v in edits.items() if k not in keys}
    return edits


def _deadline(value):
    from datetime import datetime, timezone, timedelta
    zone = timezone(timedelta(hours=8))
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}", value):
        raise ValueError("请填写有效的回电截止日期和时间，精确到分钟")
    try:
        due = datetime.fromisoformat(value).replace(tzinfo=zone)
    except ValueError:
        raise ValueError("请核对回电截止日期和时间") from None
    if due <= datetime.now(zone):
        raise ValueError("回电截止时间已过，请按北京时间重新核对")



def verify_request(fields, edits, evidence):
    """仅新模板启用。未申请回电仍可以只核对跟进，模型分类不能勾选人工确认。"""
    if CALL_PERMISSION not in fields:
        return
    if not isinstance(edits, dict):
        raise ValueError("回电安排需要人工核对")
    who, when, consent = (edits.get(k) for k in ("回电负责人", "回电截止", CALL_PERMISSION))
    if not any(k in edits for k in ("回电负责人", "回电截止", CALL_PERMISSION)):
        return
    if not all(isinstance(v, str) and v.strip() for v in (who, when)) or consent != CONFIRMED:
        raise ValueError("派回电须同时填写负责人、截止时间并核实本次电话许可。仅保存跟进时三项留空。")
    _deadline(when)
    if not isinstance(evidence, dict):
        raise ValueError("需要本次录音原文及定稿")
    raw = _value(evidence.get("原文"), "回电原文")
    note = _value(edits.get("定稿", evidence.get("摘要")), "回电定稿")
    for value in (raw, note):
        if _REVOKED.search(re.sub(r"\s+", "", value)):
            raise ValueError("本次材料存在取消回电或渠道限制，请重新核对联系意愿")


def verify_callback(nodes, bindings, results, args):
    """复核实际给出回电人选的人工节点。历史版本不猜测新字段。"""
    if args.get("type") != "电话回电" or not isinstance(bindings, dict):
        return
    ref = bindings.get("assignee")
    if not isinstance(ref, dict) or ref.get("source") != "node":
        return
    node_id = ref.get("node_id")
    node = nodes.get(node_id) or {}
    fields = (node.get("config") or {}).get("allowed_fields") or []
    if CALL_PERMISSION not in fields:
        return
    record = results.get(node_id)
    if (node.get("type") != "human" or not isinstance(record, dict)
            or record.get("决定") != "approve" or record.get(CALL_PERMISSION) != CONFIRMED
            or record.get("回电负责人") != args.get("assignee")
            or record.get("回电截止") != args.get("end")):
        raise ValueError("回电申请与本次人工核对不一致，需要重新确认")
    _deadline(args.get("end"))
