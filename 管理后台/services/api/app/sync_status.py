"""本机运行就绪页的辅助信息。只读已有元数据，不探测、不取数、不影响放行。"""
import os
from sqlalchemy import text

import report_identity as RI
import runtime_cfg


def _identity(c, project):
    if not os.environ.get(RI.SERVER):
        return "未启用", "仅在本机配置专用账号，先核对门店、发起人和版本。"
    try:
        profile = RI.load_profile(server=True)
        if profile["project"] != project:
            raise RI.Denied()
        from report_service import check_member
        check_member(c, RI._scope(profile))
        if not profile.get("shop_digest"):
            return "仅可预检", "缺少门店名称核对信息，不能取单。"
    except RI.Denied:
        return "待核对", "检查有效期、项目成员、门店、工号绑定及冻结版本。"
    return "服务端已配置", "还需在同步进程做同一身份的只读预检。"


def _model(c, project):
    rows = c.execute(text("""
        select case when mc.adapter='codex-workflow-stdio' then 'Codex 业务'
                    when mc.adapter='anthropic-messages' then 'Anthropic 兼容'
                    when mc.adapter='deepseek-business-messages' then 'DeepSeek 业务'
                    when mc.adapter='deepseek-flash-messages' then 'DeepSeek 隔离'
                    when mc.id is null then '缺连接' else '其他' end channel,
               count(*) total,
               count(*) filter(where mc.status='active') enabled
        from environment_bindings e
        join applications a on a.project_id=e.project_id and a.id=e.application_id and a.archived_at is null
        join workflows w on w.project_id=e.project_id and w.id=a.workflow_id and w.archived_at is null
        left join release_manifests m on m.project_id=e.project_id and m.application_id=a.id
           and m.id=e.release_manifest_id and m.archived_at is null
        left join workflow_versions v on v.project_id=e.project_id and v.workflow_id=w.id
           and v.id=m.workflow_version_id and v.archived_at is null
        left join lateral jsonb_array_elements(case when jsonb_typeof(v.nodes)='array' then v.nodes
                                                 else '[]'::jsonb end) n on n->>'type'='llm'
        left join connection_versions cv on cv.project_id=e.project_id
           and cv.id=n->'config'->>'connection_version_id' and cv.archived_at is null
        left join model_connections mc on mc.project_id=e.project_id
           and mc.id=cv.connection_id and mc.archived_at is null
        where e.project_id=:p and e.environment='production' and e.archived_at is null and n is not null
        group by 1 order by 1
    """), dict(p=project)).mappings().all()
    counts = "，".join(f"{x['channel']} {x['enabled']}/{x['total']}" for x in rows)
    return (counts or "未找到直接生成节点", "按当前绑定统计已启用节点数和直接生成节点总数。配置启用仍需同版本运行回执。")


def _waiting(c, project):
    row = c.execute(text("""
        select count(*) waiting,
          count(*) filter(where not exists (
              select 1 from workflow_versions v
               where v.project_id=x.project_id and v.id=x.definition_ref->>'version_id'
                 and v.workflow_id=x.definition_ref->>'id' and v.archived_at is null
                 and nullif(trim(x.definition_hash),'') is not null and v.logical_hash=x.definition_hash
          )) version_unconfirmed,
          count(*) filter(where x.created_at < (date_trunc('day', statement_timestamp()
                              at time zone 'Asia/Shanghai') at time zone 'Asia/Shanghai')) prior_day,
          count(*) filter(where nullif(trim(x.definition_ref->>'受理门店'),'') is null) unassigned
        from execution_runs x
        join bridge_calls b on b.project_id=x.project_id and b.organization_id=x.organization_id
          and b.execution_run_id=x.id and b.node_id=x.current_step_id
        where x.project_id=:p and x.environment='development' and x.kind='workflow'
          and x.definition_ref->>'发起'='定时' and x.status='waiting_external' and x.archived_at is null
          and b.tool_name='store_report' and b.archived_at is null and b.status='待执行'
          and x.checkpoint_seq>0 and b.idempotency_key=x.id || ':' || b.node_id || ':' || x.checkpoint_seq::text
          and x.resume_snapshot->>'从'=b.node_id
          and x.resume_snapshot #>> '{等待,种类}'='external' and x.resume_snapshot #>> '{等待,node_id}'=b.node_id
          and x.resume_snapshot #>> '{等待,载荷,工具}'=b.tool_name
          and jsonb_typeof(b.arguments_snapshot)='object'
          and x.resume_snapshot #> '{等待,载荷,参数}'=b.arguments_snapshot
    """), dict(p=project)).mappings().one()
    state = f"待签收 {row['waiting']} · 缺门店 {row['unassigned']}"
    next_step = ("先核对原单归属。专用账号不会接管缺少受理门店的旧单。" if row["unassigned"] else
                 "核对本轮签收和恢复状态，不要重复发起。" if row["waiting"] else "当前未发现符合条件的待签收记录。")
    if row["prior_day"]:
        state += f" · 已跨日 {row['prior_day']}"
        next_step = ("跨日单可能也缺门店。先核对归属和原回执，不自动重取。" if row["unassigned"]
                     else "跨日单仍在待签收总数内。请核对原回执，系统不会自动重取。")
    if row["version_unconfirmed"]:
        state += f" · 版本待核 {row['version_unconfirmed']}"
        next_step = ("先核对原受理门店、冻结版本和编译摘要。待签收原因可能重叠，不要改旧单或重新取数。"
                     if row["unassigned"] or row["prior_day"] else
                     "核对原任务的冻结版本和编译摘要。专用客户端显示空闲时，仍需查原单的签收状态。")
    return state, next_step


def _recent(c, project):
    row = c.execute(text("""
        select count(distinct x.id) filter (where x.status='failed' and x.completion_reason='SECRET_UNRESOLVED') unresolved,
               count(distinct x.id) filter (where x.status='succeeded') succeeded
          from execution_runs x
          join environment_bindings e on e.project_id=x.project_id and e.environment='production'
            and e.archived_at is null and e.release_manifest_id=x.definition_ref->>'清单id'
          join release_manifests m on m.id=e.release_manifest_id and m.project_id=e.project_id
            and m.application_id=e.application_id and m.archived_at is null
          join workflow_versions v on v.id=m.workflow_version_id and v.project_id=x.project_id
            and v.archived_at is null and v.id=x.definition_ref->>'version_id'
            and v.workflow_id=x.definition_ref->>'id' and x.definition_hash=v.logical_hash
          join applications a on a.id=e.application_id and a.project_id=e.project_id
            and a.workflow_id=v.workflow_id and a.archived_at is null
          join workflows w on w.id=v.workflow_id and w.project_id=v.project_id and w.archived_at is null
         where x.project_id=:p and x.environment='development' and x.execution_mode='live'
           and x.definition_ref->>'发起'='定时' and x.kind='workflow' and x.archived_at is null
           and coalesce(x.definition_ref->>'跑法','正常')='正常'
           and x.definition_ref->>'真实业务读写' is distinct from 'false'
           and x.definition_ref->>'人工决定' is distinct from '合成' and not (x.definition_ref ? '合成用例')
           and x.created_at between now()-interval '7 days' and now()
    """),dict(p=project)).mappings().one()
    tip = ("按同版失败记录检查执行进程的凭据来源，保留原回执。" if row["unresolved"]
           else "仅统计与当前清单及版本一致的开发定时任务。")
    return f"成功 {row['succeeded']} · 凭据解析失败 {row['unresolved']}", tip



def diagnose(c, project, me):
    """项目级管理员可见。不能让诊断查询失败改变就绪结果。"""
    if (runtime_cfg.APP_ENV not in ("development","test") or runtime_cfg.AUTH_MODE != "dev"
            or getattr(me,"project_id",None) != project or getattr(me,"store_id",None)
            or getattr(me,"role",None) != "admin" or not me.能("配置密钥与预算")[0]):
        return None
    items = []
    for title, read in (("报告专用账号",_identity), ("定时经营报告",_waiting), ("已绑定模型",_model),
                        ("近七天同版定时运行",_recent)):
        try:
            with c.begin_nested():
                status, tip = read(c, project)
        except Exception:
            status, tip = "暂时无法核实", "请稍后刷新或联系维护人员。"
        items.append({"项目":title, "状态":status, "下一步":tip})
    return items
