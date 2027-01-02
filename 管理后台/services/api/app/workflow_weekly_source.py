"""交付周清单来源预检。读取原始两份数据，不从订单日期和通知状态猜测类型。"""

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
