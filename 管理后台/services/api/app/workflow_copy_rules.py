"""核对模型输出。本模块不发送消息，不批准赔偿，也不修改原文。"""
import re
import unicodedata

RECALL_KEYS = {"逐人", "摘要"}
COMPLAINT_KEYS = {"事实", "判责依据", "处置建议"}
_IDENTITY = re.compile(
    r"我(?:们)?是(?!想|希望|打算|来问|来确认|否|准备问)|我(?:们)?(?:叫|来自)|这里是|这边是|本人是"
    r"|(?:落款|署名|发信人|发送人|签名)[:：]|^【(?!(?:预约|到店|试穿|试衣|取衣|到货|回访)(?:提示|提醒|通知|确认)】)[^】]+】"
    r"|(?:^|[。!！?？,，;；])(?:您的)?(?:专属)?(?:顾问|导购|店长|客服)"
    r"(?!叫(?:什么|哪|谁)|可以|能否|是否|能不能|方便|需要|是(?:谁|不是|[^。!?？]{0,30}[吗么?？]))(?:是|叫|[:：]|[\w·]{1,12}?(?:在此|为您|给您|邀您|邀请|向您|发来|问候|竭诚))"
    r"|(?:—{2,}|--)(?!请问|欢迎|如果|您|可否|请您|想问)(?:[\w·]{1,18}[。.!！]?$)|敬上$"
)


def _facts(customer):
    # 只对照取数包中可定位到某一人的具体商品和兴趣，不把共享品类或通用回访理由当作独占事实。
    values = [customer.get(key) for key in ("兴趣", "商品名", "商品号", "新进展")]
    for group in ("小程序里最近在看", "可以推的"):
        hints = customer.get(group)
        if isinstance(hints, list):
            for hint in hints:
                if isinstance(hint, dict):
                    values.extend([hint.get("商品"),hint.get("商品名")])
    return {_compact(v) for v in values if isinstance(v,str) and len(_compact(v)) >= 2}


def _referenced(fact, line):
    if fact not in line:
        return False
    # 二字名称和动词重叠式容易撞上日常问候，只在明确指向款式的上下文使用。
    if len(fact) > 2 and not re.fullmatch(r"(.)一\1", fact):
        return True
    token = re.escape(fact)
    return bool(re.search(
        r"(?:[《「『【“]|(?:关注|喜欢|看过|问过|咨询|试穿|收藏|选中|中意)(?:过)?的?|款式|商品|货号|款号)" + token
        + "|" + token + r"(?:[》」』】”]|款|系列|补货|上新|已到|到货|到店|样衣|样品|现货|新色)",line))


def _check_assignment(entries, roster):
    people = {row["客户号"]: _facts(row) for row in roster}
    known = set().union(*people.values())
    if not known:
        return
    for item in entries:
        own = people[item["客户号"]]
        words = [_compact(item[k]) for k in ("为什么是他", "为什么是现在", "开口说什么")]
        for fact in known - own:
            if any(fact in value for value in own):
                continue
            if any(_referenced(fact,line) for line in words):
                raise ValueError("话术引用了另一位客户的商品或兴趣，请逐人对照取数记录")


def _compact(text):
    return re.sub(r"[\s*\x60_\u200b-\u200f\ufeff]", "", unicodedata.normalize("NFKC", text))


def check_recall(result, packet):
    """只使用本次可联系列表。不能将归属顾问推断为实际发送人。"""
    if not isinstance(packet, dict) or packet.get("error"):
        raise ValueError("请重新取得本次可联系名单")
    roster = packet.get("名单")
    entries = result.get("逐人")
    if not isinstance(roster, list) or not roster or not isinstance(entries, list):
        raise ValueError("当前没有可供逐人核实的召回名单")

    def ids(rows):
        seen = set()
        for row in rows:
            cid = row.get("客户号") if isinstance(row, dict) else None
            if not isinstance(cid, str) or not cid.strip() or cid != cid.strip() or cid in seen:
                raise ValueError("名单和话术中每人必须有一个不重复的客户号")
            seen.add(cid)
        return seen

    if ids(roster) != ids(entries):
        raise ValueError("话术与本次可联系名单不一致，请核对新增或遗漏的客户")
    if "列出" in packet and (type(packet["列出"]) is not int or packet["列出"] != len(roster)):
        raise ValueError("列出人数与本次名单不一致，请重新取数")
    for item in entries:
        for field in ("为什么是他", "为什么是现在", "开口说什么"):
            if not isinstance(item.get(field), str) or not _compact(item[field]):
                raise ValueError("请为每位客户填写本人的回访依据、时机和建议话术")
        if _IDENTITY.search(_compact(item["开口说什么"])):
            raise ValueError("本次名单没有核实发信人，请去掉自报身份或代签，由实际联系人员补充")

    _check_assignment(entries, roster)


# 只识别完整的否定短语，保留后文以便继续核对同一句中的其他动作。
_DISCLAIMER = re.compile(
    r"(?<!非)(?<!不是)(?<!不可能)(?<!不会)(?<!并非)(?<!没有)(?<!不得)(?<!不能)(?<!不可)(?<!不)"
    r"(?:不得|不能|不应|不可|请勿|禁止|没有|未|不会|不可以|无权|不)(?:预先|事先|提前)?(?:承诺|保证)"
    r"(?:退[款钱还]|赔付|赔偿|补偿)(?=$|[。！？!?；;，,、]|也|但|且|并|随后|仍|不过|而|同时|然而|却)"
)
_PROMISE = re.compile(
    r"(?:我们会|我方会|本店会|将全额|会全额|承诺|保证|确保|同意|决定|批准|可以直接|今天|当天|立即|马上|按时|一定|必定|将为|将向|将会).{0,14}(?:退[款钱还]|赔付|补偿|支付|赔偿)"
    r"|(?:退款|赔偿|赔付|补偿).{0,10}(?:已批|到账|元|万元|完成|成功)"
)
_NEGATED = re.compile(
    r"(?:尚未|还未|未曾|并未|未|不|不会|不能|不得|不应|禁止|不可|没有|无法|请勿|是否|有无|未见|并非|尚无证据表明|没有证据证明|无证据支持|不能证明|无法证明)"
    r"(?:确认|实际|直接|擅自|对外|向顾客|向客户|能|可|已|已经)?$"
)


def has_commitment(text):
    raw = _compact(text)
    # 相反限定词叠用时不推断真实态度，交由门店澄清。
    if re.search(r"(?:并非|不是|不可能|不能|不得|没有|不会)(?:不可能|不会|不得|不|未|没有|不能).{0,8}(?:承诺|保证|同意).{0,8}(?:退款|赔付|补偿|赔偿)",raw):
        return True
    # 仅去除完整的询问或核实短语，不能把同一行的后续承诺一并放过。
    if re.search(r"(?:顾客|客户)(?:提问|问|询问)[:「“\x22]", raw):
        raw = re.sub(r"(?:顾客|客户)(?:提问|问|询问):?[「“\x22](?:能否|是否可以|可否)(?:承诺|保证)(?:退款|赔付|赔偿|补偿)\?[」”\x22]", "。", raw)
    raw = re.sub(r"(?:我们|我方|本店)会(?:向您|给您|为您)?(?:协助|帮您|帮助)?(?:说明|介绍|核查|核实|查询|跟进)(?:退款|赔付|赔偿|补偿)(?:进度|情况|流程|手续|标准)(?=$|[。！？!?；;，,]|并|但|随后)", "。", raw)
    line = _DISCLAIMER.sub("。", raw)
    for clause in re.split(r"[。！？!?；;，,]|但是|然而|不过|但(?=已)", line):
        start = 0
        while (matched := _PROMISE.search(clause, start)):
            before = clause[:matched.start()]
            if (not _NEGATED.search(before)
                    or re.search(r"(?:并非|不是|不能|不得|没有|不可能|不)(?:不|未|没有|不能|不会|不得)$", before)):
                return True
            start = matched.start() + 1
    return False


def check_wording(output, inputs, fields):
    """供未接入完整业务校验器的执行器使用。只处理明确的业务取数节点。"""
    if not isinstance(inputs, dict) or "取数包" not in inputs:
        return
    if set(fields) == RECALL_KEYS:
        check_recall(output, inputs["取数包"])
    elif set(fields) == COMPLAINT_KEYS | {"待确认项"}:
        lines = [output.get(k) for k in COMPLAINT_KEYS]
        questions = output.get("待确认项")
        if not isinstance(questions, list) or any(not isinstance(x, str) for x in lines+questions):
            raise ValueError("请核对差评处置的字段格式")
        if any(has_commitment(x) for x in lines+questions):
            raise ValueError("审核前不能承诺退款、赔付或到账时间，请先提交审核")
