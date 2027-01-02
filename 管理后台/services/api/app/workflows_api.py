#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Workflow 编排接口(规格 §17.1 的 `/workflows` 和 `/execution-runs`)。

## 为什么单独一个文件

`main.py` 已经七百行。**一个越长的 handler 文件越容易长出第二套规矩** ——
而这个项目的纪律是「权限从 contract/perms.py 判、状态问 contract/states.py」。
所以这里也一样:一条判断都不自己写。

## 这个文件里最要紧的三件事

① **校验和冻结是同一个校验器。** `POST /validate` 和 `POST /versions` 都调
   `runtime/validator.校验()`。分成两套的话,一定会出现「校验说没问题但冻结被拒」
   或者更糟的「校验拦住了但冻结放过了」。

② **`依赖存在` 由这一层提供,而且按项目范围查。** 校验器自己不碰数据库(它要能在
   没有库的情况下跑夹具),所以「这个 Prompt 版本在不在、是不是这个项目的」
   由这里查。⚠️ 查询**必须带 project_id** —— 拿另一个项目的版本 ID 去引用,
   在这里就要不成立。

③ **试运行返回 202,一个模型都还没调。** Job + Outbox 同事务,worker 捞到才真跑。
   规格 §17.1:「POST 异步创建返回 202/Run ID 或 Job ID,**不能宣称已执行完成**」。
"""
import json
import run_scope as RSCOPE
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "contract"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobs"))

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy import text

import dsl as DS
import states as ST
import validator as V
import compiler as CP
import outbox as OB
from runs_api import 脱敏 as _形状
from db import 连接, 事务
from deps import 身份, 要权限, _错

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"

# 引用字段 → (表名, 说明)。**每一条都按 project_id 过滤。**
_引用表 = {
    "glossary_version_id": ("glossary_versions", "术语版本"),     # 11-06:整条工作流选一版术语(挂在开始节点的配置上)
    "connection_version_id": ("connection_versions", "连接版本"),
    "prompt_version_id": ("prompt_versions", "Prompt 版本"),
    "tool_version_id": ("tool_versions", "工具版本"),
    "agent_version_id": ("agent_versions", "Agent 版本"),
    "knowledge_base_id": ("knowledge_bases", "知识库"),
    "index_build_id": ("index_builds", "索引构建"),
    "retrieval_config_version_id": ("retrieval_config_versions", "检索配置版本"),
    "workflow_version_id": ("workflow_versions", "工作流版本"),
    "connection_id": ("capability_connections", "工具连接"),      # HTTP 请求节点选的连接(三期 3-1)
    "notify_connection_id": ("capability_connections", "通知连接"),   # 人工介入到这一步推飞书通知用的连接(四期 4-1,11-20)
}


def _依赖查询(c, project_id, 本工作流=None):
    """给校验器用的 `依赖存在()`。**按项目范围查** —— 这是跨项目引用的第一道闸,
    第二道是数据库的复合外键(那道不靠任何人记得检查)。
    `本工作流` = 正在校验的是哪条工作流的草稿(11-16 子工作流静态禁递归要知道「我是谁」);不给就查不出绕回自己那种。"""
    def 存在(字段, 值):
        if 字段 not in _引用表:
            # 认不出的引用字段**当场当成不存在**,不放行。
            # 未知不等于安全:一个我不知道怎么查的引用,最可能的情况是它指向了
            # 一个我也不知道怎么授权的东西。
            return False
        表, _ = _引用表[字段]
        r = c.execute(text(f"select 1 from {表} where project_id=:p and id=:i"
                           f"{' and archived_at is null' if 表 not in ('connection_versions',) else ''}"),
                      {"p": project_id, "i": 值}).first()
        return r is not None

    def 工具读写(tv):
        # 校验器「写数据的业务动作不许按默认值继续」(用户 11-15 拍)靠它:查不到 → None,校验器当写入挡
        if not tv:
            return None
        return c.execute(text("select side_effect_type from tool_versions where project_id=:p and id=:i"),
                         {"p": project_id, "i": tv}).scalar()
    def 取版本(vid):
        # 子工作流(11-16):校验器顺着「这一版引了谁」走递归链、看子流程里有没有等人的步骤、要哪些输入 —— 只给它定义,不给别的
        if not vid:
            return None
        v = c.execute(text("""select workflow_id, nodes, edges, input_schema, output_schema from workflow_versions
                              where project_id=:p and id=:i"""), {"p": project_id, "i": vid}).mappings().first()
        return {"workflow_id": v["workflow_id"], "nodes": v["nodes"] or [], "edges": v["edges"] or [],
                "input_schema": v["input_schema"] or {}, "output_schema": v["output_schema"] or {}} if v else None
    # 挂在同一个函数上交出去:四处调用点(检查配置 / 冻结 / 编译 ×2)不用一处处改签名,漏改一处就漏挡一处
    存在.工具读写 = 工具读写
    存在.取版本 = 取版本
    存在.本工作流 = 本工作流
    return 存在


def _新id(前缀):
    import uuid
    return f"{前缀}_{uuid.uuid4().hex[:12]}"


# ── 模板(§4.2:模板仅预填草稿)─────────────────────────────────────

def _两项都填了吗(id_, 名, 谁, 何时, x, y):
    """「填了负责人吗 → 填了截止吗」两个节点合成一个(用户 10-27 拍「重搭,旧版留着可退」;条件分支一路几条条件之后才做得到)。
    三个出口,**结果和原来一模一样**:都填了 → yes;没填负责人 → no_who(不管截止填没填,和原来先判负责人一致);
    填了负责人、没填截止 → 都不满足(else)→ no_when。两条「没派」的说明还是分开写 —— 合成一个节点不等于把原因也合掉"""
    return {"id": id_, "type": "condition", "name": 名, "layout": {"x": x, "y": y},
            "config": {"branches": [
                {"key": "yes", "logic": "and", "conditions": [{"op": "exists", "left": 谁}, {"op": "exists", "left": 何时}]},
                {"key": "no_who", "conditions": [{"op": "not_exists", "left": 谁}]}],
                "else_policy": "fail"}}

def _音频整理(桥):
    """**音频整理**(用户 2026-10-24 拍):选录音 → 取转写 → 提取需求 → 人工核对 →(通过)写跟进 /(退回)记理由。

    `桥` = {"取转写": 工具版本id, "写跟进": 工具版本id}(项目里登记过的澜绣桥工具;没登记就留空,
    校验会点名缺哪一个 —— 不摆一个看着能跑、一跑就挂的模板)。
    **模型不预填**:用哪个模型是项目的决定,模板替你选了就等于没问过你。
    **处理要求默认选上**「客户需求提取」(用户 10-24 拍「带一份、默认选上」),随时可以换;
    项目里没登记就留空,校验会点名。
    """
    def 引(n, p):
        return {"source": "node", "node_id": n, "pointer": p}
    串 = {"type": "string"}
    结果Schema = {"type": "object", "properties": {"结果": 串}, "required": ["结果"],
                  "additionalProperties": False}
    提取Schema = {"type": "object", "properties": {
        "需求": 串, "时间": 串, "预算": 串, "待确认项": {"type": "array", "items": 串},
        "跟进草稿": 串,
        # 判断类别(10-24 录音加回电,方案文档工作流二):只有前两类才可能派回电
        "类别": {"type": "string", "enum": ["明确需求", "考虑中", "无明确需求", "信息不足"]}},
        "required": ["跟进草稿", "待确认项", "类别"], "additionalProperties": False}
    节点 = [
        {"id": "start", "type": "start", "name": "选择录音", "layout": {"x": 40, "y": 160},
         "config": {"input_schema": {"type": "object", "properties": {
             "call_id": {"type": "string", "minLength": 1, "title": "通话号", "description": "如 TS-001"},
             "customer_id": {"type": "string", "minLength": 1, "title": "客户号", "description": "如 C10001"}},
             "required": ["call_id", "customer_id"], "additionalProperties": False}}},
        {"id": "fetch", "type": "tool", "name": "取转写", "layout": {"x": 220, "y": 160},
         "config": {"tool_version_id": 桥.get("取转写"),
                    "bindings": {"call_id": {"source": "input", "pointer": "/call_id"}}}},
        {"id": "extract", "type": "llm", "name": "提取客户需求", "layout": {"x": 400, "y": 160},
         "config": {"output_schema": 提取Schema, "prompt_version_id": 桥.get("处理要求"),
                    "bindings": {"转写": 引("fetch", "/text"),
                                 "客户": {"source": "input", "pointer": "/customer_id"}}}},
        {"id": "review", "type": "human", "name": "人工核对", "layout": {"x": 580, "y": 160},
         # approver 默认能批;admin 那一格是「可授权」(默认关),**只有拿到专项授权的 admin 才批得了**
         # (10-24 真模型验证时撞到:正式项目里只有两个 admin、都没授权,核对待办谁都批不了 ——
         #  用户拍「给两个管理员单独授权审批」,所以 admin 留在候选里,批不批得了由那条专项授权决定)
         # 回电(用户 10-24 拍「两个都要:先写跟进,有意向再派回电」):**负责人和时间由核对人填**,不让模型猜
         # (方案文档工作流二「不根据模型猜测派单人选与约定时间」)。填了这两样 = 要派;没填 = 只写跟进
         "config": {"request_kind": "核对", "candidate_roles": ["approver", "admin"],
                    "allowed_fields": ["定稿", "回电负责人", "回电截止", "顾客回电许可"],
                    "expires_at_policy": {"小时": 48, "到期": "fail"},
                    "payload_binding": {"摘要": 引("extract", "/跟进草稿"), "类别": 引("extract", "/类别"),
                                        "待确认项": 引("extract", "/待确认项"),
                                        "原文": 引("fetch", "/text"),
                                        "客户": {"source": "input", "pointer": "/customer_id"},
                                        "通话": {"source": "input", "pointer": "/call_id"}}}},
        {"id": "decide", "type": "condition", "name": "通过了吗", "layout": {"x": 760, "y": 160},
         "config": {"branches": [{"key": "approve", "when": {
             "op": "equals", "left": 引("review", "/决定"),
             "right": {"source": "constant", "value": "approve"}}}], "else_policy": "fail"}},
        {"id": "save", "type": "tool", "name": "写跟进", "layout": {"x": 940, "y": 80},
         "config": {"tool_version_id": 桥.get("写跟进"),
                    "bindings": {"customer_id": {"source": "input", "pointer": "/customer_id"},
                                 "内容": 引("review", "/定稿"),
                                 "call_id": {"source": "input", "pointer": "/call_id"}}}},
        {"id": "rejected", "type": "transform", "name": "记下退回理由", "layout": {"x": 940, "y": 240},
         "config": {"operations": [{"op": "to_string", "from": 引("review", "/理由"), "into": "结果"}],
                    "output_schema": 结果Schema}},
        # ── 写完跟进之后:问题分类器分三路(用户 10-27 拍:有意向 / 没意向 / 说不清,**说不清交人**)──────────
        # 原来是条件分支看提取结果里的「类别」字段;现在让模型按定稿和原文判一次。模型没选模型 = 模板不替你选(同提取那一步)。
        # 分类器答了不在三类里的(或调用失败)→ 也交人,不猜
        {"id": "intent", "type": "classifier", "name": "有意向吗", "layout": {"x": 1120, "y": 80},
         "config": {"classes": [
             # 11-02 连接测试:只问自己那条马面裙物流到哪了 → 被判「有意向」(理由「是已确认的订单需求」)→ 会给顾问派没必要的回电。
             # 用户拍:问已有订单归「没意向」只写跟进。分界写成「为的是新的一单,还是已经下过的那一单」,不枚举说法
             # ⚠️ 说明里别用 ** 加粗:v2 连接测试模型把「有意向:客户想要**新的一单**」整段当类别名答回来 → 不在类别里 → 交人
             {"key": "有意向", "说明": "客户想要新的一单:提了明确需求,或在考虑 —— 问了款式、价格、档期,或者约了到店 / 量体"},
             {"key": "没意向", "说明": "客户明确说不需要,或者只是随便问问、没有要做的意思;"
                                    "也包括这通电话只为他已经下过的订单(物流、做到哪了、取衣、售后)—— 那是服务,不是新的意向"},
             {"key": "说不清", "说明": "前两类都不像,或者通话太短、信息不够判断"}],
             "instruction": "只看客户说的话,别把顾问的推销当成客户的意向",
             "bindings": {"跟进定稿": 引("review", "/定稿"), "通话原文": 引("fetch", "/text")},
             "failure_policy": "branch"}},
        # 说不清 → 交人:核对人看原文和分类理由,定要不要派回电;要派就填负责人和截止(和核对那一步同一套字段)
        {"id": "ask", "type": "human", "name": "说不清:人来定要不要回电", "layout": {"x": 1120, "y": 280},
         "config": {"request_kind": "核对", "candidate_roles": ["approver", "admin"],
                    "allowed_fields": ["回电负责人", "回电截止", "顾客回电许可"],
                    "expires_at_policy": {"小时": 48, "到期": "fail"},
                    "payload_binding": {"摘要": 引("review", "/定稿"), "原文": 引("fetch", "/text"),
                                        "客户": {"source": "input", "pointer": "/customer_id"}}}},
        {"id": "asked", "type": "condition", "name": "要派回电吗", "layout": {"x": 1300, "y": 280},
         "config": {"branches": [{"key": "approve", "when": {
             "op": "equals", "left": 引("ask", "/决定"), "right": {"source": "constant", "value": "approve"}}}],
             "else_policy": "fail"}},
        _两项都填了吗("who", "负责人和截止都填了吗", 引("review", "/回电负责人"), 引("review", "/回电截止"), 1300, 40),
        {"id": "callback", "type": "tool", "name": "派电话回电", "layout": {"x": 1660, "y": 0},
         "config": {"tool_version_id": 桥.get("assign_task"),
                    "bindings": {"type": {"source": "constant", "value": "电话回电"},
                                 "assignee": 引("review", "/回电负责人"), "note": 引("review", "/定稿"),
                                 "end": 引("review", "/回电截止"),
                                 "ref_id": {"source": "input", "pointer": "/customer_id"}}}},
        # 说不清那条路自己的「填了吗 → 派」:负责人和截止取交人那一步填的。**不用汇合把两路并成一项** ——
        # 「填了吗」看的是字段在不在,两路都没填时汇合会直接失败,而不是走「没填就不派」(10-27 改的时候先这么写错过)
        _两项都填了吗("who2", "负责人和截止都填了吗(交人定的)", 引("ask", "/回电负责人"), 引("ask", "/回电截止"), 1480, 280),
        {"id": "callback2", "type": "tool", "name": "派电话回电(交人定的)", "layout": {"x": 1660, "y": 280},
         "config": {"tool_version_id": 桥.get("assign_task"),
                    "bindings": {"type": {"source": "constant", "value": "电话回电"},
                                 "assignee": 引("ask", "/回电负责人"), "note": 引("review", "/定稿"),
                                 "end": 引("ask", "/回电截止"),
                                 "ref_id": {"source": "input", "pointer": "/customer_id"}}}},
        {"id": "cb_done", "type": "transform", "name": "记下派了回电", "layout": {"x": 1840, "y": 0},
         "config": {"operations": [{"op": "concat", "parts": [引("save", "/结果"), {"source": "constant",
             "value": ",并派了电话回电"}], "into": "结果"}], "output_schema": 结果Schema}},
        {"id": "no_intent", "type": "transform", "name": "只写跟进(没意向)", "layout": {"x": 1300, "y": 160},
         "config": {"operations": [{"op": "concat", "parts": [引("save", "/结果"), {"source": "constant",
             "value": ";客户没有明确需求 / 信息不足,不派回电"}], "into": "结果"}], "output_schema": 结果Schema}},
        {"id": "no_who", "type": "transform", "name": "只写跟进(没填负责人)", "layout": {"x": 1480, "y": 160},
         "config": {"operations": [{"op": "concat", "parts": [引("save", "/结果"), {"source": "constant",
             "value": ";核对人没填回电负责人,不派回电"}], "into": "结果"}], "output_schema": 结果Schema}},
        {"id": "no_when", "type": "transform", "name": "只写跟进(没填截止)", "layout": {"x": 1660, "y": 160},
         "config": {"operations": [{"op": "concat", "parts": [引("save", "/结果"), {"source": "constant",
             "value": ";核对人没填回电截止时间,不派回电"}], "into": "结果"}], "output_schema": 结果Schema}},
        {"id": "merge", "type": "merge", "name": "汇合", "layout": {"x": 2020, "y": 160},
         "config": {"candidates": [引("cb_done", "/结果"), 引("no_intent", "/结果"), 引("no_who", "/结果"),
                                   引("no_when", "/结果"), 引("rejected", "/结果")],
                    "output_field": "结果"}},
        {"id": "finish", "type": "end", "name": "返回结果", "layout": {"x": 2200, "y": 160},
         "config": {"output_schema": 结果Schema, "bindings": {"结果": 引("merge", "/结果")}}},
    ]
    边 = [{"source": a, "target": b, "port": "success"} for a, b in
          (("start", "fetch"), ("fetch", "extract"), ("extract", "review"), ("review", "decide"),
           ("save", "intent"), ("ask", "asked"), ("callback", "cb_done"), ("callback2", "cb_done"), ("cb_done", "merge"), ("no_intent", "merge"),
           ("no_who", "merge"), ("no_when", "merge"), ("rejected", "merge"), ("merge", "finish"))]
    分 = lambda a, b, k: {"source": a, "target": b, "port": "branch", "branch_key": k}
    边 += [分("decide", "save", "approve"), 分("decide", "rejected", "else"),
          分("intent", "who", "有意向"), 分("intent", "no_intent", "没意向"), 分("intent", "ask", "说不清"),
          {"source": "intent", "target": "ask", "port": "error"},
          分("asked", "who2", "approve"), 分("asked", "no_intent", "else"),
          分("who2", "callback2", "yes"), 分("who2", "no_who", "no_who"), 分("who2", "no_when", "else"),
          分("who", "callback", "yes"), 分("who", "no_who", "no_who"), 分("who", "no_when", "else")]
    return {"definition_schema_version": "1", "kind": "workflow",
            "input_schema": 节点[0]["config"]["input_schema"], "output_schema": 结果Schema,
            "nodes": 节点, "edges": 边}


def _经营报告(桥):
    """**经营报告**(六条业务工作流第一条,10-24):取数 → 写正文 → 店长核对 →(通过)保存前再取一次比指纹 → 存。

    用户 10-24 拍「比对指纹,变了就重写」:澜绣存报告时会**重新取数**并冻结那一份,正文要是照旧数写的,
    正文和冻结的取数包就对不上,而且不报错。所以存之前再取一次:指纹一样才存;变了就拿新数重写、请店长再看一遍。
    10-27 起是**一个有界循环**(原来展开成最多两轮;退回就结束):数据变了或店长退回都再写一轮,最多 4 轮,跑满还没存 = 没做完。
    只存不确认:确认要过必选指标,留给店长在澜绣页面上点。
    """
    def 引(n, p):
        return {"source": "node", "node_id": n, "pointer": p}
    入 = lambda k: {"source": "input", "pointer": "/" + k}
    串 = {"type": "string"}
    结果Schema = {"type": "object", "properties": {"结果": 串}, "required": ["结果"], "additionalProperties": False}
    写Schema = {"type": "object", "properties": {"正文": 串, "待确认项": {"type": "array", "items": 串}},
               "required": ["正文", "待确认项"], "additionalProperties": False}
    def 取(id_, x):
        return {"id": id_, "type": "tool", "name": "取经营数据", "layout": {"x": x, "y": 160},
                "config": {"tool_version_id": 桥.get("store_report"),
                           "bindings": {"kind": 入("kind"), "date": 入("date")}}}
    def 写(id_, 包, x, y):
        return {"id": id_, "type": "llm", "name": "写报告正文", "layout": {"x": x, "y": y},
                "config": {"output_schema": 写Schema, "prompt_version_id": 桥.get("处理要求"),
                           "bindings": {"取数包": 引(包, "/数据")}}}
    def 核(id_, 稿, x, y):
        return {"id": id_, "type": "human", "name": "店长核对", "layout": {"x": x, "y": y},
                "config": {"request_kind": "核对", "candidate_roles": ["approver", "admin"],
                           "allowed_fields": ["定稿"], "expires_at_policy": {"小时": 48, "到期": "fail"},
                           "payload_binding": {"摘要": 引(稿, "/正文"), "待确认项": 引(稿, "/待确认项")}}}
    def 批了吗(id_, 核点, x, y):
        return {"id": id_, "type": "condition", "name": "通过了吗", "layout": {"x": x, "y": y},
                "config": {"branches": [{"key": "approve", "when": {"op": "equals", "left": 引(核点, "/决定"),
                                         "right": {"source": "constant", "value": "approve"}}}],
                           "else_policy": "fail"}}
    def 存(id_, 核点, x, y):
        return {"id": id_, "type": "tool", "name": "存报告", "layout": {"x": x, "y": y},
                "config": {"tool_version_id": 桥.get("save_report"),
                           "bindings": {"body": 引(核点, "/定稿"), "kind": 入("kind"), "date": 入("date")}}}
    # 10-27 改成**有界循环**(用户拍「核对不过 → AI 重写 → 店长再核,最多重写 3 次」):原来是整段复制两遍、退回就结束。
    # 一轮 = 拿循环里的数据写 → 店长核对 → 通过就再取一次比指纹:一样 → 存、不再写;变了 → 带新数据再来一轮;
    # **退回 → 带着店长的理由再写一轮**(用户拍,原来退回就结束)。上限 4 轮 = 第一稿 + 3 次重写,跑满还没存 → 没做完
    S = lambda k: {"source": "scope", "pointer": "/" + k}
    常 = lambda v: {"source": "constant", "value": v}
    def 本轮(id_, 名, 还要写, 意见=None, 结果=None, x=0, y=0):
        ops = [{"op": "default", "from": 常(还要写), "value": 还要写, "into": "还要写"}]
        if 意见 is not None:
            ops.append({"op": "to_string", "from": 意见, "into": "店长意见"})
        if 结果 is not None:
            ops.append({"op": "to_string", "from": 结果, "into": "结果"})
        return {"id": id_, "type": "transform", "name": 名, "container": "rounds", "layout": {"x": x, "y": y},
                "config": {"operations": ops, "output_schema": {"type": "object"}}}
    写节点 = 写("write", "fetch0", 520, 160)
    写节点["config"]["bindings"] = {"取数包": S("取数包"), "店长意见": S("店长意见")}
    节点 = [
        {"id": "start", "type": "start", "name": "选报告期", "layout": {"x": 40, "y": 160},
         "config": {"input_schema": {"type": "object", "properties": {
             "kind": {"type": "string", "enum": ["日", "周", "月"], "title": "报告种类", "description": "日 / 周 / 月"},
             "date": {"type": "string", "title": "那一期里的任意一天", "description": "不填就是上一个完整的那一期"}},
             "required": ["kind"], "additionalProperties": False}}},
        取("fetch0", 200),
        {"id": "rounds", "type": "loop", "name": "写到店长通过为止", "layout": {"x": 360, "y": 160},
         "config": {"max_iterations": 4,
                    "condition": {"op": "equals", "left": S("还要写"), "right": 常(True)},
                    "loop_state": {"还要写": {"initial": True, "update": 引("本轮", "/本轮/还要写")},
                                   "取数包": {"initial": 引("fetch0", "/数据"), "update": 引("refetch", "/数据")},
                                   "指纹": {"initial": 引("fetch0", "/指纹"), "update": 引("refetch", "/指纹")},
                                   "店长意见": {"initial": "", "update": 引("本轮", "/本轮/店长意见")},
                                   "结果": {"initial": "", "update": 引("本轮", "/本轮/结果")}}}},
        {**写节点, "container": "rounds"},
        {**核("review", "write", 680, 160), "container": "rounds"},
        {**批了吗("ok", "review", 840, 160), "container": "rounds"},
        {**取("refetch", 1000), "container": "rounds", "name": "存之前再取一次数"},
        {"id": "same", "type": "condition", "name": "数据变了没有", "container": "rounds", "layout": {"x": 1160, "y": 160},
         "config": {"branches": [{"key": "same", "when": {"op": "equals", "left": 引("refetch", "/指纹"),
                                  "right": S("指纹")}}], "else_policy": "fail"}},
        {**存("save", "review", 1320, 60), "container": "rounds"},
        本轮("saved", "存好了,不再写", False, 结果=引("save", "/结果"), x=1480, y=60),
        本轮("changed", "数据变了,用新数再写", True,
             意见=常("核对期间数据变了 —— 用新数据重写,上一版店长已经看过"), x=1320, y=260),
        本轮("rejected", "店长退回,带着理由再写", True, 意见=引("review", "/理由"), x=1000, y=320),
        {"id": "本轮", "type": "merge", "name": "这一轮的结论", "container": "rounds", "layout": {"x": 1640, "y": 160},
         "config": {"candidates": [引("saved", "/"), 引("changed", "/"), 引("rejected", "/")], "output_field": "本轮"}},
        {"id": "finish", "type": "end", "name": "返回结果", "layout": {"x": 1800, "y": 160},
         "config": {"output_schema": 结果Schema, "bindings": {"结果": 引("rounds", "/结果")}}},
    ]
    边 = [{"source": a, "target": b, "port": "success"} for a, b in (
        ("start", "fetch0"), ("fetch0", "rounds"), ("write", "review"), ("review", "ok"), ("refetch", "same"),
        ("save", "saved"), ("saved", "本轮"), ("changed", "本轮"), ("rejected", "本轮"))]
    分 = lambda a, b, k: {"source": a, "target": b, "port": "branch", "branch_key": k}
    边 += [{"source": "rounds", "target": "write", "port": "loop_body"},
          {"source": "rounds", "target": "finish", "port": "loop_exit"},
          分("ok", "refetch", "approve"), 分("ok", "rejected", "else"),
          分("same", "save", "same"), 分("same", "changed", "else")]
    return {"definition_schema_version": "1", "kind": "workflow",
            "input_schema": 节点[0]["config"]["input_schema"], "output_schema": 结果Schema,
            "nodes": 节点, "edges": 边}


def _订单风险(桥):
    """**订单 → 交付风险 → 处理与复查**(六条第三条,10-25)。用户拍「全用规则分档,模型只写建议」:
    档由澜绣桥那一侧的规则判(knowledge/delivery_risk.py),模型只组织建议;店长核对时填跟踪负责人和截止时间
    (方案文档「不根据模型猜测派单人选与约定时间」);派之前再取一次比指纹 —— 核对期间订单变了就不派,请店长重新发起
    (方案「核查期间订单状态变化:审核前重新核验,变化明显时请店长重新查看」)。首版不自动复查、不改交期。"""
    def 引(n, p):
        return {"source": "node", "node_id": n, "pointer": p}
    串 = {"type": "string"}
    结果Schema = {"type": "object", "properties": {"结果": 串}, "required": ["结果"], "additionalProperties": False}
    建议Schema = {"type": "object", "properties": {"建议": 串, "需要核实": {"type": "array", "items": 串}},
                 "required": ["建议", "需要核实"], "additionalProperties": False}
    def 取(id_, x, y):
        return {"id": id_, "type": "tool", "name": "取这一单的交付风险", "layout": {"x": x, "y": y},
                "config": {"tool_version_id": 桥.get("订单交付风险"),
                           "bindings": {"order_id": {"source": "input", "pointer": "/order_id"}}}}
    def 记(id_, 名, 来, 尾, x, y):
        return {"id": id_, "type": "transform", "name": 名, "layout": {"x": x, "y": y},
                "config": {"operations": [{"op": "concat", "parts": [来, {"source": "constant", "value": 尾}],
                                           "into": "结果"}], "output_schema": 结果Schema}}
    def 判(id_, 名, when, x, y):
        return {"id": id_, "type": "condition", "name": 名, "layout": {"x": x, "y": y},
                "config": {"branches": [{"key": "yes", "when": when}], "else_policy": "fail"}}
    节点 = [
        {"id": "start", "type": "start", "name": "选订单", "layout": {"x": 40, "y": 160},
         "config": {"input_schema": {"type": "object", "properties": {
             "order_id": {"type": "string", "minLength": 1, "title": "订单号"}},
             "required": ["order_id"], "additionalProperties": False}}},
        取("fetch1", 200, 160),
        判("track", "要跟踪吗", {"op": "equals", "left": 引("fetch1", "/数据/要跟踪吗"),
                              "right": {"source": "constant", "value": True}}, 360, 160),
        记("no_track", "不派(档不用跟踪)", 引("fetch1", "/结果"), " —— 这一档不派跟踪任务", 520, 300),
        {"id": "advise", "type": "llm", "name": "写处理建议", "layout": {"x": 520, "y": 80},
         "config": {"output_schema": 建议Schema, "prompt_version_id": 桥.get("处理要求"),
                    "bindings": {"取数包": 引("fetch1", "/数据")}}},
        {"id": "review", "type": "human", "name": "店长决定", "layout": {"x": 680, "y": 80},
         "config": {"request_kind": "核对", "candidate_roles": ["approver", "admin"],
                    "allowed_fields": ["定稿", "跟踪负责人", "跟踪截止"],
                    "expires_at_policy": {"小时": 48, "到期": "fail"},
                    "payload_binding": {"摘要": 引("advise", "/建议"), "待确认项": 引("advise", "/需要核实"),
                                        "风险": 引("fetch1", "/数据/风险"), "订单": {"source": "input", "pointer": "/order_id"}}}},
        判("ok", "店长确认了吗", {"op": "equals", "left": 引("review", "/决定"),
                               "right": {"source": "constant", "value": "approve"}}, 840, 80),
        {"id": "rejected", "type": "transform", "name": "记下店长的理由(误报 / 退回)", "layout": {"x": 1000, "y": 300},
         "config": {"operations": [{"op": "to_string", "from": 引("review", "/理由"), "into": "结果"}],
                    "output_schema": 结果Schema}},
        取("fetch2", 1000, 80),
        判("same", "核对期间订单变了没有", {"op": "equals", "left": 引("fetch1", "/指纹"), "right": 引("fetch2", "/指纹")}, 1160, 80),
        记("changed", "不派(核对期间变了)", 引("fetch2", "/结果"), " —— 店长核对期间这一单的情况变了,没派;请重新发起一次看最新的", 1320, 220),
        _两项都填了吗("who", "负责人和截止都填了吗", 引("review", "/跟踪负责人"), 引("review", "/跟踪截止"), 1320, 80),
        记("no_who", "不派(没填负责人)", 引("fetch1", "/结果"), " —— 店长没填跟踪负责人,没派", 1480, 220),
        记("no_when", "不派(没填截止)", 引("fetch1", "/结果"), " —— 店长没填跟踪截止时间,没派", 1640, 220),
        {"id": "task", "type": "tool", "name": "派订单跟踪", "layout": {"x": 1640, "y": 0},
         "config": {"tool_version_id": 桥.get("assign_task"),
                    "bindings": {"type": {"source": "constant", "value": "订单跟踪"},
                                 "assignee": 引("review", "/跟踪负责人"), "note": 引("review", "/定稿"),
                                 "end": 引("review", "/跟踪截止"),
                                 "ref_id": {"source": "input", "pointer": "/order_id"}}}},
        记("tasked", "记下派了", 引("fetch1", "/结果"), " —— 已派订单跟踪任务", 1800, 0),
        {"id": "merge", "type": "merge", "name": "汇合", "layout": {"x": 1960, "y": 160},
         "config": {"candidates": [引("tasked", "/结果"), 引("no_track", "/结果"), 引("rejected", "/结果"),
                                   引("changed", "/结果"), 引("no_who", "/结果"), 引("no_when", "/结果")],
                    "output_field": "结果"}},
        {"id": "finish", "type": "end", "name": "返回结果", "layout": {"x": 2120, "y": 160},
         "config": {"output_schema": 结果Schema, "bindings": {"结果": 引("merge", "/结果")}}},
    ]
    边 = [{"source": a, "target": b, "port": "success"} for a, b in (
        ("start", "fetch1"), ("fetch1", "track"), ("advise", "review"), ("review", "ok"), ("fetch2", "same"),
        ("task", "tasked"), ("tasked", "merge"), ("no_track", "merge"), ("rejected", "merge"),
        ("changed", "merge"), ("no_who", "merge"), ("no_when", "merge"), ("merge", "finish"))]
    分 = lambda a, b, k: {"source": a, "target": b, "port": "branch", "branch_key": k}
    边 += [分("track", "advise", "yes"), 分("track", "no_track", "else"), 分("ok", "fetch2", "yes"),
          分("ok", "rejected", "else"), 分("same", "who", "yes"), 分("same", "changed", "else"),
          分("who", "task", "yes"), 分("who", "no_who", "no_who"), 分("who", "no_when", "else")]
    return {"definition_schema_version": "1", "kind": "workflow",
            "input_schema": 节点[0]["config"]["input_schema"], "output_schema": 结果Schema,
            "nodes": 节点, "edges": 边}


def _老客召回(桥):
    """**老客召回 → 回访名单 → 回访任务**(六条第五条,10-25)。交叉规则复用澜绣「客户召回」技能第二步(不新造口径),
    由澜绣桥的「召回名单」逐人核实(两份名单一次最多 100 个,拿两页去交叉会漏)。模型只写每人的依据和开口话术,
    **不增删人**;店长勾要派的客户号、填回访截止才派。派的那一步在澜绣逐人再核:不在名单里 / 顾问离职 /
    已有未完成回访 / 派之前已经没由头的,跳过并写明(方案文档「归属顾问已离职:转店长分配」「不重复派」)。"""
    def 引(n, p):
        return {"source": "node", "node_id": n, "pointer": p}
    串 = {"type": "string"}
    结果Schema = {"type": "object", "properties": {"结果": 串}, "required": ["结果"], "additionalProperties": False}
    话术Schema = {"type": "object", "properties": {
        "逐人": {"type": "array", "items": {"type": "object", "properties": {
            "客户号": 串, "为什么是他": 串, "为什么是现在": 串, "开口说什么": 串},
            "required": ["客户号", "为什么是他", "为什么是现在", "开口说什么"], "additionalProperties": False}},
        "摘要": 串}, "required": ["逐人", "摘要"], "additionalProperties": False}
    def 记(id_, 名, 来, 尾, x, y):
        return {"id": id_, "type": "transform", "name": 名, "layout": {"x": x, "y": y},
                "config": {"operations": [{"op": "concat", "parts": [来, {"source": "constant", "value": 尾}],
                                           "into": "结果"}], "output_schema": 结果Schema}}
    def 判(id_, 名, when, x, y):
        return {"id": id_, "type": "condition", "name": 名, "layout": {"x": x, "y": y},
                "config": {"branches": [{"key": "yes", "when": when}], "else_policy": "fail"}}
    节点 = [
        {"id": "start", "type": "start", "name": "开始", "layout": {"x": 40, "y": 160},
         "config": {"input_schema": {"type": "object", "properties": {
             "上限": {"type": "integer", "minimum": 1, "maximum": 100, "title": "最多列几个人(默认 20)"}},
             "additionalProperties": False}}},
        {"id": "fetch", "type": "tool", "name": "取召回名单(促活 × 流失逐人交叉)", "layout": {"x": 200, "y": 160},
         "config": {"tool_version_id": 桥.get("召回名单"),
                    "bindings": {"上限": {"source": "input", "pointer": "/上限"}}}},
        判("any", "有该联系的吗", {"op": "equals", "left": 引("fetch", "/数据/列出"),
                               "right": {"source": "constant", "value": 0}}, 360, 160),
        记("none", "没人可列", 引("fetch", "/结果"), " —— 这一次没有有由头的人,不硬凑名单", 520, 300),
        {"id": "write", "type": "llm", "name": "逐人写依据和话术", "layout": {"x": 520, "y": 80},
         "config": {"output_schema": 话术Schema, "prompt_version_id": 桥.get("处理要求"),
                    "bindings": {"取数包": 引("fetch", "/数据")}}},
        {"id": "review", "type": "human", "name": "店长勾选", "layout": {"x": 680, "y": 80},
         "config": {"request_kind": "核对", "candidate_roles": ["approver", "admin"],
                    "allowed_fields": ["要派的客户号", "回访截止"],
                    "expires_at_policy": {"小时": 72, "到期": "fail"},
                    "payload_binding": {"原文": 引("fetch", "/数据/名单文字"), "摘要": 引("write", "/摘要"),
                                        "逐人": 引("write", "/逐人")}}},
        判("ok", "店长通过了吗", {"op": "equals", "left": 引("review", "/决定"),
                               "right": {"source": "constant", "value": "approve"}}, 840, 80),
        {"id": "rejected", "type": "transform", "name": "记下店长的理由", "layout": {"x": 1000, "y": 300},
         "config": {"operations": [{"op": "to_string", "from": 引("review", "/理由"), "into": "结果"}],
                    "output_schema": 结果Schema}},
        _两项都填了吗("who", "勾了人、也填了截止吗", 引("review", "/要派的客户号"), 引("review", "/回访截止"), 1000, 80),
        记("no_who", "只出名单不派", 引("fetch", "/结果"), " —— 店长没勾要派的人,名单归档、没派任务", 1160, 220),
        记("no_when", "不派(没填截止)", 引("fetch", "/结果"), " —— 店长没填回访截止,没派", 1320, 220),
        {"id": "task", "type": "tool", "name": "派回访任务", "layout": {"x": 1320, "y": 0},
         "config": {"tool_version_id": 桥.get("派回访任务"),
                    "bindings": {"客户号们": 引("review", "/要派的客户号"), "截止": 引("review", "/回访截止"),
                                 "名单": 引("fetch", "/数据/名单"), "话术": 引("write", "/逐人")}}},
        记("tasked", "记下派了谁", 引("task", "/结果"), "", 1480, 0),
        {"id": "merge", "type": "merge", "name": "汇合", "layout": {"x": 1640, "y": 160},
         "config": {"candidates": [引("tasked", "/结果"), 引("none", "/结果"), 引("rejected", "/结果"),
                                   引("no_who", "/结果"), 引("no_when", "/结果")],
                    "output_field": "结果"}},
        {"id": "finish", "type": "end", "name": "返回结果", "layout": {"x": 1800, "y": 160},
         "config": {"output_schema": 结果Schema, "bindings": {"结果": 引("merge", "/结果")}}},
    ]
    边 = [{"source": a, "target": b, "port": "success"} for a, b in (
        ("start", "fetch"), ("fetch", "any"), ("write", "review"), ("review", "ok"),
        ("task", "tasked"), ("tasked", "merge"), ("none", "merge"), ("rejected", "merge"),
        ("no_who", "merge"), ("no_when", "merge"), ("merge", "finish"))]
    分 = lambda a, b, k: {"source": a, "target": b, "port": "branch", "branch_key": k}
    边 += [分("any", "none", "yes"), 分("any", "write", "else"), 分("ok", "who", "yes"), 分("ok", "rejected", "else"),
          分("who", "task", "yes"), 分("who", "no_who", "no_who"), 分("who", "no_when", "else")]
    return {"definition_schema_version": "1", "kind": "workflow",
            "input_schema": 节点[0]["config"]["input_schema"], "output_schema": 结果Schema,
            "nodes": 节点, "edges": 边}


def _库存补货(桥):
    """**库存预警 → 补货跟进**(六条第六条,10-25)。档由澜绣现成的库存预警口径判(不新造),只有
    发不出 / 断货 / 快没了才往下走;卖不动(压货)/ 够 / 已有没办完的补货跟进 → 不派,说明为什么。
    模型只写建议(补货量只给区间);店长 / 总部填负责人和截止才派;派走澜绣现成的预警派单 ——
    派的那一刻档位当场重算、同一件事没办完不重派(方案文档「补货任务不许从预警以外的入口派出」)。"""
    def 引(n, p):
        return {"source": "node", "node_id": n, "pointer": p}
    串 = {"type": "string"}
    结果Schema = {"type": "object", "properties": {"结果": 串}, "required": ["结果"], "additionalProperties": False}
    建议Schema = {"type": "object", "properties": {"建议": 串, "需要核实": {"type": "array", "items": 串}},
                 "required": ["建议", "需要核实"], "additionalProperties": False}
    def 记(id_, 名, 来, 尾, x, y):
        return {"id": id_, "type": "transform", "name": 名, "layout": {"x": x, "y": y},
                "config": {"operations": [{"op": "concat", "parts": [来, {"source": "constant", "value": 尾}],
                                           "into": "结果"}], "output_schema": 结果Schema}}
    def 判(id_, 名, when, x, y):
        return {"id": id_, "type": "condition", "name": 名, "layout": {"x": x, "y": y},
                "config": {"branches": [{"key": "yes", "when": when}], "else_policy": "fail"}}
    节点 = [
        {"id": "start", "type": "start", "name": "选 SKU", "layout": {"x": 40, "y": 160},
         "config": {"input_schema": {"type": "object", "properties": {
             "sku": {"type": "string", "minLength": 1, "title": "SKU 号(库存预警那一行)"}},
             "required": ["sku"], "additionalProperties": False}}},
        {"id": "fetch", "type": "tool", "name": "取这个 SKU 的预警", "layout": {"x": 200, "y": 160},
         "config": {"tool_version_id": 桥.get("补货预警"),
                    "bindings": {"sku": {"source": "input", "pointer": "/sku"}}}},
        判("go", "要派补货吗", {"op": "equals", "left": 引("fetch", "/数据/要派吗"),
                             "right": {"source": "constant", "value": True}}, 360, 160),
        记("no_go", "不派(档不用补 / 已有人在跟)", 引("fetch", "/结果"), "", 520, 300),
        {"id": "advise", "type": "llm", "name": "写补货建议", "layout": {"x": 520, "y": 80},
         "config": {"output_schema": 建议Schema, "prompt_version_id": 桥.get("处理要求"),
                    "bindings": {"取数包": 引("fetch", "/数据")}}},
        {"id": "review", "type": "human", "name": "店长 / 总部确认", "layout": {"x": 680, "y": 80},
         "config": {"request_kind": "核对", "candidate_roles": ["approver", "admin"],
                    "allowed_fields": ["补货负责人", "补货截止"],
                    "expires_at_policy": {"小时": 48, "到期": "fail"},
                    "payload_binding": {"原文": 引("fetch", "/结果"), "摘要": 引("advise", "/建议"),
                                        "待确认项": 引("advise", "/需要核实")}}},
        判("ok", "确认了吗", {"op": "equals", "left": 引("review", "/决定"),
                            "right": {"source": "constant", "value": "approve"}}, 840, 80),
        {"id": "rejected", "type": "transform", "name": "记下理由(误报 / 退回)", "layout": {"x": 1000, "y": 300},
         "config": {"operations": [{"op": "to_string", "from": 引("review", "/理由"), "into": "结果"}],
                    "output_schema": 结果Schema}},
        _两项都填了吗("who", "负责人和截止都填了吗", 引("review", "/补货负责人"), 引("review", "/补货截止"), 1000, 80),
        记("no_who", "不派(没填负责人)", 引("fetch", "/结果"), " —— 没填补货负责人,没派", 1160, 220),
        记("no_when", "不派(没填截止)", 引("fetch", "/结果"), " —— 没填补货截止,没派", 1320, 220),
        {"id": "task", "type": "tool", "name": "派补货跟进", "layout": {"x": 1320, "y": 0},
         "config": {"tool_version_id": 桥.get("派补货跟进"),
                    "bindings": {"sku": {"source": "input", "pointer": "/sku"}, "负责人": 引("review", "/补货负责人"),
                                 "截止": 引("review", "/补货截止"), "note": 引("advise", "/建议")}}},
        记("tasked", "记下派了", 引("task", "/结果"), "", 1480, 0),
        {"id": "merge", "type": "merge", "name": "汇合", "layout": {"x": 1640, "y": 160},
         "config": {"candidates": [引("tasked", "/结果"), 引("no_go", "/结果"), 引("rejected", "/结果"),
                                   引("no_who", "/结果"), 引("no_when", "/结果")], "output_field": "结果"}},
        {"id": "finish", "type": "end", "name": "返回结果", "layout": {"x": 1800, "y": 160},
         "config": {"output_schema": 结果Schema, "bindings": {"结果": 引("merge", "/结果")}}},
    ]
    边 = [{"source": a, "target": b, "port": "success"} for a, b in (
        ("start", "fetch"), ("fetch", "go"), ("advise", "review"), ("review", "ok"),
        ("task", "tasked"), ("tasked", "merge"), ("no_go", "merge"), ("rejected", "merge"),
        ("no_who", "merge"), ("no_when", "merge"), ("merge", "finish"))]
    分 = lambda a, b, k: {"source": a, "target": b, "port": "branch", "branch_key": k}
    边 += [分("go", "advise", "yes"), 分("go", "no_go", "else"), 分("ok", "who", "yes"), 分("ok", "rejected", "else"),
          分("who", "task", "yes"), 分("who", "no_who", "no_who"), 分("who", "no_when", "else")]
    return {"definition_schema_version": "1", "kind": "workflow",
            "input_schema": 节点[0]["config"]["input_schema"], "output_schema": 结果Schema,
            "nodes": 节点, "edges": 边}


def _差评返修(桥):
    """**差评 → 判责 → 返修处置**(六条第四条,10-25)。判责复用澜绣现成的返修判定表(knowledge/liability.py),
    模型只组织四段、不改判;店长在核对页定处置(返修 / 说明后关闭)、责任方、预估费用。
    用户 10-25 拍「停下报总部,不写」:我方出钱超过店长权限(> 1000)→ 澜绣那一侧什么都不写,结果写明要报总部;
    出钱的关闭方式(退款)要第二个人批,流程不经手钱 → 也不写。返修件回店核码等现有的闸照旧在澜绣里。"""
    def 引(n, p):
        return {"source": "node", "node_id": n, "pointer": p}
    串 = {"type": "string"}
    结果Schema = {"type": "object", "properties": {"结果": 串}, "required": ["结果"], "additionalProperties": False}
    四段Schema = {"type": "object", "properties": {"事实": 串, "判责依据": 串, "处置建议": 串,
                                                 "待确认项": {"type": "array", "items": 串}},
                 "required": ["事实", "判责依据", "处置建议", "待确认项"], "additionalProperties": False}
    def 记(id_, 名, 来, 尾, x, y):
        return {"id": id_, "type": "transform", "name": 名, "layout": {"x": x, "y": y},
                "config": {"operations": [{"op": "concat", "parts": [来, {"source": "constant", "value": 尾}],
                                           "into": "结果"}], "output_schema": 结果Schema}}
    def 判(id_, 名, when, x, y):
        return {"id": id_, "type": "condition", "name": 名, "layout": {"x": x, "y": y},
                "config": {"branches": [{"key": "yes", "when": when}], "else_policy": "fail"}}
    节点 = [
        {"id": "start", "type": "start", "name": "选差评", "layout": {"x": 40, "y": 160},
         "config": {"input_schema": {"type": "object", "properties": {
             "pkg": {"type": "string", "minLength": 1, "title": "差评的包裹号(待处理差评那一行)"}},
             "required": ["pkg"], "additionalProperties": False}}},
        {"id": "fetch", "type": "tool", "name": "取差评事实和判责建议", "layout": {"x": 200, "y": 160},
         "config": {"tool_version_id": 桥.get("差评研判"),
                    "bindings": {"pkg": {"source": "input", "pointer": "/pkg"}}}},
        判("done", "已经处理过了吗", {"op": "equals", "left": 引("fetch", "/数据/已处理"),
                                 "right": {"source": "constant", "value": True}}, 360, 160),
        记("already", "不再办(已处理过)", 引("fetch", "/结果"), " —— 这条差评已经不是待处理,没再办", 520, 300),
        {"id": "write", "type": "llm", "name": "写四段研判", "layout": {"x": 520, "y": 80},
         "config": {"output_schema": 四段Schema, "prompt_version_id": 桥.get("处理要求"),
                    "bindings": {"取数包": 引("fetch", "/数据")}}},
        {"id": "review", "type": "human", "name": "店长判定", "layout": {"x": 680, "y": 80},
         "config": {"request_kind": "核对", "candidate_roles": ["approver", "admin"],
                    "allowed_fields": ["处置", "责任方", "预估费用", "关闭方式", "说明", "顾客同意凭据"],
                    "expires_at_policy": {"小时": 72, "到期": "fail"},
                    "payload_binding": {"原文": 引("fetch", "/数据/差评/顾客说"), "摘要": 引("write", "/处置建议"),
                                        "待确认项": 引("write", "/待确认项")}}},
        判("ok", "店长通过了吗", {"op": "equals", "left": 引("review", "/决定"),
                               "right": {"source": "constant", "value": "approve"}}, 840, 80),
        {"id": "rejected", "type": "transform", "name": "记下店长的理由", "layout": {"x": 1000, "y": 300},
         "config": {"operations": [{"op": "to_string", "from": 引("review", "/理由"), "into": "结果"}],
                    "output_schema": 结果Schema}},
        判("pick", "选了处置吗", {"op": "exists", "left": 引("review", "/处置")}, 1000, 80),
        记("no_pick", "只出研判不办", 引("fetch", "/结果"), " —— 店长没选处置,研判归档、没建单没关差评", 1160, 220),
        {"id": "act", "type": "tool", "name": "差评处置", "layout": {"x": 1160, "y": 0},
         "config": {"tool_version_id": 桥.get("差评处置"),
                    "bindings": {"pkg": {"source": "input", "pointer": "/pkg"}, "店长定的": 引("review", "/")}}},
        记("acted", "记下办了什么", 引("act", "/结果"), "", 1320, 0),
        {"id": "merge", "type": "merge", "name": "汇合", "layout": {"x": 1480, "y": 160},
         "config": {"candidates": [引("acted", "/结果"), 引("already", "/结果"), 引("rejected", "/结果"),
                                   引("no_pick", "/结果")], "output_field": "结果"}},
        {"id": "finish", "type": "end", "name": "返回结果", "layout": {"x": 1640, "y": 160},
         "config": {"output_schema": 结果Schema, "bindings": {"结果": 引("merge", "/结果")}}},
    ]
    边 = [{"source": a, "target": b, "port": "success"} for a, b in (
        ("start", "fetch"), ("fetch", "done"), ("write", "review"), ("review", "ok"),
        ("act", "acted"), ("acted", "merge"), ("already", "merge"), ("rejected", "merge"),
        ("no_pick", "merge"), ("merge", "finish"))]
    分 = lambda a, b, k: {"source": a, "target": b, "port": "branch", "branch_key": k}
    边 += [分("done", "already", "yes"), 分("done", "write", "else"), 分("ok", "pick", "yes"), 分("ok", "rejected", "else"),
          分("pick", "act", "yes"), 分("pick", "no_pick", "else")]
    return {"definition_schema_version": "1", "kind": "workflow",
            "input_schema": 节点[0]["config"]["input_schema"], "output_schema": 结果Schema,
            "nodes": 节点, "edges": 边}


模板们 = ("空白", "文本处理", "音频整理", "经营报告", "经营日报草稿", "订单风险", "每周交付风险清单", "老客召回", "库存补货", "差评返修")

# ── 聊天接管(用户 2026-10-24 拍「默认关;打开时聊天站改走工作流」)──────────────────
# 能被接管的只有澜绣**自有**技能(agentsite/skills_own.py 的 OURS)—— 第三方技能没有业务写口,接管它没有意义。
# 这张表是登记,不是猜:新加一个自有技能要在这里加一行,而 tools/takeover_skills_check.py 盯着两边一致。
可接管技能 = {
    "call-notes": "通话整理", "store-report": "经营报告", "customer-recall": "客户召回",
    "rating-repair": "差评与维修研判", "deadline-rescue": "工期抢救",
    "quote": "报价", "growth-plan": "成长计划", "roster": "排班", "exchange": "换货",
    "pattern-draft": "打版",
    # 2026-11-06 用户拍「把库存巡检优化为我的技能」→ 进了 skills_own.OURS,
    # 而 tools/takeover_skills_check.py 要求两边登记一致(一边有一边没有的两种后果都不报错:
    # 这边多登记 = 拨开接管开关而聊天站永远碰不到,**看着接管了其实什么都没变**;
    # 那边多 = 这件事想接管也选不到)。这个技能是**纯只读**的,接管它只是改「谁来做」。
    "stock-patrol-lanxiu": "库存巡检",
    # 2026-11-17 用户 11-12 拍的「两个改造版转自有」(业务拍板 十一)落地:进了 skills_own.OURS,这边同步登记。都是纯只读
    "activity-review-lanxiu": "活动投入产出复盘",
    "metric-diagnostics-lanxiu": "指标异动诊断",
}
_模板技能 = {"音频整理": "call-notes", "经营报告": "store-report", "订单风险": "deadline-rescue",
            "老客召回": "customer-recall", "差评返修": "rating-repair"}


def _审计(c, me, action, target, reason=None):
    c.execute(text("""
        insert into audit_events (id, organization_id, project_id, actor, action,
            target_ref, environment, at, result, reason, created_at, created_by)
        values (:i,:o,:p,:a,:ac,cast(:t as jsonb),:e, now(), 'ok', :rs, now(), :a)
    """), {"i": _新id("aud"), "o": me.org_id, "p": me.project_id, "a": me.user_id, "ac": action,
           "t": json.dumps(target, ensure_ascii=False), "e": os.environ.get("APP_ENV", "development"),
           "rs": reason})


def _桥工具(c, project_id):
    """项目里登记过的澜绣桥工具 → {名字: 最新版本 id}(`tools/seed_bridge_tools.py` 登记)。"""
    rs = c.execute(text("""
        select td.name, (select tv.id from tool_versions tv where tv.project_id=td.project_id
                          and tv.tool_definition_id=td.id order by tv.version_no desc limit 1) vid
          from tool_definitions td
         where td.project_id=:p and td.archived_at is null
           and (td.adapter='lanxiu_bridge' or left(td.adapter, 7) = 'lanxiu-')"""),
                   {"p": project_id}).mappings().all()
    # 两种登记都认(10-24):早先专门做的 lanxiu_bridge,和从澜绣导入的业务工具(lanxiu-*);**只认桥名单里的名字**
    import 桥工具 as _桥
    return {r["name"]: r["vid"] for r in rs if r["vid"] and _桥.种类(r["name"])}


def _默认处理要求(c, project_id, key="customer_needs_extract"):
    """模板默认选上的处理要求的最新版本(seed_bridge_tools 登记):音频整理 = customer_needs_extract,
    经营报告 = store_report_write。"""
    return c.execute(text("""select id from prompt_versions where project_id=:p and key=:k
                             order by version_no desc limit 1"""), {"p": project_id, "k": key}).scalar()


_模板要求 = {"音频整理": "customer_needs_extract", "经营报告": "store_report_write", "经营日报草稿": "store_daily_draft_write", "订单风险": "order_risk_advise",
            "每周交付风险清单": "delivery_risk_list_write",
            "老客召回": "recall_script", "库存补货": "restock_advise", "差评返修": "rating_review"}


def _经营日报草稿(桥):
    """**经营日报草稿 + Markdown 导出**(用户 11-21 拍,台账第八十六条:第一个业务定时任务)。
    定时开始(每天 08:00,统计前一天)→ 取经营数据(日报取数包)→ 写报告正文(模型只归纳 / 解释,数字来自取数包)→ Markdown 导出(存成文件)→ 结束。
    **只出草稿给人看**:不存进澜绣的报告表、不确认、不派单、不发消息 —— 存和确认仍由店长在澜绣页面上做(和「经营报告」那条流程分开)。
    文档归哪个门店 = 打开定时的那个人在成员表里登记的门店(先覆盖一个授权门店,用户拍);发布到生产、在「版本与发布」页打开定时后才会按时跑。"""
    def 引(n, p):
        return {"source": "node", "node_id": n, "pointer": p}
    入 = lambda k: {"source": "input", "pointer": "/" + k}
    常 = lambda v: {"source": "constant", "value": v}
    串 = {"type": "string"}
    写Schema = {"type": "object", "properties": {"正文": 串, "待确认项": {"type": "array", "items": 串}},
               "required": ["正文", "待确认项"], "additionalProperties": False}
    开始 = {"id": "start", "type": "start", "name": "开始", "layout": {"x": 40, "y": 160},
            "config": {"start_mode": "定时", "schedule_rule": {"周期": "日", "时刻": "08:00"},
                       "input_schema": {"type": "object", "properties": {"统计起": {"type": "string", "title": "统计起", "description": "这一期从哪天起,定时自己填"},
                                                                      "统计止": {"type": "string", "title": "统计止", "description": "这一期到哪天止,定时自己填"}},
                                        "required": ["统计起", "统计止"]}}}
    取 = {"id": "fetch", "type": "tool", "name": "取经营数据", "layout": {"x": 300, "y": 160},
          "config": {"tool_version_id": 桥.get("store_report"), "bindings": {"kind": 常("日"), "date": 入("统计起")}}}
    写 = {"id": "write", "type": "llm", "name": "写报告正文", "layout": {"x": 560, "y": 160},
          "config": {"output_schema": 写Schema, "prompt_version_id": 桥.get("处理要求"), "bindings": {"取数包": 引("fetch", "/数据")}}}
    存 = {"id": "export", "type": "markdown_export", "name": "存成 Markdown", "layout": {"x": 820, "y": 160},
          "config": {"title": "经营日报", "template_version": "v1",
                     "bindings": {"正文": 引("write", "/正文"), "统计起": 入("统计起"), "统计止": 入("统计止")}}}
    结束 = {"id": "finish", "type": "end", "name": "结束", "layout": {"x": 1080, "y": 160},
            "config": {"output_schema": {"type": "object", "properties": {"文件": 串, "哈希": 串, "下载": 串, "待确认项": {"type": "array", "items": 串}},
                                         "required": ["文件"], "additionalProperties": False},
                       "bindings": {"文件": 引("export", "/file_name"), "哈希": 引("export", "/content_hash"), "下载": 引("export", "/下载"),
                                    "待确认项": 引("write", "/待确认项")}}}
    边 = [{"source": "start", "target": "fetch", "port": "success"}, {"source": "fetch", "target": "write", "port": "success"},
         {"source": "write", "target": "export", "port": "success"}, {"source": "export", "target": "finish", "port": "success"}]
    return {"definition_schema_version": "1", "kind": "workflow", "input_schema": 开始["config"]["input_schema"],
            "output_schema": 结束["config"]["output_schema"], "nodes": [开始, 取, 写, 存, 结束], "edges": 边}


def _每周交付风险清单(桥):
    """**每周交付风险清单**(用户 11-22 拍,方案《业务定时与项目定期审查及 Markdown 交付》§3.5:第二个业务定时任务)。
    定时开始(每周一 09:00)→ 取「该催工厂的单」(全店)→ 取「延期未告知的单」(全店)→ 整理成清单(模型只整理原因和建议,全部标尚未执行)→ Markdown 导出 → 结束。
    **只读、只出清单**:不催、不派、不改交期 —— 催办 / 派单由店长看了清单后在聊天站或订单风险流程里做。
    不另造「全店交付风险」桥工具:两个现成只读工具就是澜绣自己判「该催 / 延期」的规则出口,拼进一份清单正是 §3.5 要的「规则算风险 → 模型整理」。
    口径:截至本次查询的**存量**(两个工具都是现状),统计起止只用来命名文件和写进证据段。"""
    def 引(n, p):
        return {"source": "node", "node_id": n, "pointer": p}
    入 = lambda k: {"source": "input", "pointer": "/" + k}
    串 = {"type": "string"}
    写Schema = {"type": "object", "properties": {"正文": 串, "待确认项": {"type": "array", "items": 串}},
               "required": ["正文", "待确认项"], "additionalProperties": False}
    开始 = {"id": "start", "type": "start", "name": "开始", "layout": {"x": 40, "y": 160},
            "config": {"start_mode": "定时", "schedule_rule": {"周期": "周", "时刻": "09:00", "周几": [0]},
                       "input_schema": {"type": "object", "properties": {"统计起": {"type": "string", "title": "统计起", "description": "这一期从哪天起,定时自己填"},
                                                                      "统计止": {"type": "string", "title": "统计止", "description": "这一期到哪天止,定时自己填"}},
                                        "required": ["统计起", "统计止"]}}}
    催 = {"id": "chase", "type": "tool", "name": "取该催工厂的单", "layout": {"x": 280, "y": 100},
         "config": {"tool_version_id": 桥.get("factory_chase"), "bindings": {}}}
    延 = {"id": "delay", "type": "tool", "name": "取延期未告知的单", "layout": {"x": 280, "y": 240},
         "config": {"tool_version_id": 桥.get("delay_pending"), "bindings": {}}}
    写 = {"id": "write", "type": "llm", "name": "整理成清单", "layout": {"x": 540, "y": 160},
         "config": {"output_schema": 写Schema, "prompt_version_id": 桥.get("处理要求"),
                    "bindings": {"该催": 引("chase", "/数据"), "延期未告知": 引("delay", "/数据")}}}
    存 = {"id": "export", "type": "markdown_export", "name": "存成 Markdown", "layout": {"x": 800, "y": 160},
         "config": {"title": "交付风险清单", "template_version": "v1",
                    "bindings": {"正文": 引("write", "/正文"), "统计起": 入("统计起"), "统计止": 入("统计止")}}}
    结束 = {"id": "finish", "type": "end", "name": "结束", "layout": {"x": 1060, "y": 160},
          "config": {"output_schema": {"type": "object", "properties": {"文件": 串, "哈希": 串, "下载": 串, "待确认项": {"type": "array", "items": 串}},
                                       "required": ["文件"], "additionalProperties": False},
                     "bindings": {"文件": 引("export", "/file_name"), "哈希": 引("export", "/content_hash"), "下载": 引("export", "/下载"),
                                  "待确认项": 引("write", "/待确认项")}}}
    边 = [{"source": "start", "target": "chase", "port": "success"}, {"source": "chase", "target": "delay", "port": "success"},
         {"source": "delay", "target": "write", "port": "success"}, {"source": "write", "target": "export", "port": "success"},
         {"source": "export", "target": "finish", "port": "success"}]
    return {"definition_schema_version": "1", "kind": "workflow", "input_schema": 开始["config"]["input_schema"],
            "output_schema": 结束["config"]["output_schema"], "nodes": [开始, 催, 延, 写, 存, 结束], "edges": 边}


def _模板(名, 桥=None):
    """**模板只预填草稿**,不调模型、不绑生产环境(§4.2)。"""
    if 名 == "音频整理":
        return _音频整理(桥 or {})
    if 名 == "经营报告":
        return _经营报告(桥 or {})
    if 名 == "经营日报草稿":
        return _经营日报草稿(桥 or {})
    if 名 == "订单风险":
        return _订单风险(桥 or {})
    if 名 == "每周交付风险清单":
        return _每周交付风险清单(桥 or {})
    if 名 == "老客召回":
        return _老客召回(桥 or {})
    if 名 == "库存补货":
        return _库存补货(桥 or {})
    if 名 == "差评返修":
        return _差评返修(桥 or {})
    开始 = {"id": "start", "type": "start", "layout": {"x": 40, "y": 120},
            "config": {"input_schema": {"type": "object",
                                        "properties": {"article": {"type": "string",
                                                                   "minLength": 1}},
                                        "required": ["article"],
                                        "additionalProperties": False}}}
    结束 = {"id": "finish", "type": "end", "layout": {"x": 620, "y": 120},
            "config": {"output_schema": {"type": "object",
                                         "properties": {"summary": {"type": "string"}},
                                         "required": ["summary"],
                                         "additionalProperties": False},
                       "bindings": {}}}
    if 名 == "文本处理":
        中 = {"id": "summarize", "type": "llm", "name": "总结",
              "layout": {"x": 330, "y": 120},
              "config": {"output_schema": {"type": "object",
                                           "properties": {"text": {"type": "string"}},
                                           "required": ["text"],
                                           "additionalProperties": False},
                         "bindings": {"article": {"source": "input",
                                                  "pointer": "/article"}}}}
        结束["config"]["bindings"] = {"summary": {"source": "node",
                                                "node_id": "summarize",
                                                "pointer": "/text"}}
        节点 = [开始, 中, 结束]
        边 = [{"source": "start", "target": "summarize", "port": "success"},
              {"source": "summarize", "target": "finish", "port": "success"}]
    else:                                    # 空白
        节点, 边 = [开始, 结束], []
    return {"definition_schema_version": "1", "kind": "workflow",
            "input_schema": 开始["config"]["input_schema"],
            "output_schema": 结束["config"]["output_schema"],
            "nodes": 节点, "edges": 边}


# ── 列表 ───────────────────────────────────────────────────────────
def 分页信封(rs, 页, 每页):
    """页码分页(用户 10-28 拍「页码」,不用游标)。总数取查询里的 `count(*) over ()` ——
    **和这一页同一句 WHERE**,另写一句 count 就是第二份条件,改筛选时只改一边、两个数对不上也不报错
    (运行列表的总数就这么漏过筛选)。
    翻过头(这一页一条都没有)时拿不到窗口计数:第 1 页就是真的 0 条,别的页给 None ——「不知道」不写成 0。
    ⚠️ 页码的代价(拍板时说过):翻页时有人新建 / 删除,下一页会重复或漏一条。排序带 id 兜底,至少同样的数据翻出来的顺序是定的"""
    总 = int(rs[0]["全量"]) if rs else (0 if 页 == 1 else None)
    return {"next_cursor": None, "total": 总, "页": 页, "每页": 每页,
            "页数": (max(1, -(-总 // 每页)) if 总 is not None else None), "这一页几条": len(rs)}


@router.get(前缀 + "/workflows")
def 工作流列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置")),
            limit: int = Query(20, ge=1, le=100), page: int = Query(1, ge=1)):
    """**最新冻结版本和生产引用版本要同时给**(§4.1)。

    只显示一个的话,「我改完了」和「线上在跑的是这个」会被当成同一件事 ——
    而那正是这个后台要解决的痛点之一。
    """
    with 连接() as c:
        rs = c.execute(text("""
            select count(*) over () 全量, w.id, w.name, w.purpose, w.owner, w.tags, w.draft_revision,
                   w.validation_status, w.updated_at, w.takeover_skill_name,
                   coalesce(w.chat_takeover_enabled, false) chat_takeover_enabled,
                   (select max(version_no) from workflow_versions v
                     where v.project_id=w.project_id and v.workflow_id=w.id) 最新冻结,
                   (select count(*) from workflow_versions v
                     where v.project_id=w.project_id and v.workflow_id=w.id) 版本数,
                   (select jsonb_build_object('id', r.id, 'status', r.status, 'at',
                           coalesce(r.ended_at, r.updated_at, r.created_at))
                      from execution_runs r
                     where r.project_id=w.project_id and r.kind='workflow'
                       and r.definition_ref->>'id' = w.id
                     order by r.created_at desc limit 1) 最近运行
              from workflows w
             where w.project_id=:p and w.archived_at is null
             order by w.updated_at desc, w.id desc limit :n offset :o
        """), {"p": project_id, "n": limit, "o": (page - 1) * limit}).mappings().all()
        生产们 = {r["id"]: _生产版本(c, project_id, r["id"]) for r in rs}
    出 = []
    for r in rs:
        出.append({
            "id": r["id"], "名称": r["name"], "用途": r["purpose"],
            "负责人": r["owner"], "标签": r["tags"] or [],
            "草稿 revision": r["draft_revision"],
            "最新冻结版本": (f"v{r['最新冻结']}" if r["最新冻结"] else None),
            "版本数": r["版本数"],
            # 10-26 发布接上了:生产环境现在指着哪一版(聊天接管 / 定时跑的就是它);None = 还没发布到生产
            "生产引用版本": (f"v{生产们[r['id']]['版本号']}" if 生产们.get(r["id"]) else None),
            "生产引用说明": ("聊天接管和定时跑的是这一版" if 生产们.get(r["id"])
                            else "还没发布到生产 —— 聊天接管不会跑它,只在测试里能跑"),
            "校验状态": r["validation_status"] or "没校验过",
            "更新时间": r["updated_at"].isoformat() if r["updated_at"] else None,
            "对应技能": r["takeover_skill_name"],
            "对应技能中文": 可接管技能.get(r["takeover_skill_name"]),
            "聊天接管": bool(r["chat_takeover_enabled"]),
            # 列表上回答「最近跑得怎么样」(改版方案 §5.1)。没跑过就是 None,不写「—」
            "最近运行": ({"id": r["最近运行"]["id"], "状态": r["最近运行"]["status"],
                         "状态中文": ST.找("execution_run")["中文状态"].get(
                             r["最近运行"]["status"], r["最近运行"]["status"]),
                         "时间": r["最近运行"]["at"]} if r["最近运行"] else None),
        })
    return {"items": 出, **分页信封(rs, page, limit)}


_模板说明 = {
    "音频整理": ("从一通录音整理客户需求,人工核对后写成澜绣客户档案里的一条跟进;有意向、核对人填了负责人和时间就再派一条电话回电",
               ["选择录音", "取转写", "提取客户需求", "人工核对", "通过 → 写跟进 / 退回 → 记理由", "有意向且填了负责人和时间 → 派电话回电"]),
    "经营报告": ("取一期门店经营数据写成报告,店长核对后存一版;核对期间数据变了就拿新数重写、再请店长看一遍",
               ["选报告期", "取经营数据", "写报告正文", "店长核对", "保存前再取一次比指纹", "一样 → 存 / 变了 → 重写再核"]),
    "经营日报草稿": ("每天 08:00 自动取前一天的经营数据写成日报草稿,存成一份 Markdown 文件给人看;**只出草稿**,不存进澜绣的报告表、不确认、不派单、不发消息(用户 11-21 拍:第一个业务定时任务)",
                 ["定时开始(每天 08:00,统计前一天)", "取经营数据(日报取数包)", "写报告正文(数字来自取数包)", "存成 Markdown 文件", "结束(文件名 / 哈希 / 下载)"]),
    "每周交付风险清单": ("每周一 09:00 自动取全店「该催工厂的单」和「延期还没告诉顾客的单」,整理成一份交付风险清单草稿存成 Markdown 给店长看;"
                  "**只读、只出清单**,不催、不派、不改交期(用户 11-22 拍:第二个业务定时任务;口径是截至本次查询的存量)",
                  ["定时开始(每周一 09:00)", "取该催工厂的单(全店)", "取延期未告知的单(全店)", "整理成清单(原因 / 建议只标尚未执行)", "存成 Markdown 文件", "结束(文件名 / 哈希 / 下载)"]),
    "订单风险": ("选一笔订单,规则判出交付风险档(已延期 / 需关注 / 暂无已识别风险 / 无法判断),要跟踪的由店长填负责人和时间后派「订单跟踪」",
               ["选订单", "取这一单的交付风险(规则分档)", "要跟踪?", "写处理建议", "店长决定", "派之前再核一次", "派订单跟踪"]),
    "老客召回": ("促活名单和流失预警逐人交叉出一张有由头的回访名单,逐人写依据和开口话术;店长勾人、填截止后,给客户的归属顾问各派一条电话回电",
               ["取召回名单(逐人交叉)", "有该联系的?", "逐人写依据和话术", "店长勾选", "派回访任务(逐人再核,不合适的跳过并写明)"]),
    "库存补货": ("选库存预警里的一个 SKU,规则判档;要断了 / 发不出的写补货建议,店长或总部填负责人和截止后派「补货跟进」(同一件事没办完不重派)",
               ["选 SKU", "取这个 SKU 的预警(规则判档)", "要派补货?", "写补货建议", "店长 / 总部确认", "派补货跟进(现成的预警派单)"]),
    "差评返修": ("选一条待处理差评,按现成的返修判定表给判责建议,写成四段;店长定处置后建返修单或关差评 —— 我方出钱超店长权限的不写、报总部",
               ["选差评", "取事实和判责建议(判定表)", "写四段研判", "店长判定", "返修 / 说明后关闭(超权限停下报总部)"]),
    "文本处理": ("一段文字进来,模型整理一遍出去(开始 → AI 处理 → 结束)", ["输入正文", "AI 处理", "返回结果"]),
    "空白": ("只有开始和结束,自己从头搭", []),
}


# ── 场景配置向导(复审 V3 · 5.1,用户 12-02 拍「填空 → 建草稿 → 发测试」)──────────────────────────
# 运营不进画布:在一张填空表里填这几项 → 从现成模板建草稿、改掉这几处 → 校验 → 冻结 → 发测试环境(后三步前端接着调现成接口)。
# 发生产照旧走「版本与发布」页(要审核);派单照旧要店长在核对那一步批。**只开这两个**,别的模板还是进画布配。
向导们 = {
    "经营日报草稿": [
        {"键": "模型", "名": "用哪个模型", "类型": "模型", "默认": None, "说明": "项目里接好的生成模型(每个只列最新版);只接了一个就默认选它"},
        {"键": "时刻", "名": "每天几点跑", "类型": "时刻", "默认": "08:00", "说明": "统计前一天;文档归打开定时那个人登记的门店"},
        {"键": "标题", "名": "文件标题", "类型": "文字", "默认": "经营日报", "说明": "存成 Markdown 时的标题"},
    ],
    "订单风险": [
        {"键": "模型", "名": "用哪个模型", "类型": "模型", "默认": None, "说明": "项目里接好的生成模型(每个只列最新版);只接了一个就默认选它"},
        {"键": "核对时限小时", "名": "店长多久内要核对(小时)", "类型": "整数", "默认": 48, "最小": 1, "最大": 168,
         "说明": "过了时限没人核对,这一次就不派(按失败收尾)"},
        {"键": "谁能核对", "名": "谁能核对并派单", "类型": "单选", "默认": "店长和管理员", "选项": ["店长和管理员", "只有管理员"],
         "说明": "派给谁、截止哪天仍由核对的人当场填,系统不猜"},
        {"键": "任务类型", "名": "派出去的任务叫什么", "类型": "文字", "默认": "订单跟踪", "说明": "出现在被派的人的待办里"},
    ],
}
_核对角色 = {"店长和管理员": ["approver", "admin"], "只有管理员": ["admin"]}


def 向导模型们(c, project_id):
    """向导「用哪个模型」的选项:这个项目里启用的生成模型,每个连接取最新一版 → [{id, 名}]。和搭建页模型下拉同一个口径。"""
    return [{"id": r["vid"], "名": r["名"]} for r in c.execute(text("""
        select distinct on (m.id) cv.id vid, coalesce(m.display_name, m.id) 名
          from connection_versions cv join model_connections m on m.project_id=cv.project_id and m.id=cv.connection_id
         where cv.project_id=:p and m.status='active' and m.purpose='generate'
         order by m.id, cv.created_at desc"""), {"p": project_id}).mappings()]


def 向导改定义(模板名, 定义, 填空, 模型们=()):
    """纯函数:把填空写进模板定义 → (新定义, 字段错误{})。只改向导登记的那几处,别的原样;填空里多出来的键也算错(别静默丢)。
    模型们 = 向导模型们() 的 id 列表;「模型」不填时只有一个可选才默认它,有几个就要人选(不替人挑)。"""
    import copy
    import re
    项 = {x["键"]: x for x in 向导们.get(模板名, [])}
    坏 = {k: "这个向导没有这一项" for k in (填空 or {}) if k not in 项}
    值 = {}
    for k, x in 项.items():
        v = (填空 or {}).get(k, x["默认"])
        if x["类型"] == "模型":
            if v in (None, "") and len(模型们) == 1:
                v = list(模型们)[0]
            if v not in 模型们:
                坏[k] = ("这个项目还没接生成模型,先让平台管理员在「模型与连接」里接一个" if not 模型们
                        else "选一个项目里接好的模型(有几个时要人选)"); continue
        elif x["类型"] == "时刻":
            if not (isinstance(v, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v.strip())):
                坏[k] = "写成 08:00 这样(24 小时制)"; continue
            v = v.strip()
        elif x["类型"] == "整数":
            if isinstance(v, bool) or not isinstance(v, int) and not (isinstance(v, str) and v.strip().isdigit()):
                坏[k] = "要是整数"; continue
            v = int(v)
            if not x["最小"] <= v <= x["最大"]:
                坏[k] = f"在 {x['最小']}–{x['最大']} 之间"; continue
        elif x["类型"] == "单选":
            if v not in x["选项"]:
                坏[k] = f"只收 {'、'.join(x['选项'])}"; continue
        else:
            v = str(v or "").strip()
            if not v or len(v) > 40:
                坏[k] = "不能空,40 字以内"; continue
        值[k] = v
    if 坏:
        return None, 坏
    d = copy.deepcopy(定义)
    点 = {n["id"]: n for n in d["nodes"]}
    for n in d["nodes"]:
        if n["type"] == "llm":
            n["config"]["connection_version_id"] = 值["模型"]
    if 模板名 == "经营日报草稿":
        点["start"]["config"]["schedule_rule"]["时刻"] = 值["时刻"]
        点["export"]["config"]["title"] = 值["标题"]
    elif 模板名 == "订单风险":
        点["review"]["config"]["expires_at_policy"]["小时"] = 值["核对时限小时"]
        点["review"]["config"]["candidate_roles"] = list(_核对角色[值["谁能核对"]])
        点["task"]["config"]["bindings"]["type"] = {"source": "constant", "value": 值["任务类型"]}
    return d, {}


@router.get(前缀 + "/workflow-templates")
def 模板列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """新建弹窗里的模板卡片:**每张写明要哪些资源、这个项目里有没有**(改版方案 §5.1)。

    缺资源的模板照样能建(建完在「搭建」里补),但卡片上标「待配置」——
    不能标成「可直接运行」,而那正是「看着能跑、一跑就挂」的来源。"""
    with 连接() as c:
        桥 = _桥工具(c, project_id)
        模们 = 向导模型们(c, project_id)     # 12-02 向导「用哪个模型」的选项
        有模型 = bool(c.execute(text("""select 1 from connection_versions cv
                                         join model_connections m on m.project_id=cv.project_id
                                          and m.id=cv.connection_id
                                        where cv.project_id=:p and m.status='active' and m.purpose='generate' limit 1"""),
                              {"p": project_id}).first())
        有要求 = bool(_默认处理要求(c, project_id))
        有报告要求 = bool(_默认处理要求(c, project_id, "store_report_write"))
        有日报要求 = bool(_默认处理要求(c, project_id, "store_daily_draft_write"))   # 11-22:日报草稿换成六段那套,不再借经营报告的
        有清单要求 = bool(_默认处理要求(c, project_id, "delivery_risk_list_write"))
        有风险要求 = bool(_默认处理要求(c, project_id, "order_risk_advise"))
        有召回要求 = bool(_默认处理要求(c, project_id, "recall_script"))
        有补货要求 = bool(_默认处理要求(c, project_id, "restock_advise"))
        有差评要求 = bool(_默认处理要求(c, project_id, "rating_review"))
    出 = []
    for 名 in ("音频整理", "经营报告", "经营日报草稿", "订单风险", "每周交付风险清单", "老客召回", "库存补货", "差评返修", "文本处理", "空白"):   # 弹窗里第一张默认选中 —— 业务模板在前,空白在后
        说, 步 = _模板说明[名]
        要 = []
        if 名 == "音频整理":
            for 工 in ("取转写", "写跟进", "assign_task"):
                要.append({"名": f"澜绣业务动作「{ {'assign_task': '派任务'}.get(工, 工) }」", "有了吗": bool(桥.get(工)),
                          "怎么补": "平台管理员跑 管理后台/tools/seed_bridge_tools.py 登记"})
            要.append({"名": "处理要求「客户需求提取」", "有了吗": 有要求,
                      "怎么补": "同一个脚本会一起登记;也可以建完后自己选一份"})
        if 名 == "订单风险":
            for 工, 中 in (("订单交付风险", "取这一单的交付风险"), ("assign_task", "派任务")):
                要.append({"名": f"澜绣业务动作「{中}」", "有了吗": bool(桥.get(工)),
                          "怎么补": "跑 管理后台/tools/seed_bridge_tools.py 登记(派任务在正式项目里用从澜绣导入的)"})
            要.append({"名": "处理要求「订单风险建议」", "有了吗": 有风险要求,
                      "怎么补": "同一个脚本会一起登记;也可以建完后自己选一份"})
        if 名 == "每周交付风险清单":
            for 工, 中 in (("factory_chase", "该催工厂的单"), ("delay_pending", "延期未告知的单")):
                要.append({"名": f"澜绣业务动作「{中}」", "有了吗": bool(桥.get(工)),
                          "怎么补": "正式项目从澜绣导入工具时就有;演示项目跑 管理后台/tools/seed_bridge_tools.py 登记"})
            要.append({"名": "处理要求「交付风险清单撰写」", "有了吗": 有清单要求, "怎么补": "同一个脚本会一起登记;也可以建完后自己选一份"})
        if 名 == "老客召回":
            for 工, 中 in (("召回名单", "取召回名单"), ("派回访任务", "派回访任务")):
                要.append({"名": f"澜绣业务动作「{中}」", "有了吗": bool(桥.get(工)),
                          "怎么补": "跑 管理后台/tools/seed_bridge_tools.py 登记"})
            要.append({"名": "处理要求「召回话术」", "有了吗": 有召回要求,
                      "怎么补": "同一个脚本会一起登记;也可以建完后自己选一份"})
        if 名 == "差评返修":
            for 工, 中 in (("差评研判", "取差评事实和判责建议"), ("差评处置", "差评处置")):
                要.append({"名": f"澜绣业务动作「{中}」", "有了吗": bool(桥.get(工)),
                          "怎么补": "跑 管理后台/tools/seed_bridge_tools.py 登记"})
            要.append({"名": "处理要求「差评研判」", "有了吗": 有差评要求,
                      "怎么补": "同一个脚本会一起登记;也可以建完后自己选一份"})
        if 名 == "库存补货":
            for 工, 中 in (("补货预警", "取这个 SKU 的预警"), ("派补货跟进", "派补货跟进")):
                要.append({"名": f"澜绣业务动作「{中}」", "有了吗": bool(桥.get(工)),
                          "怎么补": "跑 管理后台/tools/seed_bridge_tools.py 登记"})
            要.append({"名": "处理要求「补货建议」", "有了吗": 有补货要求,
                      "怎么补": "同一个脚本会一起登记;也可以建完后自己选一份"})
        if 名 == "经营报告":
            for 工, 中 in (("store_report", "取经营数据"), ("save_report", "存报告")):
                要.append({"名": f"澜绣业务动作「{中}」", "有了吗": bool(桥.get(工)),
                          "怎么补": "正式项目从澜绣导入;别的项目跑 管理后台/tools/seed_bridge_tools.py 登记"})
            要.append({"名": "处理要求「经营报告撰写」", "有了吗": 有报告要求,
                      "怎么补": "同一个脚本会一起登记;也可以建完后自己选一份"})
        if 名 == "经营日报草稿":
            要.append({"名": "澜绣业务动作「取经营数据」", "有了吗": bool(桥.get("store_report")),
                      "怎么补": "正式项目从澜绣导入;别的项目跑 管理后台/tools/seed_bridge_tools.py 登记"})
            要.append({"名": "处理要求「经营日报草稿撰写」(六段)", "有了吗": 有日报要求, "怎么补": "同一个脚本会一起登记;也可以建完后自己选一份"})
        if 名 in ("音频整理", "经营报告", "经营日报草稿", "订单风险", "每周交付风险清单", "老客召回", "库存补货", "差评返修", "文本处理"):
            要.append({"名": "一个可用的模型", "有了吗": 有模型, "怎么补": "平台管理员在「模型与连接」里接一个"})
        出.append({"名": 名, "说明": 说, "步骤": 步, "需要的资源": 要,
                   "能直接跑吗": all(x["有了吗"] for x in 要) and 名 != "空白",
                   "向导": ([{**x, "选项": 模们} if x["类型"] == "模型" else x for x in 向导们[名]] if 名 in 向导们 else None)})
    return {"items": 出, "note": "模板只预填草稿 —— 不调模型、不绑生产环境"}


@router.get(前缀 + "/workflow-resources")
def 搭建用的资源(project_id: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """搭建页的下拉:模型 / 处理要求 / 业务动作 / 角色。**按名字和用途选,底层存确切版本**(方案 §4.3)。

    只列这个项目里的、可用的。前端隐藏不是授权 —— 运行时还会按版本再查一遍(编译时的依赖检查)。"""
    import perms as PM
    with 连接() as c:
        模 = c.execute(text("""select cv.id vid, m.display_name, m.adapter, cv.capabilities
                                from connection_versions cv
                                join model_connections m on m.project_id=cv.project_id
                                 and m.id=cv.connection_id
                               where cv.project_id=:p and m.status='active' and m.purpose='generate'
                               order by m.display_name, cv.created_at desc"""), {"p": project_id}).mappings().all()
        要 = c.execute(text("""select distinct on (v.key) v.id, v.key, v.version_no, d.messages
                                from prompt_versions v
                                left join prompt_drafts d on d.project_id=v.project_id and d.key=v.key
                               where v.project_id=:p
                               order by v.key, v.version_no desc"""), {"p": project_id}).mappings().all()
        工 = c.execute(text("""select distinct on (td.id) tv.id vid, td.name, td.purpose, td.adapter,
                                       tv.side_effect_type, tv.output_schema, tv.input_schema, tv.version_no
                                  from tool_definitions td
                                  join tool_versions tv on tv.project_id=td.project_id
                                   and tv.tool_definition_id=td.id
                                 where td.project_id=:p and td.archived_at is null and td.status='active'
                                 order by td.id, tv.version_no desc"""), {"p": project_id}).mappings().all()
        # HTTP 请求节点选的工具连接(11-16 三期 3-1):**密钥一个字都不给**(连形状也不用,面板只要选哪一条);端点白名单给出来,面板按序号选
        连 = c.execute(text("""select id, name, adapter, allowed_endpoints, status, auth
                                 from capability_connections
                                where project_id=:p and archived_at is null
                                order by name, created_at"""), {"p": project_id}).mappings().all()
        # 子工作流节点选的冻结版本(11-16 三期 3-3):本项目里每条工作流的所有冻结版本,带它要什么输入 / 返回什么(面板按它配映射、列结果)
        版们 = c.execute(text("""select v.id, v.workflow_id, v.version_no, v.input_schema, v.output_schema, w.name wname, w.archived_at
                                   from workflow_versions v join workflows w on w.project_id=v.project_id and w.id=v.workflow_id
                                  where v.project_id=:p and w.archived_at is null
                                  order by w.name, v.version_no desc"""), {"p": project_id}).mappings().all()
        import glossaries_api as _GA
        术语们 = _GA.可选术语版本(c, project_id)
        # 知识检索节点(11-20 三期 3-5 做通):资料库带「最新已就绪的索引」—— 面板选库时顺手填 index_build_id,检索只在就绪的索引上跑;
        # 检索配置版本带召回设置那几项(候选数 / 最终片段数 / 召回方式 / 上下文预算 / 精排),面板只读显示 —— 口径在版本上,改了要重建索引才可比
        库们 = c.execute(text("""select kb.id, kb.name, kb.status,
                                       (select ib.id from index_builds ib
                                         where ib.project_id=kb.project_id and ib.knowledge_base_id=kb.id and ib.status='已就绪'
                                         order by ib.updated_at desc nulls last, ib.created_at desc limit 1) 就绪索引,
                                       (select ib.retrieval_config_version_id from index_builds ib
                                         where ib.project_id=kb.project_id and ib.knowledge_base_id=kb.id and ib.status='已就绪'
                                         order by ib.updated_at desc nulls last, ib.created_at desc limit 1) 索引用的配置
                                  from knowledge_bases kb
                                 where kb.project_id=:p and kb.archived_at is null
                                 order by kb.name"""), {"p": project_id}).mappings().all()
        配置们 = c.execute(text("""select id, recall_modes, candidate_k, final_chunk_limit, context_budget_tokens, rerank, created_at
                                   from retrieval_config_versions
                                  where project_id=:p and archived_at is null
                                  order by created_at desc"""), {"p": project_id}).mappings().all()
    读写 = {"read_only": "只读", "write": "写入", "irreversible": "写入 · 不可撤"}
    能批 = {r for r in PM.角色们 if PM.判("审批工具动作", r, [])[0]}
    return {
        "模型": [{"版本id": r["vid"], "名": r["display_name"] or r["adapter"],
                  "是假的": ((r["capabilities"] or {}).get("execution_mode") == "mock"),
                  "支持的参数": (r["capabilities"] or {}).get("支持的参数") or []} for r in 模],
        "处理要求": [{"版本id": r["id"], "名": ((r["messages"] or {}).get("用途") or r["key"]),
                      "key": r["key"], "版本": r["version_no"],
                      "用途": (r["messages"] or {}).get("用途")} for r in 要],
        "工具": [{"版本id": r["vid"], "名": r["name"], "说明": r["purpose"],
                  "读写": 读写.get(r["side_effect_type"], r["side_effect_type"]),
                  "接入方式": r["adapter"], "出参": r["output_schema"] or {},
                  # 编辑器换业务动作前要摆出「新增必填 / 移除 / 类型变化」的真实差异(交互控件设计 §8.1),
                  # 所以入参和版本号也给 —— 没有入参,页面只能悄悄把旧参数原样送进新工具
                  "入参": r["input_schema"] or {}, "版本": r["version_no"]}
                 for r in sorted(工, key=lambda x: (x["adapter"] != "lanxiu_bridge", x["name"]))],
        "工具连接": [{"id": r["id"], "名": r["name"], "适配器": r["adapter"],
                    "允许的端点": list(r["allowed_endpoints"] or []), "状态": r["status"],
                    "鉴权方式": ((r["auth"] or {}).get("方式") or "无")} for r in 连],
        "工作流版本": [{"id": r["id"], "工作流id": r["workflow_id"], "名": f"{r['wname']} v{r['version_no']}", "版本": r["version_no"],
                    "入参结构": r["input_schema"] or {}, "出参结构": r["output_schema"] or {}} for r in 版们],
        "角色": [{"码": r, "中文": PM.角色中文.get(r, r), "能审批": r in 能批} for r in PM.角色们],
        # 开始节点「这条流程用哪一版术语」的下拉框(11-06 深夜补:接口早就收 glossary_version_id,页面上却选不了)
        "术语": 术语们,
        # 知识检索节点的两个下拉(11-20):没有就绪索引的库也列(标出来),选了检查配置会拦 —— 不藏,藏了人以为库不存在
        "资料库": [{"id": r["id"], "名": r["name"], "状态": r["status"], "就绪索引": r["就绪索引"],
                    "索引用的配置": r["索引用的配置"]} for r in 库们],
        "检索配置": [{"id": r["id"],
                      "名": f"候选 {r['candidate_k']} 条 · 最终 {r['final_chunk_limit']} 片 · {'+'.join(r['recall_modes'] or []) or '没配召回方式'}",
                      "候选数": r["candidate_k"], "最终片段数": r["final_chunk_limit"],
                      "召回方式": list(r["recall_modes"] or []), "上下文预算": r["context_budget_tokens"],
                      "精排": r["rerank"],   # 原样给(现在全是 None = 没配;配了是一段 JSON),面板只显示,不替它解释
                      "建于": r["created_at"].isoformat() if r["created_at"] else None} for r in 配置们],
    }


@router.patch(前缀 + "/workflows/{wid}")
async def 改工作流信息(project_id: str, wid: str, request: Request,
                 if_match: str = Header(default=None, alias="If-Match"),
                 me: 身份 = Depends(要权限("改编排草稿"))):
    """名称 / 用途 / 负责人。**不碰定义** —— 定义只走草稿那条。**要 If-Match**(工作流的 revision)。"""
    if not if_match:
        raise _错(409, "IF_MATCH_REQUIRED", "要带 If-Match",
                  "把详情里工作流的 revision 放进 If-Match 头再提交 —— 两个人同时改,后到的不许悄悄盖掉先到的")
    体 = await request.json()
    名 = (体.get("名称") or "").strip()
    if not 名:
        raise _错(422, "VALIDATION", "名称不能空", "给这条流程起个名字", field_errors={"名称": "必填"})
    技能 = 体.get("对应技能", ...)
    if 技能 is not ... and 技能 not in (None, "") and 技能 not in 可接管技能:
        raise _错(422, "VALIDATION", f"没有这个可接管的技能:{技能}", f"只收 {sorted(可接管技能)}",
                  field_errors={"对应技能": "不在可接管技能里"})
    接管 = 体.get("聊天接管", ...)
    if 接管 is not ... and not isinstance(接管, bool):
        raise _错(422, "VALIDATION", "聊天接管要 true / false", "不给就是不改", field_errors={"聊天接管": "要布尔值"})
    with 事务() as c:
        老 = c.execute(text("""select revision, takeover_skill_name, coalesce(chat_takeover_enabled, false) on_
                                from workflows where project_id=:p and id=:i for update"""),
                       {"p": project_id, "i": wid}).mappings().first()
        现 = 老["revision"] if 老 else None
        if 现 is None:
            raise _错(404, "NOT_FOUND", "没有这条工作流", "回列表重新进入")
        if str(现) != str(if_match).strip('"'):
            raise _错(409, "REVISION_CONFLICT", f"这条工作流已经被改过了(你拿到的是 {if_match},现在是 {现})",
                      "刷新看一眼别人改了什么再改 —— **不要直接覆盖**")
        新技能 = 老["takeover_skill_name"] if 技能 is ... else (技能 or None)
        新接管 = 老["on_"] if 接管 is ... else 接管
        if 新接管:
            # 打开接管的前提:**登记了对应技能 + 已经发布到生产**(10-26 改:原来是「有候选版本」,
            # 而聊天里跑最新候选版 = 生成一版就上线、没人审)。草稿、候选都不跑,只跑生产指着的那一版
            if not 新技能:
                raise _错(422, "TAKEOVER_NO_SKILL", "还没登记这条工作流对应哪个技能",
                          "先在「对应技能」里选一个,再打开聊天接管")
            if not _生产版本(c, project_id, wid):
                raise _错(422, "TAKEOVER_NO_VERSION", "这条工作流还没有发布到生产",
                          "聊天接管只跑生产环境里的那一版 —— 先在「版本与发布」里生成一版、审核后发布到生产")
            占 = c.execute(text("""select id, name from workflows where project_id=:p and id<>:i
                                    and takeover_skill_name=:s and coalesce(chat_takeover_enabled, false)"""),
                           {"p": project_id, "i": wid, "s": 新技能}).mappings().first()
            if 占:
                raise _错(409, "TAKEOVER_TAKEN", f"「{可接管技能[新技能]}」已经被「{占['name']}」接管了",
                          "同一个技能同时只能由一条工作流接管 —— 先把那一条关掉")
        r = c.execute(text("""update workflows set name=:n, purpose=:pu, owner=coalesce(:ow, owner),
                                     takeover_skill_name=:s, chat_takeover_enabled=:t,
                                     updated_at=now(), revision=revision+1
                               where project_id=:p and id=:i
                           returning name, purpose, owner, revision, takeover_skill_name, chat_takeover_enabled"""),
                      {"n": 名, "pu": 体.get("用途"), "ow": 体.get("负责人"), "p": project_id,
                       "i": wid, "s": 新技能, "t": bool(新接管)}).mappings().first()
        if bool(新接管) != bool(老["on_"]) or 新技能 != 老["takeover_skill_name"]:
            _审计(c, me, "workflow.takeover", {"workflow_id": wid, "对应技能": 新技能, "聊天接管": bool(新接管),
                                               "之前": {"对应技能": 老["takeover_skill_name"], "聊天接管": bool(老["on_"])}},
                  reason=("打开:聊天站碰到这件事改走工作流" if 新接管 else "关闭:交给 harness(技能自己做)"))
    return {"id": wid, "名称": r["name"], "用途": r["purpose"], "负责人": r["owner"], "revision": r["revision"],
            "对应技能": r["takeover_skill_name"], "聊天接管": bool(r["chat_takeover_enabled"])}


# ── 工作流接进发布(10-26,方案 §8.4,用户拍「照你的建议走」)──────────────────────────
# 每条工作流对应一个流水线为「工作流」的应用(applications.workflow_id),清单钉确切的工作流版本;
# 清单 / 审核 / 环境指针 / 回滚全用应用那一套(apps_api._出清单 / _切指针),**不另写一份**。
# **聊天接管和定时只认生产环境指着的那一版** —— 原来跑「最新生成的候选版」,生成一版就等于上线、没人审。
def _应用环境快照(c, project_id, wid):
    """一次读取应用与各环境。无效清单不显示为在跑，保留未归档绑定的修订号。"""
    import release as RL
    各环境 = {e: {"revision": None} for e in RL.环境们}
    rows = c.execute(text("""
        with target as (
            select id, project_id, workflow_id from applications
             where project_id=:p and workflow_id=:w and archived_at is null
             order by id limit 1
        )
        select a.id as aid, b.id as bid, b.environment, b.revision, m.id as rid, v.id as vid, v.version_no
          from target a
          left join environment_bindings b on b.project_id=a.project_id and b.application_id=a.id
               and b.archived_at is null and b.environment=any(:envs)
          left join workflows w on w.project_id=a.project_id and w.id=a.workflow_id and w.archived_at is null
          left join release_manifests m on m.project_id=a.project_id and m.application_id=a.id
               and m.id=b.release_manifest_id and m.archived_at is null
          left join workflow_versions v on v.project_id=a.project_id and v.workflow_id=w.id
               and v.id=m.workflow_version_id and v.archived_at is null
    """), {"p": project_id, "w": wid, "envs": list(RL.环境们)}).mappings()
    aid = None
    for row in rows:
        aid = row["aid"]
        if row["environment"] not in 各环境:
            continue
        entry = 各环境[row["environment"]]
        entry["revision"] = row["revision"]
        entry["绑定id"] = row["bid"]
        if row["vid"] is not None:
            entry.update({"应用id": aid, "清单id": row["rid"], "版本id": row["vid"], "版本号": row["version_no"]})
    return aid, 各环境


def _生产版本(c, project_id, wid, 环境="production"):
    """这条工作流在某个环境现在跑的是哪一版 → {版本id, 版本号, 清单id, 应用id} 或 None(还没发布到这个环境)。"""
    r = c.execute(text("""select a.id 应用id, m.id 清单id, v.id 版本id, v.version_no 版本号
                            from applications a
                            join workflows w on w.project_id=a.project_id and w.id=a.workflow_id and w.archived_at is null
                            join environment_bindings b on b.project_id=a.project_id and b.application_id=a.id
                                                       and b.environment=:e
                            join release_manifests m on m.project_id=b.project_id and m.id=b.release_manifest_id
                                 and m.application_id=a.id and b.archived_at is null and m.archived_at is null
                            join workflow_versions v on v.project_id=m.project_id and v.id=m.workflow_version_id
                                 and v.workflow_id=a.workflow_id and v.archived_at is null
                           where a.project_id=:p and a.workflow_id=:w and a.archived_at is null"""),
                  {"p": project_id, "w": wid, "e": 环境}).mappings().first()
    return dict(r) if r else None


def _工作流应用(c, project_id, wid, me=None, 名=None):
    """这条工作流对应的应用 id;没有且给了 me 就建一个(连同空候选)。"""
    aid = c.execute(text("select id from applications where project_id=:p and workflow_id=:w and archived_at is null"),
                    {"p": project_id, "w": wid}).scalar()
    if aid or me is None:
        return aid
    aid, org = _新id("app"), me.org_id
    c.execute(text("""insert into applications (id, organization_id, project_id, name, pipeline_type, workflow_id,
                          created_at, created_by, updated_at, revision)
                      values (:i,:o,:p,:n,'workflow',:w, now(), :by, now(), 1)"""),
              {"i": aid, "o": org, "p": project_id, "n": 名 or wid, "w": wid, "by": me.user_id})
    c.execute(text("""insert into application_drafts (id, organization_id, project_id, application_id, definition,
                          created_at, created_by, updated_at, revision)
                      values (:i,:o,:p,:a, cast('{}' as jsonb), now(), :by, now(), 1)"""),
              {"i": _新id("appd"), "o": org, "p": project_id, "a": aid, "by": me.user_id})
    _审计(c, me, "application.create", {"application_id": aid, "工作流": wid, "来源": "工作流发布"})
    return aid


@router.get(前缀 + "/workflows/{wid}/releases")
def 工作流发布状态(project_id: str, wid: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """每个环境现在跑的是哪一版 + 每一版出过的清单和审核情况(给「版本与发布」页)。"""
    import release as RL
    with 连接() as c:
        aid, 环境们 = _应用环境快照(c, project_id, wid)
        import release_channels as RC
        版本 = {x["id"]: x for x in c.execute(text("""
            select v.id, v.nodes, v.logical_hash from workflow_versions v
              join workflows w on w.project_id=v.project_id and w.id=v.workflow_id
             where v.project_id=:p and v.workflow_id=:w and v.archived_at is null and w.archived_at is null
            """), {"p": project_id, "w": wid}).mappings()}
        冻结 = {k: x["nodes"] for k, x in 版本.items()}
        步骤 = [n for nodes in 冻结.values() for n in (nodes or [])]
        绑定 = _代理绑定(c, project_id, _代理引用(步骤))
        清单们 = [dict(r) for r in c.execute(text("""select m.id, m.workflow_version_id, m.approval, m.content_hash, m.created_at, m.archived_at, m.connection_version_id
                                                  from release_manifests m where m.project_id=:p and m.application_id=:a
                                                 order by (m.archived_at is null) desc, m.created_at desc, m.id desc"""), {"p": project_id, "a": aid}).mappings()] if aid else []
        清单连接 = {m["connection_version_id"] for m in 清单们 if m["connection_version_id"]}
        快照 = _列表连接资料(c, project_id, 清单连接 | set(_用的连接(步骤)) | {v for v in 绑定.values() if v})
        类型 = 快照["类型"]
        通道 = {vid: RC.summary(nodes, 绑定, 类型) for vid, nodes in 冻结.items()}
        import apps_api as AP
        各版, 待核, 资料 = {}, {}, {}
        for m in 清单们:
            vid = m["workflow_version_id"]
            if not vid or vid in 各版:
                continue
            审 = AP._审核体(m["approval"]) or {}
            有效, 原因 = RL.审核还算数吗(审核=审, 清单内容哈希=m["content_hash"] or "")
            # 已归档的清单只作提示，不能审核或作为发布依据。
            归档 = m["archived_at"] is not None
            可发 = False
            if 归档:
                _, 问题 = AP._检查清单(c, project_id, m, RL.生产环境)
                原因 = "；".join(问题)
            else:
                待核[vid] = m
                if vid in 版本 and 冻结[vid] is not None:
                    nodes = 冻结[vid]
                    连接们 = set(_用的连接(nodes)) | {绑定[k] for k in _代理引用(nodes) if 绑定.get(k)}
                    资料[vid] = {"节点": nodes, "哈希": 版本[vid]["logical_hash"],
                                 "连接": sorted(连接们), "清单连接": m["connection_version_id"]}
            各版[vid] = {"清单id": m["id"], "审核": 审.get("结论"), "审核人": 审.get("审核人"),
                         "已归档": 归档, "审核有效": 有效 and not 归档,
                         "生产能发吗": 可发, "为什么不能": 原因}
        _补齐发布资料(c, project_id, wid, 资料, 快照)
        历史资料 = {"节点": None, "探测": 快照["探测"]}
        for vid, m in 待核.items():
            # 归档或不属于此工作流的版本，不沿用其他版本的运行或连接。
            if vid not in 资料:
                _, 问题 = AP._检查清单(c, project_id, m, RL.生产环境, 列表资料=历史资料)
            else:
                _, 问题 = AP._检查清单(c, project_id, m, RL.生产环境, 列表资料=资料[vid])
            各版[vid].update({"生产能发吗": not 问题, "为什么不能": "；".join(问题)})
    return {"应用id": aid, "各环境": 环境们, "各版本": 各版, "模型通道": 通道,
            "环境中文": {"test": "测试", "staging": "预发", "production": "生产"},
            "note": "聊天接管和定时只跑「生产」指着的那一版;测试 / 预发直接切,生产要审核过才能切"}


@router.post(前缀 + "/workflows/{wid}/releases", status_code=202)
async def 发布工作流(project_id: str, wid: str, request: Request,
                idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
                me: 身份 = Depends(要权限("生产审核/发布/回滚"))):
    """把第几版发到某个环境:`{版本id, 环境, 环境revision, 绑定id（已有绑定时必填）}`。一步办完:建应用(第一次)→ 候选钉这一版 → 出清单 → 切指针。
    **生产要先审核过这份清单**(POST /releases/{清单id}/reviews,审核人是有生产审核权的人);没审过 → 422,带上清单id 去审。"""
    import apps_api as AP
    import release as RL
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key", "发布是对外的动作,超时重发是常态")
    体 = await request.json()
    vid, 环境 = (体.get("版本id") or "").strip(), (体.get("环境") or "").strip()
    if 环境 not in RL.环境们:
        raise _错(422, "VALIDATION", "环境只收 测试 / 预发 / 生产", "选一个环境", field_errors={"环境": "test / staging / production"})
    预期 = 体.get("环境revision")
    绑定id = 体.get("绑定id")
    AP._要求环境条件(预期, 绑定id)
    with 事务() as c:
        w = c.execute(text("select id, name from workflows where project_id=:p and id=:w and archived_at is null for no key update"),
                      {"p": project_id, "w": wid}).mappings().first()
        if not w:
            raise _错(404, "NOT_FOUND", "没有这条工作流", "回列表重新进入")
        if not c.execute(text("select 1 from workflow_versions where project_id=:p and id=:v and workflow_id=:w"),
                         {"p": project_id, "v": vid, "w": wid}).first():
            raise _错(422, "VALIDATION", "这一版不是这条工作流的,或者不存在", "在「版本与发布」里选这条工作流自己的版本",
                      field_errors={"版本id": "不属于这条工作流"})
        aid = _工作流应用(c, project_id, wid, me, w["name"])
        候选 = {"d": json.dumps({"workflow_version_id": vid}), "p": project_id, "a": aid}
        # 同一候选重复申请不改变修订。即使内容相同也要锁住，确保出清单用的是所选版本。
        相同 = c.execute(text("""select definition = cast(:d as jsonb) from application_drafts
                               where project_id=:p and application_id=:a for update"""), 候选).first()
        if not 相同:
            raise _错(409, "REVISION_CONFLICT", "工作流候选已不存在", "请刷新并核实工作流的应用候选")
        if not 相同[0]:
            c.execute(text("""update application_drafts set definition=cast(:d as jsonb), revision=revision+1, updated_at=now()
                              where project_id=:p and application_id=:a"""), 候选)
        单 = AP._出清单(c, project_id, aid, me)
        拦了, 从 = AP._切指针(c, project_id, 单["id"], 环境, me, 预期, 绑定id)
        if 拦了:
            # 缺审核也会保存候选，必须在事务提交前验证所见环境。保持先清单再应用的锁顺序。
            # 旧确认抛出 409，整笔事务回退。当前确认保留清单，事务外返回 422 供送审。
            AP._锁定环境指针(c, project_id, aid, 环境, 预期, 绑定id)
        跑通模式 = 这一版跑通的模式(c, project_id, vid)
        定时停了 = None
        if not 拦了 and 环境 == "production":
            # 11-21(复审 P1-04,用户拍):发到生产的这一版不是定时开头,而定时开着 → 当场停用并说清;不等到点才被扫描拦
            s = c.execute(text("select * from workflow_schedules where project_id=:p and workflow_id=:w and schedule_enabled for update"),
                          {"p": project_id, "w": wid}).mappings().first()
            if s and not _生产开始规则(c, project_id, _生产版本(c, project_id, wid)):
                号 = c.execute(text("select version_no from workflow_versions where project_id=:p and id=:v"), {"p": project_id, "v": vid}).scalar()
                _停定时(c, s, f"发布到生产的第 {号} 版不是定时开头 —— 定时已停用;要定时跑,把开始方式改回定时触发器、发布后重新打开")
                定时停了 = "这一版不是定时开头,原来开着的定时已停用(到「版本与发布」页能看到为什么)"
    if 拦了:
        raise _错(422, "CANNOT_DEPLOY", "这一版还不能发到" + {"test": "测试", "staging": "预发", "production": "生产"}[环境],
                  "生产要先有人审核这份清单、这一版要整条跑通过一次;按下面每一条处理", field_errors={"闸": 拦了, "清单id": 单["id"]})
    return {"环境": 环境, "清单id": 单["id"], "版本id": vid, "从": 从,
            "跑通模式": 跑通模式, **({"定时": 定时停了} if 定时停了 else {}),
            "note": "已切换。" + (("聊天接管和定时从现在起跑这一版" if not 定时停了 else 定时停了) if 环境 == "production" else "只影响这个环境,生产不变")}


@router.get(前缀 + "/chat-takeovers")
def 聊天接管清单(project_id: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """给澜绣聊天站问的:**现在哪些技能被工作流接管了**,各发起哪条工作流的哪一版。

    没在清单里的技能 = 交给 harness(聊天站照常用技能做)。版本取**生产环境指着的那一版**(10-26);
    开着接管但生产还没发布过的,不列 —— 聊天站照常用技能做,不跑没审过的版本。"""
    with 连接() as c:
        rs = c.execute(text("""
            select w.id, w.name, w.takeover_skill_name
              from workflows w
             where w.project_id=:p and coalesce(w.chat_takeover_enabled, false) and w.archived_at is null"""),
                       {"p": project_id}).mappings().all()
        生产 = {r["id"]: _生产版本(c, project_id, r["id"]) for r in rs}
        必填 = {}
        for wid, g in 生产.items():
            if g:
                v = c.execute(text("select * from workflow_versions where project_id=:p and id=:i"),
                              {"p": project_id, "i": g["版本id"]}).mappings().first()
                必填[wid] = _开始必填(_版本定义(v)) if v else []
    return {"items": [{"技能": r["takeover_skill_name"], "技能中文": 可接管技能.get(r["takeover_skill_name"]),
                       "workflow_id": r["id"], "名称": r["name"], "版本id": 生产[r["id"]]["版本id"],
                       "版本": f"v{生产[r['id']]['版本号']}", "必填": 必填.get(r["id"], [])}
                      for r in rs if 生产[r["id"]]],
            "note": "不在清单里的技能 = 交给 harness(聊天站照常用技能做)。默认一条都没有"}


@router.get(前缀 + "/staff-bindings")
def 账号绑定清单(project_id: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """管理后台账号 ↔ 澜绣员工(工号),一对一(用户 10-24 拍)。"""
    with 连接() as c:
        rs = c.execute(text("""select id, user_id, lanxiu_staff_code, note, revision, updated_at
                                 from staff_bindings where project_id=:p and archived_at is null
                                order by user_id"""), {"p": project_id}).mappings().all()
    return {"items": [{"id": r["id"], "账号": r["user_id"], "澜绣工号": r["lanxiu_staff_code"],
                       "备注": r["note"], "revision": r["revision"]} for r in rs]}


@router.put(前缀 + "/staff-bindings/{user_id}")
async def 绑定账号(project_id: str, user_id: str, request: Request,
               me: 身份 = Depends(要权限("配置密钥与预算"))):
    """绑定 / 改绑。**谁能绑 = 谁能决定「这个账号以哪个澜绣员工的身份办事」**,
    和管凭证是同一件事,所以用「配置密钥与预算」,不给编辑者。"""
    体 = await request.json()
    工号 = str(体.get("澜绣工号") or "").strip()
    if not 工号:
        raise _错(422, "VALIDATION", "澜绣工号不能空", "填这个人在澜绣的员工工号",
                  field_errors={"澜绣工号": "必填"})
    with 事务() as c:
        成员 = c.execute(text("""select 1 from memberships where user_id=:u and status='active'
                                  and (project_id=:p or project_id is null) limit 1"""),
                         {"u": user_id, "p": project_id}).first()
        if not 成员:
            raise _错(404, "NOT_FOUND", "这个项目里没有这个账号", "先在「成员与权限」里加他")
        占 = c.execute(text("""select user_id from staff_bindings where project_id=:p
                                and lanxiu_staff_code=:g and user_id<>:u and archived_at is null"""),
                       {"p": project_id, "g": 工号, "u": user_id}).first()
        if 占:
            raise _错(409, "STAFF_TAKEN", f"澜绣工号 {工号} 已经绑给了 {占[0]}",
                      "一对一:先解绑那个账号,再绑这里 —— 两个账号共用一个员工,台账上就说不清是谁做的")
        老 = c.execute(text("""select id, lanxiu_staff_code from staff_bindings
                                where project_id=:p and user_id=:u"""),
                       {"p": project_id, "u": user_id}).mappings().first()
        if 老:
            c.execute(text("""update staff_bindings set lanxiu_staff_code=:g, note=:n, archived_at=null,
                                  updated_at=now(), revision=coalesce(revision,0)+1
                               where project_id=:p and id=:i"""),
                      {"g": 工号, "n": 体.get("备注"), "p": project_id, "i": 老["id"]})
        else:
            c.execute(text("""insert into staff_bindings (id, organization_id, project_id, user_id,
                                  lanxiu_staff_code, note, created_at, created_by, updated_at, revision)
                               values (:i,:o,:p,:u,:g,:n, now(), :by, now(), 1)"""),
                      {"i": _新id("sb"), "o": me.org_id, "p": project_id, "u": user_id, "g": 工号,
                       "n": 体.get("备注"), "by": me.user_id})
        _审计(c, me, "staff_binding.set", {"账号": user_id, "澜绣工号": 工号,
                                           "原来": 老["lanxiu_staff_code"] if 老 else None})
    return {"账号": user_id, "澜绣工号": 工号}


@router.delete(前缀 + "/staff-bindings/{user_id}")
def 解绑账号(project_id: str, user_id: str, me: 身份 = Depends(要权限("配置密钥与预算"))):
    with 事务() as c:
        老 = c.execute(text("""update staff_bindings set archived_at=now(), updated_at=now(),
                                  revision=coalesce(revision,0)+1
                                where project_id=:p and user_id=:u and archived_at is null
                            returning lanxiu_staff_code"""), {"p": project_id, "u": user_id}).first()
        if not 老:
            raise _错(404, "NOT_FOUND", "这个账号没有绑定", "回绑定列表看一眼")
        _审计(c, me, "staff_binding.unset", {"账号": user_id, "澜绣工号": 老[0]})
    return {"账号": user_id, "解绑": 老[0]}


@router.post(前缀 + "/chat-takeovers/{skill}/runs", status_code=202)
async def 聊天发起接管(project_id: str, skill: str, request: Request,
                 idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
                 me: 身份 = Depends(要权限("运行编排测试"))):
    """澜绣聊天站碰到一件被接管的事 → 来这里发起(用户 10-24 拍「打开时聊天站改走工作流」)。

    两件事**只在这里判**,聊天站不判第二份:
      · 这个技能**现在真开着接管**吗 —— 聊天站手里的清单可能是几十秒前的,关掉之后不许再发起
      · 澜绣工号绑的是哪个管理后台账号 —— **以那个人的身份**发起(运行的发起人、核对页、审计都记他);
        没绑定就不发起,不拿调用方(服务账号)顶替"""
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key",
                  "聊天站按「会话 + 这一次工具调用」生成 —— 模型重试同一次调用不会发起第二条")
    体 = await request.json()
    工号 = str(体.get("澜绣工号") or "").strip()
    输入 = 体.get("输入") or {}
    with 事务() as c:
        w = c.execute(text("""select w.id, w.name from workflows w
                               where w.project_id=:p and w.takeover_skill_name=:s
                                 and coalesce(w.chat_takeover_enabled, false) and w.archived_at is null"""),
                      {"p": project_id, "s": skill}).mappings().first()
        生产 = _生产版本(c, project_id, w["id"]) if w else None
        if not w or not 生产:
            # 没开接管,或开着但**生产还没发布过** —— 都交还给技能(聊天站认这个码:交还 + 重拉清单)。
            # 不跑最新候选版:那等于生成一版就上线、没人审(10-26)
            raise _错(409, "TAKEOVER_OFF", f"技能「{skill}」现在没有被工作流接管"
                      + ("(那条工作流还没发布到生产)" if w else ""),
                      "交给 harness:聊天站照常用技能做")
        w = dict(w, vid=生产["版本id"], 清单id=生产["清单id"])
        绑 = c.execute(text("""select user_id from staff_bindings where project_id=:p
                                and lanxiu_staff_code=:g and archived_at is null"""),
                       {"p": project_id, "g": 工号}).first()
        if not 绑:
            raise _错(409, "NOT_BOUND", f"澜绣工号「{工号 or '?'}」没有绑定管理后台账号",
                      "请管理员在「账号绑定」里绑上 —— 没绑定不发起,不拿服务账号顶替")
        本人 = _成员身份(c, project_id, 绑[0])
        if not 本人:
            raise _错(409, "NOT_BOUND", f"绑定的账号 {绑[0]} 在这个项目里已经没有成员记录", "请管理员改绑")
        能, 为什么 = 本人.能("运行编排测试")
        if not 能:
            raise _错(403, "FORBIDDEN", f"绑定的账号 {本人.user_id} 没有发起运行的权限", 为什么 or "")
        v = c.execute(text("select * from workflow_versions where project_id=:p and id=:i"),
                      {"p": project_id, "i": w["vid"]}).mappings().first()
        定义 = _版本定义(v)
        # 必填项在这里先判,**不建运行**(11-18 夜跑:缺项的运行建出来、跑到开始节点才失败,
        # 一晚留下 32 条失败运行;聊天站只看到「已发起」,用户以为在办)。
        缺 = [x for x in _开始必填(定义) if not str((输入 or {}).get(x["名"]) or "").strip()]
        if 缺:
            raise _错(422, "TAKEOVER_INPUT_MISSING",
                      f"工作流「{w['name']}」要的这几项没给:"
                      + "、".join(f"{x['名']}({x['叫']}{', ' + x['说明'] if x['说明'] else ''})" for x in 缺),
                      "先查清这几项再发起(比如先用工具认出客户号);这次没有建运行")
        来源 = {"kind": "workflow_version", "id": w["id"], "version_id": w["vid"],
                "version_no": v["version_no"], "环境": "production", "清单id": w["清单id"], "发起": "聊天接管", "技能": skill,
                "澜绣工号": 工号, "代发": me.user_id}
        回 = _受理运行(c, 本人, project_id, 定义, 来源, 输入, idempotency_key)
        if not 回.get("note", "").startswith("同一个幂等键"):
            _审计(c, 本人, "workflow.chat_takeover_run",
                  {"运行": 回["resource_id"], "技能": skill, "澜绣工号": 工号, "代发": me.user_id})
    回["工作流"] = w["name"]
    回["核对入口"] = f"/#/wfrun/{回['resource_id']}"
    return 回


@router.get(前缀 + "/chat-takeovers/runs/{rid}/replies")
def 聊天取回复(project_id: str, rid: str, 澜绣工号: str = "",
          me: 身份 = Depends(要权限("运行编排测试"))):
    """澜绣聊天站来问:**这条从聊天发起的运行,现在说了什么、跑到哪了**(用户 10-27 拍「发起时等一会儿 + 可追问」)。

    只回**聊天发起的、并且就是这个澜绣工号发起的**运行 —— 服务账号能调这个口,不等于聊天里任何人
    报一个运行号就能读别人那条运行的回复。对不上一律 404(不说「有这条但不是你的」)。
    回复是要说给发起人听的,所以这里给原文,不按管理后台的「查看敏感输入」授权打码。"""
    工号 = (澜绣工号 or "").strip()
    with 连接() as c:
        r = c.execute(text("""select id, status, completion_reason, definition_ref from execution_runs
                               where project_id=:p and id=:i"""), {"p": project_id, "i": rid}).mappings().first()
        来 = (r or {}).get("definition_ref") or {}
        if not r or 来.get("发起") != "聊天接管" or not 工号 or 来.get("澜绣工号") != 工号:
            raise _错(404, "NOT_FOUND", "没有这条从聊天发起的运行", "核对运行号;只能查自己从聊天发起的那几条")
        steps = c.execute(text("""select node_id, kind, status, output_ref from run_steps
                                   where project_id=:p and execution_run_id=:i"""),
                          {"p": project_id, "i": rid}).mappings().all()
        steps = _按回复先后(c, project_id, rid, steps)
    状态 = r["status"]
    return {"运行号": rid, "执行状态": 状态,
            "执行状态中文": ST.找("execution_run")["中文状态"].get(状态, 状态),
            "是终态吗": 状态 in ST.找("execution_run")["终态"],
            "在等人工核对": 状态 == "waiting_approval",
            "回复们": [x["文本"] for x in _回复们(steps)
                     if x["文本"]],
            "核对入口": f"/#/wfrun/{rid}"}


# ── 定时触发(10-26,方案 §8.5;用户拍「照你的建议走」+「现在做,验完就推」)──────────────
# 时间口径(哪天跑、统计哪一段、该补哪一期)只在 runtime/定时.py 算;这里只管存规则、核前提、照常受理。
# **发起走 `_受理运行` 那一个口**(和聊天接管、手动试运行同一套),幂等键 = 期键 —— 同一期重启、两个 worker 同时扫都只跑一次。
_定时统计字段 = ("统计起", "统计止")


def _定时规则(s):
    """库里一行 → runtime/定时.py 的规则。周几 / 几号(11-16 加的三种频率,台账第六十八条)存在 cadence_detail 里;
    老行那一列是空的 → 校验规则 给默认(周一 / 1 号),算出来和 10-26 那版一样。"""
    return {"周期": s["cadence"], "时刻": s["fire_time"], "时区": s["timezone"], **(s["cadence_detail"] or {})}


def _定时细节(规则):
    """规则里要落库的那部分(周几 / 几号);日 / 时没有 → {}。"""
    return {k: 规则[k] for k in ("周几", "几号") if k in 规则}


def _开始节点(定义):
    return next((n for n in (定义 or {}).get("nodes") or [] if isinstance(n, dict) and n.get("type") == "start"), None)


def _开始定时规则(定义):
    """这份定义的「开始」是定时触发器 → 它的规则(已规范化);是「用户输入」开头 → None。
    (11-16,台账第六十九条:一条流程要么人点、要么定时,**二选一**;频率定在开始节点上,定时表只存一份照它同步的副本)"""
    import 定时 as T
    起 = _开始节点(定义)
    c = (起 or {}).get("config") or {}
    if c.get("start_mode") != "定时":
        return None
    return T.校验规则(c.get("schedule_rule") or {})


def _生产开始规则(c, project_id, 生产):
    """生产那一版的开始节点规则;没发布 / 不是定时开头 → None。"""
    if not 生产:
        return None
    v = c.execute(text("select nodes from workflow_versions where project_id=:p and id=:i"),
                  {"p": project_id, "i": 生产["版本id"]}).mappings().first()
    return _开始定时规则({"nodes": (v or {}).get("nodes") or []})


def _定时自填(定义, 输入, 来源, 现在=None):
    """定时开头的流程被人手动 / 试运行发起时,统计起 / 止没人填 → 用「现在」模拟一期(最近该跑的那期;一期都没到就下一期),
    并在来源里记「模拟期」(规划 2-1 验收:试运行选定时触发器 → 不真等到点)。不是定时开头、或已经给了就原样返回。"""
    import 定时 as T
    from datetime import datetime, timezone
    规则 = _开始定时规则(定义)
    if not 规则 or all((输入 or {}).get(k) for k in _定时统计字段):
        return 输入
    现在 = 现在 or datetime.now(timezone.utc)
    期 = T.最近该跑的(规则, 现在) or T.下次执行(规则, 现在)
    _, 起, 止 = 期
    来源["模拟期"] = {"统计起": 起.isoformat(), "统计止": 止.isoformat(), "说法": T.说法(规则)}
    return {**(输入 or {}), "统计起": 起.isoformat(), "统计止": 止.isoformat()}


def _开始必填(定义):
    """工作流开始节点要的必填项 [{名, 叫, 说明}] —— 和 runtime/runner.py 开始节点判 INPUT_MISSING 用的是同一份
    (节点里的 input_schema 优先,顶层只当兜底)。聊天接管清单和发起口都读它(11-18:夜跑 40 条接管里 32 条
    跑到开始节点才报 INPUT_MISSING —— 聊天站从头到尾不知道要填哪几项,每次猜错都留下一条失败运行)。"""
    s = None
    for n in 定义.get("nodes") or []:
        if n.get("type") == "start":
            s = (n.get("config") or {}).get("input_schema")
            break
    s = s or 定义.get("input_schema") or {}
    props = s.get("properties") or {}
    return [{"名": k, "叫": (props.get(k) or {}).get("title") or k,
             "说明": (props.get(k) or {}).get("description") or ""} for k in s.get("required") or []]


def _版本定义(v):
    return {"definition_schema_version": v["definition_schema_version"], "kind": "workflow",
            "nodes": v["nodes"], "edges": v["edges"], "input_schema": v["input_schema"],
            "output_schema": v["output_schema"]}


def _成员身份(c, project_id, user_id):
    """某个账号在这个项目里的身份;没有成员记录就 None(聊天接管、定时都**以那个人**发起,不拿服务账号顶替)。"""
    m = c.execute(text("""select user_id, organization_id, role, special_grants, store_id from memberships
                           where user_id=:u and (project_id=:p or project_id is null) and status='active'
                           order by (project_id is null) limit 1"""),
                  {"u": user_id, "p": project_id}).mappings().first()
    return 身份(m["user_id"], m["organization_id"], project_id, m["role"], m["special_grants"] or [], store_id=m["store_id"]) if m else None


def _定时出(c, project_id, s, 现在=None):
    import 定时 as T
    from datetime import datetime, timezone
    if not s:
        return None
    规则 = T.校验规则(_定时规则(s))
    下次 = T.下次执行(规则, 现在 or datetime.now(timezone.utc)) if s["schedule_enabled"] else None
    # 接下来 5 次(11-15,照 Dify):关着也算 —— 让人看清「打开的话会在这几天跑、各统计哪一段」
    接下来 = T.接下来几次(规则, 现在 or datetime.now(timezone.utc), 5)
    return {"周期": s["cadence"], "时刻": s["fire_time"], "时区": s["timezone"], "开着": bool(s["schedule_enabled"]),
            "周几": 规则.get("周几"), "几号": 规则.get("几号"), "说法": T.说法(规则),
            "以谁的身份": s["principal"], "固定输入": s["input_snapshot"] or {},
            "打开于": s["armed_at"].isoformat() if s["armed_at"] else None,
            "最近一期": s["last_period_start"].isoformat() if s["last_period_start"] else None,
            "最近运行": s["last_run_id"], "记录": s["missed_detail"] or [],
            "下次": {"时刻": 下次[0].isoformat(), "统计起": 下次[1].isoformat(), "统计止": 下次[2].isoformat()}
                    if 下次 else None,
            "接下来": [{"时刻": a.isoformat(), "统计起": b.isoformat(), "统计止": e.isoformat()} for a, b, e in 接下来],
            "revision": s["revision"]}


@router.get(前缀 + "/schedule-preview")
def 定时预览(project_id: str, 周期: str = "周", 时刻: str = "08:00", 周几: str = "", 几号: str = "", 表达式: str = "",
          me: 身份 = Depends(要权限("查看有权配置"))):
    """编排页「开始 · 定时触发器」面板用:传频率,回人话说法 + 接下来 5 次各统计哪一段。不存不改。
    周期=cron 时只看「表达式」(11-21,规划 2-1 的 Cron 模式);顺带回「可视化等价 Cron」,面板切模式时带过去。"""
    import 定时 as T
    from datetime import datetime, timezone
    if 周期 == T.CRON:
        体 = {"周期": T.CRON, "表达式": 表达式}
    else:
        体 = {"周期": 周期, "时刻": 时刻}
        if 周几.strip():
            体["周几"] = [x.strip() for x in 周几.split(",") if x.strip()]
        if 几号.strip():
            体["几号"] = [x.strip() for x in 几号.split(",") if x.strip()]
    try:
        规则 = T.校验规则(体)
    except T.规则不对 as e:
        raise _错(422, "VALIDATION", str(e), "周期选 日 / 周 / 月 / 时;周几 0–6 逗号分开;几号 1–31 或「末」逗号分开;时刻写 08:00 这样;Cron 写五段「分 时 日 月 周」")
    现在 = datetime.now(timezone.utc)
    出 = {"说法": T.说法(规则), "规则": 规则,
         "接下来": [{"时刻": a.isoformat(), "统计起": b.isoformat(), "统计止": e.isoformat()}
                 for a, b, e in T.接下来几次(规则, 现在, 5)]}
    if 规则["周期"] != T.CRON:
        出["等价Cron"], 出["等价Cron说明"] = T.可视化转cron(规则)
    return 出


@router.get(前缀 + "/workflows/{wid}/schedule")
def 看定时(project_id: str, wid: str, me: 身份 = Depends(要权限("查看有权配置"))):
    with 连接() as c:
        s = c.execute(text("select * from workflow_schedules where project_id=:p and workflow_id=:w"),
                      {"p": project_id, "w": wid}).mappings().first()
        生产 = _生产版本(c, project_id, wid)
        要填 = []
        if 生产:
            sch = c.execute(text("select input_schema from workflow_versions where project_id=:p and id=:i"),
                            {"p": project_id, "i": 生产["版本id"]}).scalar() or {}
            属性 = sch.get("properties") or {}
            要填 = [{"字段": f, "说明": (属性.get(f) or {}).get("title") or (属性.get(f) or {}).get("description") or ""}
                    for f in (sch.get("required") or []) if f not in _定时统计字段]
        节点规则 = _生产开始规则(c, project_id, 生产)
        import 定时 as T
        # 要填:生产版的必填项里,定时没法自己填的那几项 —— 页面按它出输入框(统计起 / 统计止定时自己填)
        return {"定时": _定时出(c, project_id, s), "生产版本": 生产, "要填": 要填,
                "生产开始方式": None if not 生产 else ("定时" if 节点规则 else "用户输入"),
                "开始节点规则": T.说法(节点规则) if 节点规则 else None}


@router.get(前缀 + "/schedules")
def 定时列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """「定时」页:所有设过定时的流程 + 下次什么时候跑、最近一期怎样。"""
    from datetime import datetime, timezone
    范围 = str(getattr(me, "store_id", None) or "").strip().upper() or None
    现在 = datetime.now(timezone.utc)
    params = {"p": project_id, "store": 范围, "now": 现在}
    历史范围 = ""
    if 范围:
        历史范围 = """
            and coalesce(nullif(upper(trim(r.definition_ref->>'受理门店')),''),:store)=:store
            and (select case when count(*)=0 then coalesce(upper(trim(r.definition_ref->>'受理门店'))=:store,false)
                             else bool_and(coalesce(upper(trim(z.store_id))=:store,false)) end
                   from (select store_id from workflow_documents where project_id=r.project_id and execution_run_id=r.id
                         union all
                         select store_id from human_requests where project_id=r.project_id and execution_run_id=r.id) z)
        """
    with 连接() as c:
        # 仅取列表所需列。生产版与流程同一快照，预览绑定或归档应用不参与。
        rs = c.execute(text("""
            select s.workflow_id, w.name 流程名, s.schedule_enabled, s.principal, s.armed_at,
                   s.cadence, s.cadence_detail, s.fire_time, s.timezone, s.revision,
                   cast('{}' as jsonb) input_snapshot, s.last_period_start, s.last_run_id, s.missed_detail, prod.生产版本, past.执行快照
              from workflow_schedules s
              join workflows w on w.project_id=s.project_id and w.id=s.workflow_id
              left join lateral (
                  select jsonb_build_object('应用id',a.id,'清单id',m.id,'版本id',v.id,'版本号',v.version_no) 生产版本
                    from applications a
                    join environment_bindings b on b.project_id=a.project_id and b.application_id=a.id
                                                and b.environment='production'
                    join release_manifests m on m.project_id=b.project_id and m.id=b.release_manifest_id
                         and m.application_id=a.id and b.archived_at is null and m.archived_at is null
                    join workflow_versions v on v.project_id=m.project_id and v.id=m.workflow_version_id
                         and v.workflow_id=a.workflow_id and v.archived_at is null
                   where a.project_id=s.project_id and a.workflow_id=s.workflow_id and a.archived_at is null
                   limit 1
              ) prod on true
              left join lateral (
                  select jsonb_build_object(
                       '运行', r.id, '版本号', v.version_no, '发起时间', r.created_at,
                       '状态', r.status,
                       '执行环境', case r.environment when 'production' then '生产' when 'development' then '开发'
                                    when 'staging' then '预发布' when 'test' then '测试' else '待核对' end,
                       '模式', case r.execution_mode when 'mock' then '模拟' when 'live' then '实际调用模式'
                               else '待核对' end,
                       '与当前绑定', case when prod.生产版本 is null then '当前未绑定'
                                          when v.id <> (prod.生产版本->>'版本id') then '版本已切换'
                                          when m.id <> (prod.生产版本->>'清单id') then '清单已切换'
                                          else '与当前绑定一致' end,
                       '需核对连接', coalesce(r.status='failed' and r.completion_reason='SECRET_UNRESOLVED', false)
                  ) 执行快照
                    from execution_runs r
                    join workflow_versions v on v.project_id=r.project_id and v.workflow_id=s.workflow_id
                         and v.id=r.definition_ref->>'version_id' and v.archived_at is null
                         and v.version_no::text=r.definition_ref->>'version_no'
                         and v.logical_hash=r.definition_hash and r.definition_hash<>''
                    join release_manifests m on m.project_id=r.project_id and m.workflow_version_id=v.id
                         and m.id=r.definition_ref->>'清单id' and m.archived_at is null
                    join applications a on a.project_id=m.project_id and a.id=m.application_id
                         and a.workflow_id=s.workflow_id and a.archived_at is null
                   where r.project_id=s.project_id and r.id=s.last_run_id and r.archived_at is null
                     and r.kind='workflow' and r.definition_ref->>'id'=s.workflow_id
                     and r.definition_ref->>'kind'='workflow_version' and r.definition_ref->>'发起'='定时'
                     and r.definition_ref->>'环境'='production' and r.definition_ref->>'node_id' is null
                     and coalesce(r.definition_ref->>'跑法','正常')='正常' and r.created_at<=:now
                     and (r.definition_ref->>'真实业务读写') is distinct from 'false'
                     and (r.definition_ref->>'人工决定') is distinct from '合成'
                     and not (r.definition_ref ? '合成用例')
            """ + 历史范围 + """
              ) past on true
             where s.project_id=:p and s.archived_at is null and w.archived_at is null
               and (cast(:store as text) is null or s.cadence_detail->>'授权门店'=:store)
             order by s.schedule_enabled desc, w.name, s.workflow_id
        """), params).mappings().all()
        from schedule_diagnosis import waiting
        waits = waiting(c, project_id, rs, 现在, me, 范围)
    items = []
    for row in rs:
        data = _定时出(None, project_id, row, 现在)
        last = row["执行快照"]
        if last and last["运行"] in waits:
            last = {**last, **waits[last["运行"]]}
        # 一期被跳过时 last_run_id 仍指向此前的运行。禁止将其状态套在跳过的这一期上。
        data["最近运行"] = last["运行"] if last else None
        data["记录"] = [{**x, "运行": x.get("运行") if last and x.get("运行") == last["运行"] else None}
                      for x in data["记录"] if isinstance(x, dict)]
        items.append({"工作流": row["workflow_id"], "名称": row["流程名"], "生产版本": row["生产版本"],
                      "执行快照": last, **data})
    return {"items": items}


@router.put(前缀 + "/workflows/{wid}/schedule")
async def 设定时(project_id: str, wid: str, request: Request, me: 身份 = Depends(要权限("改编排草稿"))):
    """设 / 改 / 关定时。**打开**有三个前提,缺一个当场说清,不留到早上 8 点才失败:
    已发布到生产、设的人自己能发起运行(之后每次就以他的身份跑)、生产版要的必填项都有着落(固定输入 + 统计起止)。"""
    import 定时 as T
    体 = await request.json()
    try:
        # 11-16 起频率定在生产版的开始节点上(二选一),这里只管开 / 关;请求里带了频率就核一遍、而且必须和开始节点一致
        体规则 = T.校验规则(体) if 体.get("周期") else None
    except T.规则不对 as e:
        raise _错(422, "VALIDATION", str(e), "周期选 日 / 周 / 月 / 时;周要给「周几」(0 = 周一 … 6 = 周日,可多选),"
                                             "月要给「几号」(1–31 或「末」,可多选);时刻写 08:00 这样;时区不填就是北京时间")
    开 = 体.get("开着", True)
    if not isinstance(开, bool):
        raise _错(422, "VALIDATION", "开着 要 true / false", "不给就是打开", field_errors={"开着": "要布尔值"})
    固定 = 体.get("固定输入") or {}
    if not isinstance(固定, dict):
        raise _错(422, "VALIDATION", "固定输入要是一组「字段: 值」", "每次定时运行都会带上这些,再加上统计起 / 统计止")
    with 事务() as c:
        if not c.execute(text("select 1 from workflows where project_id=:p and id=:w and archived_at is null"),
                         {"p": project_id, "w": wid}).first():
            raise _错(404, "NOT_FOUND", "没有这条工作流", "回列表重新进入")
        老 = c.execute(text("select * from workflow_schedules where project_id=:p and workflow_id=:w for update"),
                       {"p": project_id, "w": wid}).mappings().first()
        生产 = _生产版本(c, project_id, wid)
        节点规则 = _生产开始规则(c, project_id, 生产)
        if 开:
            if not 生产:
                raise _错(422, "SCHEDULE_NO_VERSION", "这条工作流还没有发布到生产",
                          "定时只跑生产环境里的那一版 —— 先在「版本与发布」里审核后发布到生产")
            if not 节点规则:
                raise _错(422, "SCHEDULE_START_NOT_TRIGGER", "生产这一版是「用户输入」开头的,定时打不开",
                          "一条流程要么人点、要么定时(二选一):在编排页把「开始」的开始方式改成「定时触发器」,"
                          "发布到生产后再来打开;两种都要就复制一条流程")
            if 体规则 and 体规则 != 节点规则:
                raise _错(422, "SCHEDULE_RULE_ON_START", "定时的频率在「开始」节点上定,这里只管开 / 关",
                          f"生产版的开始节点是「{T.说法(节点规则)}」;要改频率:改开始节点 → 发布到生产 → 再来打开")
            能, 为什么 = me.能("运行编排测试")
            if not 能:
                raise _错(403, "FORBIDDEN", "你自己没有发起运行的权限,不能打开定时",
                          "定时以打开它的人的身份跑 —— 请有「运行编排测试」权限的人来打开。" + (为什么 or ""))
            v = c.execute(text("select input_schema from workflow_versions where project_id=:p and id=:i"),
                          {"p": project_id, "i": 生产["版本id"]}).mappings().first()
            缺 = sorted(set((v["input_schema"] or {}).get("required") or []) - set(固定) - set(_定时统计字段))
            if 缺:
                raise _错(422, "SCHEDULE_INPUT_MISSING", f"生产版要的这几项没有着落:{'、'.join(缺)}",
                          "定时运行没人在场填 —— 在「固定输入」里写上它们(每次都用同一个值),"
                          "统计起 / 统计止由定时自己填", field_errors={f"固定输入.{f}": "必填" for f in 缺})
        规则 = 节点规则 or 体规则 or (T.校验规则(_定时规则(老)) if 老 else T.校验规则({"周期": "日"}))
        # 重新打开(原来关着 / 改了周期)才重置「打开于」—— 打开之前的期不算错过;一直开着只改时刻不重置
        细 = _定时细节(规则)
        重开 = 开 and (not 老 or not 老["schedule_enabled"] or 老["cadence"] != 规则["周期"]
                     or _定时细节(T.校验规则(_定时规则(老))) != 细)
        if 老:
            c.execute(text("""update workflow_schedules set cadence=:c, fire_time=:t, timezone=:z, schedule_enabled=:on,
                                     cadence_detail=cast(:cd as jsonb),
                                     principal=case when :on then :u else principal end,
                                     input_snapshot=cast(:in as jsonb),
                                     armed_at=case when :rk then now() else armed_at end,
                                     last_period_start=case when :rk then null else last_period_start end,
                                     archived_at=null, updated_at=now(), revision=revision+1
                               where project_id=:p and workflow_id=:w"""),
                      {"p": project_id, "w": wid, "c": 规则["周期"], "t": 规则["时刻"], "z": 规则["时区"], "on": 开,
                       "cd": json.dumps(细, ensure_ascii=False),
                       "u": me.user_id, "in": json.dumps(固定, ensure_ascii=False), "rk": 重开})
        else:
            c.execute(text("""insert into workflow_schedules (id, organization_id, project_id, workflow_id, cadence,
                                  cadence_detail, fire_time, timezone, schedule_enabled, armed_at, principal, input_snapshot,
                                  created_at, created_by, updated_at, revision)
                              values (:i, :o, :p, :w, :c, cast(:cd as jsonb), :t, :z, :on, case when :on then now() end, :u,
                                      cast(:in as jsonb), now(), :u, now(), 1)"""),
                      {"i": _新id("sch"), "o": me.org_id, "p": project_id, "w": wid, "c": 规则["周期"], "t": 规则["时刻"],
                       "cd": json.dumps(细, ensure_ascii=False),
                       "z": 规则["时区"], "on": 开, "u": me.user_id, "in": json.dumps(固定, ensure_ascii=False)})
        # 「之前」也记(10-28 开关监督):工作台要能说「从关到开」「从每天 9 点改成每周一」,只记改成什么说不出这句
        _审计(c, me, "workflow.schedule", {"workflow_id": wid, "规则": 规则, "开着": 开, "固定输入字段": sorted(固定),
                                           "之前": ({"开着": bool(老["schedule_enabled"]), "周期": 老["cadence"],
                                                     **(老["cadence_detail"] or {}),
                                                     "时刻": str(老["fire_time"])} if 老 else None)},
              reason=("打开定时:以本人身份跑生产版" if 开 else "关掉定时"))
        s = c.execute(text("select * from workflow_schedules where project_id=:p and workflow_id=:w"),
                      {"p": project_id, "w": wid}).mappings().first()
        return {"定时": _定时出(c, project_id, s)}


def _定时发起一期(c, s, 起, 止, 生产):
    """发起一期 → (结果, 为什么, 运行id)。结果:已发起 / 跳过。每一期只判这一次 —— 跳过的不会下一分钟再试。"""
    p, wid = s["project_id"], s["workflow_id"]
    if s["last_run_id"]:
        状 = c.execute(text("select status from execution_runs where project_id=:p and id=:r"),
                       {"p": p, "r": s["last_run_id"]}).scalar()
        if 状 and 状 not in ST.找("execution_run")["终态"]:
            return "跳过", f"上一期那次运行还没结束({ST.找('execution_run')['中文状态'].get(状, 状)})—— 两期叠着跑会互相覆盖", None
    if not 生产:
        return "跳过", "到点时这条工作流没有发布到生产(可能被撤下了)—— 定时只跑生产那一版", None
    if not _生产开始规则(c, p, 生产):
        return "跳过", "生产那一版不是定时开头(用户输入 / Webhook)—— 不按旧频率发起;定时应已停用", None
    本人 = _成员身份(c, p, s["principal"])
    能, 为什么 = 本人.能("运行编排测试") if 本人 else (False, "")
    if not 能:
        return "跳过", f"打开定时的人({s['principal']})已经没有发起运行的权限 —— 请有权限的人重新打开定时。{为什么 or ''}", None
    import 定时 as T
    v = c.execute(text("select * from workflow_versions where project_id=:p and id=:i"),
                  {"p": p, "i": 生产["版本id"]}).mappings().first()
    规则 = _定时规则(s)
    来源 = {"kind": "workflow_version", "id": wid, "version_id": v["id"], "version_no": v["version_no"],
            "环境": "production", "清单id": 生产["清单id"], "发起": "定时", "周期": s["cadence"],
            "统计起": 起.isoformat(), "统计止": 止.isoformat()}
    输入 = {**(s["input_snapshot"] or {}), "统计起": 起.isoformat(), "统计止": 止.isoformat()}
    from fastapi import HTTPException
    try:
        with c.begin_nested():
            回 = _受理运行(c, 本人, p, _版本定义(v), 来源, 输入, T.期键(wid, T.校验规则(规则), 起))
    except HTTPException as e:
        if e.status_code not in (409, 422):
            raise
        return "跳过", "本期受理校验未通过，请检查生产版本和输入", None
    if not 回.get("note", "").startswith("同一个幂等键"):
        _审计(c, 本人, "workflow.scheduled_run", {"运行": 回["resource_id"], "workflow_id": wid,
                                                "统计起": 起.isoformat(), "统计止": 止.isoformat()})
    return "已发起", "", 回["resource_id"]


def _停定时(c, s, 为什么, 现在=None):
    """把一条定时关掉并记下为什么(生产版改成非定时开头时用;11-21 复审 P1-04)。记进 missed_detail 让「版本与发布」页「最近几期」看得见,再记一条审计。"""
    from datetime import datetime, timezone
    现在 = 现在 or datetime.now(timezone.utc)
    记 = list(s["missed_detail"] or [])
    记.append({"起": 现在.date().isoformat(), "止": 现在.date().isoformat(), "结果": "停用", "为什么": 为什么, "于": 现在.isoformat()})
    c.execute(text("""update workflow_schedules set schedule_enabled=false, missed_detail=cast(:m as jsonb), updated_at=now(), revision=revision+1
                       where project_id=:p and id=:i"""), {"m": json.dumps(记[-30:], ensure_ascii=False), "p": s["project_id"], "i": s["id"]})
    # 审计记成系统动作(没有点按钮的人):和别处同一个口 _审计,只是身份是个只带三个字段的替身
    系统 = type("系统身份", (), {"user_id": "system", "org_id": s["organization_id"], "project_id": s["project_id"]})()
    _审计(c, 系统, "workflow.schedule_disabled", {"workflow_id": s["workflow_id"], "schedule_id": s["id"]}, reason=为什么[:400])


class _定时绑定变化(Exception):
    """本轮判定已过时，不消耗期次。"""


def _锁定本期绑定(c, s, 预期):
    # 只在要变更计划或推进期次时取短锁。应用部署和回滚也会更新此行。
    # 定时扫描已经持有计划锁，禁止反向等待发布事务持有的绑定锁。
    from sqlalchemy.exc import DBAPIError
    try:
        c.execute(text("""select b.id from environment_bindings b
                            join applications a on a.project_id=b.project_id and a.id=b.application_id
                           where b.project_id=:p and a.workflow_id=:w and b.environment='production'
                             and a.archived_at is null and b.archived_at is null
                           for share of b nowait"""),
                  {"p": s["project_id"], "w": s["workflow_id"]}).all()
    except DBAPIError as e:
        if (getattr(e.orig, "sqlstate", None) or getattr(e.orig, "pgcode", None)) == "55P03":
            raise _定时绑定变化 from e
        raise
    if _生产版本(c, s["project_id"], s["workflow_id"]) != 预期:
        raise _定时绑定变化


def 定时扫一遍(c, 现在, 只看=None):
    """worker 每分钟调一次:到点的发起最近一期,关机错过的更早几期只记下来不补。→ 这一遍做了什么(给日志)。

    `for update skip locked`:两个 worker 同时扫,同一条定时只被一个处理;就算漏过这一层,期键当幂等键也只受理一次。
    `只看`:只扫这几条工作流(给检查用 —— 拿一个假的「现在」去扫,不许顺手把库里别的定时也发起了)。"""
    if 只看 is not None:
        只看 = [只看] if isinstance(只看, str) else list(只看)
        if not 只看:
            return []
    话 = []
    rs = c.execute(text("""select s.* from workflow_schedules s
                             join workflows w on w.project_id=s.project_id and w.id=s.workflow_id
                            where s.schedule_enabled and s.archived_at is null and w.archived_at is null
                              and (cast(:only as text[]) is null or s.workflow_id = any(cast(:only as text[])))
                              for update of s skip locked"""), {"only": 只看}).mappings().all()
    for s in rs:
        try:
            # 行锁在保存点之前获取，单项失败不回滚相邻任务，也不保留半次受理。
            with c.begin_nested():
                本条 = _扫一条定时(c, s, 现在)
            话.extend(本条)
        except _定时绑定变化:
            话.append(f"{s['workflow_id']} 生产绑定切换中，本期未推进，下次按当前规则重判")
        except Exception as e:
            话.append(f"{s['workflow_id']} 定时扫描失败（{type(e).__name__}），本期未推进，请核对规则和运行记录")
    return 话


def _扫一条定时(c, s, 现在):
    import 定时 as T
    话 = []
    规则 = T.校验规则(_定时规则(s))
    # 频率定在生产版的开始节点上(11-16):发了新版、频率变了 → 定时表跟着改,不用人再来点一次保存
    生产 = _生产版本(c, s["project_id"], s["workflow_id"])
    节点规则 = _生产开始规则(c, s["project_id"], 生产)
    已锁定 = bool(生产 and 节点规则 != 规则)
    if 已锁定:
        _锁定本期绑定(c, s, 生产)
    if 生产 and not 节点规则:
        # 11-21(复审 P1-04,用户拍):生产版改成了「用户输入 / Webhook」开头,旧定时**不许再按旧频率发起** ——
        # 原来只在「找到新的定时规则」时同步,没找到就照旧;发布那一步也会停(发布工作流),这里是第二道
        _停定时(c, s, "生产那一版已经不是定时开头(改成了用户输入 / Webhook)—— 定时停用;要定时跑,把开始方式改回定时触发器、发布后重新打开", 现在)
        话.append(f"{s['workflow_id']}:生产版不是定时开头 → 定时停用")
        return 话
    if 节点规则 and (节点规则["周期"], 节点规则["时刻"], _定时细节(节点规则)) != (规则["周期"], 规则["时刻"], _定时细节(规则)):
        c.execute(text("""update workflow_schedules set cadence=:c, cadence_detail=cast(:cd as jsonb), fire_time=:t,
                                 updated_at=now(), revision=revision+1 where project_id=:p and workflow_id=:w"""),
                  {"p": s["project_id"], "w": s["workflow_id"], "c": 节点规则["周期"], "t": 节点规则["时刻"],
                   "cd": json.dumps(_定时细节(节点规则), ensure_ascii=False)})
        话.append(f"{s['workflow_id']}:生产版开始节点的频率变了 → 定时跟着改成「{T.说法(节点规则)}」")
        s = {**s, "cadence": 节点规则["周期"], "fire_time": 节点规则["时刻"], "cadence_detail": _定时细节(节点规则)}
        规则 = 节点规则
    判 = T.该发起吗(规则, 现在, 上次统计起=s["last_period_start"], 设定于=s["armed_at"])
    if not 判["发起"]:
        return 话
    if not 已锁定:
        _锁定本期绑定(c, s, 生产)
    _, 起, 止 = 判["发起"]
    记 = list(s["missed_detail"] or [])
    for o, z in reversed(判["错过"]):
        记.append({"起": o.isoformat(), "止": z.isoformat(), "结果": "错过",
                   "为什么": "到点时后台没在跑(关机 / 停机)。只补最近一期 —— 这一期要补请手动发起"})
    结果, 为什么, 运行 = _定时发起一期(c, s, 起, 止, 生产)
    记.append({"起": 起.isoformat(), "止": 止.isoformat(), "结果": 结果, "为什么": 为什么, "运行": 运行,
               "于": 现在.isoformat()})
    c.execute(text("""update workflow_schedules set last_period_start=:o, last_run_id=coalesce(:r, last_run_id),
                             missed_detail=cast(:m as jsonb), updated_at=now(), revision=revision+1
                       where project_id=:p and id=:i"""),
              {"o": 起, "r": 运行, "m": json.dumps(记[-30:], ensure_ascii=False), "p": s["project_id"], "i": s["id"]})
    话.append(f"{s['workflow_id']} {起}~{止}:{结果}" + (f"({为什么})" if 为什么 else "")
              + (f",另有 {len(判['错过'])} 期错过未补" if 判["错过"] else ""))
    return 话


@router.post(前缀 + "/workflows", status_code=201)
async def 建工作流(project_id: str, request: Request,
               me: 身份 = Depends(要权限("改编排草稿"))):
    """**创建不调用模型,不绑定生产环境**(§4.2)。"""
    体 = await request.json()
    名 = (体.get("名称") or "").strip()
    if not 名:
        raise _错(422, "VALIDATION", "名称不能空", "给这条流程起个名字",
                  field_errors={"名称": "必填"})
    模板名 = 体.get("模板") or "空白"
    if 模板名 not in 模板们:
        raise _错(422, "VALIDATION", f"没有这个模板:{模板名}",
                  f"现在有:{'、'.join(模板们)}。"
                  "**规格 §4.2 还列了「RAG 问答」和「受控调研」,那两个还没做** —— "
                  "不摆一个选了没反应的选项")
    wid, did = _新id("wf"), _新id("gd")
    with 事务() as c:
        定义 = _模板(模板名, ({**_桥工具(c, project_id), "处理要求": _默认处理要求(c, project_id, _模板要求[模板名])}
                             if 模板名 in _模板要求 else None))
        if 体.get("填空") is not None:      # 12-02 场景配置向导:只有登记了向导的模板收填空
            if 模板名 not in 向导们:
                raise _错(422, "VALIDATION", f"「{模板名}」没有向导", f"有向导的:{'、'.join(向导们)};别的模板建完进画布配",
                          field_errors={"填空": "这个模板不收"})
            if not isinstance(体["填空"], dict):
                raise _错(422, "VALIDATION", "填空要是对象", "见模板列表里的「向导」", field_errors={"填空": "要是对象"})
            定义, 坏 = 向导改定义(模板名, 定义, 体["填空"], [x["id"] for x in 向导模型们(c, project_id)])
            if 坏:
                raise _错(422, "VALIDATION", "向导里有几项没填对", "见字段错误", field_errors=坏)
        布局 = {n["id"]: n.get("layout", {"x": 0, "y": 0}) for n in 定义["nodes"]}
        if 模板名 == "空白":
            # 11-20 二期 2-3(照 Dify):空白流程的「开始」先显示成虚线占位「点击配置开始节点」,进编排页弹一次「用户输入 / 触发器」二选一。
            # 这个标只在布局里(和 $注释 / $线 同一个做法),**不进定义、不改执行语义**:定义里的开始照旧按「用户输入」校验和跑,前端选了方式就摘掉
            布局["$开始待配置"] = True
        c.execute(text("""
            insert into workflows (id, organization_id, project_id, name, purpose,
                owner, tags, draft_revision, validation_status, status,
                takeover_skill_name, chat_takeover_enabled,
                created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:n,:pu,:ow,:tg,1,'没校验过','草稿', :sk, false, now(), :u, now(), 1)
        """), {"i": wid, "o": me.org_id, "p": project_id, "n": 名, "sk": _模板技能.get(模板名),
               "pu": 体.get("用途"), "ow": 体.get("负责人") or me.user_id,
               "tg": json.dumps(体.get("标签") or [], ensure_ascii=False),
               "u": me.user_id})
        c.execute(text("""
            insert into graph_drafts (id, organization_id, project_id, workflow_id,
                definition, layout, validation_report, created_at, created_by,
                updated_at, revision)
            values (:i,:o,:p,:w,:d,:l,null, now(), :u, now(), 1)
        """), {"i": did, "o": me.org_id, "p": project_id, "w": wid,
               "d": json.dumps(定义, ensure_ascii=False),
               "l": json.dumps(布局, ensure_ascii=False),
               "u": me.user_id})
    return {"id": wid, "revision": 1, "模板": 模板名,
            "note": "草稿建好了。**还没校验、没冻结版本、和生产没有任何关系。**"}


def _代码节点只许管理员(me, 新定义, 老定义=None):
    """「代码执行」步骤只有管理员能加 / 改(三期 3-4,用户 11-15 拍的边界;11-20 落地):比老草稿多出来的 (节点, 代码) 组合,非管理员一律 403。
    删代码节点、改别的步骤不受影响 —— 普通编排者照旧能在带代码节点的流程上干活,只是碰不了那段代码。
    存草稿 / 导入新流程 / 导入覆盖草稿三条口都走这一个,少一处就是漏一条塞代码的路。"""
    if me.role == "admin":
        return
    def 码们(定义):
        return {(n.get("id"), (n.get("config") or {}).get("code")) for n in ((定义 or {}).get("nodes") or []) if isinstance(n, dict) and n.get("type") == "code"}
    多 = 码们(新定义) - 码们(老定义)
    if 多:
        raise _错(403, "CODE_NODE_ADMIN_ONLY", "「代码执行」步骤只有管理员能加或改",
                  f"这次改动新增 / 改了 {len(多)} 处代码执行步骤({'、'.join(sorted(str(x[0]) for x in 多))});让管理员来加,或换成字段转换 / 列表操作")


@router.post(前缀 + "/workflows/import", status_code=201)
async def 导入工作流(project_id: str, request: Request, me: 身份 = Depends(要权限("改编排草稿"))):
    """从备份导入成一条**新**流程(四期 4-3,11-20):只建草稿,不发布、不动生产。
    入参 `{名称?, 用途?, 备份}`;返回 `{id, revision, 未找到, 改写了}`。引用按(类型, 名, 版本)在本项目里找,找不到保留原值并列出来。"""
    import workflow_backup as WB
    体 = await request.json()
    备份 = 体.get("备份")
    with 事务() as c:
        try:
            定义, 布局, 未找到, 改写了 = WB.解析(c, project_id, 备份)
        except WB.备份不对 as e:
            raise _错(422, "BACKUP_INVALID", e.为什么, e.怎么办, field_errors={"备份": e.为什么})
        来源 = (备份.get("来源") or {})
        名 = (体.get("名称") or "").strip() or f"{来源.get('工作流') or '导入的流程'}(导入)"
        _代码节点只许管理员(me, 定义)
        DS.同步顶层结构(定义)
        wid, did = _新id("wf"), _新id("gd")
        c.execute(text("""
            insert into workflows (id, organization_id, project_id, name, purpose, owner, tags, draft_revision, validation_status, status,
                takeover_skill_name, chat_takeover_enabled, created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:n,:pu,:ow,:tg,1,'没校验过','草稿', null, false, now(), :u, now(), 1)
        """), {"i": wid, "o": me.org_id, "p": project_id, "n": 名, "pu": (体.get("用途") or 来源.get("用途")),
               "ow": me.user_id, "tg": json.dumps(["导入"], ensure_ascii=False), "u": me.user_id})
        c.execute(text("""
            insert into graph_drafts (id, organization_id, project_id, workflow_id, definition, layout, validation_report, created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:w,:d,:l,null, now(), :u, now(), 1)
        """), {"i": did, "o": me.org_id, "p": project_id, "w": wid, "d": json.dumps(定义, ensure_ascii=False),
               "l": json.dumps(布局, ensure_ascii=False), "u": me.user_id})
        _审计(c, me, "workflow.import", {"workflow_id": wid, "来源": 来源, "未找到": len(未找到), "改写了": len(改写了)})
    return {"id": wid, "revision": 1, "未找到": 未找到, "改写了": 改写了,
            "note": "只建了草稿:没校验、没冻结版本、和生产没有任何关系。" + (f"**{len(未找到)} 处引用在这个项目里找不到**,原值保留着,检查配置会标红,去面板里重新选" if 未找到 else "引用都在本项目里找到了")}


@router.post(前缀 + "/workflows/{wid}/import")
async def 导入覆盖草稿(project_id: str, wid: str, request: Request,
                 if_match: str = Header(default=None, alias="If-Match"),
                 me: 身份 = Depends(要权限("改编排草稿"))):
    """从备份导入**覆盖当前草稿**(照 Dify 画布右键「导入 DSL」→「当前草稿将被覆盖,请先导出备份」)。**要 If-Match**(草稿 revision)。"""
    import workflow_backup as WB
    if not if_match:
        raise _错(409, "IF_MATCH_REQUIRED", "要带 If-Match", "把草稿的 revision 放进 If-Match 头再提交 —— 覆盖草稿这种事,后到的不许悄悄盖掉别人刚存的")
    体 = await request.json()
    with 事务() as c:
        d = c.execute(text("select revision from graph_drafts where project_id=:p and workflow_id=:i for update"), {"p": project_id, "i": wid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条工作流的草稿", "回列表重新进入")
        if str(if_match).strip('"') != str(d["revision"]):
            raise _错(409, "REVISION_CONFLICT", f"草稿已经被改过了(你拿到的是 {if_match},现在是 {d['revision']})",
                      "刷新看一眼别人改了什么再决定;**不要直接覆盖**", field_errors={"revision": f"当前 {d['revision']}"})
        try:
            定义, 布局, 未找到, 改写了 = WB.解析(c, project_id, 体.get("备份"))
        except WB.备份不对 as e:
            raise _错(422, "BACKUP_INVALID", e.为什么, e.怎么办, field_errors={"备份": e.为什么})
        老 = c.execute(text("select definition from graph_drafts where project_id=:p and workflow_id=:i"), {"p": project_id, "i": wid}).scalar()
        _代码节点只许管理员(me, 定义, 老 if isinstance(老, dict) else (json.loads(老) if 老 else None))
        DS.同步顶层结构(定义)
        新版 = int(d["revision"]) + 1
        c.execute(text("""update graph_drafts set definition=:d, layout=:l, revision=:r, validation_report=null, updated_at=now()
                          where project_id=:p and workflow_id=:i"""),
                  {"d": json.dumps(定义, ensure_ascii=False), "l": json.dumps(布局, ensure_ascii=False), "r": 新版, "p": project_id, "i": wid})
        c.execute(text("update workflows set draft_revision=:r, updated_at=now(), validation_status='改过之后没再校验' where project_id=:p and id=:i"),
                  {"r": 新版, "p": project_id, "i": wid})
        _审计(c, me, "workflow.import_overwrite", {"workflow_id": wid, "来源": (体.get("备份") or {}).get("来源"), "未找到": len(未找到), "改写了": len(改写了)})
    return {"revision": 新版, "未找到": 未找到, "改写了": 改写了, "校验状态": "改过之后没再校验",
            "note": "当前草稿已被备份里的内容替换(冻结版本和生产不受影响)。" + (f"**{len(未找到)} 处引用找不到**,检查配置会标红" if 未找到 else "")}


@router.get(前缀 + "/workflows/{wid}/export")
def 导出工作流(project_id: str, wid: str, 版本id: str = Query(None), me: 身份 = Depends(要权限("查看有权配置"))):
    """导出整条流程成我们自己的 JSON 备份(四期 4-3):`?版本id=` 导那个冻结版,不给导当前草稿。**不含任何密钥 / 凭据值**;交出系统的东西逐次记审计。"""
    import workflow_backup as WB
    with 事务() as c:
        备 = WB.导出(c, project_id, wid, 版本id)
        if not 备:
            raise _错(404, "NOT_FOUND", "没有这条工作流 / 这个版本", "回「版本与发布」重新选")
        _审计(c, me, "workflow.export", {"workflow_id": wid, "版本": 备["来源"].get("版本"), "引用数": len(备["引用"])})
    return 备


@router.get(前缀 + "/workflows/{wid}")
def 工作流详情(project_id: str, wid: str,
            me: 身份 = Depends(要权限("查看有权配置"))):
    with 连接() as c:
        w = c.execute(text("select * from workflows where project_id=:p and id=:i"),
                      {"p": project_id, "i": wid}).mappings().first()
        if not w:
            # 404 而不是 403:**不泄露「这个 ID 在别的项目里存在」**(§17.4)
            raise _错(404, "NOT_FOUND", "没有这条工作流", "回列表重新进入")
        d = c.execute(text("""select * from graph_drafts
                             where project_id=:p and workflow_id=:i"""),
                      {"p": project_id, "i": wid}).mappings().first()
        # 名字和「删掉了」在旁表上(10-27 版本历史照 Dify);删掉的不列,但版本行还在,运行和清单照样能打开它
        vs = c.execute(text("""
            select v.id, v.version_no, v.logical_hash, v.change_note, v.created_at, v.created_by, mk.version_name,
                   coalesce(mk.revision, 0) mark_rev
              from workflow_versions v
              left join workflow_version_marks mk on mk.project_id=v.project_id and mk.version_id=v.id
             where v.project_id=:p and v.workflow_id=:i and mk.removed_at is null
             order by v.version_no desc limit 20
        """), {"p": project_id, "i": wid}).mappings().all()
    return {
        "id": w["id"], "名称": w["name"], "用途": w["purpose"], "负责人": w["owner"],
        "revision": w["revision"],      # 改名称 / 用途要拿它做 If-Match(草稿有自己那一个)
        "对应技能": w["takeover_skill_name"], "聊天接管": bool(w["chat_takeover_enabled"]),
        "可接管技能": 可接管技能,
        "标签": w["tags"] or [], "校验状态": w["validation_status"],
        "草稿": {
            "revision": d["revision"] if d else None,
            "定义": d["definition"] if d else None,
            "布局": d["layout"] if d else {},
            "上次校验报告": d["validation_report"] if d else None,
        },
        "版本们": [{"id": v["id"], "版本": f"v{v['version_no']}",
                  "逻辑哈希": (v["logical_hash"] or "")[:19] + "…",
                  "变更说明": v["change_note"], "名称": v["version_name"], "标记revision": v["mark_rev"],
                  "冻结于": v["created_at"].isoformat() if v["created_at"] else None,
                  "冻结人": v["created_by"]} for v in vs],
        "节点库": [{"名": n["名"], "中文": n["中文"], "可用": n["实现"] == DS.已实现,
                  "端口": n["端口"], "配置": n["配置"], "必填": n["必填"],
                  "说明": n["说明"][:180],
                  "不适用": n["不适用"],
                  # 失败后能不能选「按默认值继续」(11-15):只读的那几类;工具节点还要看它的读写登记,由检查配置挡
                  "可按默认值继续": n["名"] in DS.默认值可用的类型} for n in DS.节点表],
        "note": "**查看历史版本时画布只读**(§4.3);要改就「基于此版创建草稿」",
    }


@router.patch(前缀 + "/workflows/{wid}/draft")
async def 改图草稿(project_id: str, wid: str, request: Request,
               if_match: str = Header(default=None, alias="If-Match"),
               me: 身份 = Depends(要权限("改编排草稿"))):
    """**允许保存不完整草稿**(§5.3)。If-Match 必填。

    配一张图是个过程。逼人一次配对才能存,会让人把半成品留在浏览器里 —— 然后丢掉。
    所以这里不校验完整性,只校验并发。**校验是另一个按钮。**
    """
    if not if_match:
        raise _错(409, "IF_MATCH_REQUIRED", "要带 If-Match",
                  "把详情里草稿的 revision 放进 If-Match 头再提交")
    体 = await request.json()
    with 事务() as c:
        d = c.execute(text("""select * from graph_drafts
                             where project_id=:p and workflow_id=:i for update"""),
                      {"p": project_id, "i": wid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条工作流的草稿", "回列表重新进入")
        if str(d["revision"]) != str(if_match):
            raise _错(409, "REVISION_CONFLICT",
                      f"这张图已经被改过(你拿的是 {if_match},现在是 {d['revision']})",
                      "刷新看一眼别人改了什么再合并;**不要直接覆盖** —— "
                      "覆盖之后对方看不到自己的改动没了",
                      field_errors={"revision": f"当前 {d['revision']}"})
        定义 = 体.get("定义")
        if 定义 is not None and not isinstance(定义, dict):
            raise _错(422, "VALIDATION", "定义要是一个对象", "检查提交的 JSON 形状")
        if 定义 is not None:
            _代码节点只许管理员(me, 定义, d["definition"])   # 「代码执行」只有管理员能加 / 改(三期 3-4)
            # 顶层 input/output_schema 改成开始 / 结束节点那份的派生副本(11-16 B-123):编辑器只改节点里的,顶层原来没人同步 →
            # 校验器 / 编译器 / 冻结三处曾各自读顶层而拿到老结构。三处读法已统一到节点,这里再把顶层对齐,两份不再分家
            DS.同步顶层结构(定义)
        # **布局单独存**(§15.1:画布坐标单独记录,不改变执行语义)
        布局 = 体.get("布局")
        新版 = int(d["revision"]) + 1
        c.execute(text("""
            update graph_drafts
               set definition=coalesce(:d, definition),
                   layout=coalesce(:l, layout),
                   revision=:r, updated_at=now()
             where project_id=:p and workflow_id=:i
        """), {"d": json.dumps(定义, ensure_ascii=False) if 定义 is not None else None,
               "l": json.dumps(布局, ensure_ascii=False) if 布局 is not None else None,
               "r": 新版, "p": project_id, "i": wid})
        c.execute(text("""update workflows set draft_revision=:r, updated_at=now(),
                              validation_status='改过之后没再校验'
                          where project_id=:p and id=:i"""),
                  {"r": 新版, "p": project_id, "i": wid})
    只改了布局 = 定义 is None and 布局 is not None
    return {"revision": 新版,
            "note": ("只动了坐标 —— **不影响执行语义,逻辑哈希不变**(附录 A-9)"
                     if 只改了布局 else
                     "草稿已保存。**这不影响任何已冻结版本,也不影响生产。**"),
            "校验状态": "改过之后没再校验"}


@router.post(前缀 + "/workflows/{wid}/validate")
def 校验图(project_id: str, wid: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """服务端权威校验(§5.3)。**只要查看权限** ——
    一个只能看的人应该能看出这张图哪里配坏了。校验不改东西,也不花钱。"""
    with 事务() as c:
        d = c.execute(text("""select * from graph_drafts
                             where project_id=:p and workflow_id=:i"""),
                      {"p": project_id, "i": wid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条工作流的草稿", "回列表重新进入")
        问题们 = V.校验(d["definition"] or {}, 依赖存在=_依赖查询(c, project_id, 本工作流=wid))
        报告 = V.报告(问题们)
        c.execute(text("""update graph_drafts set validation_report=:r, updated_at=now()
                          where project_id=:p and workflow_id=:i"""),
                  {"r": json.dumps(报告, ensure_ascii=False, default=str),
                   "p": project_id, "i": wid})
        c.execute(text("""update workflows set validation_status=:s, updated_at=now()
                          where project_id=:p and id=:i"""),
                  {"s": "通过" if 报告["通过"] else f"{报告['阻断数']} 条阻断",
                   "p": project_id, "i": wid})
    return 报告


def _遮凭据词(s):
    """校验报告里的字段路径 / 消息带着用户写的键名;键名像凭据(api_token 之类)时,错误体那道闸(errors.错)会整条拒 ——
    于是一条本该是 422 的校验错误变成 500(10-25 实测)。只把像凭据的那个词换成占位,**闸本身不动、拒的东西不变**。
    用的是错误体那道闸**自己的**词表,两边不会一个改了一个没改。"""
    import re as _re
    import errors as _E
    return _re.sub(r"[A-Za-z0-9_\-]*(?:" + _E._密钥形状.pattern + r")[A-Za-z0-9_\-]*", "(像凭据的键名)", str(s or ""),
                   flags=_re.I)


@router.post(前缀 + "/workflows/{wid}/versions", status_code=201)
async def 冻结版本(project_id: str, wid: str, request: Request,
               me: 身份 = Depends(要权限("改编排草稿"))):
    """固定逻辑图和确切依赖(§5.3)。**所有阻断校验必须过,变更说明必填。**

    ⚠️ 这里调的是**同一个**校验器。分成两套的话一定会出现
    「校验说没问题但冻结被拒」,或者更糟的「校验拦住了但冻结放过了」。
    """
    体 = await request.json()
    说明 = (体.get("变更说明") or "").strip()
    if not 说明:
        raise _错(422, "CHANGE_NOTE_REQUIRED", "变更说明必填",
                  "写一句「这一版改了什么、为什么」—— 它是版本对比时唯一"
                  "能说清意图的东西(哈希只能说明「变了」)",
                  field_errors={"变更说明": "必填"})
    with 事务() as c:
        d = c.execute(text("""select * from graph_drafts
                             where project_id=:p and workflow_id=:i for update"""),
                      {"p": project_id, "i": wid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条工作流的草稿", "回列表重新进入")
        定义 = d["definition"] or {}
        问题们 = V.校验(定义, 依赖存在=_依赖查询(c, project_id, 本工作流=wid))
        if V.有阻断(问题们):
            # 一张有阻断的图冻结出来的版本,发布清单指着它却跑不起来
            raise _错(422, "VALIDATION", f"还有 {sum(1 for p in 问题们 if p['级别'] == V.阻断)} 处没配好,暂时不能生成版本",
                      "按下面列出的逐处改好,再点「准备发布」",
                      field_errors={_遮凭据词((p["node_id"] or "图") + "." + (p["field_path"] or "")):
                                    _遮凭据词(p["消息"]) for p in 问题们 if p["级别"] == V.阻断})
        计划 = CP.编译(定义, 依赖存在=_依赖查询(c, project_id, 本工作流=wid))
        哈希 = 计划["逻辑哈希"]
        上一版 = c.execute(text("""
            select version_no, logical_hash from workflow_versions
             where project_id=:p and workflow_id=:i
             order by version_no desc limit 1"""),
                        {"p": project_id, "i": wid}).mappings().first()
        if 上一版 and 上一版["logical_hash"] == 哈希:
            # **同一份语义内容不再开一个版本号。** 这不是省事:
            # 两个逻辑上一模一样的版本会让「生产引用的是哪一版」变成一个
            # 没有意义的问题,而版本对比上什么都看不出来。
            raise _错(409, "NO_SEMANTIC_CHANGE",
                      f"和 v{上一版['version_no']} 的逻辑完全一样(同一个哈希)",
                      "只挪了位置或改了显示名的话,**不需要新版本** —— "
                      "坐标不进逻辑哈希(附录 A-9)。真要改行为就改条件/绑定/依赖版本",
                      field_errors={"logical_hash": 哈希[:26] + "…"})
        版本号 = (上一版["version_no"] + 1) if 上一版 else 1
        vid = _新id("wfv")
        # 版本上的入参 / 出参结构**以开始 / 结束节点里那份为准**(11-16 查实的口子):编辑器和运行时读的都是节点里的,
        # 定义顶层那份只在建模板时抄了一遍、之后没人同步 —— 原来这里抄顶层,于是开始节点改了字段、冻出来的版本还是老入参,
        # 定时那条「必填入参要么固定要么统计字段」就会按老的报 SCHEDULE_INPUT_MISSING。顶层只当节点里没有时的兜底
        入参结构 = DS.入参结构(定义)   # 取法在 dsl 只写一份:校验器 ⑧ / 编译器 / 这里三处同一个
        出参结构 = DS.出参结构(定义)
        依赖 = sorted({f"{f}:{(n.get('config') or {}).get(f)}"
                      for n in 定义["nodes"] for f in _引用表
                      if (n.get("config") or {}).get(f)})
        c.execute(text("""
            insert into workflow_versions (id, organization_id, project_id, workflow_id,
                version_no, definition_schema_version, nodes, edges, logical_hash,
                dependencies, layout, input_schema, output_schema, change_note,
                created_at, created_by)
            values (:i,:o,:p,:w,:vn,:dsv,:nd,:ed,:lh,:dep,:ly,:isc,:osc,:cn, now(), :u)
        """), {"i": vid, "o": me.org_id, "p": project_id, "w": wid, "vn": 版本号,
               "dsv": 定义.get("definition_schema_version") or "1",
               "nd": json.dumps(定义["nodes"], ensure_ascii=False),
               "ed": json.dumps(定义.get("edges") or [], ensure_ascii=False),
               "lh": 哈希,
               "dep": json.dumps(依赖, ensure_ascii=False),
               # 坐标存在版本上(否则看历史版本只能看到一团重叠的节点),
               # 但它**不进 logical_hash** —— 两件事分开。
               "ly": json.dumps(d["layout"] or {}, ensure_ascii=False),
               "isc": json.dumps(入参结构, ensure_ascii=False),
               "osc": json.dumps(出参结构, ensure_ascii=False),
               "cn": 说明, "u": me.user_id})
        c.execute(text("""update workflows set validation_status='通过', updated_at=now()
                          where project_id=:p and id=:i"""),
                  {"p": project_id, "i": wid})
    return {"id": vid, "版本": f"v{版本号}", "逻辑哈希": 哈希,
            "依赖": 依赖, "变更说明": 说明,
            "note": "**冻结了,但没发布。**生产指针没有任何变化(§15.6)"}


@router.get(前缀 + "/workflows/{wid}/versions/{vid}")
def 看冻结版本(project_id: str, wid: str, vid: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """一个冻结版本的图(只读)。**冻结版本不可原地编辑**(交互控件设计 §10.4)——
    这里只给看;要在它的基础上改,前端「复制为草稿」走 PATCH 草稿(乐观锁照旧,会覆盖当前草稿,前端先确认)。"""
    with 连接() as c:
        v = c.execute(text("""select id, version_no, nodes, edges, layout, logical_hash, change_note, created_at, created_by,
                                     input_schema, output_schema, archived_at
                                from workflow_versions where project_id=:p and workflow_id=:w and id=:v"""),
                      {"p": project_id, "w": wid, "v": vid}).mappings().first()
        验证 = _验证记录(c, project_id, wid, v["logical_hash"], 门店=me.store_id) if v else None
        if 验证 is not None:
            验证["已归档"] = v["archived_at"] is not None
            验证["限定门店"] = bool(me.store_id)
            验证["含模型"] = _有模型步(v["nodes"])
            验证["够发生产"] = 这一版跑通过吗(c, project_id, vid)    # 和发生产那道闸同一个函数,页面不自己推
            if 验证["已归档"]:
                验证["够发生产"] = False
            验证["停用的连接"] = 这一版停用的连接(c, project_id, vid)
    if not v:
        # 404 而不是 403:不泄露「这个版本 ID 在别处存在」(§17.4)
        raise _错(404, "NOT_FOUND", "没有这个版本", "回「版本与发布」重新选一个")
    return {"id": v["id"], "版本": f"v{v['version_no']}", "逻辑哈希": v["logical_hash"], "变更说明": v["change_note"],
            "冻结于": v["created_at"].isoformat() if v["created_at"] else None, "冻结人": v["created_by"],
            "定义": {"nodes": v["nodes"] or [], "edges": v["edges"] or []}, "布局": v["layout"] or {},
            # 这一版冻住的「要用户给什么 / 最后返回什么」(11-16:以前不回,测试只能读库;冻结时取的是开始 / 结束节点那份)
            "入参结构": v["input_schema"] or {}, "出参结构": v["output_schema"] or {},
            "只读": True, "验证记录": 验证,
            "note": "冻结版本只读 —— 要改先「复制为草稿」,不会原地覆盖历史版本"}


# 节点配置里带 connection_version_id 的那几类(contract/dsl.py 节点表)。受理时定 mock / live、取连接 / 依赖指纹用这一张。
用模型连接的步骤 = ("llm", "classifier", "extractor")
# 「会调模型的步骤」= 上面那几类 + Agent。发生产的闸判「有没有模型步」用**这一张**(11-06)。
# Agent 的模型配在 Agent 版本上、不在这一步的配置里,所以它不在上一张;原来闸只看上一张 ——
# 只有 Agent 步骤的流程会被当成「一步模型都没有」,**演示模式跑通一次就放行生产**,正好绕过用户 11-05 拍的「必须真模型跑通」。
# 今天这条路还没被走通(工作流的 worker 没给 Agent 步骤接执行器,跑到这一步就 ADAPTER_MISSING,整条跑不成),
# 所以没有真被绕过;这一刀是在有人接上执行器之前把门先关上:算模型步 → 必须 live 跑通,接的人得把 live 一起接对。
调模型的步骤 = 用模型连接的步骤 + ("agent",)
不算跑通的跑法 = ("样例预览", "回放")   # 回放(12-04)喂的是源运行的数据快照、写入只演练,跑完了说明的是「和当时比变没变」,不是「现在取数写数是通的」。 样例预览不真跑模型 / 检索 / 业务动作,拿上次的输出顶 —— 跑完了也不说明这一版能跑


def 这一版跑通过吗(c, project_id, 版本id):
    """生产判定。模型工作流只用同一冻结版本、同依赖、有效期内的最近一次整条实测。
    无模型步骤的工作流沿用原有按逻辑哈希判定的规则。
    """
    v = c.execute(text("""select id, workflow_id, logical_hash, nodes from workflow_versions
                           where project_id=:p and id=:v and archived_at is null"""),
                  {"p": project_id, "v": 版本id}).mappings().first()
    if not v:
        return False
    if _有模型步(v["nodes"]):
        import readiness_api as RD
        return RD.同版实测通过(c, project_id, v["workflow_id"], v)
    import release as RL
    return RL.跑通够不够(_跑通模式(c, project_id, v["workflow_id"], v["logical_hash"]), False)


def _有模型步(节点们):
    return any(n.get("type") in 调模型的步骤 for n in (节点们 or []))


def _代理引用(nodes):
    return {(n.get("config") or {}).get("agent_version_id") for n in (nodes or [])
            if n.get("type") == "agent"} - {None, ""}


def _代理绑定(c, project_id, agents):
    if not agents:
        return {}
    return dict(c.execute(text("""select id, connection_version_id from agent_versions
                     where project_id=:p and id=any(:ids) and connection_version_id is not null"""),
                     {"p": project_id, "ids": sorted(agents)}).all())


def _依赖工具(nodes):
    return [x[5:] for x in _用的依赖(nodes) if x.startswith("tool:")]


def _依赖状态(c, project_id, cvs, tvs):
    连接表, 工具表 = {}, {}
    if cvs:
        连接表 = {r["id"]: r for r in c.execute(text("""
            select cv.id, coalesce(mc.display_name, mc.id) 名, mc.status from connection_versions cv
            join model_connections mc on mc.project_id=cv.project_id and mc.id=cv.connection_id
            where cv.project_id=:p and cv.id = any(:ids) and cv.archived_at is null and mc.archived_at is null
        """), {"p": project_id, "ids": list(cvs)}).mappings()}
    if tvs:
        工具表 = {r["id"]: r for r in c.execute(text("""
            select tv.id, '业务动作「' || td.name || '」' 名, td.status from tool_versions tv
            join tool_definitions td on td.project_id=tv.project_id and td.id=tv.tool_definition_id
            where tv.project_id=:p and tv.id = any(:ids) and tv.archived_at is null and td.archived_at is null
        """), {"p": project_id, "ids": list(tvs)}).mappings()}
    return 连接表, 工具表


def _停用明细(cvs, tvs, 连接表, 工具表):
    def 查(ids, 表, 缺失):
        名单 = sorted({表[k]["名"] for k in ids if k in 表 and 表[k]["status"] != "active"})
        return 名单 + ([缺失] if any(k not in 表 for k in ids) else [])
    return 查(cvs, 连接表, "(有连接配置版本已经查不到)") + 查(tvs, 工具表, "(有工具版本已经查不到)")


def 这一版停用的连接(c, project_id, 版本id):
    """这一版用到的模型连接里,父行不是 active 的那几条(显示名)。worker 运行时读 model_connections.status,
    停用的连接每一跑都 MODEL_CONNECTION_DISABLED —— 而它不在哈希、不在依赖指纹里,所以发生产时单独查。"""
    节点们 = c.execute(text("select nodes from workflow_versions where project_id=:p and id=:v"),
                       {"p": project_id, "v": 版本id}).scalar()
    cvs = sorted(set(_用的连接(节点们)) | set(_Agent步骤的连接(c, project_id, 节点们)))
    tvs = _依赖工具(节点们)
    return _停用明细(cvs, tvs, *_依赖状态(c, project_id, cvs, tvs))


def _列表连接资料(c, project_id, ids):
    """仅本次列表使用。复用同一行的通道、探测、停用和依赖依据，不返回原始配置。"""
    import connections as CN
    result = {"类型": {}, "探测": {}, "状态": {}, "当前": {}, "旧": {}}
    if not ids:
        return result
    rows = c.execute(text("""
        select v.id, v.capabilities, m.purpose, m.adapter, m.status,
               coalesce(m.display_name, m.id) as 名,
               (v.archived_at is null and m.archived_at is null) as 有效,
               md5(coalesce(v.capabilities, '{}'::jsonb)::text) as 旧
          from connection_versions v join model_connections m
            on m.project_id=v.project_id and m.id=v.connection_id
         where v.project_id=:p and v.id=any(:ids)
    """), {"p": project_id, "ids": sorted(ids)}).mappings()
    for row in rows:
        key = row["id"]
        # 归档仍保留历史用途分类，不能作为可用连接。
        result["类型"][key] = (row["purpose"], row["adapter"])
        if not row["有效"]:
            continue
        caps = row["capabilities"]
        result["状态"][key] = {"名": row["名"], "status": row["status"]}
        result["探测"][key] = CN.探过吗({"capabilities": caps})
        if caps is None or isinstance(caps, dict):
            result["当前"][key] = 能力指纹(caps)
            result["旧"][key] = row["旧"]
    return result


def _补齐发布资料(c, project_id, wid, 资料, 快照):
    """一次列表请求里的版本和依赖，不能用作真实切换指针的授权。"""
    import release as RL
    if not 资料:
        return
    工具 = {vid: _依赖工具(v["节点"]) for vid, v in 资料.items()}
    _, 工具表 = _依赖状态(c, project_id, [], {k for xs in 工具.values() for k in xs})
    状态 = (快照["状态"], 工具表)
    普通 = {vid: v["哈希"] for vid, v in 资料.items() if not _有模型步(v["节点"])}
    模式 = _多版跑通模式(c, project_id, wid, set(普通.values()))
    import readiness_api as RD
    实测 = RD._多版实测通过(c, project_id, wid, {vid: v for vid, v in 资料.items() if vid not in 普通}, 快照)
    for vid, v in 资料.items():
        v["探测"] = 快照["探测"]
        v["停用"] = _停用明细(v["连接"], 工具[vid], *状态)
        if vid in 普通:
            v["跑通"] = RL.跑通够不够(模式.get(v["哈希"], []), False)
        else:
            v["跑通"] = 实测[vid]


def 这一版跑通的模式(c, project_id, 版本id):
    """这一版跑通过的那几次用的是什么模式 → ["live"] / ["mock"] / ["live", "mock"] / []。发布页照着标明。"""
    v = c.execute(text("select workflow_id, logical_hash from workflow_versions where project_id=:p and id=:v"),
                  {"p": project_id, "v": 版本id}).mappings().first()
    return _跑通模式(c, project_id, v["workflow_id"], v["logical_hash"]) if v else []


# 连接指纹只吃**运行时真用到的能力项**(用户 11-06 拍「改,只算能力项」)。原来是 md5(整份 capabilities),
# 而探测每次都会改 往返毫秒 / 探的人 / http状态 / 端点原话 这些**测量噪声** —— 能力一个字没变的重探也必然让之前的真跑通作废。
# 留下的键:execution_mode(worker 靠它定 mock / live)、原生工具调用(Agent 校验 / 真跑)、支持的方法 / 必留字段(适配器契约)、
# endpoint、是mock探的(mock 探的和真探的不是一回事)、探成了吗。新加一项能力要不要进指纹,在这里决定
能力指纹键 = ("execution_mode", "原生工具调用", "支持的方法", "必留字段", "endpoint", "是mock探的", "探成了吗")
指纹前缀 = "v2:"     # 新算法的值带前缀;不带的是 11-06 之前按 md5(整份) 记的老值 —— release.依赖没变吗 两种都认


def 能力指纹(能力):
    """capabilities → 新算法的指纹(纯函数,离线可测)。缺的键记成 null —— 「没这一项」和「这一项是 false」分开。"""
    import hashlib
    取 = {k: (能力 or {}).get(k) for k in 能力指纹键}
    return 指纹前缀 + hashlib.md5(json.dumps(取, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _依赖指纹旧(c, project_id, cvs):
    """**过渡期**:老算法(md5 整份 capabilities)现算一份,只用来认 11-06 之前记下的老值。
    什么时候能摘:`还靠旧算法的版本数()` 降到 0(test_agent_bridge_flow 旁边那条反向检查盯着,只许降不许涨)。"""
    if not cvs:
        return {}
    return {r["id"]: r["h"] for r in c.execute(text("""select id, md5(coalesce(capabilities, '{}'::jsonb)::text) h
                from connection_versions where project_id=:p and id = any(:ids)"""), {"p": project_id, "ids": sorted(cvs)}).mappings()}


def _依赖指纹(c, project_id, 要的):
    """依赖 → 它现在**运行时真读的那几列**的指纹。受理时记一份、闸那边现算一份,两边**同一个函数**。

      · 连接配置版本 id → capabilities(探测会原地改它;里面有 execution_mode)
      · "tool:" + 工具版本 id → 父行 tool_definitions 的 name / adapter / side_effect_type
        (worker 取工具时 join 父行,按 name / adapter 定走哪个执行通道 —— 工具目录页允许改这几列,
        所以这里不用触发器拦,改了就让之前的跑通失效;并行会话 11-05 指出)
    jsonb::text 是规范化表示(键序无关);两边都从库里现读,不存在两种序。"""
    cvs = sorted({x for x in 要的 if x and not x.startswith("tool:")})
    tvs = sorted({x[5:] for x in 要的 if x and x.startswith("tool:")})
    出 = {}
    if cvs:
        出.update({r["id"]: 能力指纹(r["capabilities"]) for r in c.execute(text("""select id, capabilities
                    from connection_versions where project_id=:p and id = any(:ids)"""), {"p": project_id, "ids": cvs}).mappings()})
    if tvs:
        出.update({"tool:" + r["id"]: r["h"] for r in c.execute(text("""select tv.id, md5(concat_ws('|', td.name, td.adapter, td.side_effect_type)) h
                    from tool_versions tv join tool_definitions td on td.project_id=tv.project_id and td.id=tv.tool_definition_id
                    where tv.project_id=:p and tv.id = any(:ids)"""), {"p": project_id, "ids": tvs}).mappings()})
    return 出


def _用的连接(节点们):
    return sorted({(n.get("config") or {}).get("connection_version_id") for n in (节点们 or [])
                   if n.get("type") in 用模型连接的步骤 and (n.get("config") or {}).get("connection_version_id")})


def _Agent步骤的连接(c, project_id, 节点们):
    """Agent 步骤的模型连接在 **Agent 版本上**,不在这一步的配置里(11-06)—— 受理定 mock / live、依赖指纹、停用检查都要把它算进去,
    不然只有 Agent 步骤的流程会被当成「一个连接都不用」:演示连接跑通也算、连接停用了也不拦。"""
    avs = sorted({(n.get("config") or {}).get("agent_version_id") for n in (节点们 or [])
                  if n.get("type") == "agent" and (n.get("config") or {}).get("agent_version_id")})
    if not avs:
        return []
    return sorted({x for x in c.execute(text("""select connection_version_id from agent_versions
                                                where project_id=:p and id = any(:ids)"""),
                                       {"p": project_id, "ids": avs}).scalars() if x})


def _用的依赖(节点们):
    """依赖指纹要盯的那几样:模型连接配置版本 + 业务动作的工具版本(记成 "tool:<id>")。"""
    return _用的连接(节点们) + sorted({"tool:" + (n.get("config") or {}).get("tool_version_id") for n in (节点们 or [])
                                    if n.get("type") == "tool" and (n.get("config") or {}).get("tool_version_id")})


def _跑通模式(c, project_id, wid, 版本哈希, 门店=None):
    """历史运行模式及无模型流程检查。对着这一版哈希、整条、succeeded、不是样例预览的那几次,各是什么模式。
    还要**那次跑时的连接设置和现在是同一份**(release.依赖没变吗)—— 探测改了 capabilities 之后,之前的跑通不算。"""
    return _多版跑通模式(c, project_id, wid, {版本哈希}, 门店).get(版本哈希, [])


def _多版跑通模式(c, project_id, wid, 哈希们, 门店=None):
    """按逻辑哈希匹配无模型流程，保留取同哈希最高版本及新旧指纹的原规则。"""
    import release as RL
    import 单步测试 as ST1
    if not 哈希们:
        return {}
    参数 = {"p": project_id, "w": wid, "hashes": list(哈希们)}
    节点表 = dict(c.execute(text("""
        select distinct on (logical_hash) logical_hash, nodes from workflow_versions
         where project_id=:p and workflow_id=:w and logical_hash=any(:hashes)
         order by logical_hash, version_no desc"""), 参数).all())
    代理 = {h: _代理引用(节点表.get(h)) for h in 哈希们}
    绑定 = _代理绑定(c, project_id, {a for xs in 代理.values() for a in xs})
    依赖表 = {h: set(_用的依赖(节点表.get(h))) | {绑定[a] for a in 代理[h] if a in 绑定} for h in 哈希们}
    全部 = {d for ds in 依赖表.values() for d in ds}
    现在 = _依赖指纹(c, project_id, 全部)
    旧 = _依赖指纹旧(c, project_id, [x for x in 全部 if x and not x.startswith("tool:")])
    范围 = RSCOPE.快照条件(参数, 门店)
    rs = c.execute(text("""select definition_ref, definition_hash, execution_mode from execution_runs r
                            where project_id=:p and kind='workflow' and status='succeeded' and archived_at is null
                              and created_at<=statement_timestamp() and execution_mode in ('mock','live')
                              and definition_ref->>'id'=:w and definition_hash=any(:hashes)
                              and definition_ref->>'kind' in ('graph_draft', 'workflow_version')""" + 范围), 参数).mappings()
    模式 = {h: set() for h in 哈希们}
    for x in rs:
        h, ref = x["definition_hash"], x["definition_ref"] or {}
        if (_整条运行证据(ref) and ST1.结果还算数吗(ref, h, h)[0]
                and RL.依赖没变吗(ref.get("依赖指纹"), 现在, 依赖表[h], 旧=旧)):
            模式[h].add(x["execution_mode"])
    return {h: sorted(ms) for h, ms in 模式.items()}


def _整条运行证据(ref):
    """同逻辑哈希仅证明图相同，回放、预览和隔离演练不证明真实链路跑通。"""
    if _单步证据(ref) or ref.get("kind") not in ("graph_draft", "workflow_version"):
        return False
    if ref.get("跑法") not in (None, "正常", "连接测试", "集成验证", "评测"):
        return False
    return ("合成用例" not in ref and ref.get("人工决定") != "合成"
            and ref.get("真实业务读写") not in (False, "false")
            and ref.get("回放源") is None and ref.get("回放") is None)


def _单步证据(ref):
    # 旧记录即使错误标成整条，指定了单个节点也只能当作单步调试。
    return ref.get("kind") == "step_test" or ref.get("node_id") is not None


def _验证记录(c, project_id, wid, 版本哈希, 条数=20, *, 门店=None):
    """能拿来做发布判定的测试记录(DF-01 §5.2-6):**只认对着这一版逻辑的那几次**。

    整条试运行 / 跑这一版的运行比 definition_hash;单步测试比受理时记下的「草稿哈希」。
    规则真调 runtime/单步测试.py::结果还算数吗 —— 和运行详情里「还算数吗」是同一个函数,两处不会说法不一。
    对不上的照数报出来(不是悄悄扔掉):「测过 30 次」和「对着这一版测过 2 次」是两件事。"""
    import 单步测试 as ST1
    params = {"p": project_id, "w": wid}
    范围 = RSCOPE.快照条件(params, 门店)
    rs = c.execute(text("""select id, status, definition_ref, definition_hash, execution_mode, created_at
                            from execution_runs r
                            where project_id=:p and kind='workflow' and archived_at is null and definition_ref->>'id'=:w
                              and definition_ref->>'kind' in ('graph_draft', 'step_test', 'workflow_version')
                            """ + 范围 + " order by created_at desc,id desc limit 500"), params).mappings().all()
    算, 不算 = [], 0
    for x in rs:
        ok, _ = ST1.结果还算数吗(x["definition_ref"], x["definition_hash"], 版本哈希)
        if ok:
            算.append(x)
        else:
            不算 += 1
    return {"对得上": len(算), "对不上不算": 不算, "看了最近几次": len(rs),
            "跑通模式": _跑通模式(c, project_id, wid, 版本哈希, 门店),
            "条目": [{"运行": x["id"], "状态": x["status"], "模式": x["execution_mode"],
                     "种类": "单步测试" if _单步证据(x["definition_ref"] or {}) else "整条流程",
                     "步骤": (x["definition_ref"] or {}).get("node_id"),
                     "跑法": (x["definition_ref"] or {}).get("跑法") or "正常",
                     "时间": x["created_at"].isoformat()} for x in 算[:条数]],
            "说法": "只列对着这一版逻辑跑的;流程改过之前或之后跑的不算这一版的验证"}


# ── 版本历史:命名 / 删除(10-27,用户确认照 Dify;适配分析「照抄但要改:生产在用的不能删」)──────────
# **冻结版本那一行一个字都不改** —— 名字和「删掉了」记在 workflow_version_marks 上。
# 改版本行会让「冻结」失效:内容哈希、发布清单、运行记录都指着它。
def _版本标记(c, me, project_id, wid, vid, **改):
    v = c.execute(text("select id from workflow_versions where project_id=:p and workflow_id=:w and id=:v"),
                  {"p": project_id, "w": wid, "v": vid}).scalar()
    if not v:
        raise _错(404, "NOT_FOUND", "没有这个版本", "回「版本与发布」刷新一下")
    已 = c.execute(text("select id from workflow_version_marks where project_id=:p and version_id=:v for update"),
                   {"p": project_id, "v": vid}).scalar()
    if not 已:
        c.execute(text("""insert into workflow_version_marks (id, organization_id, project_id, workflow_id, version_id,
                              created_at, created_by, updated_at, revision)
                          values (:i, :o, :p, :w, :v, now(), :by, now(), 1)"""),
                  {"i": _新id("wvm"), "o": me.org_id, "p": project_id, "w": wid, "v": vid, "by": me.user_id})
    设 = ", ".join(f"{k}=:{k}" for k in 改)
    c.execute(text(f"""update workflow_version_marks set {设}, updated_at=now(), revision=coalesce(revision,0)+1
                       where project_id=:p and version_id=:v"""), {"p": project_id, "v": vid, **改})


@router.patch(前缀 + "/workflows/{wid}/versions/{vid}")
async def 给版本起名(project_id: str, wid: str, vid: str, request: Request,
                 if_match: str = Header(default=None, alias="If-Match"),
                 me: 身份 = Depends(要权限("改编排草稿"))):
    """If-Match = 详情列表里这一版的「标记revision」(还没起过名字是 0)—— 两个人同时改名,后存的不许悄悄盖掉前一个"""
    if not if_match:
        raise _错(409, "IF_MATCH_REQUIRED", "改名字要带 If-Match",
                  "用详情列表里这一版的「标记revision」—— 两个人同时改,后到的不许悄悄盖掉先到的")
    体 = await request.json()
    名 = (体.get("名称") or "").strip()
    if len(名) > 40:
        raise _错(422, "VALIDATION", "名字太长了(最多 40 个字)", "写短一点,细节写在变更说明里", field_errors={"名称": "最多 40 个字"})
    with 事务() as c:
        现 = c.execute(text("select revision from workflow_version_marks where project_id=:p and version_id=:v for update"),
                       {"p": project_id, "v": vid}).scalar() or 0
        if str(现) != str(if_match).strip('"'):
            raise _错(409, "REVISION_CONFLICT", f"这一版的名字刚被别人改过(你拿到的是 {if_match},现在是 {现})", "刷新一下再改")
        _版本标记(c, me, project_id, wid, vid, version_name=名 or None)
        _审计(c, me, "workflow.version.name", {"工作流": wid, "版本": vid, "名称": 名 or None})
        新 = c.execute(text("select revision from workflow_version_marks where project_id=:p and version_id=:v"),
                       {"p": project_id, "v": vid}).scalar()
    return {"id": vid, "名称": 名 or None, "标记revision": 新}


@router.delete(前缀 + "/workflows/{wid}/versions/{vid}")
def 删掉版本(project_id: str, wid: str, vid: str, me: 身份 = Depends(要权限("生产审核/发布/回滚"))):
    """从列表里藏起来,版本行不删。**任何环境正在用的、还有没跑完的运行在用的,不能删** ——
    Dify 只拦生产在用的;停在人工核对里的运行恢复时要按它的图接着跑,删了就找不到了。"""
    import release as RL
    with 事务() as c:
        在用 = [{"test": "测试", "staging": "预发", "production": "生产"}.get(e, e) for e in RL.环境们
                if ((_生产版本(c, project_id, wid, e) or {}).get("版本id")) == vid]
        if 在用:
            raise _错(409, "VERSION_IN_USE", f"{'、'.join(在用)}环境正在跑这一版,不能删",
                      "先把那个环境切到别的版本,再来删")
        没完 = c.execute(text("""select count(*) from execution_runs where project_id=:p
                                   and definition_ref->>'version_id' = :v
                                   and status in ('queued', 'running', 'waiting_approval', 'waiting_external')"""),
                         {"p": project_id, "v": vid}).scalar()
        if 没完:
            raise _错(409, "VERSION_HAS_LIVE_RUNS", f"还有 {没完} 次运行在用这一版没跑完(排队 / 在跑 / 等人核对)",
                      "等它们跑完或取消之后再删 —— 删了之后它们恢复时找不到自己的图")
        _版本标记(c, me, project_id, wid, vid, removed_by=me.user_id)
        c.execute(text("update workflow_version_marks set removed_at=now() where project_id=:p and version_id=:v"),
                  {"p": project_id, "v": vid})
        _审计(c, me, "workflow.version.remove", {"工作流": wid, "版本": vid})
    return {"id": vid, "已删": True, "note": "只是不在列表里显示了;跑过它的运行、出过的发布清单照样能打开"}


@router.post(前缀 + "/workflows/{wid}/archive")
async def 归档工作流(project_id: str, wid: str, request: Request, me: 身份 = Depends(要权限("生产审核/发布/回滚"))):
    """归档一条工作流(连同它的应用),**行不删** —— 跑过它的运行、出过的发布清单、调用记录都还指着它。
    11-13 加:正式项目里 e2e 测试堆了 176 条工作流(每条都发过生产),用户拍「现在就清,并加自动收尾」,而原来**没有任何归档口**。

    三道闸,任何一道不过都 409、什么都不改:
      ① 还有**没吊销的访问密钥**绑在它的应用上 —— 先吊销(吊销有自己的审计和理由);归档不替人吊销
      ② 还有没跑完的运行(排队 / 在跑 / 等人核对 / 等外部)在用它的任何一个版本
      ③ 开着聊天接管 —— 聊天助手正把问题转给它,先关接管
    要写理由(进审计)。已经归档的再点一次:什么都不改,照实说。"""
    体 = await request.json() if await request.body() else {}
    理由 = (体.get("理由") or "").strip()
    if len(理由) < 2:
        raise _错(422, "VALIDATION", "要写归档理由", "比如「e2e 测试残留」「流程已停用」", field_errors={"理由": "必填"})
    with 事务() as c:
        w = c.execute(text("""select id, name, archived_at, coalesce(chat_takeover_enabled, false) 接管
                                from workflows where project_id=:p and id=:w for update"""),
                      {"p": project_id, "w": wid}).mappings().first()
        if not w:
            raise _错(404, "NOT_FOUND", "没有这条工作流", "回列表重新进入")
        if w["archived_at"]:
            return {"id": wid, "已归档": True, "note": "早就归档了,这次什么都没改"}
        钥 = c.execute(text("""select count(*) from access_keys k join applications a
                                 on a.project_id=k.project_id and a.id=k.application_id
                               where k.project_id=:p and a.workflow_id=:w and k.revoked_at is null
                                 and k.archived_at is null and (k.expires_at is null or k.expires_at > now())"""),
                       {"p": project_id, "w": wid}).scalar()
        if 钥:
            raise _错(409, "WORKFLOW_HAS_LIVE_KEYS", f"还有 {钥} 把访问密钥没吊销,外面的系统还能调它",
                      "先在「访问接口」里把这些密钥吊销(要写理由),再来归档")
        没完 = c.execute(text("""select count(*) from execution_runs r join workflow_versions v
                                   on v.project_id=r.project_id and v.id = r.definition_ref->>'version_id'
                                 where r.project_id=:p and v.workflow_id=:w
                                   and r.status in ('queued', 'running', 'waiting_approval', 'waiting_external')"""),
                         {"p": project_id, "w": wid}).scalar()
        if 没完:
            raise _错(409, "WORKFLOW_HAS_LIVE_RUNS", f"还有 {没完} 次运行没跑完(排队 / 在跑 / 等人核对)",
                      "等它们跑完或取消之后再归档 —— 归档了它们恢复时找不到自己的来路")
        if w["接管"]:
            raise _错(409, "WORKFLOW_CHAT_TAKEOVER_ON", "聊天接管还开着,聊天助手正把问题转给它",
                      "先关掉这条工作流的聊天接管,再来归档")
        c.execute(text("""update workflows set archived_at=now(), updated_at=now(), revision=revision+1
                           where project_id=:p and id=:w"""), {"p": project_id, "w": wid})
        应用 = c.execute(text("""update applications set archived_at=now(), updated_at=now(), revision=revision+1
                                  where project_id=:p and workflow_id=:w and archived_at is null returning id"""),
                         {"p": project_id, "w": wid}).scalars().all()
        _审计(c, me, "workflow.archive", {"工作流": wid, "名称": w["name"], "应用": list(应用)}, reason=理由)
    return {"id": wid, "已归档": True, "应用": list(应用),
            "note": "不在列表里了;跑过它的运行、发布清单、调用记录照样能打开"}


# ── 试运行 ─────────────────────────────────────────────────────────
# ── 测试样例与历史输入(10-26,方案 §8.1「保存样例、选择历史输入」)─────────────────
# 整条流程用的样例 node_id 为空;单步测试用的样例记着是哪一步。
# **用样例 / 沿用某次运行的输入跑,都由服务端按 id 取出来填进去** —— 没有「查看敏感输入」授权的人
# 看不到原文,但照样能拿它跑;原文不经过他的浏览器。看不到原文和用不了是两件事。
def _样例内容(c, project_id, wid, node_id, 样例id=None, 沿用运行=None, *, me):
    if 样例id:
        params = {"p": project_id, "i": 样例id, "w": wid}
        r = c.execute(text("""select node_id, input_snapshot from workflow_test_samples t
                               where project_id=:p and id=:i and workflow_id=:w and archived_at is null"""
                           + RSCOPE.样例范围(params, me)), params).mappings().first()
        if not r:
            raise _错(404, "NOT_FOUND", "这条样例不在了,可能刚被删掉", "刷新后重新选一条")
        if (r["node_id"] or None) != (node_id or None):
            raise _错(422, "VALIDATION", "这条样例是给别的步骤用的" if r["node_id"] else "这条样例是给整条流程用的",
                      "选一条给这一步存的样例" if node_id else "选一条给整条流程存的样例")
        return r["input_snapshot"] or {}
    params = {"p": project_id, "i": 沿用运行, "w": wid}
    r = c.execute(text("""select definition_ref, input_snapshot from execution_runs r
                           where project_id=:p and id=:i and definition_ref->>'id'=:w
                             and kind='workflow' and archived_at is null"""
                       + RSCOPE.范围(params, me)), params).mappings().first()
    if not r:
        raise _错(404, "NOT_FOUND", "这条流程没有这次运行", "从「最近的输入」里重新选")
    if not node_id:
        if _单步证据(r["definition_ref"] or {}):
            raise _错(422, "VALIDATION", "那次是单步测试,它的输入只是一步的,不能当整条流程的输入", "选一次整条流程的试运行")
        return r["input_snapshot"] or {}
    i = c.execute(text("""select input_ref from run_steps
                           where project_id=:p and execution_run_id=:r and node_id=:n and input_ref is not null
                           order by attempt desc limit 1"""), {"p": project_id, "r": 沿用运行, "n": node_id}).scalar()
    if i is None:
        raise _错(422, "VALIDATION", "那次运行没有记下这一步的输入(没跑到它,或是改版前跑的)", "换一次跑到过这一步的运行")
    v = json.loads(i)
    if isinstance(v, dict) and "__没存全__" in v:
        raise _错(422, "VALIDATION", "那次这一步的输入太长,只存了前一段,不能原样再用", "手动填一份,或换一次运行")
    return v


def _样例原文或形状(v, 看原文):
    from runs_api import 脱敏 as _形状
    return v if 看原文 else _形状(v)


@router.get(前缀 + "/workflows/{wid}/test-samples")
def 测试样例列表(project_id: str, wid: str, node_id: str = Query(default=None),
             me: 身份 = Depends(要权限("查看有权配置"))):
    看原文, _ = me.能("查看敏感输入/独立测试答案")
    with 连接() as c:
        params = {"p": project_id, "w": wid, "n": node_id}
        rs = c.execute(text("""select id, node_id, name, input_snapshot, source, source_run_id, note, created_at, created_by
                                from workflow_test_samples t
                               where project_id=:p and workflow_id=:w and archived_at is null
                                 and coalesce(node_id, '') = coalesce(cast(:n as text), '')"""
                            + RSCOPE.样例范围(params, me) + " order by created_at desc,id desc"), params).mappings().all()
    return {"看得到原文": bool(看原文), "items": [
        {"id": r["id"], "名称": r["name"], "步骤": r["node_id"], "来路": r["source"], "来自运行": r["source_run_id"],
         "说明": r["note"], "建于": r["created_at"] and r["created_at"].isoformat(), "建者": r["created_by"],
         "内容": _样例原文或形状(r["input_snapshot"], 看原文)} for r in rs]}


@router.get(前缀 + "/workflows/{wid}/recent-inputs")
def 最近的输入(project_id: str, wid: str, node_id: str = Query(default=None),
          me: 身份 = Depends(要权限("查看有权配置"))):
    """最近几次运行收到的输入 —— 整条流程的(试运行的输入快照),或某一步的(那一步记下的输入)。"""
    看原文, _ = me.能("查看敏感输入/独立测试答案")
    with 连接() as c:
        params = {"p": project_id, "w": wid, "n": node_id}
        scope = RSCOPE.范围(params, me)
        筛选 = """ where r.project_id=:p and r.kind='workflow' and r.archived_at is null
                    and r.definition_ref->>'id'=:w """ + scope
        最近 = " order by r.created_at desc,r.id desc limit 10"
        if node_id:
            # 与实际沿用输入一致，重试多次只展示最后一次有输入的尝试。
            rs = c.execute(text("""select r.id, r.status, r.created_at, s.input_ref as v
                    from execution_runs r join lateral (
                        select input_ref from run_steps
                         where project_id=r.project_id and execution_run_id=r.id
                           and node_id=:n and input_ref is not null
                         order by attempt desc limit 1
                    ) s on true""" + 筛选 + 最近), params).mappings()
            rs = [dict(r, v=json.loads(r["v"])) for r in rs]
        else:
            rs = c.execute(text("""select id, status, created_at, input_snapshot as v from execution_runs r"""
                                + 筛选 + """ and coalesce(definition_ref->>'kind','')<>'step_test'
                                and definition_ref->>'node_id' is null""" + 最近), params).mappings().all()
    return {"看得到原文": bool(看原文), "items": [
        {"运行": r["id"], "状态": r["status"], "时间": r["created_at"] and r["created_at"].isoformat(),
         "没存全": isinstance(r["v"], dict) and "__没存全__" in r["v"],
         "内容": _样例原文或形状(r["v"], 看原文)} for r in rs]}


@router.post(前缀 + "/workflows/{wid}/test-samples", status_code=201)
async def 存测试样例(project_id: str, wid: str, request: Request,
                me: 身份 = Depends(要权限("运行编排测试"))):
    """存一条样例。内容要么是这次填的(`输入`),要么**从某次运行原样拷**(`来自运行`)——
    后者在服务端拷,没授权看原文的人也能把一次跑得好的输入存下来。"""
    体 = await request.json()
    名 = (体.get("名称") or "").strip()
    node_id = 体.get("node_id") or None
    if not 名:
        raise _错(422, "VALIDATION", "样例要起个名字", "比如「宋制褙子 · 预算三千」,下次一眼认得出", field_errors={"名称": "必填"})
    if len(名) > 60:
        raise _错(422, "VALIDATION", "名字太长了", "60 个字以内", field_errors={"名称": "太长"})
    with 事务() as c:
        if not c.execute(text("select 1 from workflows where project_id=:p and id=:w"), {"p": project_id, "w": wid}).first():
            raise _错(404, "NOT_FOUND", "没有这条工作流", "回列表重新进入")
        if 体.get("来自运行"):
            内容, 来路, 源 = _样例内容(c, project_id, wid, node_id, 沿用运行=体["来自运行"], me=me), "来自运行", 体["来自运行"]
        else:
            内容, 来路, 源 = 体.get("输入"), "手填", None
            if not isinstance(内容, dict) or not 内容:
                raise _错(422, "VALIDATION", "样例里一项内容都没有", "先填好测试输入再存", field_errors={"输入": "不能空"})
        sid = _新id("smp")
        c.execute(text("""insert into workflow_test_samples (id, organization_id, project_id, workflow_id, node_id,
                              name, input_snapshot, source, source_run_id, note, created_at, created_by, updated_at, revision)
                          values (:i,:o,:p,:w,:n,:nm,cast(:v as jsonb),:s,:sr,:nt, now(), :u, now(), 1)"""),
                  {"i": sid, "o": me.org_id, "p": project_id, "w": wid, "n": node_id, "nm": 名,
                   "v": json.dumps(内容, ensure_ascii=False), "s": 来路, "sr": 源, "nt": 体.get("说明"), "u": me.user_id})
        _审计(c, me, "存测试样例", {"工作流": wid, "样例": sid, "步骤": node_id, "来路": 来路})
    return {"id": sid, "名称": 名, "来路": 来路}


@router.delete(前缀 + "/workflows/{wid}/test-samples/{sid}")
def 删测试样例(project_id: str, wid: str, sid: str, me: 身份 = Depends(要权限("运行编排测试"))):
    """归档,不物理删 —— 用它跑过的运行还指着它的来路。"""
    with 事务() as c:
        params = {"p": project_id, "w": wid, "i": sid}
        n = c.execute(text("""update workflow_test_samples t set archived_at=now(), updated_at=now(), revision=revision+1
                              where project_id=:p and workflow_id=:w and id=:i and archived_at is null"""
                           + RSCOPE.样例范围(params, me)), params).rowcount
        if not n:
            raise _错(404, "NOT_FOUND", "这条样例不在了", "刷新看看")
        _审计(c, me, "删测试样例", {"工作流": wid, "样例": sid})
    return {"id": sid, "已删": True}


@router.post(前缀 + "/execution-runs", status_code=202)
async def 发起运行(project_id: str, request: Request,
               idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
               me: 身份 = Depends(要权限("运行编排测试"))):
    """**202 + Run ID,一个模型都还没调**(§17.1)。

    Job + Outbox 在同一个事务里 —— 「写库」和「发队列」分成两件独立的事的话,
    它们之间一定有窗口:写库成功但没发出去 → 任务永远不被跑而库里它是「排队中」;
    发出去但写库回滚 → worker 捞到一个幽灵。**两个方向都难查,因为各自看起来都自洽。**
    """
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key",
                  "前端为这一次点击生成一个 UUID 放进 Idempotency-Key 头 —— "
                  "网络超时重发时它保证不会跑第二遍(也不会多花一次钱)")
    体 = await request.json()
    wid = 体.get("workflow_id")
    版本id = 体.get("workflow_version_id")          # 给了就跑冻结版本,否则跑草稿快照
    输入 = 体.get("输入") or {}
    # 模式不再由请求说了算(段 3,2026-10-24):每个 AI 步骤用**它自己选的那条连接**,
    # 选的是演示连接就是 mock、选的是真连接就真跑 —— 运行上记的 execution_mode 由下面按节点算出来
    if 体.get("模式") not in (None, "mock", "live"):
        raise _错(422, "VALIDATION", "模式只收 mock / live,或者不给", "一般不用给 —— 按每一步选的模型连接定")
    跑法 = _跑法(体)
    with 事务() as c:
        # 取定义:冻结版本优先(生产必须用版本;草稿只给调试)
        if 版本id:
            v = c.execute(text("""select * from workflow_versions
                                 where project_id=:p and id=:i"""),
                          {"p": project_id, "i": 版本id}).mappings().first()
            if not v:
                raise _错(404, "NOT_FOUND", "没有这个工作流版本", "回详情页选一个")
            定义 = {"definition_schema_version": v["definition_schema_version"],
                    "kind": "workflow", "nodes": v["nodes"], "edges": v["edges"],
                    "input_schema": v["input_schema"],
                    "output_schema": v["output_schema"]}
            来源 = {"kind": "workflow_version", "id": v["workflow_id"],
                    "version_id": 版本id, "version_no": v["version_no"]}
        else:
            d = c.execute(text("""select * from graph_drafts
                                 where project_id=:p and workflow_id=:i"""),
                          {"p": project_id, "i": wid}).mappings().first()
            if not d:
                raise _错(404, "NOT_FOUND", "没有这条工作流的草稿", "回列表重新进入")
            定义 = d["definition"] or {}
            来源 = {"kind": "graph_draft", "id": wid, "draft_revision": d["revision"]}
            if 体.get("样例id") or 体.get("沿用运行"):
                # 输入由服务端按 id 取 —— 没有原文授权的人也能用(原文不经过他的浏览器)
                输入 = _样例内容(c, project_id, wid, None, 体.get("样例id"), 体.get("沿用运行"), me=me)
                来源["输入来自"] = {"样例": 体.get("样例id")} if 体.get("样例id") else {"运行": 体.get("沿用运行")}
        if 跑法 != "正常":
            来源["跑法"] = 跑法
        输入 = _定时自填(定义, 输入, 来源)
        return _受理运行(c, me, project_id, 定义, 来源, 输入, idempotency_key, 体.get("上限"))


跑法们 = ("正常", "连接测试", "样例预览", "集成验证")


def _跑法(体):
    """试运行 / 单步测试的跑法(10-26,方案 §8.1)。正常 = 照现在这样;连接测试 = 模型真调、澜绣数据真读,
    **写入类业务动作不发给澜绣**,只记「本来会写什么」(Worker 的 _工具 里拦);
    样例预览 = 模型 / 检索 / 业务动作 / 人工核对都不真做,用每一步上次成功的输出(runner 的 样例);
    集成验证 = 照常真跑、写入真发,**只许写 IT- 测试客户**(Worker 发出前核一次,澜绣执行前再核一次)。"""
    v = (体.get("跑法") or "正常").strip()
    if v not in 跑法们:
        raise _错(422, "VALIDATION", "跑法只收「正常」「连接测试」「样例预览」「集成验证」", "不给就是正常",
                  field_errors={"跑法": "正常 / 连接测试 / 样例预览 / 集成验证"})
    return v


@router.post(前缀 + "/workflows/{wid}/steps/{node_id}/test-runs", status_code=202)
async def 单步测试(project_id: str, wid: str, node_id: str, request: Request,
               idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
               me: 身份 = Depends(要权限("运行编排测试"))):
    """只跑草稿里的这一步(10-26,方案 §8.1)。拼一张「开始 → 这一步 → 结束」的小图,
    **走试运行同一个受理口** —— 幂等、排队、按连接定 mock / 真跑、记用量、记输入输出、打码全是同一套。
    哪些步骤能单测、为什么写入类不行,见 runtime/单步测试.py 文件头。"""
    import 单步测试 as ST1
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key",
                  "前端为这一次点击生成一个 UUID 放进 Idempotency-Key 头 —— 网络超时重发时不会跑第二遍")
    体 = await request.json()
    输入 = 体.get("输入") or {}
    跑法 = _跑法(体)
    if not isinstance(输入, dict):
        raise _错(422, "VALIDATION", "测试输入格式不对", "每一项填一个值再试", field_errors={"输入": "要是一组「项: 值」"})
    with 事务() as c:
        d = c.execute(text("""select definition, revision from graph_drafts
                             where project_id=:p and workflow_id=:i"""),
                      {"p": project_id, "i": wid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条工作流的草稿", "回列表重新进入")

        def 工具读写(tv):
            if not tv:
                return None
            return c.execute(text("select side_effect_type from tool_versions where project_id=:p and id=:i"),
                             {"p": project_id, "i": tv}).scalar()
        try:
            小图, 要填 = ST1.拼小图(d["definition"] or {}, node_id, 工具读写=工具读写, 写入只演练=(跑法 == "连接测试"))
        except ST1.不能单测 as e:
            raise _错(422, "STEP_TEST_UNSUPPORTED", e.消息, e.建议)
        if 体.get("样例id") or 体.get("沿用运行"):
            输入 = _样例内容(c, project_id, wid, node_id, 体.get("样例id"), 体.get("沿用运行"), me=me)
            if not isinstance(输入, dict):
                raise _错(422, "VALIDATION", "那份输入的格式不对", "手动填一份再测")
        缺 = [f for f in 要填 if f not in 输入 or 输入[f] in (None, "")]
        if 缺:
            raise _错(422, "VALIDATION", f"还有 {len(缺)} 项没填,这次没有开始运行",
                      "把每一项都填上再测。这次一个模型都没调用,不花钱",
                      field_errors={f: "必填" for f in 缺})
        来源 = {"kind": "step_test", "id": wid, "node_id": node_id, "draft_revision": d["revision"],
                # 对着哪份草稿(DF-01 §5.2-6):小图自己的哈希和草稿对不上,另记当时草稿的逻辑哈希 ——
                # 草稿改过之后,这次结果就标「修改前的图跑的」,也进不了发布判定的验证记录
                "草稿哈希": _草稿哈希(d["definition"])}
        if 跑法 != "正常":
            来源["跑法"] = 跑法
        if 体.get("样例id") or 体.get("沿用运行"):
            来源["输入来自"] = {"样例": 体.get("样例id")} if 体.get("样例id") else {"运行": 体.get("沿用运行")}
        return _受理运行(c, me, project_id, 小图, 来源, {f: 输入[f] for f in 要填}, idempotency_key, 体.get("上限"))


def _草稿哈希(定义):
    """草稿的逻辑哈希;算不出(草稿是空的 / 里面有密钥明文)就 None —— 调用方按「说不清」处理,不猜。"""
    try:
        return DS.逻辑哈希(定义 or {})
    except Exception:
        return None


def _调试信息(c, project_id, r):
    """一次运行的调试信息(DF-01,方案 §5.2 第 2 / 5 / 6 条)。

    · 还算数吗:对着的那份图和**现在的草稿**比逻辑哈希(规则在 runtime/单步测试.py::结果还算数吗,判据真调它)
    · 第几次:单步测试才有 —— 这条工作流的这一步,连这次在内一共测过几次(每次都是新的一条运行,不覆盖上一次)
    · 费用:按这次运行的 trace 从 usage_ledger 现算;演示模型写「不花钱」,有算不出的笔数照实写,不当成 0"""
    import 单步测试 as ST1
    来源 = r["definition_ref"] or {}
    wid = 来源.get("id")
    出 = {"对着的图": None, "还算数": None, "说法": None, "第几次": None}
    if 来源.get("kind") in ("step_test", "graph_draft", "workflow_version") and wid:
        d = c.execute(text("select definition from graph_drafts where project_id=:p and workflow_id=:i"),
                      {"p": project_id, "i": wid}).scalar()
        现在 = _草稿哈希(d) if d is not None else None
        算数, 说法 = ST1.结果还算数吗(来源, r["definition_hash"], 现在)
        对着 = ST1.对着的草稿哈希(来源, r["definition_hash"])
        出.update({"对着的图": 对着, "现在的草稿": 现在, "还算数": 算数, "说法": 说法,
                  "对着哪一版": (f"v{来源['version_no']}" if 来源.get("kind") == "workflow_version" and 来源.get("version_no")
                              else "草稿")})
    if 来源.get("kind") == "step_test" and wid:
        出["第几次"] = c.execute(text("""select count(*) from execution_runs
             where project_id=:p and kind='workflow' and definition_ref->>'kind'='step_test'
               and definition_ref->>'id'=:w and definition_ref->>'node_id'=:n and created_at <= :t"""),
            {"p": project_id, "w": wid, "n": 来源.get("node_id"), "t": r["created_at"]}).scalar()
    费 = c.execute(text("""select coalesce(sum(amount) filter (where amount_known), 0) 已知,
                                 count(*) filter (where not amount_known) 算不出, count(*) 笔数
                            from usage_ledger where project_id=:p and trace_id=:t"""),
                  {"p": project_id, "t": r["trace_id"]}).mappings().first() if r["trace_id"] else None
    if r["execution_mode"] == "mock":
        出["费用"] = {"状态": "演示模型,不花钱", "金额": 0}
    elif not 费 or not 费["笔数"]:
        出["费用"] = {"状态": "还没有记账(运行没结束,或这次没调用要计费的服务)", "金额": None}
    else:
        出["费用"] = {"状态": "有算不出的" if 费["算不出"] else "已记账", "金额": float(费["已知"]),
                    "算不出笔数": int(费["算不出"])}
    return 出


def _受理运行(c, me, project_id, 定义, 来源, 输入, idempotency_key, 上限=None):
    """编译 + 建 trace / run / job / 事件 + 入箱,**在调用方的同一个事务里**。

    抽出来的理由(2026-10-24 聊天接管):聊天站发起被接管的工作流也要走这一整套,
    抄第二份的话,下次改受理(比如模式怎么算)只会改到一处,而两处都「能跑」。"""
    老 = c.execute(text("""select id, status, target_ref from jobs
                         where project_id=:p and idempotency_key=:k"""),
                   {"p": project_id, "k": idempotency_key}).mappings().first()
    if 老:
        RSCOPE.核对(c, project_id, me, (老["target_ref"] or {}).get("run_id"))
        return {"job_id": 老["id"], "status": 老["status"],
                "resource_id": (老["target_ref"] or {}).get("run_id"),
                "status_url": f"{前缀.format(project_id=project_id)}/jobs/{老['id']}",
                "trace_id": None,
                "note": "同一个幂等键 → **返回原任务,不新建**"}
    # **编译在这里做,不留到 worker**:配置错了要当场知道,
    # 而不是排队等一会儿再看到一条「失败」。
    try:
        计划 = CP.编译(定义, 依赖存在=_依赖查询(c, project_id, 本工作流=来源.get("id")))
    except CP.编译失败 as e:
        阻 = [p for p in e.问题们 if p["级别"] == V.阻断]
        raise _错(422, "VALIDATION", f"还有 {len(阻)} 处没配好,这次没有开始运行",
                  "按下面列出的逐处改好再试运行。这次一个模型都没调用,不花钱",
                  field_errors={(p["node_id"] or "图") + "." + (p["field_path"] or ""):
                                p["消息"] for p in 阻})
    # 这次运行算 mock 还是 live:**有一个 AI 步骤选了真连接就是 live**(而部署没明确选只跑 mock)
    # 11-05:原来只看 llm 步骤 —— 问题分类器 / 参数提取器也走模型连接,只有它们的流程选了真连接也一律跑成 mock,
    # 而且「发生产要真模型跑通」那道闸对它们永远过不去。三类一张表(用模型连接的步骤);
    # 闸判「有没有模型步」用的是它再加上 Agent 那一张(调模型的步骤,11-06)—— Agent 的连接在 Agent 版本上,这里取不到
    cvs = [n["config"].get("connection_version_id") for n in 定义.get("nodes") or []
           if n.get("type") in 用模型连接的步骤 and (n.get("config") or {}).get("connection_version_id")]
    cvs += _Agent步骤的连接(c, project_id, 定义.get("nodes"))      # Agent 的连接在 Agent 版本上(11-06)
    真的 = c.execute(text("""select count(*) from connection_versions where project_id=:p and id = any(:ids)
                               and coalesce(capabilities->>'execution_mode', '') <> 'mock'"""),
                     {"p": project_id, "ids": cvs}).scalar() if cvs else 0
    # 11-16(三期 3-1 之后):HTTP 请求步骤选了工具连接也算「选了真连接」—— 工具连接没有演示版,选了就是要真发。
    # 原来只看模型连接,**只有 HTTP 步骤的流程永远算 mock、一个字节都发不出去**(http_node e2e 第一版就是这么「跑成」的)。
    # 连接测试 / 评测跑法在 worker 的 _http 里照旧交替身,不受这里影响
    有HTTP连接 = any(n.get("type") == "http_request" and (n.get("config") or {}).get("connection_id")
                   for n in 定义.get("nodes") or [])
    # 11-20(三期 3-5 做通):知识检索选了资料库也算要真跑 —— 资料库没有演示版,选了就是要真查(worker 的 _retrieve 在非 live / 连接测试 / 评测时照旧交空替身)
    有检索 = any(n.get("type") == "retrieve" and (n.get("config") or {}).get("knowledge_base_id")
                for n in 定义.get("nodes") or [])
    模式 = "live" if ((真的 or 有HTTP连接 or 有检索) and not __import__("runtime_cfg").模型是mock()) else "mock"
    _要的 = sorted(set(_用的依赖(定义.get("nodes"))) | set(_Agent步骤的连接(c, project_id, 定义.get("nodes"))))
    if _要的:
        # 依赖指纹(DF-01 欠债,11-05):这一跑用的连接设置 / 工具父行是哪一份。探测会原地改 capabilities、
        # 工具目录能改 name / adapter(id 不变、哈希不变)—— 发生产的闸拿它判「那次跑通时的,现在还是不是这一份」
        来源 = {**来源, "依赖指纹": _依赖指纹(c, project_id, _要的)}
    job, run, trace = _新id("job"), _新id("xr"), _新id("tr")
    # trace 先建:execution_runs 有一条指向 traces 的复合外键
    c.execute(text("""
        insert into traces (id, organization_id, project_id, session_id, request_id,
            environment, started_at, created_at, created_by)
        values (:i,:o,:p,:s,:rq,:e, now(), now(), :u)
    """), {"i": trace, "o": me.org_id, "p": project_id, "s": run, "rq": job,
           "e": os.environ.get("APP_ENV", "development"), "u": me.user_id})
    c.execute(text("""
        insert into execution_runs (id, organization_id, project_id, kind,
            definition_ref, input_snapshot, definition_hash, principal, status,
            limits, environment, execution_mode, quality_evaluation_status,
            started_at, trace_id, idempotency_key,
            created_at, created_by, updated_at, revision)
        values (:i,:o,:p,'workflow',:dr,:isn,:dh,:pr,'queued',:lm,:env,:md,
                '未评', null, :t, :k, now(), :u, now(), 1)
    """), {"i": run, "o": me.org_id, "p": project_id,
           "dr": json.dumps(RSCOPE.受理来源(me, 来源, 输入), ensure_ascii=False),
           "isn": json.dumps(输入, ensure_ascii=False),
           "dh": 计划["逻辑哈希"], "pr": me.user_id,
           "lm": json.dumps(上限 or {"max_model_turns": 8},
                            ensure_ascii=False),
           "env": os.environ.get("APP_ENV", "development"),
           "t": trace, "k": idempotency_key, "u": me.user_id, "md": 模式})
    c.execute(text("""
        insert into jobs (id, organization_id, project_id, type, target_ref, status,
            attempts, max_attempts, snapshot_hash, idempotency_key,
            created_at, created_by, updated_at, revision)
        values (:i,:o,:p,'workflow_run',:t,'排队中',0,3,:sh,:k, now(), :u, now(), 1)
    """), {"i": job, "o": me.org_id, "p": project_id,
           "t": json.dumps({"run_id": run}, ensure_ascii=False),
           "sh": 计划["逻辑哈希"], "k": idempotency_key, "u": me.user_id})
    c.execute(text("""
        insert into job_events (id, organization_id, project_id, job_id, seq, kind,
            payload, at, created_at, created_by)
        values (:i,:o,:p,:j,1,'已受理',:pl, now(), now(), :u)
    """), {"i": _新id("je"), "o": me.org_id, "p": project_id, "j": job,
           # 「已受理」不是「开始」—— 到这一刻一个模型都还没调。
           # 写「开始」会让事件流上出现两个开始,读的人分不清真起点。
           "pl": json.dumps({"阶段": "排队", "说明": "已受理,等 worker 捞"},
                            ensure_ascii=False), "u": me.user_id})
    c.execute(text("""
        insert into run_events (id, organization_id, project_id, execution_run_id,
            seq, event_type, payload, occurred_at, created_at, created_by)
        values (:i,:o,:p,:r,1,'run.accepted',:pl, now(), now(), :u)
    """), {"i": _新id("re"), "o": me.org_id, "p": project_id, "r": run,
           "pl": json.dumps({"来源": 来源, "模式": 模式}, ensure_ascii=False),
           "u": me.user_id})
    OB.入箱(c, org=me.org_id, 项目=project_id, job_id=job, topic="workflow_run",
           payload={"run_id": run}, 新id=_新id("ob"))
    return {"job_id": job, "status": "排队中", "resource_id": run,
            "status_url": f"/api/v1/projects/{project_id}/jobs/{job}",
            "trace_id": None,
            "note": "**排队中,一个模型都还没调** —— 这正是 202 的含义。"
                    "Worker 捞到之后才真的跑(`make dev` 会把 worker 一起起来)"}


@router.get(前缀 + "/execution-runs")
def 运行列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置")),
           workflow_id: str = Query(default=None), limit: int = Query(20, ge=1, le=100),
           page: int = Query(1, ge=1)):
    """运行列表。

    ## 两个坑记在这儿(都不能写进下面那段 SQL 里)

    ⚠️ **① `:w` 必须显式 `cast(... as text)`。** 不转的话 PostgreSQL 推断不出它的类型
    (两次出现都在定不了类型的位置:`is null`,以及和 JSONB 取出来的 text 比较),
    直接 500 `AmbiguousParameter`。

    这条 bug 活下来的原因值得记:我手敲 curl 验的时候**只测了详情,没测不带参数的
    列表** —— 列表是最容易被认为「不用测」的那种接口,它看起来只是把详情少显示
    几个字段。抓到它的是 `docs/实现进度.md`:那份报告不问「你觉得验过了吗」,
    它问「测试**打过**这条路由吗」,而 10 条没打过的里第一条就藏着这个 500。

    ⚠️ **② 上面这段说明不能写成 SQL 注释。** 第一版我把它写进 `text()` 里的
    `--` 注释,而注释里有个中文冒号 —— **SQLAlchemy 把 `:那份报告不问` 当成了
    绑定参数名**,于是报「A value is required for bind parameter '那份报告不问'」。
    `text()` 里的 `--` 对 SQLAlchemy **不透明**,它只认 `:name` 这个词法。
    **SQL 字符串里不许出现 `:` 开头的自然语言。**
    """
    with 连接() as c:
        params = {"p": project_id, "w": workflow_id, "n": limit, "o": (page - 1) * limit}
        rs = c.execute(text("""
            select count(*) over () 全量, id, kind, definition_ref, status, completion_reason,
                   quality_evaluation_status, execution_mode, principal,
                   started_at, ended_at, trace_id
              from execution_runs r
             where project_id=:p
               and (cast(:w as text) is null
                    or definition_ref->>'id' = cast(:w as text))
               """ + RSCOPE.范围(params, me) + """
             order by coalesce(started_at, created_at) desc, id desc limit :n offset :o   -- 11-18:老运行 started_at 为空,只按它排等于没排
        """), params).mappings().all()
        # 10-28:总数原来是另一句 count、**没带 workflow_id 筛选** —— 一条工作流的「日志」页报的是整个项目的运行数
    出 = []
    for r in rs:
        出.append({
            "id": r["id"], "类型": r["kind"],
            "对象": (r["definition_ref"] or {}).get("id"),
            "版本": (r["definition_ref"] or {}).get("version_no")
                    or f"草稿 r{(r['definition_ref'] or {}).get('draft_revision')}",
            # **执行状态和任务达标状态分两列**(§14.2)——
            # 合成一列就没法回答「跑完了但没做成」这种最常见的情况
            "执行状态": r["status"],
            "执行状态中文": ST.找("execution_run")["中文状态"].get(r["status"], r["status"]),
            "停止原因": r["completion_reason"],
            "任务达标": r["quality_evaluation_status"],
            "模式": r["execution_mode"], "请求人": r["principal"],
            # 编辑器「运行历史」弹层要分得出整条试运行和单独测一步(11-15)
            "种类": {"step_test": "单独测一步", "graph_draft": "整条试运行", "workflow_version": "跑这一版"}.get(
                (r["definition_ref"] or {}).get("kind"), "其他"),
            "开始": r["started_at"].isoformat() if r["started_at"] else None,
            "结束": r["ended_at"].isoformat() if r["ended_at"] else None,
        })
    return {"items": 出, **分页信封(rs, page, limit)}


# 控制动作 → 它要把状态推到哪。**从状态机现读,不手抄一张表。**
_控制动作表 = (
    ("pause", "请求暂停", "pause_requested"),
    ("resume", "继续", "queued"),
    ("cancel", "请求取消", "cancel_requested"),
)


def _控制动作们(当前):
    """现在这个状态上,哪几个控制动作是合法的。

    ⚠️ **`cancel` 有两条路**:有些状态直接走到 `cancelled`(还没开跑,
    没有在途调用要掐),有些走到 `cancel_requested`。两条都算「能取消」——
    `runctl.py` 里那段逻辑就是这么判的,这里跟它一致。
    少判一条的表现是:界面藏掉一个其实能用的「取消」按钮,而没人知道为什么。
    """
    机 = ST.找("execution_run")
    去的地方 = set(机["流转"].get(当前) or [])
    出 = []
    for 名, 中文, 目标 in _控制动作表:
        能 = 目标 in 去的地方
        if 名 == "cancel" and not 能:
            能 = "cancelled" in 去的地方
        为什么 = (None if 能 else f"状态机里「{当前}」走不到「{目标}」—— "
                                f"它现在能去的是 {sorted(去的地方) or '哪儿都去不了(终态)'}")
        if 名 == "resume" and 当前 in ("waiting_approval", "waiting_external"):
            # 等人 / 等澜绣的运行**没有「手动继续」**:那件事办完自动接着跑(run_resume.排恢复)。
            # 手动继续只会把它排回队列却没有结果可接 —— worker 拿不到决定 / 回执,只能报错
            能, 为什么 = False, "它在等人工核对 / 澜绣回执 —— 办完会自动接着跑,不能手动继续"
        出.append({"动作": 名, "中文": 中文, "现在能吗": 能, "为什么不能": 为什么})
    # ⚠️ `reconcile` 单独列:它**不改状态**(只去问一次外部系统),
    # 所以只要不是终态就能做 —— 和上面三个的判据不是一回事。
    # 11-18:原来写「不是终态就能」,而状态机只许 running / pause_requested / cancel_requested → reconciling;
    # queued / paused / waiting_* 的运行页面摆了按钮,点了 409 BAD_TRANSITION。按状态机判,和上面三个一个口径
    能核 = "reconciling" in 去的地方
    出.append({"动作": "reconcile", "中文": "核实外部状态",
               "现在能吗": 能核,
               "为什么不能": (None if 能核
                          else ("已经是终态了,没有外部状态要核实" if 当前 in 机["终态"]
                                else f"状态机里「{当前}」走不到「reconciling」—— 它现在能去的是 {sorted(去的地方)}"))})
    return 出


# ── 原始日志(交互控件设计 §15 · L01–L07)──────────────────────────────
#
# **只读库里已经记下的原始记录**,不重新执行任何模型 / 工具 / SQL,不让模型生成「日志」:
#   run_events(只追加,事件原件)· run_steps(每次尝试一行)· tool_invocations(先登记意图、再登记结果)·
#   human_decisions(只追加)· bridge_calls(澜绣桥请求与回执)
# 原件按「查看敏感输入/独立测试答案」决定给不给 —— 和运行详情同一条规矩;没授权给的是**打码副本**,并且标明。
# 每条带「来源表 + 主键 + 字节数 + 内容指纹」:截断 / 打码 / 缺失分开标,不把子集说成全部(§15.2)。
_日志来源 = ("事件", "步骤尝试", "工具调用", "人工决定", "桥请求")


def _原始记录(c, project_id, rid):
    出 = []
    for r in c.execute(text("""select seq, event_type, step_id, payload_ref, payload, occurred_at from run_events
                               where project_id=:p and execution_run_id=:i order by seq"""), {"p": project_id, "i": rid}).mappings():
        出.append({"来源": "事件", "来源表": "run_events", "主键": f"seq={r['seq']}", "时间": r["occurred_at"], "节点": None,
                   "步骤": r["step_id"], "类型": r["event_type"], "是错误": "fail" in (r["event_type"] or "") or "error" in (r["event_type"] or ""),
                   "原件": r["payload"], "外部引用": r["payload_ref"]})
    步 = {}
    for r in c.execute(text("""select id, node_id, kind, attempt, status, execution_key, branch_key, skipped_reason,
                                      error_code, error_detail, input_ref, output_ref, started_at, ended_at
                                 from run_steps where project_id=:p and execution_run_id=:i
                                order by started_at nulls last, node_id, attempt"""), {"p": project_id, "i": rid}).mappings():
        步[r["id"]] = r["node_id"]
        出.append({"来源": "步骤尝试", "来源表": "run_steps", "主键": r["id"], "时间": r["started_at"] or r["ended_at"],
                   "节点": r["node_id"], "尝试": r["attempt"], "类型": f"{r['kind']}:{r['status']}", "是错误": bool(r["error_code"]),
                   "原件": {k: r[k] for k in ("status", "attempt", "execution_key", "branch_key", "skipped_reason", "error_code",
                                              "error_detail", "input_ref", "output_ref")}
                         | {"开始": r["started_at"] and r["started_at"].isoformat(), "结束": r["ended_at"] and r["ended_at"].isoformat()},
                   "外部引用": None})
    for r in c.execute(text("""select t.* from tool_invocations t join run_steps s on s.project_id=t.project_id and s.id=t.run_step_id
                               where t.project_id=:p and s.execution_run_id=:i order by t.intent_at nulls last"""),
                       {"p": project_id, "i": rid}).mappings():
        出.append({"来源": "工具调用", "来源表": "tool_invocations", "主键": r["id"], "时间": r["intent_at"] or r["responded_at"],
                   "节点": 步.get(r["run_step_id"]), "类型": f"tool:{r['status']}", "是错误": bool(r["error_code"]),
                   "原件": {k: r[k] for k in ("tool_version_id", "side_effect_type", "arguments_hash", "idempotency_key", "outcome",
                                              "status", "execution_mode", "result_ref", "duration_ms", "error_code", "error_detail",
                                              "needs_human_check")}
                         | {"登记意图": r["intent_at"] and r["intent_at"].isoformat(), "收到响应": r["responded_at"] and r["responded_at"].isoformat()},
                   "外部引用": r["result_ref"]})
    for r in c.execute(text("""select d.*, h.run_step_id from human_decisions d join human_requests h
                                 on h.project_id=d.project_id and h.id=d.human_request_id
                               where d.project_id=:p and h.execution_run_id=:i order by d.at"""), {"p": project_id, "i": rid}).mappings():
        出.append({"来源": "人工决定", "来源表": "human_decisions", "主键": r["id"], "时间": r["at"], "节点": 步.get(r["run_step_id"]),
                   "类型": f"human:{r['decision']}", "是错误": False,
                   "原件": {k: r[k] for k in ("actor", "decision", "edited_fields", "reason", "request_revision", "idempotency_key")},
                   "外部引用": None})
    for r in c.execute(text("""select * from bridge_calls where project_id=:p and execution_run_id=:i order by created_at"""),
                       {"p": project_id, "i": rid}).mappings():
        出.append({"来源": "桥请求", "来源表": "bridge_calls", "主键": r["id"], "时间": r["created_at"], "节点": r["node_id"],
                   "类型": f"bridge:{r['status']}", "是错误": bool(r["error_detail"]),
                   "原件": {k: r[k] for k in ("tool_name", "arguments_snapshot", "idempotency_key", "status", "result_output", "error_detail")}
                         | {"回执于": r["acked_at"] and r["acked_at"].isoformat()},
                   "外部引用": None})
    出.sort(key=lambda x: (x["时间"].isoformat() if x["时间"] else "9999", x["来源"]))
    return 出


# 带业务内容的字段才打码 —— 和运行详情同一口径(那里事件和步骤人人可见,只打码输入快照和输出)。
# 打得比详情页还多,就成了「同一条记录换个页面看不到」,人会以为是两份不同的数据
# 10-26:步骤尝试的 input_ref / output_ref 原来一直是空的,所以没进这张表也没漏过东西;
# 开始记每一步的输入输出之后它们装的就是客户原文,必须跟着打码。工具调用的 result_ref 同理(Agent 运行的工具结果),
# 它还会以「载荷在外部存储」再出现一次 —— 两处都要打,只打一处等于没打
_日志敏感键 = {"桥请求": ("arguments_snapshot", "result_output"), "人工决定": ("edited_fields", "reason"),
            "步骤尝试": ("input_ref", "output_ref"), "工具调用": ("result_ref",)}


def _日志条(x, 看原文):
    import hashlib
    原 = json.dumps(x["原件"], ensure_ascii=False, sort_keys=True, default=str)
    件, 打了 = x["原件"], False
    if not 看原文 and isinstance(件, dict):
        件 = dict(件)
        for k in _日志敏感键.get(x["来源"], ()):
            if 件.get(k) not in (None, {}, [], ""):
                件[k] = "***(要「查看敏感输入/独立测试答案」专项授权)"; 打了 = True
    return {"来源": x["来源"], "来源表": x["来源表"], "主键": x["主键"], "时间": x["时间"] and x["时间"].isoformat(),
            "节点": x["节点"], "步骤": x.get("步骤"), "尝试": x.get("尝试"), "类型": x["类型"], "是错误": x["是错误"],
            "原件": 件, "是打码副本": 打了,
            "字节数": len(原.encode()), "指纹": hashlib.sha256(原.encode()).hexdigest()[:16],
            "载荷在外部存储": (x["外部引用"] if 看原文 or x["来源"] != "工具调用" or not x["外部引用"]
                          else "***(要「查看敏感输入/独立测试答案」专项授权)")}


def _筛(rs, 节点, 来源, 只看错误, 尝试):
    return [x for x in rs if (not 节点 or x["节点"] == 节点 or x.get("步骤") == 节点)
            and (not 来源 or x["来源"] == 来源) and (not 只看错误 or x["是错误"])
            and (尝试 is None or x.get("尝试") == 尝试)]


@router.get(前缀 + "/execution-runs/{rid}/raw-log")
def 原始日志(project_id: str, rid: str, 节点: str = None, 来源: str = None, 只看错误: bool = False,
         尝试: int = None, 从: int = 0, 条数: int = 100, me: 身份 = Depends(要权限("查看有权配置"))):
    """L01–L05:看一次运行的原始记录。分页按位置游标续,**给出总数和这一页的范围**,不把前 N 条说成全部。"""
    看原文, _ = me.能("查看敏感输入/独立测试答案")
    条数 = max(1, min(int(条数 or 100), 500))
    with 连接() as c:
        r = c.execute(text("select id, definition_hash, definition_ref, status from execution_runs where project_id=:p and id=:i"),
                      {"p": project_id, "i": rid}).mappings().first()
        if not r:
            raise _错(404, "NOT_FOUND", "没有这次运行", "回运行列表")
        全 = _原始记录(c, project_id, rid)
    if 来源 and 来源 not in _日志来源:
        raise _错(422, "VALIDATION", f"来源只收 {list(_日志来源)}", "不给就是全部来源")
    中 = _筛(全, 节点, 来源, 只看错误, 尝试)
    页 = 中[从:从 + 条数]
    return {"运行": r["id"], "运行状态": r["status"], "定义哈希": r["definition_hash"], "定义来源": r["definition_ref"],
            "共": len(全), "筛选后": len(中), "这一页": [从, 从 + len(页)], "下一页从": (从 + len(页)) if 从 + len(页) < len(中) else None,
            "能看原文": bool(看原文), "条目": [_日志条(x, 看原文) for x in 页],
            "按来源": {k: sum(1 for x in 全 if x["来源"] == k) for k in _日志来源},
            "采集边界": "只列管理后台自己记下的五类原始记录(事件 / 步骤尝试 / 工具调用 / 人工决定 / 桥请求)。"
                       "模型请求与响应的原文在运行记录(traces / spans)那一侧,这里不重复列;"
                       "服务商内部过程拿不到,不承诺。查看不会重新执行任何东西。"}


@router.post(前缀 + "/execution-runs/{rid}/raw-log/export")
async def 导出原始日志(project_id: str, rid: str, request: Request, me: 身份 = Depends(要权限("查看有权配置"))):
    """L06:下载(单独一个接口,**每次导出记审计**)。附来源、定义版本、筛选范围、条数、整份指纹、缺口;
    原件还是副本跟着授权走,文件里写明。"""
    import hashlib
    体 = await request.json() if (request.headers.get("content-length") or "0") != "0" else {}
    看原文, _ = me.能("查看敏感输入/独立测试答案")
    with 事务() as c:
        r = c.execute(text("select id, definition_hash, definition_ref from execution_runs where project_id=:p and id=:i"),
                      {"p": project_id, "i": rid}).mappings().first()
        if not r:
            raise _错(404, "NOT_FOUND", "没有这次运行", "回运行列表")
        全 = _原始记录(c, project_id, rid)
        中 = _筛(全, 体.get("节点"), 体.get("来源"), bool(体.get("只看错误")), 体.get("尝试"))
        条 = [_日志条(x, 看原文) for x in 中]
        _审计(c, me, "导出原始日志", {"运行": rid, "条数": len(条), "原件": bool(看原文),
                                     "筛选": {k: 体.get(k) for k in ("节点", "来源", "只看错误", "尝试") if 体.get(k) not in (None, "", False)}})
    包 = {"运行": rid, "定义哈希": r["definition_hash"], "定义来源": r["definition_ref"],
          "是全部还是子集": "全部" if len(中) == len(全) else f"筛选子集({len(中)} / {len(全)})",
          "内容": "原件" if 看原文 else "部分打码(没有「查看敏感输入」授权:桥请求的参数 / 回执、人工决定的改动 / 理由、每一步的输入 / 输出、工具调用的结果打了码,其余是原件)",
          "导出人": me.user_id, "条目": 条,
          "缺口": [x["主键"] for x in 条 if x["载荷在外部存储"]] or None,
          "缺口说明": "「载荷在外部存储」的条目只带了引用,正文不在这份文件里" }
    包["整份指纹"] = hashlib.sha256(json.dumps(包, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    return 包


# ── 业务结果:「流程跑完了」和「业务上合格」分开说(10-26,方案 §8.2)──────────────
# 执行状态只说流程走没走完;这一栏用人话说「这次结果能不能用、差什么、下一步干什么」。
# 例:流程按定义跑完、但条件都不满足 → 不是「失败」,是「已完成,需补充资料」;某一步失败 → 说是哪一步、它自己的报错。
_停止原因说法 = {
    "missing_evidence": "流程跑完了,但没产出要求的结果(比如条件都不满足,或必需的结果没出来)",
    "max_turns": "到了这次运行允许的模型调用次数上限",
    "INPUT_MISSING": "使用者没填必填的内容",
    "END_OUTPUT_MISSING": "最后要返回的内容缺了几项",
    "BIND_MISSING_AT_RUNTIME": "某一步要用的数据取不到(前面那一步这一路没跑)",
    "MERGE_NO_CANDIDATE": "分支汇合的几路一个都没有结果",
    "NO_MODEL_CONNECTION": "选的模型在这个项目里找不到",
    "HUMAN_REVIEW_EXPIRED": "人工核对到期没人处理",
}


def _业务结论(状态, 原因, 步骤们, 等):
    失败步 = next((s for s in 步骤们 if s["status"] == "failed"), None)
    if 状态 == "succeeded":
        return {"结论": "已完成", "说明": "流程按定义跑完了。内容对不对还要人看(任务达标:未评)"}
    if 状态 == "incomplete":
        if 原因 == "max_turns":
            return {"结论": "没做完", "说明": _停止原因说法["max_turns"] + ";要么调高上限,要么减少要调模型的步骤"}
        return {"结论": "已完成,需补充资料",
                "说明": _停止原因说法.get(原因 or "missing_evidence", "流程跑完了,但结果不完整") + ";补上资料再跑一次"}
    if 状态 == "failed":
        细 = (失败步 or {}).get("error_detail") or {}
        if isinstance(细, str):
            try:
                细 = json.loads(细)
            except ValueError:
                细 = {"消息": 细}
        说 = 细.get("消息") or _停止原因说法.get(原因 or "", "") or "有一步没做成"
        return {"结论": "失败", "哪一步": 失败步 and 失败步["node_id"], "说明": 说, "下一步": 细.get("建议")}
    if 等:
        return {"结论": "进行中", "说明": "停着等人工核对" if 等.get("种类") == "human" else "停着等澜绣执行并回执"}
    return {"结论": ST.找("execution_run")["中文状态"].get(状态, 状态), "说明": ""}


def _连接测试注(结论, 跑法, 步骤们):
    """连接测试跑完,业务结果里写明「几处写入没真的执行」—— 不写的话,「已完成」会被读成「已经写进澜绣了」(10-26)。
    样例预览 / 集成验证同理:结论旁边写明这次是怎么跑的。"""
    if 跑法 == "样例预览":
        return dict(结论, 跑法="样例预览",
                    说明=(结论.get("说明") or "") + "。这是样例预览:模型、业务动作、人工核对都没真做,"
                         "每一步用的是它上次成功的输出 —— 只说明流程接得通,**不代表现在跑会得到这个结果,什么都没写**")
    if 跑法 == "集成验证":
        return dict(结论, 跑法="集成验证",
                    说明=(结论.get("说明") or "") + "。这是集成验证:写入真发给了澜绣,只写在 IT- 测试客户身上")
    if 跑法 != "连接测试":
        return 结论
    没写 = 0
    for s in 步骤们:
        try:
            if (json.loads(s["output_ref"]) if s["output_ref"] else {}).get("未执行"):
                没写 += 1
        except (ValueError, TypeError, AttributeError):
            pass
    return dict(结论, 跑法="连接测试",
                说明=(结论.get("说明") or "") + f"。这是连接测试:{没写} 处写入没有发给澜绣" + ("" if 没写 else "(这次没走到写入)"))


def _按回复先后(c, project_id, rid, 步骤们):
    """「直接回复」要按**执行的先后**排:同一批写进来的步骤 started_at 相同,按 node_id 排就乱了。
    事件 seq 才是真顺序 —— 取每一步「node.succeeded」那条事件的 seq。"""
    序 = {e["node_id"]: e["seq"] for e in c.execute(text("""
        select payload->>'node_id' as node_id, min(seq) as seq from run_events
         where project_id=:p and execution_run_id=:i and event_type='node.succeeded'
           and payload->>'kind'='answer' group by 1"""), {"p": project_id, "i": rid}).mappings()}
    return sorted(步骤们, key=lambda s: 序.get(s["node_id"], 1 << 30))


def _回复们(步骤们, 看原文=True):
    """这次运行里「直接回复」那几步说了什么,按发生顺序(10-27)。运行详情、试运行面板、聊天站取回复**都调这一处**。

    没有原文授权 → 只说「有一句、多长」,不给文字(和每一步的输入输出同一条打码规矩);
    回复太长被截过 → 给存下的前一段并标出来,不冒充是全文。"""
    出 = []
    for s in 步骤们:
        if s["kind"] != "answer" or s["status"] != "succeeded":
            continue
        try:
            v = json.loads(s["output_ref"]) if s["output_ref"] else {}
        except (ValueError, TypeError):
            v = {}
        全 = isinstance(v, dict) and "回复" in v
        文 = v["回复"] if 全 else (v.get("前一段") if isinstance(v, dict) else None)
        出.append({"节点": s["node_id"],
                   "文本": 文 if 看原文 else None,
                   "长度": len(文 or ""),
                   "没存全": not 全,
                   **({} if 看原文 else {"说明": "看回复原文要「查看敏感输入/独立测试答案」专项授权"})})
    return 出


@router.get(前缀 + "/workflows/{wid}/nodes/{nid}/last-run")
def 这一步上次运行(project_id: str, wid: str, nid: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """编辑器「上次运行」页签(工作流一期第三件,11-15;照 Dify)。

    这条流程、这一步**最近一次真跑到它**的记录(整条试运行 / 单独测这一步 / 跑某一版都算;没跑到它的「跳过」不算)。
    **和运行详情同一权限**,有「查看敏感输入」授权才给原文,**原文里的手机号前三后四、固话前三后三**(用户 11-22 拍)。
    整理和打码在 runtime/上次运行.py(不碰库,夹具真调它)。"""
    import 上次运行 as LR
    看原文, _ = me.能("查看敏感输入/独立测试答案")
    with 连接() as c:
        params = {"p": project_id, "n": nid, "w": wid}
        步 = c.execute(text("""
            select s.execution_run_id, s.node_id, s.status, s.attempt, s.error_code, s.error_detail,
                   s.input_ref, s.output_ref, s.started_at, s.ended_at
              from run_steps s join execution_runs r on r.project_id=s.project_id and r.id=s.execution_run_id
             where s.project_id=:p and s.node_id=:n and r.kind='workflow' and r.definition_ref->>'id'=:w
               and r.definition_ref->>'kind' in ('graph_draft', 'step_test', 'workflow_version')
               and s.status not in ('skipped', 'queued')
             """ + RSCOPE.范围(params, me) + """
             order by coalesce(s.ended_at, s.started_at) desc nulls last limit 1
        """), params).mappings().first()
        运行 = None
        if 步:
            运行 = c.execute(text("select * from execution_runs where project_id=:p and id=:i"),
                           {"p": project_id, "i": 步["execution_run_id"]}).mappings().first()
        包 = LR.整理(dict(步) if 步 else None, dict(运行) if 运行 else None, 看原文=看原文, 形状=_形状,
                    解析=lambda v: v if isinstance(v, (dict, list)) else _解析json(v))
        if 运行:
            # 还算不算数(跑完之后流程改过没有)、花了多少 —— 和运行详情「调试」那一栏同一个函数
            包["调试"] = _调试信息(c, project_id, 运行)
    return 包


def _解析json(v):
    try:
        return json.loads(v)
    except (ValueError, TypeError):
        return v


@router.get(前缀 + "/execution-runs/{rid}")
def 运行详情(project_id: str, rid: str, me: 身份 = Depends(要权限("查看有权配置"))):
    看原文, _ = me.能("查看敏感输入/独立测试答案")
    with 连接() as c:
        params = {"p": project_id, "i": rid}
        r = c.execute(text("select * from execution_runs r where project_id=:p and id=:i"
                           + RSCOPE.范围(params, me)), params).mappings().first()
        if not r:
            raise _错(404, "NOT_FOUND", "没有这次运行", "回运行列表")
        steps = c.execute(text("""
            select node_id, kind, status, attempt, execution_key, branch_key,
                   skipped_reason, error_code, error_detail, input_ref, output_ref, started_at, ended_at
              from run_steps where project_id=:p and execution_run_id=:i
             order by started_at nulls last, node_id
        """), {"p": project_id, "i": rid}).mappings().all()
        调试 = _调试信息(c, project_id, r)
        回复步 = _按回复先后(c, project_id, rid, steps)
        evs = c.execute(text("""
            select seq, event_type, payload, occurred_at from run_events
             where project_id=:p and execution_run_id=:i order by seq
        """), {"p": project_id, "i": rid}).mappings().all()
        等 = None
        if r["status"] in ("waiting_approval", "waiting_external"):
            # **挂着的运行要说清在等谁**(方案 §8.3「业务进度」):只写「运行中」的话,
            # 「在等人批」「在等澜绣」和「卡死了」长得一模一样
            停 = (r["resume_snapshot"] or {}).get("从") or r["current_step_id"]
            if r["status"] == "waiting_approval":
                h = c.execute(text("""select id, expires_at from human_requests
                                       where project_id=:p and execution_run_id=:i and status='pending'
                                       order by created_at desc limit 1"""),
                              {"p": project_id, "i": rid}).mappings().first()
                等 = {"种类": "human", "步骤": 停, "待办": h and h["id"],
                      "截止": h and h["expires_at"] and h["expires_at"].isoformat()}
            else:
                b = c.execute(text("""select id, tool_name, created_at from bridge_calls
                                       where project_id=:p and execution_run_id=:i and status='待执行'
                                       order by created_at desc limit 1"""),
                              {"p": project_id, "i": rid}).mappings().first()
                等 = {"种类": "external", "步骤": 停, "桥请求": b and b["id"], "工具": b and b["tool_name"],
                      "排于": b and b["created_at"].isoformat()}
    def _脱(v):
        if 看原文:
            return v
        return "***(要「查看敏感输入/独立测试答案」专项授权)" if v else v

    def _步(v):
        """每一步的输入输出(10-26)。有授权看原文;没有只给**形状**(项数和各项长度)——
        配流程的人靠形状就能看出「这一步收到的东西是空的 / 少了一项」,而不读到客户原文。"""
        if v is None:
            return None
        if not 看原文:
            return _形状(v)
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            return v
    return {
        "id": r["id"], "执行状态": r["status"],
        # ⚠️ **revision 必须给出来。** 暂停 / 继续 / 取消三条接口都要拿它做
        # `If-Match`(见 `runctl.py::_要键和锁`),而在这之前**任何读接口都不给** ——
        # 于是那三个动作在界面上**做不起来**:不是前端没写,是它拿不到必须带的值。
        # 2026-09-29 补的;同一天同一个洞在发布链和工具草稿上各有一处。
        # 判据 `tools/ifmatch_reachable_check.py` 现在盯着这件事。
        "revision": r["revision"],
        # ⚠️ **哪几个控制动作现在合法,由接口算,不让界面自己推。**
        #
        # 2026-09-29:页面控制按钮第一版**四个一起摆**,而 `queued` 的运行
        # 点「请求暂停」会回 `BAD_TRANSITION`(状态机只允许从 `running` 走)。
        # 那正是我在按钮那段注释里写的毛病:
        # > **「点了没用」比「没有这个按钮」更费时间** ——
        # > 它让人以为还能操作,然后花时间去找为什么没反应。
        #
        # 为什么不让前端按状态自己判:那等于把状态机在前端**再抄一遍**,
        # 而抄件会漂 —— 漂的表现是界面上摆着一个不合法的按钮,
        # 或者藏掉一个其实能用的,**两者都不报错**。
        # 所以这里从 `states.py` 现读,前端只管照着摆。
        "可执行的控制动作": _控制动作们(r["status"]),
        "在等什么": 等,
        "执行状态中文": ST.找("execution_run")["中文状态"].get(r["status"], r["status"]),
        "是终态吗": r["status"] in ST.找("execution_run")["终态"],
        "停止原因": r["completion_reason"],
        "停止原因说法": _停止原因说法.get(r["completion_reason"] or "", None),
        # 用人话说这次结果能不能用、差什么、下一步干什么(§8.2)—— 页面先摆这一栏,执行状态放在后面
        "业务结果": _连接测试注(_业务结论(r["status"], r["completion_reason"], [dict(x) for x in steps], 等),
                              (r["definition_ref"] or {}).get("跑法"), steps),
        "跑法": (r["definition_ref"] or {}).get("跑法") or "正常",
        # **两栏分开**(§16.4):succeeded 只说流程按定义跑完了、
        # 确定性输出检查过了,**不说明里面的事实都对**
        "任务达标": r["quality_evaluation_status"],
        "达标说明": "**`succeeded` 不等于任务达标**(§16.4)—— "
                    "里面的事实对不对要靠评测或人工,这一栏默认是「未评」",
        "模式": r["execution_mode"], "定义来源": r["definition_ref"],
        "逻辑哈希": r["definition_hash"], "请求人": r["principal"],
        "输入快照": _脱(r["input_snapshot"]),
        "输出": _脱(r["output_ref"]),
        "上限": r["limits"], "用量": r["usage_snapshot"],
        "trace_id": r["trace_id"],
        "步骤": [{"节点": s["node_id"], "类型": s["kind"], "状态": s["status"],
                "尝试": s["attempt"], "执行键": s["execution_key"],
                "走的分支": s["branch_key"], "为什么跳过": RSCOPE.受限内容(s["skipped_reason"], 看原文),
                "错误码": s["error_code"], "错误细节": RSCOPE.受限内容(s["error_detail"], 看原文),
                "按默认值继续": isinstance(s["error_detail"], dict) and s["error_detail"].get("处理") == "按默认值继续",
                "输入": _步(s["input_ref"]), "输出": _步(s["output_ref"]),
                "开始于": s["started_at"].isoformat() if s["started_at"] else None,
                "结束于": s["ended_at"].isoformat() if s["ended_at"] else None,
                "耗时毫秒": int((s["ended_at"] - s["started_at"]).total_seconds() * 1000)
                           if s["started_at"] and s["ended_at"] else None}
               for s in steps],
        # DF-01 §5.2:这次结果对着哪份图、还算不算数、第几次测这一步、花了多少
        "调试": 调试,
        # 前端据此决定写「原文」还是「只看得到形状」—— 不让它从值长什么样去猜
        "看得到原文": bool(看原文),
        # 「直接回复」那几步说的话(10-27,用户:「要呈现出来,不然测试时不好看结果」)—— 页面用对话气泡摆
        "回复们": _回复们(回复步, 看原文),
        "事件": [{"seq": e["seq"], "类型": e["event_type"], "载荷": RSCOPE.受限内容(e["payload"], 看原文),
                "时间": e["occurred_at"].isoformat() if e["occurred_at"] else None}
               for e in evs],
    }


# ── 开关监督(用户 10-28 拍;起因见交接「没人看着的一件」)──────────────────────────────────────
# 并行会话那三个技能就是这么丢的:后台一个默认值让它们没挂上,**功能测试照样全绿**,两天没人知道。
# 这里只回答两件事:**现在各开关是什么状态**、**最近谁把什么从什么改成了什么**。
# 「改了真生效没有」(聊天站眼里的接管清单和这里一致吗)由 tools/takeover_effect_check.py 真调聊天站的代码核对,不在这里猜。
开关们 = {   # 审计动作 → (开关名, 改了线上会变什么)。新加一种开关:写审计 + 登记在这里,tools/switch_registry_check.py 盯着
    "workflow.takeover": ("聊天接管", "打开后聊天站碰到这件事改走这条工作流的生产版,不再用技能"),
    "release.deploy": ("生产版本", "聊天接管和定时跑的就是生产指着的那一版"),
    "release.rollback": ("生产版本(回滚)", "同上:回滚 = 把生产指针切回旧的那一版"),
    "workflow.schedule": ("定时", "到点以设置人的身份跑生产版"),
    "workflow.schedule_disabled": ("定时(系统停用)", "生产版改成了用户输入 / Webhook 开头,系统把开着的定时关掉(11-21 复审 P1-04);要定时跑得把开始方式改回定时触发器、发布后重新打开"),
    "chat_task.switch": ("员工定时任务开关", "员工在聊天站建 / 停 / 归档一条定时 agent 任务,或系统因连续失败 / 人不在职自动停用(11-22,台账第九十条);开着的到点真调模型"),
    "chat_annotation.switch": ("标注回复总开关", "打开后聊天站对每个新问题先比对「启用」的标注,命中直接回标注答案不调工具(11-21;实时数据的问题在标注时已拦住)"),
    "chat_assistant.deploy": ("聊天助手生产版本", "聊天站读生产指着的那一版(现在只有店长助手接上了,读开头 / 结尾 / 工具 / 默认模型)—— 切了 30 秒内线上就变"),
}
# 也改线上行为、但开关不在这个后台的 —— 摆出来写明在哪、归谁,不装作没有
别处的开关 = [
    {"开关": "技能放行", "在哪": "澜绣后台「系统 → Skill 管理」(backend/lanxiu.db 的 skill_cfg)",
     "改了会变什么": "聊天站挂不挂这个技能。⚠️ 没登记过的第三方技能默认「待审查」= 不挂(10-28 三个经营分析技能就是这样两天没挂上)"},
    {"开关": "工具停用 / 超时 / 限流", "在哪": "澜绣后台「系统 → MCP 服务与工具」",
     "改了会变什么": "模型还能不能调那个工具、等多久"},
]


@router.get(前缀 + "/switches")
def 开关现状(project_id: str, me: 身份 = Depends(要权限("查看有权配置")), 天: int = Query(7, ge=1, le=90)):
    with 连接() as c:
        接管 = c.execute(text("""select id, name, takeover_skill_name, coalesce(chat_takeover_enabled, false) 开
                                  from workflows where project_id=:p and archived_at is null
                                   and takeover_skill_name is not null order by name"""),
                         {"p": project_id}).mappings().all()
        定时 = c.execute(text("""select s.workflow_id, w.name, s.cadence, s.fire_time, s.schedule_enabled
                                  from workflow_schedules s join workflows w on w.project_id=s.project_id and w.id=s.workflow_id
                                 where s.project_id=:p and s.schedule_enabled order by w.name"""),
                         {"p": project_id}).mappings().all()
        生产 = c.execute(text("""select w.id, w.name, v.version_no
                                  from applications a
                                  join workflows w on w.project_id=a.project_id and w.id=a.workflow_id
                                  join environment_bindings b on b.project_id=a.project_id and b.application_id=a.id
                                                             and b.environment='production'
                                  join release_manifests m on m.project_id=b.project_id and m.id=b.release_manifest_id
                                       and m.application_id=a.id and b.archived_at is null and m.archived_at is null
                                  join workflow_versions v on v.project_id=m.project_id and v.id=m.workflow_version_id
                                       and v.workflow_id=a.workflow_id and v.archived_at is null
                                 where a.project_id=:p and a.archived_at is null and w.archived_at is null order by w.name"""),
                         {"p": project_id}).mappings().all()
        变 = c.execute(text("""select at, actor, action, target_ref, reason from audit_events
                                where project_id=:p and action = any(:a) and at > now() - make_interval(days => :d)
                                order by at desc limit 200"""),
                       {"p": project_id, "a": list(开关们), "d": 天}).mappings().all()
        # 发布审计里记的是清单 id —— 翻成「哪条工作流的第几版」才看得懂
        清单们 = {x for r in 变 for k in ("release_id", "从", "到") for x in [(r["target_ref"] or {}).get(k)] if x}
        版 = {r["id"]: (r["wid"], r["name"], r["version_no"]) for r in c.execute(text("""
                select m.id, w.id wid, w.name, v.version_no from release_manifests m
                  join workflow_versions v on v.project_id=m.project_id and v.id=m.workflow_version_id
                  join workflows w on w.project_id=v.project_id and w.id=v.workflow_id
                 where m.project_id=:p and m.id = any(:i)"""), {"p": project_id, "i": list(清单们)}).mappings()} if 清单们 else {}
        名 = {r["id"]: r["name"] for r in c.execute(text("select id, name from workflows where project_id=:p"),
                                                    {"p": project_id}).mappings()}
    def 版本说(mid):
        return f"v{版[mid][2]}" if mid in 版 else ("还没发布" if mid is None else "(清单已不在)")
    变动 = []
    for r in 变:
        t, a = r["target_ref"] or {}, r["action"]
        前 = t.get("之前") or {}
        if a == "workflow.takeover":
            对象, 从, 到 = 名.get(t.get("workflow_id"), t.get("workflow_id")), \
                ("开" if 前.get("聊天接管") else "关") + (f" · {可接管技能.get(前.get('对应技能'), 前.get('对应技能'))}" if 前.get("对应技能") else ""), \
                ("开" if t.get("聊天接管") else "关") + (f" · {可接管技能.get(t.get('对应技能'), t.get('对应技能'))}" if t.get("对应技能") else "")
            if not 前:
                从 = "(这条审计早于记「之前」)"
        elif a in ("release.deploy", "release.rollback"):
            if t.get("environment") != "production":
                continue      # 测试 / 预发换版本不改线上行为
            新 = t.get("release_id") or t.get("到")
            对象 = 版[新][1] if 新 in 版 else "(清单已不在)"
            从, 到 = 版本说(t.get("从")), 版本说(新)
        elif a == "chat_assistant.deploy":
            # 原来这里只有三种,最后一支 else 就是定时 —— 加第四种不单开一支,它会被翻成一条乱码的定时记录
            对象, 从, 到 = t.get("名称") or t.get("角色键"), t.get("之前") or "还没指定", t.get("之后")
        elif a == "workflow.schedule":
            规 = t.get("规则") or {}
            对象 = 名.get(t.get("workflow_id"), t.get("workflow_id"))
            到 = ("开 · " if t.get("开着") else "关 · ") + f"{规.get('周期', '')} {规.get('时刻', '')}".strip()
            从 = ("(这条审计早于记「之前」)" if "之前" not in t else "还没设过" if not 前
                 else ("开 · " if 前.get("开着") else "关 · ") + f"{前.get('周期', '')} {str(前.get('时刻', ''))[:5]}")
        else:     # 登记了却没在这里写怎么翻的 —— 照实摆原始内容,不猜成别的那几种
            对象, 从, 到 = a, "(这种开关还没写怎么显示)", json.dumps(t, ensure_ascii=False)[:120]
        变动.append({"时间": r["at"].isoformat() if r["at"] else None, "谁": r["actor"], "开关": 开关们[a][0],
                     "对象": 对象, "从": 从, "到": 到, "理由": r["reason"]})
    return {
        "现状": {
            "聊天接管": [{"workflow_id": r["id"], "工作流": r["name"], "技能": r["takeover_skill_name"],
                          "技能中文": 可接管技能.get(r["takeover_skill_name"]), "开着": bool(r["开"])} for r in 接管],
            "生产版本": [{"workflow_id": r["id"], "工作流": r["name"], "版本": f"v{r['version_no']}"} for r in 生产],
            "开着的定时": [{"workflow_id": r["workflow_id"], "工作流": r["name"],
                            "规则": f"{r['cadence']} {str(r['fire_time'])[:5]}"} for r in 定时],
        },
        "最近变动": 变动, "天数": 天,
        "开关们": [{"审计动作": k, "开关": v[0], "改了会变什么": v[1]} for k, v in 开关们.items()],
        "别处的开关": 别处的开关,
        "note": "「现状」是这个后台记着的;**聊天站真按它在跑吗**另由 tools/takeover_effect_check.py 真调聊天站代码核对",
    }
