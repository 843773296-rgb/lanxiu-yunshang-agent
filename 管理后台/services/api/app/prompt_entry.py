"""Prompt 草稿、调试和 Worker 共用的模板规则。不执行表达式，不递归替换变量值。"""
import json
import re


_NAME = r"[\w.-]+"
TOKEN = re.compile(r"\{\{\s*(" + _NAME + r")\s*\}\}")


def _empty(value):
    return value is None or (isinstance(value, str) and not value.strip())


def schema_errors(messages, variables):
    problems = []
    if not isinstance(messages, dict):
        problems.append("消息为旧版格式。请保留原记录，按角色整理为新草稿后再运行")
    elif any(not isinstance(messages.get(key, ""), str) for key in ("system", "user", "变更说明")):
        problems.append("系统指令、用户模板和变更说明必须是文本")
    # 历史导入记录用空对象表示没有变量。
    if variables == {}:
        return problems
    if not isinstance(variables, list):
        return problems + ["输入变量需要逐行填写"]
    seen = set()
    for index, field in enumerate(variables, 1):
        name = field.get("名称") if isinstance(field, dict) else None
        if not isinstance(name, str) or not re.fullmatch(_NAME, name):
            problems.append(f"第 {index} 个变量名应由中文、字母、数字、下划线、点或短横线组成")
        elif name in seen:
            problems.append(f"第 {index} 个变量与前面重名，请合并或改名")
        else:
            seen.add(name)
    return problems


def inspect_draft(draft, *, for_version=True):
    messages = draft.get("messages")
    variables = draft.get("variable_schema", [])
    errors = schema_errors(messages, variables)
    if errors:
        return {"行": False, "原因": errors}
    roles = [messages.get(role, "") for role in ("system", "user")]
    if all(_empty(part) for part in roles):
        errors.append("系统指令和用户模板不能都是空的")
    if for_version and _empty(messages.get("变更说明")):
        errors.append("变更说明必填，请说明本次调整")
    boundary = len(roles[0])
    if any(m.start() < boundary < m.end() for m in TOKEN.finditer("".join(roles))):
        errors.append("一个占位符不能跨越系统指令和用户模板，请在同一栏补齐双括号")
    declared = {v["名称"] for v in variables}
    used = {match.group(1) for part in roles for match in TOKEN.finditer(part)}
    if used - declared:
        errors.append("模板里用了没定义的变量 " + "、".join(sorted(used - declared)) + "，请先补齐输入变量")
    warnings = []
    if declared - used:
        warnings.append("定义了但模板里没用到 " + "、".join(sorted(declared - used)) + "，请核对")
    return {"行": not errors, "原因": errors + warnings}


def required_missing(schema, values):
    return [v["名称"] for v in schema if v.get("必填") and _empty(values.get(v["名称"]))]


def render(snapshot, values):
    """先分别处理两种角色。替换函数只看模板本身，不二次扫描用户输入。"""
    messages = snapshot["messages"]
    fields = {v["名称"]: v for v in (snapshot.get("variable_schema") or [])}
    def replace(match):
        key = match.group(1)
        value = values.get(key)
        if _empty(value):
            value = fields.get(key, {}).get("默认值")
        if value is None:
            return ""
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    system = TOKEN.sub(replace, messages.get("system", ""))
    user = TOKEN.sub(replace, messages.get("user", ""))
    # 延续只有系统指令时的单消息调用约定。
    return (system or None, user) if messages.get("user", "").strip() else (None, system)
