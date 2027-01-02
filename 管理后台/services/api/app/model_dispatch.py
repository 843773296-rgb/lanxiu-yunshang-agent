"""为单轮文字节点登记发起意图。登记成功不代表请求已送达或产生费用。"""
import hashlib
import json
from sqlalchemy import text


class DispatchBlocked(Exception):
    """公开错误只含固定文案，不回显数据库异常或业务输入。"""


def marker(project, run, node, iteration):
    if any(type(part) is not str or not part.strip() for part in (project, run, node, iteration)):
        raise DispatchBlocked("无法核实本轮调用位置，未发起")
    value = json.dumps(["workflow.model.reserve", project, run, node, iteration],
                       ensure_ascii=True, separators=(",", ":"))
    return "aud_" + hashlib.sha256(value.encode()).hexdigest()


def reserve(engine, job, owner, *, run, node, iteration, version, connection):
    """在单独的短事务里先登记再交给模型。无法确认提交结果也不能自动重发。"""
    if any(type(v) is not str or not v.strip() for v in (owner, version, connection)):
        raise DispatchBlocked("缺少执行身份或配置版本，未发起")
    if type(job.get("attempts")) is not int or job["attempts"] < 1:
        raise DispatchBlocked("领取轮次无效，未发起")
    key = marker(job["project_id"], run, node, iteration)
    params = dict(key=key, org=job["organization_id"], project=job["project_id"], job=job["id"],
                  worker=owner, attempt=job["attempts"], run=run, ver=version,
                  ref=json.dumps({"run_id":run, "node_id":node, "iteration_path":iteration,
                                  "version_id":version, "connection_version_id":connection,
                                  "job_id":job["id"], "attempt":job["attempts"]}))
    try:
        with engine.begin() as c:
            c.execute(text("set local lock_timeout='1500ms'"))
            c.execute(text("set local statement_timeout='3000ms'"))
            # 更新租约、取消或换领取轮次均应先于本次发送得到处理。
            eligible = c.execute(text("""
                select 1 from jobs j join execution_runs x
                    on x.project_id=j.project_id and x.id=j.target_ref->>'run_id'
                   and x.organization_id=j.organization_id
                 where j.id=:job and j.project_id=:project and j.organization_id=:org
                   and j.archived_at is null and j.type='workflow_run' and j.status='执行中'
                   and j.lease_owner=:worker and j.attempts=:attempt
                   and j.lease_until>clock_timestamp() and not coalesce(j.cancel_requested,false)
                   and x.id=:run and x.kind='workflow' and x.archived_at is null
                   and x.status='running' and x.execution_mode='live'
                   and x.definition_ref->>'version_id'=:ver
                   and not coalesce(x.cancel_requested,false) and not coalesce(x.pause_requested,false)
                 -- 调用事务可能持有运行行锁。独立事务只锁当前任务租约，
                 -- 以数据库可见的已提交运行状态检查取消和暂停。
                 for share of j nowait
            """),params).first()
            if not eligible:
                raise DispatchBlocked("任务已过期、暂停或执行权限改变，未发起")
            created = c.execute(text("""
                insert into audit_events(id,organization_id,project_id,actor,action,
                        target_ref,environment,at,result,reason,created_at,created_by)
                select :key,:org,:project,:worker,'workflow.model.reserve',
                       cast(:ref as jsonb),x.environment,clock_timestamp(),'ok',
                       '已登记发起意图，实际调用和用量以模型回执为准',now(),:worker
                  from execution_runs x where x.project_id=:project and x.id=:run
                on conflict (project_id, id) do nothing returning id
            """),params).scalar()
            if created != key:
                raise DispatchBlocked("本轮已有发起记录，已阻止重发，请核对执行回执与用量")
    except DispatchBlocked:
        raise
    except Exception:
        raise DispatchBlocked("无法确认本轮发起登记，停止自动调用，请核对记录") from None
    return key
