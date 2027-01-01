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
import run_scope
from runtime import 桥工具
from db import 连接, 事务
from deps import 身份, 要权限, _错

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"
状态们 = ("待执行", "已执行", "执行失败")

# 当前轮次由 Worker 写入的运行、节点和挂起次数唯一确定。同一节点可多次等待。
# 列表、详情、入账使用完全相同的判据。行锁只在入账事务中持有。
_当前等待 = "x.status='waiting_external' and " + RR.本轮桥条件
_仍在等 = f"""exists (select 1 from execution_runs x
    where x.project_id=bridge_calls.project_id and x.id=bridge_calls.execution_run_id
      and {_当前等待})"""

# 列表和详情共用的派生列(只拼常量,不拼入参)。
# 办事人(2026-10-24 账号绑定) —— 这张单创建时**最后一个批准核对的人**,没核对过就是发起人;
# 澜绣那边以他绑定的员工身份写台账。created_by 是 worker 进程号,不是人
_派生列 = """coalesce((select d.actor from human_decisions d join human_requests h
                               on h.project_id=d.project_id and h.id=d.human_request_id
                              where h.project_id=bridge_calls.project_id
                                and h.execution_run_id=bridge_calls.execution_run_id
                                and d.decision='approved' and d.at<=bridge_calls.created_at
                              order by d.at desc, d.human_request_id desc limit 1),
                            (select x.principal from execution_runs x where x.project_id=bridge_calls.project_id
                                and x.id=bridge_calls.execution_run_id)) 办事人,
                   (select x.definition_ref->>'跑法' from execution_runs x where x.project_id=bridge_calls.project_id
                       and x.id=bridge_calls.execution_run_id) 跑法"""


def _门店范围(params, me):
    """列表、详情和回执均遵循运行的快照归属。未限定门店的同步账号按项目工作。"""
    范围 = run_scope.范围(params, me)
    if not 范围:
        return ""
    return """and exists (select 1 from execution_runs r
             where r.project_id=bridge_calls.project_id and r.id=bridge_calls.execution_run_id
             """ + 范围 + ")"


def _员工绑定(c, project_id, rows):
    """空队列免查，只读当前页涉及的办事人，单条详情使用相同规则。"""
    users = sorted({r["办事人"] for r in rows if r["办事人"]})
    if not users:
        return {}
    return {b["user_id"]: b["lanxiu_staff_code"] for b in c.execute(text(
        """select user_id, lanxiu_staff_code from staff_bindings
            where project_id=:p and user_id=any(cast(:users as text[]))
              and archived_at is null"""), {"p": project_id, "users": users}).mappings()}


def _补转写客户(c, project_id, cards):
    """按当前页运行批量取受理客户编号。工具参数与冻结版本保持原样。"""
    runs = sorted({d["运行"] for d in cards if d["工具"] == "取转写" and d["运行"]})
    if not runs:
        return
    expected = dict(c.execute(text("""
        select id, input_snapshot->>'customer_id' from execution_runs
         where project_id=:p and id=any(cast(:ids as text[]))
    """), {"p": project_id, "ids": runs}).all())
    for d in cards:
        if d["工具"] == "取转写" and expected.get(d["运行"]) is not None:
            d["预期客户"] = expected[d["运行"]]


@router.get(前缀 + "/bridge-calls")
def 桥请求列表(project_id: str, me: 身份 = Depends(要权限("运行评测")),
          状态: str = Query("待执行"), execution_run_id: str = Query(None),
          limit: int = Query(100, ge=1, le=500)):
    if 状态 not in 状态们:
        raise _错(422, "VALIDATION", "状态不对", "只收 待执行 / 已执行 / 执行失败",
                  field_errors={"状态": "只收 待执行 / 已执行 / 执行失败"})
    # 跑法(10-26):集成验证的单,澜绣执行前要再核一次「是不是测试客户」—— 两边各守一道。
    # (这句注释原来写在 SQL 的 -- 注释里,冒号后面那几个字被 text() 当成了绑定参数,接口一调就 500 —— 体检当场抓到)
    params = {"p": project_id, "s": 状态, "r": execution_run_id, "n": limit}
    范围 = _门店范围(params, me)
    with 连接() as c:
        rs = c.execute(text(f"""
            select count(*) over () 全量, id, execution_run_id, node_id, tool_name,
                   arguments_snapshot, idempotency_key, status, result_output, error_detail,
                   created_at, acked_at, created_by,
                   {_派生列}
              from bridge_calls
             where project_id=:p and status=:s and archived_at is null
               and (cast(:r as text) is null or execution_run_id = cast(:r as text))
               -- 待执行的单只给还挂着等它的运行(运行被取消 / 过期之后,澜绣不该再去写跟进)
               {范围}
               and (:s <> '待执行' or {_仍在等})
             order by created_at, id
             limit :n"""), params).mappings().all()
        绑定 = _员工绑定(c, project_id, rs)
        页 = [_一张(r, 绑定) for r in rs]
        _补转写客户(c, project_id, 页)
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


def _业务结果(单):
    """只解释这张回执。运行终止不能反推写入撤销，批量动作不能按清单长度算新增。"""
    工具, 状态 = 单["工具"], 单["状态"]
    if 状态 == "待执行" and 单["还在等它吗"]:
        return dict(结论="等待回执", 说明="运行停在这一步，正在等业务系统回复。", 下一步="稍后刷新查看回执。")
    if 工具 in 桥工具.只读:
        结论 = {"已执行": "读取完成", "执行失败": "读取失败"}.get(状态, "未收到读取结果")
        return dict(结论=结论, 说明="本次查询不写入业务数据。",
                    下一步="查看下方返回内容。" if 状态 == "已执行" else "查看运行记录，核对查询条件和读取权限。")
    if 工具 not in 桥工具.要批准:
        return dict(结论="结果待核实", 说明="暂时无法识别工具类型。", 下一步="请先联系管理员核对原始回执。")
    输出 = 单["结果"] if isinstance(单["结果"], dict) else {}
    新增 = 输出.get("是新写的" if 工具 == "写跟进" else "是新执行的")
    if 状态 == "已执行" and type(新增) is bool:
        说明 = "业务系统确认已新增或更新记录。" if 新增 else "可能已处理过或未满足办理条件，请查看回执说明。"
        数据 = 输出.get("数据")
        if 工具 == "派回访任务" and isinstance(数据, dict):
            派了, 跳过 = 数据.get("派了"), 数据.get("跳过")
            if isinstance(派了, list) and isinstance(跳过, list):
                说明 = f"累计已派 {len(派了)} 项（含此前已派），跳过 {len(跳过)} 项。"
        if 单["运行状态"] in ("cancelled", "expired"):
            说明 += "运行结束不会撤回已生效的操作。"
        return dict(结论="已确认写入" if 新增 else "本次未新增", 说明=说明, 下一步="按回执核对原业务单据，避免重复办理。")
    if 状态 == "执行失败" and 桥工具.失败码(单["失败"]) not in 桥工具.待核实错误:
        return dict(结论="业务执行失败", 说明="业务系统返回失败。", 下一步="核对下方失败原因及原单状态后再处理。")
    说明 = {"待执行": "运行已不再等待这张单，尚未收到回执。已在途的操作仍可能生效。",
          "已执行": "已收到回执，但缺少有效的新增标记。"}.get(状态, "业务系统未能确认最终写入结果。")
    return dict(结论="写入待核实", 说明=说明, 下一步="先按单号和时间核对原业务记录，核实前请勿重新发起。")


@router.get(前缀 + "/bridge-calls/{call_id}")
def 桥请求详情(project_id: str, call_id: str, me: 身份 = Depends(要权限("运行评测"))):
    """一张桥请求的详情(11-20,还体检欠账「桥请求没有详情页、运行页链不过去」)。

    权限和列表**同一档**(运行评测)—— 参数里有转写原文、客户订单号,不因为「只是看一张」就放宽。
    不按状态筛:待执行 / 已执行 / 执行失败都能看,运行被取消了的单也能看(列表的待执行只给还挂着的运行,
    那是给澜绣拉活用的;人来查「当时发了什么、回了什么」要看得到全部)。
    """
    params = {"p": project_id, "i": call_id}
    范围 = _门店范围(params, me)
    with 连接() as c:
        r = c.execute(text(f"""
            select id, execution_run_id, node_id, tool_name,
                   arguments_snapshot, idempotency_key, status, result_output, error_detail,
                   created_at, acked_at, created_by,
                   {_派生列},
                   {_仍在等} 当前挂起,
                   (select x.status from execution_runs x where x.project_id=bridge_calls.project_id
                       and x.id=bridge_calls.execution_run_id) 运行状态
              from bridge_calls where project_id=:p and id=:i and archived_at is null
               {范围}"""), params).mappings().first()
        if not r:
            # 别的项目的单也走这里 —— 404 不说「它在别的项目」,免得拿 id 探出别的项目有什么
            raise _错(404, "NOT_FOUND", "这个项目里没有这张桥请求", "从运行详情页点进来,或者核对一下单号")
        绑定 = _员工绑定(c, project_id, [r])
        d = _一张(r, 绑定)
        _补转写客户(c, project_id, [d])
    d["运行状态"] = r["运行状态"]
    d["还在等它吗"] = r["status"] == "待执行" and r["当前挂起"]
    d["业务结果"] = _业务结果(d)
    return d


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
        r = c.execute(text(f"""select bridge_calls.status, bridge_calls.execution_run_id,
                                    ({_当前等待}) as 当前挂起
                               from execution_runs x join bridge_calls
                                 on x.project_id=bridge_calls.project_id and x.id=bridge_calls.execution_run_id
                              where bridge_calls.project_id=:p and bridge_calls.id=:i
                                and bridge_calls.archived_at is null
                                {范围}
                              for update of x, bridge_calls"""), params).mappings().first()
        if not r:
            raise _错(404, "NOT_FOUND", "没有这张桥请求", "重新拉一次待执行列表")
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
        if r["当前挂起"]:
            job, 说 = RR.排恢复(c, project_id=project_id, run_id=r["execution_run_id"],
                              为什么=f"澜绣回执 {call_id}:{结果}", 谁=me.user_id)
        else:
            # 外部动作可能已完成。保留回执供对账，绝不触发别的挂起点。
            job, 说 = None, "已记录迟到回执，当前运行没有在等待这张单，未排恢复"
    return {"id": call_id, "状态": 结果, "恢复任务": job, "说明": 说}
