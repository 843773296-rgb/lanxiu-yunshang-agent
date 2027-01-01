#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""澜绣桥(2026-10-24,用户拍「音频整理全流程」+「核对即定稿,直接写跟进」)。

    GET  /bridge-calls                 澜绣来拉「待执行」的请求(取转写 / 写跟进)
    POST /bridge-calls/{id}/ack        澜绣用它自己的函数执行完,回执结果

## 方向:这边记请求、那边拉去执行 —— 和产出打回同一个形状

工作流里的工具步骤要读澜绣的转写、要往澜绣写一条跟进。管理后台**绝不碰澜绣的库**,
所以工具步骤只在这里记一张单,运行挂起(waiting_external);澜绣的 supervise_sync
拉回去、走它自己的正门执行(那条路上有身份、台账、去重),再回执。回执到了,运行才排回队列接着走。

> 一张「发出去了」就当办成的单,和一张真办成了的,**在运行记录上长得一模一样** ——
> 所以没回执就一直挂着待执行,运行也一直停在那一步。

## 白名单在库里

`tool_name` 只收 取转写 / 写跟进,是表上的 CHECK —— 这条桥不是一个能让工作流
调澜绣任意函数的通道。要加一种,得改契约、出迁移,而那会被看见。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text

import run_resume as RR
from db import 连接, 事务
from deps import 身份, 要权限, _错
from bridge_visibility import 有原文权限, 受限摘要

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"
状态们 = ("待执行", "已执行", "执行失败")

# 列表和详情共用的派生列(只拼常量,不拼入参)。
# 办事人(2026-10-24 账号绑定) —— 这次运行里**最后一个批准核对的人**,没核对过就是发起人;
# 澜绣那边以他绑定的员工身份写台账。created_by 是 worker 进程号,不是人
_派生列 = """coalesce((select d.actor from human_decisions d join human_requests h
                               on h.project_id=d.project_id and h.id=d.human_request_id
                              where h.project_id=bridge_calls.project_id
                                and h.execution_run_id=bridge_calls.execution_run_id
                                and d.decision='approved' order by d.at desc limit 1),
                            (select x.principal from execution_runs x where x.project_id=bridge_calls.project_id
                                and x.id=bridge_calls.execution_run_id)) 办事人,
                   (select x.definition_ref->>'跑法' from execution_runs x where x.project_id=bridge_calls.project_id
                       and x.id=bridge_calls.execution_run_id) 跑法"""


def _门店范围(params, me):
    """限定门店只取本店快照。冲突、空归属和归档不放行。"""
    门店 = getattr(me, "store_id", None)
    if not 门店:
        return ""
    params["run_store"] = str(门店).strip().upper()
    return """and exists (select 1 from execution_runs r
              where r.project_id=bridge_calls.project_id and r.id=bridge_calls.execution_run_id
                and r.archived_at is null
                and coalesce(nullif(upper(trim(r.definition_ref->>'受理门店')),''),:run_store)=:run_store
                and (select case when count(*)=0 then coalesce(upper(trim(r.definition_ref->>'受理门店'))=:run_store,false)
                         else bool_and(coalesce(upper(trim(s.store_id))=:run_store,false)) end
                     from (select store_id from workflow_documents where project_id=r.project_id and execution_run_id=r.id
                           union all
                           select store_id from human_requests where project_id=r.project_id and execution_run_id=r.id) s))"""


@router.get(前缀 + "/bridge-sync/permission")
def 同步权限预检(project_id: str, me: 身份 = Depends(要权限("运行评测"))):
    """仅确认请求方自身的权限条件，不拉单、不探测模型，不回传账号或店号。"""
    from bridge_readiness import find_scope

    if me.project_id != project_id or not me.user_id or not 有原文权限(me):
        raise _错(403, "BRIDGE_RESTRICTED", "当前身份没有桥同步权限", "核对当前项目的运行评测及原文专项授权。")
    with 连接() as c:
        scope = find_scope(c, project_id, operator=me.user_id, store=me.store_id)
    expected = "store" if me.store_id else "project"
    if scope != expected:
        raise _错(403, "BRIDGE_RESTRICTED", "当前身份或范围已经变化", "请复核同步设置。")
    return {"协议": "bridge-permission-v1", "项目": project_id, "范围": scope, "具备权限": True}


@router.get(前缀 + "/bridge-calls")
def 桥请求列表(project_id: str, me: 身份 = Depends(要权限("运行评测")),
          状态: str = Query("待执行"), execution_run_id: str = Query(None),
          limit: int = Query(100, ge=1, le=500)):
    if 状态 not in 状态们:
        raise _错(422, "VALIDATION", "状态不对", "只收 待执行 / 已执行 / 执行失败",
                  field_errors={"状态": "只收 待执行 / 已执行 / 执行失败"})
    # 跑法(10-26):集成验证的单,澜绣执行前要再核一次「是不是测试客户」—— 两边各守一道。
    # (这句注释原来写在 SQL 的 -- 注释里,冒号后面那几个字被 text() 当成了绑定参数,接口一调就 500 —— 体检当场抓到)
    原文 = 有原文权限(me)
    params = {"p": project_id, "s": 状态, "r": execution_run_id, "n": limit}
    范围 = _门店范围(params, me)
    with 连接() as c:
        rs = c.execute(text(f"""
            select count(*) over () 全量, id, execution_run_id, node_id, tool_name,
                   arguments_snapshot, idempotency_key, status, result_output, error_detail,
                   created_at, acked_at, created_by,
                   {_派生列}
              from bridge_calls
             where project_id=:p and status=:s and archived_at is null {范围}
               and (cast(:r as text) is null or execution_run_id = cast(:r as text))
               -- 待执行的单只给还挂着等它的运行(运行被取消 / 过期之后,澜绣不该再去写跟进)
               and (:s <> '待执行' or exists (select 1 from execution_runs x where x.project_id=bridge_calls.project_id
                        and x.id=bridge_calls.execution_run_id and x.status='waiting_external'))
             order by created_at, id
             limit :n"""), params).mappings().all()
        绑定 = {b["user_id"]: b["lanxiu_staff_code"] for b in c.execute(text(
            """select user_id, lanxiu_staff_code from staff_bindings
                where project_id=:p and archived_at is null"""), {"p": project_id}).mappings()} if 原文 else {}
    页 = [_一张(r, 绑定) for r in rs]
    if not 原文:
        页 = [受限摘要(d) for d in 页]
    总 = int(rs[0]["全量"]) if rs else 0
    return {"items": 页, "next_cursor": None, "total": 总, "rows": 页, "总数": 总}


def _一张(r, 绑定):
    """列表和详情共用的一张单的形状 —— 两处各拼一份,迟早一处多一个字段、另一处没有。"""
    return dict(id=r["id"], 运行=r["execution_run_id"], 步骤=r["node_id"], 工具=r["tool_name"],
                参数=r["arguments_snapshot"] or {}, 幂等键=r["idempotency_key"], 状态=r["status"],
                结果=r["result_output"], 失败=r["error_detail"], created_by=r["created_by"],
                办事人=r["办事人"], 办事人澜绣工号=绑定.get(r["办事人"]), 跑法=r["跑法"] or "正常",
                created_at=r["created_at"].isoformat(),
                acked_at=r["acked_at"].isoformat() if r["acked_at"] else None)


@router.get(前缀 + "/bridge-calls/{call_id}")
def 桥请求详情(project_id: str, call_id: str, me: 身份 = Depends(要权限("运行评测"))):
    """一张桥请求的详情(11-20,还体检欠账「桥请求没有详情页、运行页链不过去」)。

    运行评测允许查看状态。原始输入、签收内容和办理信息另需原文授权。
    不按状态筛:待执行 / 已执行 / 执行失败都能看,运行被取消了的单也能看(列表的待执行只给还挂着的运行,
    那是给澜绣拉活用的;人来查「当时发了什么、回了什么」要看得到全部)。
    """
    原文 = 有原文权限(me)
    params = {"p": project_id, "i": call_id}
    范围 = _门店范围(params, me)
    with 连接() as c:
        r = c.execute(text(f"""
            select id, execution_run_id, node_id, tool_name,
                   arguments_snapshot, idempotency_key, status, result_output, error_detail,
                   created_at, acked_at, created_by,
                   {_派生列},
                   (select x.status from execution_runs x where x.project_id=bridge_calls.project_id
                       and x.id=bridge_calls.execution_run_id) 运行状态
              from bridge_calls where project_id=:p and id=:i and archived_at is null {范围}"""),
                      params).mappings().first()
        if not r:
            # 别的项目的单也走这里 —— 404 不说「它在别的项目」,免得拿 id 探出别的项目有什么
            raise _错(404, "NOT_FOUND", "这个项目里没有这张桥请求", "从运行详情页点进来,或者核对一下单号")
        绑定 = {b["user_id"]: b["lanxiu_staff_code"] for b in c.execute(text(
            """select user_id, lanxiu_staff_code from staff_bindings
                where project_id=:p and archived_at is null"""), {"p": project_id}).mappings()} if 原文 else {}
    d = _一张(r, 绑定)
    d["运行状态"] = r["运行状态"]
    d["还在等它吗"] = r["status"] == "待执行" and r["运行状态"] == "waiting_external"
    return d if 原文 else 受限摘要(d)


@router.post(前缀 + "/bridge-calls/{call_id}/ack")
async def 桥回执(project_id: str, call_id: str, request: Request,
           me: 身份 = Depends(要权限("运行评测"))):
    """入参 `{结果: 已执行|执行失败, 输出?: {...}, 失败?: {code, 消息, 建议?}}`。"""
    try:
        体 = await request.json()
    except Exception:
        体 = {}
    体 = 体 if isinstance(体, dict) else {}
    结果, 输出, 失败 = 体.get("结果"), 体.get("输出"), 体.get("失败")
    坏 = {}
    if 结果 not in ("已执行", "执行失败"):
        坏["结果"] = "只收 已执行 / 执行失败"
    if 结果 == "已执行" and not isinstance(输出, dict):
        坏["输出"] = "已执行要带输出(对象)—— 下一步要拿它当这一步的结果"
    if 结果 == "执行失败" and not (isinstance(失败, dict) and 失败.get("code")):
        坏["失败"] = "执行失败要带 {code, 消息} —— 一条不说为什么的失败,运行页上只能写「出错」"
    if 坏:
        raise _错(422, "VALIDATION", "回执的字段不合格", "结果 / 输出 / 失败", field_errors=坏)
    import json as _j
    params = {"p": project_id, "i": call_id}
    范围 = _门店范围(params, me)
    with 事务() as c:
        r = c.execute(text(f"""select status, execution_run_id from bridge_calls
                             where project_id=:p and id=:i and archived_at is null {范围} for update"""),
                      params).mappings().first()
        if not r:
            raise _错(404, "NOT_FOUND", "没有这张桥请求", "重新拉一次待执行列表")
        if not 有原文权限(me):
            raise _错(403, "BRIDGE_RESTRICTED", "当前账号只能查看回执状态", "请由具有原文授权的同步账号核对并签收。")
        if r["status"] != "待执行":
            raise _错(409, "NOT_PENDING", f"这张单已经是「{r['status']}」了,不能再回执",
                      "回执过的不许改 —— 同一步要重做就重新发起一次运行")
        c.execute(text("""
            update bridge_calls
               set status=:s, result_output=cast(:o as jsonb), error_detail=cast(:e as jsonb),
                   acked_at=now(), updated_at=now(), revision=revision+1
             where project_id=:p and id=:i"""),
                  {"s": 结果, "o": _j.dumps(输出, ensure_ascii=False) if 结果 == "已执行" else None,
                   "e": _j.dumps(失败, ensure_ascii=False) if 结果 == "执行失败" else None,
                   "p": project_id, "i": call_id})
        job, 说 = RR.排恢复(c, project_id=project_id, run_id=r["execution_run_id"],
                          为什么=f"澜绣回执 {call_id}:{结果}", 谁=me.user_id)
    return {"id": call_id, "状态": 结果, "恢复任务": job, "说明": 说}
