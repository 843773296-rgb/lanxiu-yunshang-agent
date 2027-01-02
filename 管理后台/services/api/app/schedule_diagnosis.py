"""只读解释已通过定时历史可见性核对的当前等待，不提交、取消或重试。"""
from datetime import timedelta
from sqlalchemy import text
from bridge_readiness import find_scope

本轮桥条件 = """
    x.archived_at is null and bridge_calls.archived_at is null
    and x.current_step_id=bridge_calls.node_id
    and x.resume_snapshot->>'从'=bridge_calls.node_id
    and x.resume_snapshot #>> '{等待,种类}'='external'
    and x.resume_snapshot #>> '{等待,node_id}'=bridge_calls.node_id
    and x.checkpoint_seq>0
    and bridge_calls.idempotency_key=x.id || ':' || bridge_calls.node_id || ':' || x.checkpoint_seq::text
    and x.resume_snapshot #>> '{等待,载荷,工具}'=bridge_calls.tool_name
    and jsonb_typeof(bridge_calls.arguments_snapshot)='object'
    and x.resume_snapshot #> '{等待,载荷,参数}'=bridge_calls.arguments_snapshot
"""

def waiting(c, project, rows, now, me, store):
    ids = [s["运行"] for row in rows if (s := row["执行快照"]) and s["状态"] == "waiting_external"]
    if not ids:
        return {}
    # 桥请求创建时间才是本轮等待的起点。旧轮、异步已回执、参数不符等均不能推定仍待执行。
    stamps = dict(c.execute(text("""
        select x.id, bridge_calls.created_at
          from execution_runs x join bridge_calls
            on x.project_id=bridge_calls.project_id and x.id=bridge_calls.execution_run_id
           and x.organization_id=bridge_calls.organization_id
         where x.project_id=:p and x.id=any(:ids) and x.status='waiting_external'
           and bridge_calls.status='待执行' and bridge_calls.created_at between x.created_at and :now
           and """ + 本轮桥条件), {"p": project, "ids": ids, "now": now}).all())
    # 仅能看配置的用户不读取项目授权汇总。存在候选成员不等于当前账号已连通。
    scope = "未检查"
    if stamps and me.能("运行评测")[0]:
        scope = "待核实际账号" if find_scope(c, project, store=store) else "范围内无授权成员"
    return {k: ({"本轮待执行分钟": (now - stamps[k]) // timedelta(minutes=1), "同步授权": scope}
                if k in stamps else {"需核实回执": True}) for k in ids}
