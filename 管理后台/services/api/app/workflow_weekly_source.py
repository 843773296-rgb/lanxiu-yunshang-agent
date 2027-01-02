"""交付周清单来源预检。读取原始两份数据，不从订单日期和通知状态猜测类型。"""

import re

WEEKLY = "delivery_risk_list_write"
SOURCES = {"该催": "factory_chase", "延期未告知": "delay_pending"}


def needs_check(key, inputs):
    return key == WEEKLY or isinstance(inputs, dict) and inputs.keys() == SOURCES.keys()


def check_sources(inputs):
    if not isinstance(inputs, dict) or inputs.keys() != SOURCES.keys():
        raise ValueError("需分别提供该催、延期未告知两份清单。请核实每份来源、原承诺日与最新日期的含义及逐单理由")
    for name, expected in SOURCES.items():
        part = inputs[name]
        if not isinstance(part, dict) or part.get("error"):
            raise ValueError(f"{name}取数未成功，请核对门店与来源")
        if "工具名" in part and part["工具名"] != expected:
            raise ValueError(f"{name}与取数工具不一致，请核对数据来源")
        if "风险类别" in part and part["风险类别"] != name:
            raise ValueError(f"{name}与原始分类不一致，请确认后再生成")
        section = part.get("该催") if name == "该催" else part
        if not isinstance(section, dict) or not isinstance(section.get("明细"), list):
            raise ValueError(f"{name}缺少明细，请核实清单归属和取数结果")


def delay_reason(row):
    """来源没有延期理由时保留缺失。通知是否送达另查回执。"""
    text = row.get("reason")
    if text is None:
        return None
    if not isinstance(text, str):
        raise ValueError("请核对原始延期理由格式")
    return text if text.strip() and text.strip() not in ("—", "-", "未提供", "待核实") else None


def verify_pending(rows):
    """只把同一次改期的日期、理由和未通知状态放在一起。保留其他记录供人工核实。"""
    current = {}
    declared = {}
    for x in rows:
        key, index = x["order_id"].strip(), x["id"]
        if key not in current or current[key]["id"] < index:
            current[key] = x
        if "is_latest_delay" in x:
            flag = x["is_latest_delay"]
            if type(flag) not in (int, bool) or flag not in (0, 1):
                raise ValueError("请核对延期记录的最新标志")
            if flag:
                if declared.get(key) is not None:
                    raise ValueError("多条延期记录标为最新，请重新取数")
                declared[key] = index
            else:
                declared.setdefault(key, None)
    for key, row in current.items():
        # 较早的待通知记录仍在清单中，最新记录可能已通知。旧包无标志时对照两列日期。
        then, latest = row.get("new_promise"), row.get("latest_promise")
        if (key in declared and declared[key] != row["id"]) or (then and latest and then != latest):
            raise ValueError("待通知记录与最新改期不一致，请逐次核对日期、理由和通知回执后再生成")


def unconfirmed_notice(line):
    """只接受整段明确否定的通知结论，不豁免其他动作。"""
    return bool(re.fullmatch(
        r"(?:不能|尚不能|无法|不可|不得)(?:据此|直接)?(?:认定|判定|断言)"
        r"(?:已经|已)(?:通知|告知)(?:顾客|客户|本人)?", line))
