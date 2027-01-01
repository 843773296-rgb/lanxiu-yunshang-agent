#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行记录与调用链(规格 §17.1「运行记录」那一组)。

    GET /traces        运行记录列表
    GET /traces/{id}   运行详情 —— **调用树(trace / span)**

## M5:调用链页

交割文档里 `/debug`(调试后台 —— 单次运行的调用树)要在管理后台重建。
**重建不是搬**:澜绣那一页读的是澜绣自己的 span 表,
这里读的是管理后台自己的 `traces` / `spans` ——
而那两张表 2026-09-28 之前基本是空的(只有 Worker 的 mock 运行写过)。
是精排记账和 A1 上报让它们有了真内容。

## ⚠️ 「看得到 trace」不等于「看得到原文」

契约给 `GET /traces/{id}` 登记了字段权限 `查看敏感输入/独立测试答案`,
而 `deps.身份.看得到原文吗()` 早就写好了 —— **只差没有接口引用它**。
> 一条登记了却没被任何接口引用的能力,在权限矩阵上和「没实现」长得一模一样。

`input_ref` / `output_ref` 里是**真实业务内容**:检索实验室问的那句话、
门店助手上报的调用参数。所以默认**脱敏**:只给形状(项数和各项长度),
不给内容。有那条专项授权才给原文。

⚠️ 脱敏不是「截断到 100 字」—— 截断之后前 100 字仍然是原文。
这里给的是**项数和各项长度**,那是形状不是内容。
"""
import json as _json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "contract"))

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy import text

from db import 连接, 事务
from deps import 身份, 要权限, _错

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"

# 一次调用树最多展开多少个 span。**写死是故意的**(棘轮):
# 一棵几千个节点的树在界面上打不开,而「打不开」和「没有数据」长得一样。
最多几个span = 200


def 脱敏(值):
    """把一段 JSON 内容换成**形状**:项数和各项长度。

    ⚠️ **不是截断。** 截断到 100 字之后,那 100 字仍然是原文 ——
    而原文里第一句往往正是最敏感的那句(客户姓名、订单号)。
    形状能回答「这里有没有东西、大概多大」,而不泄露任何一个字。
    """
    if 值 is None:
        return None
    try:
        d = _json.loads(值) if isinstance(值, str) else 值
    except (ValueError, TypeError):
        return {"__不是JSON__": True, "字符数": len(str(值))}
    if isinstance(d, dict):
        # 自由键可能含有业务原文。编号只表示本次返回的排列顺序。
        return {f"字段 {i}": (f"<{type(v).__name__} · {len(str(v))} 字>" if v is not None else None)
                for i, v in enumerate(d.values(), 1)}
    if isinstance(d, list):
        return {"__列表__": len(d)}
    return {"__标量__": f"<{type(d).__name__} · {len(str(d))} 字>"}


成功的结束原因 = ("completed", "ok", "end_turn")          # end_turn:模型自然停下(SDK 的 stop_reason 直接落了库)
失败的结束原因 = ("failed", "error", "interrupted")


@router.get(前缀 + "/traces")
def 运行记录列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置")),
            limit: int = Query(30, ge=1, le=200), page: int = Query(1, ge=1),
            end_reason: str = Query(None), entry_kind: str = Query(None)):
    """运行记录列表。**每条要带「花了多少」和「有几步」** ——

    一个只有 id 和时间的列表,回答不了「哪次贵、哪次慢」,
    而那正是人打开这一页要找的东西。
    """
    with 连接() as c:
        # ⚠️ 先在 traces 自己身上挑出这一页(带总数),**再**只给这一页的几条算步数 / 花费。
        # 原来一句里 count(*) over () + 每行四个子查询 + offset:翻到后面的页,被跳过的每一行也要先算一遍,
        # 第 99999 页直接 60 秒超时(11-03 加翻页时测出来的)
        rs = c.execute(text("""
            with 页 as (
              select count(*) over () 全量, t.id, t.request_id, t.session_id, t.entry_kind, t.environment,
                     t.started_at, t.ended_at, t.end_reason, t.created_by, t.project_id
                from traces t
               where t.project_id=:p
                 and (cast(:er as text) is null or t.end_reason = cast(:er as text))
                 and (cast(:ek as text) is null or t.entry_kind = cast(:ek as text))
               order by t.started_at desc nulls last, t.id desc
               limit :n offset :o)
            select 页.全量, 页.id, 页.request_id, 页.session_id, 页.entry_kind, 页.environment, 页.started_at,
                   页.ended_at, 页.end_reason, 页.created_by,
                   (select count(*) from spans s
                     where s.project_id=页.project_id and s.trace_id=页.id) 步数,
                   (select count(*) from spans s
                     where s.project_id=页.project_id and s.trace_id=页.id
                       and s.error is not null) 出错的步数,
                   (select coalesce(sum(u.quantity), 0) from usage_ledger u
                     where u.project_id=页.project_id and u.trace_id=页.id) token数,
                   (select count(*) filter (where not u.amount_known)
                      from usage_ledger u
                     where u.project_id=页.project_id and u.trace_id=页.id) 金额未知的行数,
                   (select coalesce(sum(u.amount) filter (where u.amount_known), 0)
                      from usage_ledger u
                     where u.project_id=页.project_id and u.trace_id=页.id) 已知金额,
                   (select max(u.caller) from usage_ledger u
                     where u.project_id=页.project_id and u.trace_id=页.id) 调用方
              from 页
             order by 页.started_at desc nulls last, 页.id desc
        """), {"p": project_id, "er": end_reason, "ek": entry_kind, "n": limit,
               "o": (page - 1) * limit}).mappings().all()
    出 = []
    for r in rs:
        d = dict(r)
        d.pop("全量", None)   # 窗口函数算给整页的,不是这一行的属性
        # ⚠️ **金额未知就是 None,不是 0**(和 `/usage` 同一条规矩)。
        # 在这里填 0 的话,列表按金额排序会把「不知道花了多少」的排在最便宜那头。
        d["参考价"] = (float(d["已知金额"]) if not d["金额未知的行数"] else None)
        d["参考价算不出吗"] = bool(d["金额未知的行数"])
        # 11-21(复审 P2-08):只认**明确成功**的结束原因;failed / error / interrupted 是失败;还没结束 / 认不出的 → None(前端显示「未结束」),
        # 原来「不是 failed/error 就算成功」把 running 和空值都算成了成功。库里现有取值:completed / ok / failed / interrupted / end_turn / 空
        d["成功吗"] = (True if d["end_reason"] in 成功的结束原因 else False if d["end_reason"] in 失败的结束原因 else None)
        d["结束了吗"] = bool(d.get("ended_at")) or d["end_reason"] is not None
        出.append(d)
    # 页码分页(Dify 四页对标 DF-03 / §3.2「只取前 100 条且没有下页」,11-03):和运行列表**同一个**信封,不另写一份。
    # 排序加 id 兜底 —— 同一秒开始的两轮,不兜底的话翻页时顺序不定,会重复或漏一条
    from workflows_api import 分页信封
    return {"items": 出, **分页信封(rs, page, limit),
            "note": ("**「参考价」是按标价估的,不是账单。** 计量的硬事实是 token;"
                     "算不出参考价的那些显示「—」而不是 0")}


def _结论给谁看(核, 看得到原文):
    """聊天站推来的「结论 ↔ 证据逐句核对」(用户 2026-10-25 拍)。
    计数和每句的状态人人可见;**句子正文、理由、核对到的值**是回答原文的一部分(会带客户号、金额),
    跟 span 的入 / 出同一条授权(查看敏感输入)—— 没授权只给状态和出处的工具名 / 字段路径。"""
    if not 核:
        return None
    if 看得到原文:
        return 核
    return {"计数": 核.get("计数"), "说明": 核.get("说明"), "脱敏了": True,
            "句们": [{"状态": x.get("状态"),
                     "依据": [{"工具": d.get("工具"), "路径": d.get("路径")} for d in (x.get("依据") or [])]}
                    for x in (核.get("句们") or [])]}


def _验结论(结):
    """推送端给的逐句核对:{计数:{四种状态: 数}, 句们:[{句, 状态, ...}], 说明}。格式不对 422,不半存。"""
    if 结 is None:
        return None
    态 = ("已核对", "存在冲突", "缺少依据", "未判定")
    if (not isinstance(结, dict) or not isinstance(结.get("句们"), list) or len(结["句们"]) > 2000
            or not isinstance(结.get("计数"), dict) or any(k not in 态 for k in 结["计数"])
            or any(not isinstance(x, dict) or x.get("状态") not in 态 for x in 结["句们"])):
        raise _错(422, "VALIDATION", f"结论要给 {{计数, 句们}},状态只能是 {' / '.join(态)}", "检查推送端",
                  field_errors={"结论": "格式不对"})
    return 结


@router.get(前缀 + "/traces/{trace_id}")
def 运行详情(project_id: str, trace_id: str,
         offset: int = Query(0, ge=0),
         me: 身份 = Depends(要权限("查看有权配置"))):
    """一次运行的**调用树**。默认脱敏(§17.1 的字段权限)。

    一页最多 `最多几个span` 步;超过的用 `offset` 翻页(12-02,外部复审 V3.0 4.4,用户拍补上):
    返回 `总步数` / `从第几步` / `下一页从`(没有下一页是 null)。标注块要用根步骤,只在第一页给。

    ⚠️ 看得到 trace **不等于**看得到原文:`input_ref` / `output_ref` 里是
    真实业务内容。要原文得有 `查看敏感输入/独立测试答案` 这条专项授权。
    """
    看得到原文 = me.看得到原文吗()
    with 连接() as c:
        t = c.execute(text("""select * from traces
                             where project_id=:p and id=:i"""),
                      {"p": project_id, "i": trace_id}).mappings().first()
        if not t:
            # 404 而不是 403:**不泄露「这个 ID 在别的项目里存在」**
            raise _错(404, "NOT_FOUND", "没有这条运行记录", "回运行记录列表重新进入")
        ss = c.execute(text("""
            select id, parent_span_id, stage, started_at, ended_at,
                   cast(input_ref as text) 入, cast(output_ref as text) 出,
                   cast(error as text) 错, created_by
              from spans
             where project_id=:p and trace_id=:i
             order by started_at, id
             limit :n offset :o
        """), {"p": project_id, "i": trace_id, "n": 最多几个span + 1, "o": offset}).mappings().all()
        总步数 = c.execute(text("select count(*) from spans where project_id=:p and trace_id=:i"),
                         {"p": project_id, "i": trace_id}).scalar() or 0
        账 = c.execute(text("""
            select resource, source, provider, caller, world_date,
                   sum(quantity) token数,
                   count(*) filter (where not amount_known) 金额未知的行数,
                   coalesce(sum(amount) filter (where amount_known), 0) 已知金额
              from usage_ledger
             where project_id=:p and trace_id=:i
             group by 1,2,3,4,5
        """), {"p": project_id, "i": trace_id}).mappings().all()

    截断了 = len(ss) > 最多几个span
    ss = ss[:最多几个span]
    步们 = []
    for s in ss:
        d = {k: s[k] for k in ("id", "parent_span_id", "stage", "started_at",
                               "ended_at", "created_by")}
        d["出错了吗"] = s["错"] is not None
        if 看得到原文:
            d["入"] = s["入"]
            d["出"] = s["出"]
            d["错"] = s["错"]
        else:
            # **形状,不是截断** —— 见文件头
            d["入_形状"] = 脱敏(s["入"])
            d["出_形状"] = 脱敏(s["出"])
            d["错_形状"] = 脱敏(s["错"])
        步们.append(d)

    tr = dict(t)
    核 = tr.pop("claims_snapshot", None)   # ⚠️ 不跟着 trace 整行出去:里面有回答原句,要按权限另给(见 _结论给谁看)
    出 = {"trace": tr, "步们": 步们, "步数": len(步们), "总步数": 总步数, "从第几步": offset, "每页": 最多几个span,
         "下一页从": (offset + 最多几个span) if 截断了 else None, "结论": _结论给谁看(核, 看得到原文),
         "用量": [dict(x) for x in 账],
         "看得到原文吗": 看得到原文}
    if tr.get("entry_kind") == "聊天站" and offset == 0:   # 标注要根步骤 —— 只在第一页给   # ⚠️ entry_kind 是「聊天站」;聊天站来源 那个常量是 request_id 的前缀,不是这一列的值(第十五轮 e2e 栽的)
        # 标注回复(11-21):聊天站的一轮才有「标注」块 —— 能不能标、为什么、已标的那条。规则在 chat_annotations_api.可标注吗,这里不重写
        from chat_annotations_api import 标注块
        with 连接() as c:
            出["标注"] = 标注块(c, project_id, trace_id, me, ss)
    out_note = []
    if not 看得到原文:
        out_note.append(
            "**默认脱敏** —— `入`/`出` 只给了形状(项数和各项长度),"
            "不是原文截断:截断之后前几十字仍然是原文,而原文第一句"
            "往往正是最敏感的那句。要原文需要「查看敏感输入/独立测试答案」这条授权")
    if 截断了:
        # ⚠️ **截断要报出来。** 一棵被悄悄砍掉一半的调用树,
        # 看起来就像「这次运行只有这么多步」。
        out_note.append(f"⚠️ **这次运行一共 {总步数} 个步骤,这一页是第 {offset + 1}–{offset + len(步们)} 个** —— "
                        f"后面的没显示,不是没有;用 offset={offset + 最多几个span} 看下一页")
        出["被截断了"] = True
    if not 步们 and offset and 总步数:
        out_note.append(f"这次运行一共 {总步数} 个步骤,offset={offset} 已经翻过头了")
    elif not 步们:
        out_note.append("这条运行记录**一个步骤都没有** —— "
                        "trace 写进去了而 span 没有,那是服务端不一致,要人看")
    出["note"] = " / ".join(out_note) if out_note else None
    return 出


# ══════════════════════════════════════════════════════════════════════
# A3 接收端 + 智能体健康(M4 的第三页)
#
# ## 为什么「采纳率」要走上报,不能直接查澜绣的库
#
# 采纳/改判这件事**发生在应用层**(人在研判队列里签字或改判),
# 而「看某个 AI 配置改动的效果」按归属判据③属于**控制面**。
# 数据在那边、看在这边 —— 中间只能是一条上报链。
#
# 管理后台**绝不反过来查澜绣的库**:那会让两个台互相依赖,
# 而「谁先起来」这种问题会在部署时才暴露。
#
# ⚠️ 这也是交割文档里那条未定项(「改判回流走哪条路」)的答案 ——
# **判据推出来的,不用另外拍一次板**:和调用记录一样走上报。
#
# ## 为什么不能用「没有标准答案就不算」
#
# 上线之后**没有标准答案**(线上问题不是评测集里的题)。
# 能拿到的只有「人采纳了没有」。所以这一页的指标是采纳率,
# 而它**不是质量分** —— 采纳率高可能是因为人懒得改。
# 这件事要写在返回里,否则它会被当成质量分用。
# ══════════════════════════════════════════════════════════════════════

_判读 = {"采纳": "人直接用了智能体给的结论",
        "改判": "人改了结论 —— **这条最有价值**,它能回流成评测样本",
        "升级": "人没法判,升级给了别人",
        "作废": "这条根本不该由智能体处理"}


@router.post(前缀 + "/feedback", status_code=201)
async def 上报一次人工判读(project_id: str, request: Request,
                 idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
                 me: 身份 = Depends(要权限("运行评测"))):
    """应用层上报一次**人对智能体结论的处置**(A3)。

    入参:`{trace_id?, 外部trace?, 判读, 说明?, 世界日期?}`

    ⚠️ **`trace_id` 和 `外部trace` 至少给一个。** 前者是管理后台自己的
    trace(A1 上报时返回的那个),后者是澜绣自己的 id。
    两个都没有的话,这条判读**挂不到任何一次调用上** ——
    而一条挂不上的判读只能进总数,进不了「哪一版改配置之后采纳率变了」。
    """
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key",
                  "同一条判读重复上报不许算两次 —— 采纳率的分母会被撑大")
    体 = await request.json()
    判读 = (体.get("判读") or "").strip()
    tid = (体.get("trace_id") or "").strip() or None
    外部 = (体.get("外部trace") or "").strip() or None
    说明 = (体.get("说明") or "").strip() or None
    世界日期 = (体.get("世界日期") or "").strip() or None

    坏 = {}
    if 判读 not in _判读:
        坏["判读"] = f"只收 {sorted(_判读)} —— **不收任意字符串**:一个拼错的判读会自成一档"
    if not tid and not 外部:
        坏["trace_id"] = ("`trace_id` 和 `外部trace` 至少给一个 —— "
                         "挂不上调用的判读进不了「改了配置之后采纳率变没变」")
    if 世界日期:
        import re as _re
        if not _re.fullmatch(r"\d{4}-\d{2}-\d{2}", 世界日期):
            坏["世界日期"] = "要 YYYY-MM-DD(演示世界的日历日,不是时刻)"
    if 坏:
        raise _错(422, "VALIDATION", "上报的字段不合格",
                  "见 `澜绣云裳agent-两个台的功能交割.md` 里 A3 那一节", field_errors=坏)

    from db import 事务
    import uuid as _uuid
    import json as _j
    with 事务() as c:
        org = c.execute(text("select organization_id from projects where id=:p"),
                        {"p": project_id}).scalar()
        if tid:
            有 = c.execute(text("select 1 from traces where project_id=:p and id=:i"),
                           {"p": project_id, "i": tid}).first()
            if not 有:
                # ⚠️ **不静默改成 NULL 收下。** 收下之后这条判读看起来挂在
                # 一次调用上,而那次调用不存在 —— 比拒掉糟得多。
                raise _错(422, "TRACE_NOT_FOUND",
                          f"没有 trace {tid}", "确认 A1 上报时返回的 trace_id;"
                          "只有澜绣自己的 id 就放进 `外部trace`",
                          field_errors={"trace_id": "这个项目里没有这条运行记录"})
        # 幂等:同一个键只记一条
        # ⚠️ 查的是 `report_detail`(JSONB)不是 `note`(TEXT)——
        # `note->>` 当场报 `operator does not exist: text ->> unknown`。
        老 = c.execute(text("""select id from feedback
                             where project_id=:p
                               and (report_detail->>'幂等键') = :k
                             limit 1"""),
                       {"p": project_id, "k": idempotency_key}).scalar()
        if 老:
            return {"id": 老, "记了吗": False,
                    "note": "**同一个幂等键 → 返回原记录**,采纳率的分母没有被撑大"}
        fid = f"fb_{_uuid.uuid4().hex[:12]}"
        c.execute(text("""
            insert into feedback (id, organization_id, project_id, trace_id,
                verdict, note, report_detail, created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:t,:v,:note, cast(:rd as jsonb), now(), :u, now(), 1)"""),
                  {"i": fid, "o": org, "p": project_id, "t": tid, "v": 判读,
                   # `note` 是 TEXT,**给人看的一句话**;结构化的进 report_detail
                   "note": 说明,
                   "rd": _j.dumps({"幂等键": idempotency_key, "说明": 说明,
                                   "外部trace": 外部, "世界日期": 世界日期},
                                  ensure_ascii=False),
                   "u": me.user_id})
    return {"id": fid, "记了吗": True, "判读": 判读, "它的意思": _判读[判读],
            "挂在": ("管理后台的 trace" if tid else "只有外部 id(挂不到调用链上)"),
            "note": ("**采纳率不是质量分** —— 采纳率高也可能是因为人懒得改。"
                     "最有价值的是「改判」那一档:它能回流成评测样本")}


@router.get(前缀 + "/agent-health")
def 智能体健康(project_id: str, me: 身份 = Depends(要权限("查看有权配置")),
           天: int = Query(30, ge=1, le=365)):
    """上线之后的健康度。**指标是采纳率,而它不是质量分。**

    ⚠️ 线上问题不在评测集里,所以**没有标准答案** —— 能拿到的只有
    「人采纳了没有」。这一页要说清这个区别,否则采纳率会被当成质量分用。
    """
    with 连接() as c:
        总 = c.execute(text("""
            select count(*) 判读数,
                   count(*) filter (where verdict = '采纳') 采纳数,
                   count(*) filter (where verdict = '改判') 改判数,
                   count(*) filter (where trace_id is not null) 挂上调用链的,
                   count(distinct trace_id) 涉及几次调用
              from feedback
             where project_id=:p and archived_at is null
               and created_at > now() - (:d || ' days')::interval
        """), {"p": project_id, "d": 天}).mappings().first()
        分档 = c.execute(text("""
            select verdict 判读, count(*) n from feedback
             where project_id=:p and archived_at is null
               and created_at > now() - (:d || ' days')::interval
             group by 1 order by n desc
        """), {"p": project_id, "d": 天}).mappings().all()
        调用数 = c.execute(text("""
            select count(*) from traces
             where project_id=:p and started_at > now() - (:d || ' days')::interval
        """), {"p": project_id, "d": 天}).scalar()

    n = 总["判读数"] or 0
    出 = {"时间范围": f"最近 {天} 天",
         "判读数": n, "这段时间的调用数": 调用数 or 0,
         "分档": [dict(x) for x in 分档],
         "挂上调用链的": 总["挂上调用链的"] or 0,
         # ⚠️ **没有判读时采纳率是 None,不是 0。**
         # 0 会被读成「一条都没被采纳」,而真相是「还没有人判过」。
         "采纳率": (round((总["采纳数"] or 0) * 100 / n, 1) if n else None),
         "改判率": (round((总["改判数"] or 0) * 100 / n, 1) if n else None),
         "采纳率是未知吗": (n == 0)}
    说 = ["**采纳率不是质量分** —— 采纳率高也可能是因为人懒得改。"
         "上线之后没有标准答案(线上问题不在评测集里),能拿到的只有这个"]
    if n == 0:
        说.append("**还没有任何人工判读** —— 采纳率显示「未知」而不是 0:"
                  "0 意味着「一条都没被采纳」,未知意味着「还没有人判过」。"
                  "要有数据,澜绣那边得接上 A3 上报(`POST /feedback`)")
    elif 调用数 and n < 调用数 * 0.1:
        # ⚠️ 覆盖率低的时候要说,否则一个 90% 的采纳率会被当成全局结论,
        # 而它可能只来自被人挑出来看的那几条。
        说.append(f"⚠️ **覆盖率低**:{调用数} 次调用里只有 {n} 条有判读。"
                  f"这个采纳率只代表被看过的那些,**不能当成全局结论**")
    未挂上 = n - (总["挂上调用链的"] or 0)
    if 未挂上:
        说.append(f"{未挂上} 条判读**没挂到调用链上**(只有外部 id)—— "
                  f"它们进得了总数,进不了「改了配置之后采纳率变没变」")
    出["说明"] = " / ".join(说)
    return 出


# ══════════════════════════════════════════════════════════════════════
# M4/M5 最后两页:回归验收 + 实验对比(评测中心)
#
# ⚠️ **「回归验收」不是「跑一遍看分数」。** 规格 §18 要求四个东西同时在场:
# 候选 + 基线 + 冻结的数据版本 + 记录在案的判据版本。
# 缺任何一个,跑出来的数**看起来仍然是个分数** —— 而那是这一组的核心危险:
# 不可比的两个数放在一起,读的人会当成「涨了 / 跌了」。
# ══════════════════════════════════════════════════════════════════════

import evals as EV


@router.get(前缀 + "/evaluations")
def 评测列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置")),
         limit: int = Query(30, ge=1, le=200)):
    """评测实验列表。

    ⚠️ 契约给这条登记了字段权限「查看敏感输入/独立测试答案」——
    **独立测试集的题面和标准答案要额外授权**:
    一套独立验收集的答案一旦被人看到,它就再也不能当独立验收用了。
    所以这里只给实验的**元信息**,不给任何题面。
    """
    with 连接() as c:
        rs = c.execute(text("""
            select count(*) over () 全量, e.id, e.candidate_ref, e.baseline_ref, e.dataset_version_id,
                   e.scorer_version, e.status, e.job_id, e.created_at, e.executor_code, e.end_reason_code,
                   (select count(*) from evaluation_items i
                     where i.project_id=e.project_id and i.evaluation_id=e.id) 题数
              from evaluations e
             where e.project_id=:p and e.archived_at is null
             order by e.created_at desc limit :n
        """), {"p": project_id, "n": limit}).mappings().all()
    出 = []
    for r in rs:
        d = dict(r)
        d.pop("全量", None)   # 窗口函数算给整页的,不是这一行的属性
        # ⚠️ **「有没有基线」是显式字段。** 没有基线的分数不能当结论,
        # 而一个只显示分数的列表会让人把它当结论用。
        d["有基线吗"] = bool(d["baseline_ref"])
        d["能当结论吗"] = bool(d["baseline_ref"]) and bool(d["dataset_version_id"]) \
            and bool(d["scorer_version"])
        if d["能当结论吗"] and d["status"] != "已完成":
            # ⚠️ 四样都在也不够:**没跑完的评测不能当结论**(11-05,DF-05)。排队中 / 执行中的分数还在变,
            # 超时 / 超出费用上限 / 已取消的只收回了一部分题 —— 拿它和别的评测比,分母不一样
            d["能当结论吗"] = False
            d["为什么不能当结论"] = (f"这次评测是「{d['status']}」,不是「已完成」—— "
                                  f"没跑完的评测只收回了一部分题,分数还在变或者分母不全")
        elif not d["能当结论吗"]:
            缺 = [名 for 名, v in (("基线", d["baseline_ref"]),
                                 ("数据集版本", d["dataset_version_id"]),
                                 ("判据版本", d["scorer_version"])) if not v]
            d["为什么不能当结论"] = (
                f"缺 {'、'.join(缺)} —— 没有基线的分数不能当结论;"
                f"没有冻结的数据版本,两轮跑的不是同一套题;"
                f"没有判据版本,换了判据的两轮不可比")
        出.append(d)
    return {"items": 出, "next_cursor": None,
            "total": (int(rs[0]["全量"]) if rs else 0),
            "这一页几条": len(出),
            "note": ("**「有分数」不等于「能当结论」** —— 四个东西要同时在场:"
                     "候选、基线、冻结的数据版本、判据版本")}


@router.get(前缀 + "/evaluations/compare")
def 实验对比(project_id: str, a: str = Query(..., description="甲:第一个评测实验 id"),
         b: str = Query(..., description="乙:第二个评测实验 id"),
         me: 身份 = Depends(要权限("查看有权配置"))):
    """同一套题两个版本并排(M5 的实验对比)。

    ⚠️ **查询参数名用 `a` / `b`,不用「甲」「乙」。**
    中文参数名能用,但**每个调用方都得记得编码它**,而忘了的表现是
    「接口没返回」不是报错 —— 今天这一族第四次
    (HTTP 头、bash 变量名、Anthropic 工具名、查询参数)。
    > **凡是要过一层协议的标识符,一律 ASCII。**
    > 内部字段名用中文没问题(它们只在 JSON body 里),出问题的一直是标识符。

    ⚠️ **先判可比,再给数。** 两轮用了不同的数据集版本或判据版本时,
    这里**不给对比结果** —— 给一个「不可比」和理由。

    并排显示两个不可比的数,比不显示糟得多:
    读的人会算出一个差值,而那个差值可能全来自题目或评分方式。
    """
    with 连接() as c:
        rs = c.execute(text("""
            select id, candidate_ref, baseline_ref, dataset_version_id,
                   scorer_version, status
              from evaluations
             where project_id=:p and id = any(:ids) and archived_at is null
        """), {"p": project_id, "ids": [a, b]}).mappings().all()
    表 = {r["id"]: dict(r) for r in rs}
    缺 = [i for i in (a, b) if i not in 表]
    if 缺:
        raise _错(404, "NOT_FOUND", f"没有这些评测实验:{缺}", "回评测列表重新选两个")
    能, 为什么 = EV.可比吗(表[a], 表[b])
    出 = {"甲": 表[a], "乙": 表[b], "可比吗": 能, "为什么": 为什么}
    if not 能:
        # ⚠️ **不给分数。** 见 docstring:并排两个不可比的数,
        # 读的人会算出一个差值,而那个差值可能全来自题目或评分方式。
        出["note"] = ("**不可比,所以这里不给分数对比。** "
                      "给了的话读的人会算出一个差值,而那个差值"
                      "可能全来自题目或评分方式,不是模型的差别")
        return 出
    with 连接() as c:
        分 = c.execute(text("""
            select i.evaluation_id, s.id, s.dimension, s.value, s.value_known,
                   s.supersedes_score_id
              from scores s
              join evaluation_items i
                on i.project_id=s.project_id and i.id=s.evaluation_item_id
             where s.project_id=:p and i.evaluation_id = any(:ids)
        """), {"p": project_id, "ids": [a, b]}).mappings().all()
    汇 = {}
    for 谁 in (a, b):
        这些 = [dict(x) for x in 分 if x["evaluation_id"] == 谁]
        # **人工改判是新增一条并指向被取代的那条** —— 算当前分要把被取代的排掉
        汇[谁] = EV.汇总分数(EV.有效分数(这些))
    出["分数"] = 汇
    出["note"] = ("**「没打分」不参与平均** —— 把它当 0 会让一个只评了一半的实验"
                  "看起来分数腰斩,而真相是另一半没测")
    return 出


# ── 从聊天站导入一轮的执行记录(证据中心第四个工作包,10-25)──────────────────────────────
# 原来管理后台的 traces / spans 只有用量上报那一条腿(每次一个汇总 span),聊天站一轮里调了哪些工具、
# 传了什么、回了什么,这边一样都看不到 —— 需求文档 1.2「上报接收端生成自己的 trace,不能等同于完整业务调用树」。
# 映射**按确切的键,不按全文 LIKE 猜**(需求文档 5.1):request_id = 「lanxiu-chat:<聊天站 trace 号>」。
# 原文(没打码、没截断)存进 input_ref / output_ref —— 看不看得到由详情接口现有的字段权限管
# (「查看敏感输入」这条专项授权;没有的只看到形状)。这就是用户 10-25 拍的「平台管理员看原文」那一半。
聊天站来源 = "lanxiu-chat"
原文留天 = 30            # 和聊天站那边同一个数(用户 10-25 拍);到期把正文换成一句到期说明


def _时刻(x):
    import datetime as _dt
    try:
        return _dt.datetime.fromtimestamp(float(x), tz=_dt.timezone.utc) if x is not None else None
    except (TypeError, ValueError):
        return None


# ── 执行故障上报(用户 2026-10-25 拍「换模型也没用的情况不升级直接上报」「上报给平台管理员,进管理后台」)──
# 类的名单和库里的 CHECK 是同一份意思(models.py ck_trace_incidents_kind);聊天站那边谁该报见 agentsite/model_route.py 该上报吗
故障类 = ("环境故障", "撞花费上限")


def _建故障单(c, me, project_id, trace_id, 报):
    """一轮只一张:(项目, trace)唯一,同一轮再推过来不新建、不改已有那张(已处理的不会被重新打开)。"""
    import uuid as _uu
    c.execute(text("""insert into trace_incidents (id, organization_id, project_id, trace_id, kind, reason, status,
                          created_at, created_by)
                      values (:i,:o,:p,:t,:k,:r,'待处理', now(), :u)
                      on conflict (project_id, trace_id) do nothing"""),
              {"i": f"inc_{_uu.uuid4().hex[:12]}", "o": me.org_id, "p": project_id, "t": trace_id,
               "k": 报["类"], "r": str(报["理由"])[:500], "u": me.user_id})


@router.get(前缀 + "/trace-incidents")
def 执行故障列表(project_id: str, me: 身份 = Depends(要权限("配置密钥与预算")),
             status: str = Query(None), limit: int = Query(50, ge=1, le=200)):
    """待处理的排前面,同状态里新的在前。每条带它那一轮的 trace(点进去看断在哪)。"""
    with 连接() as c:
        rs = c.execute(text("""
            select count(*) over () 全量,
                   count(*) filter (where i.status = '待处理') over () 待处理总数,
                   i.id, i.trace_id, i.kind, i.reason, i.status, i.created_at, i.handled_by, i.handled_at, i.note,
                   t.request_id, t.session_id, t.started_at
              from trace_incidents i
              join traces t on t.project_id = i.project_id and t.id = i.trace_id
             where i.project_id = :p and (cast(:s as text) is null or i.status = cast(:s as text))
             order by (i.status = '待处理') desc, i.created_at desc
             limit :n"""), {"p": project_id, "s": status, "n": limit}).mappings().all()
    出 = [{k: v for k, v in dict(r).items() if k not in ("全量", "待处理总数")} for r in rs]
    return {"items": 出, "next_cursor": None, "total": (int(rs[0]["全量"]) if rs else 0),
            "待处理": (int(rs[0]["待处理总数"]) if rs else 0), "这一页几条": len(出)}


@router.post(前缀 + "/trace-incidents/{incident_id}/handle")
async def 标故障已处理(project_id: str, incident_id: str, request: Request,
                 me: 身份 = Depends(要权限("配置密钥与预算"))):
    体 = await request.json()
    话 = str((体 or {}).get("note") or "").strip()
    if not 话:
        raise _错(422, "VALIDATION", "要写怎么处理的", "比如「库锁是夜间造数占的,已错开」「预算从 $50 调到 $80」",
                  field_errors={"note": "必填"})
    with 事务() as c:
        老 = c.execute(text("select status from trace_incidents where project_id=:p and id=:i for update"),
                       {"p": project_id, "i": incident_id}).first()
        if not 老:
            raise _错(404, "NOT_FOUND", "没有这张故障单", "刷新列表再试", field_errors={})
        if 老[0] != "待处理":
            raise _错(409, "ALREADY_HANDLED", "这张单已经处理过了", "标过的不再改;同样的问题再出现会是新的一轮、新的单",
                      field_errors={})
        c.execute(text("""update trace_incidents set status='已处理', handled_by=:u, handled_at=now(), note=:n,
                              updated_at=now(), revision=coalesce(revision, 0) + 1
                           where project_id=:p and id=:i"""),
                  {"u": me.user_id, "n": 话[:1000], "p": project_id, "i": incident_id})
        import uuid as _uu
        c.execute(text("""insert into audit_events (id, organization_id, project_id, actor, action,
                              target_ref, environment, at, result, reason, created_at, created_by)
                          values (:i,:o,:p,:a,'trace_incident.handle',cast(:t as jsonb),:e, now(), 'ok', :rs, now(), :a)"""),
                  {"i": f"aud_{_uu.uuid4().hex[:12]}", "o": me.org_id, "p": project_id, "a": me.user_id,
                   "t": _json.dumps({"故障单": incident_id}, ensure_ascii=False),
                   "e": os.environ.get("APP_ENV", "development"), "rs": 话[:500]})
    return {"id": incident_id, "status": "已处理"}


@router.post(前缀 + "/trace-imports", status_code=201)
async def 导入执行记录(project_id: str, request: Request, me: 身份 = Depends(要权限("运行评测"))):
    """体:{外部trace, 会话号?, 状态, 开始, 结束?, 步们:[{id, parent, stage, 开始, 结束?, 状态, 入?, 出?, 错?}], 上报?, 结论?}。

    · 同一个外部 trace 再来:**已经收尾的(completed / failed / interrupted)不重写**;还在「进行中」的整棵换成新的
      —— 聊天站边跑边记,一轮可能先以「进行中」推过来,跑完再推一次
    · 每次导入顺手把超过 30 天的聊天站原文换成到期说明(trace 和步骤的骨架留着,正文不留)"""
    import uuid as _uu
    体 = await request.json()
    外 = str(体.get("外部trace") or "").strip()
    if not 外:
        raise _错(422, "VALIDATION", "要给外部trace", "聊天站那一轮的 trace 号", field_errors={"外部trace": "必填"})
    步们 = 体.get("步们") or []
    if not isinstance(步们, list) or len(步们) > 2000:
        raise _错(422, "VALIDATION", "步们要是列表,一轮最多 2000 步", "检查推送端", field_errors={"步们": "格式不对"})
    状 = {"进行中": "running", "中断": "interrupted", "error": "failed"}.get(体.get("状态"), "completed")
    键 = f"{聊天站来源}:{外}"
    报 = 体.get("上报")
    if 报 is not None and (not isinstance(报, dict) or 报.get("类") not in 故障类 or not str(报.get("理由") or "").strip()):
        raise _错(422, "VALIDATION", f"上报要给 {{类, 理由}},类只能是 {' / '.join(故障类)}", "检查推送端",
                  field_errors={"上报": "格式不对"})
    结 = _验结论(体.get("结论"))
    结串 = _json.dumps(结, ensure_ascii=False) if 结 is not None else None
    with 事务() as c:
        老 = c.execute(text("select id, end_reason, claims_snapshot is not null 有结论 from traces "
                            "where project_id=:p and request_id=:k"),
                       {"p": project_id, "k": 键}).mappings().first()
        if 老 and 老["end_reason"] != "running":
            # 收尾了不重写 —— 但**上报照样要建**:上报是轮末才知道的,可能正好赶上这一轮最后那次推送
            if 报: _建故障单(c, me, project_id, 老["id"], 报)
            # 逐句核对同理:10-25 之前导入的那些轮没有,补推时只补这一栏(已经有的不覆盖 —— 快照,当时判成什么就是什么)
            补了 = bool(结串 and not 老["有结论"] and c.execute(text(
                "update traces set claims_snapshot = cast(:j as jsonb) where project_id=:p and id=:t and claims_snapshot is null"),
                {"j": _json.dumps(结, ensure_ascii=False) if 结 is not None else None, "p": project_id, "t": 老["id"]}).rowcount)
            return {"trace_id": 老["id"], "导入了吗": False, "补了逐句核对吗": 补了,
                    "note": "这一轮已经收尾、导入过了,没重写"}
        tid = 老["id"] if 老 else f"tr_{_uu.uuid4().hex[:12]}"
        if 老:
            c.execute(text("delete from spans where project_id=:p and trace_id=:t"), {"p": project_id, "t": tid})
            c.execute(text("""update traces set end_reason=:er, ended_at=:en, session_id=:s,
                                  claims_snapshot = coalesce(cast(:j as jsonb), claims_snapshot)
                              where project_id=:p and id=:t"""),
                      {"er": 状, "en": _时刻(体.get("结束")), "s": 体.get("会话号"), "j": _json.dumps(结, ensure_ascii=False) if 结 is not None else None, "p": project_id, "t": tid})
        else:
            c.execute(text("""insert into traces (id, organization_id, project_id, request_id, session_id, entry_kind,
                                  environment, started_at, ended_at, end_reason, claims_snapshot, created_at, created_by)
                              values (:i,:o,:p,:k,:s,'聊天站',:e,:st,:en,:er, cast(:j as jsonb), now(), :u)"""),
                      {"i": tid, "o": me.org_id, "p": project_id, "k": 键, "s": 体.get("会话号"),
                       "e": os.environ.get("APP_ENV", "development"), "st": _时刻(体.get("开始")),
                       "en": _时刻(体.get("结束")), "er": 状, "j": _json.dumps(结, ensure_ascii=False) if 结 is not None else None, "u": me.user_id})
        短 = _uu.uuid5(_uu.NAMESPACE_URL, 键).hex[:8]
        for x in 步们:
            sid = str(x.get("id") or "")
            c.execute(text("""insert into spans (id, organization_id, project_id, trace_id, parent_span_id, stage,
                                  input_ref, output_ref, started_at, ended_at, error, created_at, created_by)
                              values (:i,:o,:p,:t,:pa,:st, cast(:ir as jsonb), cast(:orf as jsonb), :sa, :ea,
                                      cast(:err as jsonb), now(), :u)"""),
                      {"i": f"cs_{短}_{sid}", "o": me.org_id, "p": project_id, "t": tid,
                       "pa": f"cs_{短}_{x['parent']}" if x.get("parent") else None, "st": str(x.get("stage") or "?")[:200],
                       "ir": _json.dumps(x.get("入"), ensure_ascii=False) if x.get("入") is not None else None,
                       "orf": _json.dumps(x.get("出"), ensure_ascii=False) if x.get("出") is not None else None,
                       "sa": _时刻(x.get("开始")), "ea": _时刻(x.get("结束")),
                       "err": _json.dumps(x.get("错"), ensure_ascii=False) if x.get("错") else None, "u": me.user_id})
        到期 = c.execute(text(f"""
            update spans s set input_ref = :z, output_ref = :z
              from traces t
             where t.project_id = s.project_id and t.id = s.trace_id and s.project_id = :p
               and t.entry_kind = '聊天站' and t.started_at < now() - interval '{原文留天} days'
               and (s.input_ref is distinct from :z or s.output_ref is distinct from :z)
               and (s.input_ref is not null or s.output_ref is not null)"""),
            {"p": project_id, "z": _json.dumps({"到期删除": f"聊天站原文保留 {原文留天} 天,已删(骨架留着)"},
                                               ensure_ascii=False)}).rowcount
        if 报: _建故障单(c, me, project_id, tid, 报)
    return {"trace_id": tid, "导入了吗": True, "步数": len(步们), "这次到期清掉的步": 到期, "上报了吗": bool(报),
            "带了逐句核对吗": 结 is not None,
            "note": "原文在 input_ref / output_ref;看不看得到由详情接口的字段权限管(查看敏感输入)"}

