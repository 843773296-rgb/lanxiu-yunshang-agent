"""运行可见范围。信任运行当时的受理身份和业务快照，不用现有成员表回填历史。"""
from sqlalchemy import text
from deps import _错


def 受理来源(me, 来源, 输入=None):
    """门店只能由服务端从登录身份写入。显式输入与身份冲突时不能用作归属。"""
    from runtime import 门店范围 as SS
    ref = dict(来源 or {})
    ref.pop("受理门店", None)
    门店 = SS.规范(getattr(me, "store_id", None))
    if 门店 and (not isinstance(输入, dict) or all(
            SS.规范(v) in (None, 门店) for k, v in 输入.items()
            if str(k).strip().lower() in SS.门店键们)):
        ref["受理门店"] = 门店
    return ref


def 快照条件(params, 门店, *, 受理兜底=False):
    """适用于 execution_runs r。先过滤再统计和分页。文档或人工单有空值、冲突时不能兜底。"""
    if not 门店:
        return ""
    params["run_store"] = str(门店).strip().upper()
    无单据 = "coalesce(upper(trim(r.definition_ref->>'受理门店'))=:run_store,false)" if 受理兜底 else "false"
    return f"""
        and coalesce(nullif(upper(trim(r.definition_ref->>'受理门店')),''), :run_store)=:run_store
        and (select case when count(*)=0 then {无单据}
                         else bool_and(coalesce(upper(trim(s.store_id))=:run_store,false)) end
               from (select store_id from workflow_documents where project_id=r.project_id and execution_run_id=r.id
                     union all
                     select store_id from human_requests where project_id=r.project_id and execution_run_id=r.id) s)"""


def 范围(params, me):
    return 快照条件(params, getattr(me, "store_id", None), 受理兜底=True)


def 关联单据范围(params, me):
    """适用于已关联执行记录 r 的单据。旧记录也要同时核对未归档运行、受理标记、关联单据。"""
    if not getattr(me, "store_id", None):
        return ""
    return " and r.id is not null and r.archived_at is null " + 范围(params, me)


def 核对(c, project, me, run_id):
    """按编号读取和复用幂等结果时也要核实门店。不可见与不存在的返回一致。"""
    params = {"p": project, "i": run_id}
    scope = 范围(params, me)
    if scope and not c.execute(text("""select 1 from execution_runs r
                  where r.project_id=:p and r.id=:i""" + scope), params).first():
        raise _错(404, "NOT_FOUND", "没有这次运行", "回运行列表重新进入")


def 样例范围(params, me):
    """手填样例按项目共享。由运行复制的样例按源运行归属查看、复用或归档。"""
    scope = 范围(params, me)
    if not scope:
        return ""
    return """
        and ((t.source='手填' and t.source_run_id is null) or exists (
               select 1 from execution_runs r
                where r.project_id=t.project_id and r.id=t.source_run_id
                  and r.kind='workflow' and r.archived_at is null
                  and r.definition_ref->>'id'=t.workflow_id
            """ + scope + "))"


def 受限内容(value, 看原文):
    """自由格式载荷的键和值均可能来自业务输入，不能按固定字段或前缀截断。"""
    if 看原文 or value is None or value == "" or value == {} or value == []:
        return value
    return "***(要「查看敏感输入/独立测试答案」专项授权)"
