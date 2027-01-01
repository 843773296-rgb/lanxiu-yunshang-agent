"""发布页展示冻结配置的通道类型。只读当前项目的用途与适配器，不读取地址、凭据或运行内容。"""
from collections import Counter
from sqlalchemy import text


def connection_types(c, project_id, ids):
    if not ids:
        return {}
    rows = c.execute(text("""
        select v.id, m.purpose, m.adapter
          from connection_versions v join model_connections m
            on m.project_id=v.project_id and m.id=v.connection_id
         where v.project_id=:p and v.id=any(:ids)"""),dict(p=project_id, ids=sorted(ids)))
    return {k:(purpose, adapter) for k, purpose, adapter in rows}


def channel(pair):
    # 只传允许的业务名称。自定义适配器的原文可能带有环境信息。
    return {
        ("generate", "anthropic-messages"): "Anthropic Messages",
        ("workflow_generate", "deepseek-flash-messages"): "DeepSeek Flash · 仅合成验证",
        ("workflow_business", "deepseek-business-messages"): "DeepSeek Flash · 业务配置",
        ("workflow_codex", "codex-workflow-stdio"): "Codex · 工作区配置",
    }.get(pair, "通道待核对")


def summary(nodes, agents, types):
    group = Counter()
    subflows = 0
    for node in nodes or []:
        kind = node.get("type")
        cfg = node.get("config") or {}
        if kind == "agent":
            key = agents.get(cfg.get("agent_version_id"))
        elif kind in ("llm", "classifier", "extractor"):
            key = cfg.get("connection_version_id")
        elif kind == "subworkflow":
            subflows += 1
            continue
        else:
            continue
        group[channel(types.get(key))] += 1
    return {"通道": [{"类型": k, "节点数": group[k]} for k in sorted(group)], "子流程数": subflows}
