#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""挂起的运行 → 重新排队接着跑(2026-10-24,音频整理那条流程)。

两个地方会叫它:人工核对有了决定(human_api)、澜绣回执了一张桥请求(bridge_api)。
**只有一个排法**,两边都调这里 —— 两份排队代码迟早分叉,而分叉时两边各自都是绿的。

## 三条在这里成立的规矩

① **只认挂起态**:运行必须正停在 waiting_approval / waiting_external。
   已经排上、已经跑完、被取消了 —— 一律不排,返回 None 并说为什么。
   重复回执、两个人前后点批准,都会走到这儿第二次,**第二次不能再排一个任务**。
② **Job + Outbox 同一个事务**(和发起运行同一条理由):写库成功但没发出去,
   这次运行就永远挂在「排队中」,而库里看起来一切正常。
③ **恢复任务的幂等键是 (运行, 停着的那一步, 第几次挂起)** —— 同一次挂起只排一个恢复。
"""
import json
import uuid

from sqlalchemy import text

import outbox as OB

挂起态 = ("waiting_approval", "waiting_external", "paused")   # 11-18:暂停也是挂起的一种,点「继续」从同一个检查点接着跑
恢复任务类型 = {"workflow": "workflow_run", "agent": "agent_run"}   # 运行的 kind → 恢复交给哪个处理器


def _新id(前缀名):
    return f"{前缀名}_{uuid.uuid4().hex[:12]}"


# x 为运行。恢复排队后状态会变化，因此等待状态由拉取、回执入口另判。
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


# h 为人工待办，r 为关联运行。由处理、恢复、到期扫描共用，调用方按所处环节另判运行状态。
# 需要先排除同一步同一轮的重复记录，再判断状态，避免跳过未决单而取到旧批准。
本轮待办条件 = """
    h.project_id=r.project_id and h.execution_run_id=r.id
    and r.archived_at is null and h.archived_at is null
    and r.checkpoint_seq>0 and r.current_step_id<>''
    and r.resume_snapshot->>'从'=r.current_step_id
    and r.resume_snapshot->'等待'->>'种类'='human'
    and r.resume_snapshot->'等待'->>'node_id'=r.current_step_id
    and h.target_ref->>'运行'=r.id
    and h.target_ref->>'node_id'=r.current_step_id
    and h.target_ref->>'第几次挂起'=cast(r.checkpoint_seq as text)
    and not exists (
        select 1 from human_requests other
         where other.project_id=h.project_id and other.execution_run_id=h.execution_run_id
           and other.id<>h.id and other.archived_at is null
           and other.target_ref->>'node_id'=r.current_step_id
           and other.target_ref->>'第几次挂起'=cast(r.checkpoint_seq as text))
    and (nullif(trim(r.definition_ref->>'受理门店'),'') is null
         or upper(trim(r.definition_ref->>'受理门店'))=upper(trim(h.store_id)))
    and case when r.kind='agent'
               or r.resume_snapshot->'等待'->'载荷'->'agent检查点' is not null
               or r.resume_snapshot->'等待'->'载荷'->>'参数摘要' is not null
               or h.target_ref->>'参数摘要' is not null
             then nullif(h.target_ref->>'参数摘要','')=r.resume_snapshot->'等待'->'载荷'->>'参数摘要'
              and h.target_ref->>'参数摘要' = (
                    case when r.kind='agent' then r.resume_snapshot->'检查点'
                         else r.resume_snapshot->'等待'->'载荷'->'agent检查点' end
                  )->'等批'->>'参数摘要'
             else true end
"""


def 本轮待办(c, r):
    """只取当前检查点绑定的唯一有效单据。"""
    return c.execute(text(f"""select h.id, h.status, h.payload_ref, h.revision, h.target_ref, h.store_id,
                                  h.kind, h.candidate_roles, h.allowed_fields
                           from execution_runs r join human_requests h on {本轮待办条件}
                          where r.project_id=:p and r.id=:r and r.checkpoint_seq=:s"""),
                     {"p": r["project_id"], "r": r["id"], "s": r["checkpoint_seq"]}).mappings().one_or_none()


def 本轮决定(c, project_id, req, 按钮=()):
    """决定行记录被处理的 revision，处理成功后待办 revision 增加一。"""
    if not req or req["status"] not in ("approved", "rejected"):
        return None
    row = c.execute(text("""select actor, decision, reason, cast(edited_fields as text) ed
                           from human_decisions
                          where project_id=:p and human_request_id=:h and request_revision=:rev"""),
                    {"p": project_id, "h": req["id"], "rev": req["revision"] - 1}).mappings().one_or_none()
    if not row or not row["actor"]:
        return None
    if row["decision"] == "rejected":
        return row if req["status"] == "rejected" else None
    if req["status"] == "approved" and (row["decision"] == "approved" or row["decision"] in 按钮):
        return row
    return None


def 排恢复(c, *, project_id, run_id, 为什么, 谁, 已排回队列=False):
    """在调用方的事务里把一次挂起的运行排回队列。返回 job_id;不该排时返回 (None, 理由)。"""
    r = c.execute(text("""select organization_id, status, resume_snapshot, checkpoint_seq, kind
                            from execution_runs where project_id=:p and id=:i for update"""),
                  {"p": project_id, "i": run_id}).mappings().first()
    if not r:
        return None, "没有这次运行"
    # 已排回队列=True:调用方(runctl.继续)已经带 If-Match 把状态推成 queued、写了事件,这里只管插任务
    if not 已排回队列 and r["status"] not in 挂起态:
        return None, f"这次运行现在是「{r['status']}」,不在挂起中 —— 不重复排"
    if 已排回队列 and r["status"] != "queued":
        return None, f"说好已排回队列,可它现在是「{r['status']}」—— 不插任务"
    快照 = r["resume_snapshot"] or {}
    停在 = 快照.get("从")
    if not 停在:
        return None, "这次运行没有检查点 —— 不知道从哪一步接着跑,不猜"
    第几次 = int(r["checkpoint_seq"] or 0)
    键 = f"resume:{run_id}:{停在}:{第几次}"
    老 = c.execute(text("select id from jobs where project_id=:p and idempotency_key=:k"),
                   {"p": project_id, "k": 键}).scalar()
    if 老:
        return 老, "这次挂起已经排过恢复了"
    job = _新id("job")
    org = r["organization_id"]
    # 排给哪个处理器按运行的种类定(11-06)—— 原来写死 workflow_run:Agent 走桥挂起之后回执一到,
    # 恢复任务会交给跑工作流的处理器,它按工作流去读一份 Agent 的检查点
    类型 = 恢复任务类型.get(r["kind"], "workflow_run")
    if not 已排回队列:
        c.execute(text("""update execution_runs set status='queued', updated_at=now(),
                                 revision=revision+1
                           where project_id=:p and id=:i"""), {"p": project_id, "i": run_id})
    c.execute(text("""
        insert into jobs (id, organization_id, project_id, type, target_ref, status,
            attempts, max_attempts, snapshot_hash, idempotency_key,
            created_at, created_by, updated_at, revision)
        values (:i,:o,:p,:ty,:t,'排队中',0,3,:sh,:k, now(), :u, now(), 1)
    """), {"i": job, "o": org, "p": project_id, "ty": 类型,
           "t": json.dumps({"run_id": run_id, "恢复": True, "停在": 停在}, ensure_ascii=False),
           "sh": 快照.get("逻辑哈希"), "k": 键, "u": 谁})
    c.execute(text("""
        insert into job_events (id, organization_id, project_id, job_id, seq, kind,
            payload, at, created_at, created_by)
        values (:i,:o,:p,:j,1,'已受理',:pl, now(), now(), :u)
    """), {"i": _新id("je"), "o": org, "p": project_id, "j": job,
           "pl": json.dumps({"阶段": "排队", "说明": f"恢复:{为什么}"}, ensure_ascii=False),
           "u": 谁})
    OB.入箱(c, org=org, 项目=project_id, job_id=job, topic=类型,
           payload={"run_id": run_id}, 新id=_新id("ob"))
    return job, f"已排恢复(从 {停在} 接着跑)"
