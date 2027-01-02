#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""管理 API。**每个按钮对应真实接口、状态和失败反馈**(实施必须遵守第 2 条)。

## 这个文件里没有第二套规矩

权限从 `contract/perms.py` 判、错误按 `contract/errors.py` 造、
状态流转问 `contract/states.py`、接口形态查 `contract/endpoints.py`。
handler 只负责取数和写库。

**凡是 handler 里出现「第二套判断」的地方,都是将来会漂的地方。**
"""
import hashlib, json, os, sys, time, uuid
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "contract"))

from fastapi import FastAPI, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

import runtime_cfg as CFG
import prompt_entry as _prompt
import errors as ER
import states as ST
import perms as PM
import endpoints as EP
from db import 连接, 事务
from deps import 身份, 取身份, 要权限, _错

# ── 启动自检:危险组合一律拒绝启动 ──────────────────────────────────
_坏 = CFG.启动自检()
if _坏:
    print("❌ 拒绝启动:", file=sys.stderr)
    for x in _坏: print("   ·", x, file=sys.stderr)
    raise SystemExit(1)

app = FastAPI(title="澜绣云裳 AI 管理后台 API", version="0.1.0", docs_url="/api/docs",
              openapi_url="/api/openapi-live.json")
前缀 = "/api/v1/projects/{project_id}"


from fastapi import HTTPException as _HE
from fastapi.exceptions import RequestValidationError as _RVE


@app.exception_handler(_HE)
async def _http错(request: Request, exc: _HE):
    """⚠️ **必须显式注册这个 handler。** FastAPI 自带的 HTTPException handler
    会把 detail 包成 `{"detail": ...}` —— 于是错误体变成两层,
    顶层没有 code/message/advice,**不符合 §19.1 的错误契约**。
    而它看起来「有错误信息」,前端也能显示出来,所以很容易一直没人发现。
    """
    d = exc.detail
    if isinstance(d, dict) and "code" in d:
        return JSONResponse(status_code=exc.status_code, content=d)
    return JSONResponse(status_code=exc.status_code, content=ER.错(
        "HTTP_ERROR", str(d), "看 message", http=exc.status_code
        if exc.status_code in ER.状态语义 else 500))


@app.exception_handler(_RVE)
async def _校验错(request: Request, exc: _RVE):
    """参数校验失败也要走错误契约,**而且要能定位到字段**(§5.3
    「错误在字段附近显示,并在提交时定位首个错误」)。"""
    fe = {}
    for e in exc.errors():
        路 = ".".join(str(x) for x in e.get("loc", []) if x != "body")
        fe[路 or "body"] = e.get("msg", "无效")
    return JSONResponse(status_code=422, content=ER.错(
        "VALIDATION", "请求参数不对", "看 field_errors 里点名的那几个字段",
        http=422, field_errors=fe))


import dsl as _DSL   # noqa: E402


@app.exception_handler(_DSL.定义里有密钥)
async def _定义里有密钥(request: Request, exc: Exception):
    """密钥扫描拒了这一版定义 → **422 说清是哪个键被哪条规则拦了**,不是 500(10-25 实测:冻结版本回 500,
    看着像服务端崩了,真因是一条规则)。只改报法,**拒的东西一样都没少** —— 不是放宽。"""
    # 错误体自己也有一道闸:不许带凭据类的词(errors.错)—— 所以**键名本身不写进来**(它就是因为带了那类词才被拦),
    # 只报它在哪一层(路径去掉最后一段)
    import re as _re
    m = _re.search(r"`([^`]*)`", str(exc))
    在哪 = (m.group(1).rsplit(".", 1)[0] if m and "." in m.group(1) else "定义") or "定义"
    return JSONResponse(status_code=422, content=ER.错(
        "DEFINITION_KEY_REJECTED", f"定义里「{在哪}」这一层有个键名被密钥规则拦下了,这一版没冻结",
        "规则按**键名**判(名字里带口令 / 令牌 / 密码那类英文词就拦),不看值。真是凭据就改成引用;"
        "不是凭据就换个键名。键名本身不写在这条错误里 —— 错误信息不许带那类词",
        http=422))


@app.exception_handler(Exception)
async def _兜底(request: Request, exc: Exception):
    """没预料到的错误也要符合错误契约 —— **包括 advice**。

    一个 500 只返回「Internal Server Error」的接口,把「服务器出问题了」
    和「你的请求有问题」压成了同一句话,而这两种的下一步动作完全不同。
    """
    # 11-25 用户拍「失败提示全站统一」:message 是给人看的一句话,**不带异常类型名**(TypeError 对操作的人没有信息量,
    # 还会被当成「系统坏了」截图发群里);类型名和原文放 detail,页面折叠着给排障的人看。和聊天站 _对人说错 同一个形状:
    # 一句人话 + 编号(trace_id)+ 怎么办(advice)+ detail。
    体 = ER.错("INTERNAL", "服务端这一步出错了,没有做成", "这不是你的请求有问题;可以再试一次,还不行把下面的请求号给运维,他们能在日志里定位",
               http=500, retryable=True, trace_id=getattr(getattr(request, "state", None), "trace_id", None))
    体["detail"] = f"{type(exc).__name__}: {exc}"[:300]
    return JSONResponse(status_code=500, content=体)


def _列表(items, total=None, next_cursor=None):
    """统一列表信封。**total 不知道就给 None,绝不给 0** ——
    0 会被读成「一条都没有」,而那是另一回事。"""
    return {"items": items, "next_cursor": next_cursor, "total": total}


def _定调试连接(c, project_id, 点名):
    """Prompt 调试运行用哪个模型连接 → (连接id 或 None, 来源一句话)。

    11-18 用户报「运行测试每次都排队、不给答案」。查实两层:快照里**从来没有** `model_connection_id`,
    Worker 的 `_取冻结的模型连接` 读不到 → 真跑模式(`MODEL_ADAPTER=anthropic`)下每一次都
    `NO_MODEL_CONNECTION`;而页面只查一次任务状态,看到的永远是「排队中」。
    `tests/e2e/test_exec_mode_flow.py` 的 `提交()` 自己往快照里塞这个键,注释写「真实链路里这是发布包给的」——
    而 Prompt 调试没有发布包,所以这条路一直是断的。

    规矩:调用方点名 → 用它(得是这个项目里启用的连接,不然 422);
    没点名 → 项目里**恰好一条**启用的生成连接就用它,来源写明「项目唯一」;零条或多条**不猜**,
    返回 None,信封里明说会失败、该去哪选 —— 让人在模型供应商页去定,而不是这里替他挑。
    ⚠️ 不按适配器是不是 mock 过滤:mock 连接也是一条连接,跑不跑 mock 由 `执行模式.定` 按 MODEL_ADAPTER 决定。
    """
    行们 = c.execute(text("""select id, adapter, display_name from model_connections
                           where project_id=:p and purpose='generate' and status='active'
                             and archived_at is null order by created_at"""),
                    {"p": project_id}).mappings().all()
    if 点名:
        点名 = str(点名).strip()
        if not any(r["id"] == 点名 for r in 行们):
            raise _错(422, "MODEL_CONNECTION_UNKNOWN", f"这个项目里没有启用的生成连接 {点名}",
                      "在「集成 → 模型供应商」里看有哪些启用的连接,或者不传这个字段让系统用项目里唯一那条",
                      field_errors={"model_connection_id": "不是这个项目里启用的生成连接"})
        return 点名, "调用方点名"
    if len(行们) == 1:
        return 行们[0]["id"], "项目里唯一一条启用的生成连接,没点名时默认用它"
    return None, ("项目里没有启用的生成连接 —— 真跑模式下这次运行会失败(NO_MODEL_CONNECTION)"
                  if not 行们 else
                  f"项目里有 {len(行们)} 条启用的生成连接,没点名不替你挑 —— 真跑模式下这次运行会失败(NO_MODEL_CONNECTION)")


def _异步(job_id, resource_id, project_id, status="排队中", trace_id=None):
    """异步信封。**status 不许写「已完成」** —— 那是用假完成冒充执行。"""
    return {"job_id": job_id, "status": status, "resource_id": resource_id,
            "status_url": f"/api/v1/projects/{project_id}/jobs/{job_id}",
            "trace_id": trace_id}


def _新id(前缀):
    return f"{前缀}_{uuid.uuid4().hex[:12]}"


def _哈希(d):
    return hashlib.sha256(json.dumps(d, ensure_ascii=False, sort_keys=True)
                          .encode()).hexdigest()[:32]


def _审计(c, me, action, target, result="ok", reason=None, diff=None):
    c.execute(text("""
        insert into audit_events (id, organization_id, project_id, actor, action,
            target_ref, environment, at, result, reason, redacted_diff, created_at, created_by)
        values (:i,:o,:p,:a,:ac,:t,:e, now(), :r, :rs, :d, now(), :a)
    """), {"i": _新id("aud"), "o": me.org_id, "p": me.project_id, "a": me.user_id,
           "ac": action, "t": json.dumps(target, ensure_ascii=False),
           "e": os.environ.get("APP_ENV", "development"), "r": result,
           "rs": reason, "d": json.dumps(diff, ensure_ascii=False) if diff else None})


# ── 路由记账(只在环境变量打开时生效)──────────────────────────────
#
# ## 为什么要它,以及它比「扫测试文件」强在哪
#
# 规格 §20 要求交付报告逐项写「**已实现且验证 / 已实现未验证 / 未实现**」,
# 并且「禁止用『所有页面都有了』代替完整功能验收」。
#
# 要算出「已实现**且验证**」就得知道「哪几条接口真的被测试打过」。
# 最省事的算法是**在测试文件里搜这条路径的字符串** —— 而那个判据比它声称的弱:
# 一条只是被注释提到、或者拼在某个没被执行的分支里的路径,也会算「验过」。
#
# 所以这里改成**运行时记账**:记 FastAPI **实际匹配到的路由模板**
# (`request.scope["route"].path`,不是原始 URL —— 后者带具体 ID,归不了类)。
# 于是「验过」= **测试真的打过这条路径**,而不是「某个文件里提到过它」。
#
# ⚠️ 它仍然**不证明断言是对的**:打过一次和「行为被断言对了」是两件事。
# 这条限制写在生成的报告里,不靠读的人自己想起来。
# 11-25 用户拍「失败提示全站统一」:每个请求一个短编号(request.state.trace_id,也回在 X-Trace-Id 头里),
# 兜底 500 的错误体带上它 —— 页面显示「一句人话 + 编号 + 能做什么」,排障的人拿编号到日志里找。
# 短:时分秒 + 4 位随机,够人念给运维;不用 uuid(店员念不清)。已经带 trace_id 的响应不覆盖。
@app.middleware("http")
async def _请求编号(request: Request, call_next):
    import time as _t, secrets as _se
    request.state.trace_id = _t.strftime("%H%M%S") + "-" + _se.token_hex(2)
    resp = await call_next(request)
    if "x-trace-id" not in resp.headers:
        resp.headers["X-Trace-Id"] = request.state.trace_id
    return resp


_路由账 = os.environ.get("AIMC_TRACE_ROUTES")
if _路由账:
    @app.middleware("http")
    async def _记路由(request: Request, call_next):
        resp = await call_next(request)
        r = request.scope.get("route")
        路 = getattr(r, "path", None)
        if 路:
            with open(_路由账, "a", encoding="utf-8") as f:
                f.write(f"{request.method} {路} {resp.status_code}\n")
        return resp
    print(f"▸ 路由记账开着,写到 {_路由账}", file=sys.stderr)


# ── 编排接口(Workflow 与 Agent 后台规格 §17.1)────────────────────
# 单独一个文件。**一个越长的 handler 文件越容易长出第二套规矩** ——
# 而这里的纪律是「权限从 contract/perms.py 判、状态问 contract/states.py」。
import workflows_api as _WF
import agents_api as _AG
import knowledge_api as _KB
import uploads_api as _UP
import runs_api as _RUN
import human_api as _HM
import documents_api as _DOC
import chat_annotations_api as _ANN
import chat_tasks_api as _CTK
import runctl as _RC
import datasets_api as _DS
import training_api as _TR
import apps_api as _AP
import connections_api as _CN
import settings_api as _SET
import tools_api as _TL
import debug_api as _DBG
import evals_api as _EVA
import lanxiu_api as _LX
import toolgroups_api as _TG
import selection_api as _SEL
import exec_policy_api as _EXP   # 执行上限:冻结 / 回执 / 查采用
import artifacts_api as _ART      # 产出监督:澜绣推产出过来、打回决定由澜绣拉回去执行(2026-10-10)
import bridge_api as _BR       # 澜绣桥:工作流里取转写 / 写跟进,由澜绣拉回去执行(2026-10-24)
import chat_assistants_api as _CA   # 聊天助手配置(10-28 分两步;第 2 步聊天站读生产那一版,11-02 店长助手上了 v2)
import alerts_api as _ALR  # 告警(11-04,DF-04 第二步):连续 N 次越线才报、连续 M 次正常才恢复
import monitoring_api as _MON  # 监测(11-04,DF-04):办成 = 跑完 + 每处写入有回执;未知不补零
import glossaries_api as _GLS  # 术语配置 / 语义层(11-06):草稿 / 冻结版本 / 试一下
import entity_dicts_api as _ENT  # 实体识别(11-08):词典草稿 / 冻结版本 / 试一句
import intents_api as _INT  # 意图识别(11-09 第三期)
import chat_handoffs_api as _HO  # 聊天转人工(11-09)
import routes_api as _RT  # 查询路由(11-08 第二期):路由草稿 / 冻结版本 / 试一句
import opinions_api as _AF  # 意见单(11-04,DF-03 第 2 步):聊天站每条问答都能提意见,记提问人工号
import issues_api as _ISS  # 问题单(11-12,意见收集 PRD §4.2 / §5.2):多条意见并进一张要修的单,流转表在 issue_flow.py
import capabilities_api as _CAP  # 能力档案与改进看板(11-12,意见收集 PRD §4.4):状态流转表在 capability_flow.py,评测 / 样本 / 运行量现查不存
import improvements_api as _IMP  # 改进验证与发布(11-12,意见收集 PRD §4.3):验证记录三组证据 / 发布记录实际采用回执,问题单三步的前置条件
import readiness_api as _RDY  # 运行就绪(12-03,复审 V3 5.8):日报 / 派单 / 商机能不能开始试点,只读;开始试点那道闸也走它
import replay_api as _RPL  # 场景回放(12-04,复审 V3 5.7):历史运行用现在的生产版本重跑一遍,比动作 / 数字 / 判官
import acceptance_api as _ACC  # 上线验收(11-12,W41):十条场景签字 + 「做完」三项判定,口径在 acceptance_flow.py
import knowledge_revisions_api as _KR  # 知识修订申请(11-17,W28):谁都能提、只总部运营审、采纳生成带注记的改动文本、开发改 md 后标已合并
import open_api as _OA              # 访问 API(11-03):外部系统带密钥跑应用的生产版;先工作流,聊天那一半还没做
app.include_router(_WF.router)
app.include_router(_AG.router)
app.include_router(_KB.router)
app.include_router(_UP.router)
app.include_router(_RUN.router)
app.include_router(_DOC.router)
app.include_router(_ANN.router)
app.include_router(_CTK.router)
app.include_router(_HM.router)
app.include_router(_KR.router)
app.include_router(_RC.router)
app.include_router(_DS.router)
app.include_router(_TR.router)
app.include_router(_AP.router)
app.include_router(_CN.router)
app.include_router(_SET.router)
app.include_router(_LX.router)
app.include_router(_TG.router)
app.include_router(_SEL.router)
app.include_router(_TL.router)
app.include_router(_DBG.router)
app.include_router(_EVA.router)
app.include_router(_EXP.router)
app.include_router(_ART.router)
app.include_router(_BR.router)
import report_service as _report_service
app.include_router(_report_service.router)
import report_exchange as _report_exchange
app.include_router(_report_exchange.router)
app.include_router(_CA.router)
app.include_router(_OA.router)
app.include_router(_AF.router)
app.include_router(_MON.router)
app.include_router(_ALR.router)
app.include_router(_GLS.router)
app.include_router(_ENT.router)
app.include_router(_RT.router)
app.include_router(_INT.router)
app.include_router(_HO.router)
app.include_router(_ISS.router)
app.include_router(_CAP.router)
app.include_router(_IMP.router)
app.include_router(_ACC.router)
app.include_router(_RDY.router)
app.include_router(_RPL.router)
import log_policy_api as _LOGP   # 日志采集策略(11-14,拍板第四十条)
app.include_router(_LOGP.router)


# ── 健康 / 运行信息 ────────────────────────────────────────────────
@app.get("/api/healthz")
def healthz():
    return {"ok": True, "env": CFG.APP_ENV, "auth_mode": CFG.AUTH_MODE,
            # **演示模式要醒目** —— 一个看不出自己在演示模式的界面,
            # 会让人拿编出来的结果当真实结果
            "演示模式": CFG.演示模式(),
            # 只看**模型**这一项(演示模式是个「或」,训练是 mock 也为真)。
            # 端到端测试按它决定「按演示模式写的那几段」在这台机器上能不能验(10-26 用户拍:真模型模式下跳过并写明)
            "模型是mock": CFG.模型是mock(),
            "演示说明": ("模型/训练走的是 mock 适配器,结果是编的,"
                        "**不许计入真实评测或发布**") if CFG.演示模式() else None}


@app.get("/api/v1/projects")
def 项目们(x_dev_user: str = Header(default=None, alias="X-Dev-User")):
    if not x_dev_user:
        raise _错(401, "NO_IDENTITY", "没有身份", "带请求头 X-Dev-User:<工号>")
    with 连接() as c:
        rows = c.execute(text("""
            select p.id, p.name, p.status, m.role, m.special_grants
              from projects p
              join memberships m on m.organization_id = p.organization_id
                                and (m.project_id = p.id or m.project_id is null)
             where m.user_id = :u and m.status='active'
             order by p.name
        """), {"u": x_dev_user}).mappings().all()
    # **全局搜索/列表只返回有权访问的对象**(§4)
    # 11-18 补「实际能做的」:页面原来把 special_grants 当成能力(app.js 的 `能力`),
    # 而专项授权只是能力的一小部分 —— 管理员默认有的「改训练样本」不在里面,于是产出监督的「打回」
    # 对管理员不摆、对拿了专项授权的编辑才摆。按角色 + 专项授权**现算**,和成员页同一个判法(perms.判)。
    import perms as _PM
    出 = []
    for r in rows:
        d = dict(r)
        专 = d.get("special_grants") or []
        if isinstance(专, str):
            try: 专 = json.loads(专)
            except Exception: 专 = []
        d["实际能做的"] = sorted(k for k in _PM.能力们 if _PM.判(k, d["role"], 专)[0])
        出.append(d)
    return _列表(出, total=len(出))


# ── 工作台(§6)────────────────────────────────────────────────────
@app.get(前缀 + "/workbench")
def 工作台(project_id: str, me: 身份 = Depends(要权限("查看有权配置")),
          范围小时: int = Query(24, ge=1, le=720),
          环境: str = Query("development")):
    """卡片每项都要带**时间范围、分母、环境、数据来源、更新时间**(§6)。

    ⚠️ **质量分不能用 HTTP 成功率代替**,没有评测覆盖就显示「尚未评测」——
    **不显示 0 分**。一个 0 分会被读成「质量很差」,而真相是「没测过」。
    """
    with 连接() as c:
        q = lambda s, **kw: c.execute(text(s), dict(p=project_id, e=环境,
                                                    h=范围小时, **kw)).mappings()
        请求 = q("""select count(*) n,
                          -- 聊天站上报(runs_api 导入)写的是 completed,早期写 ok;只认 ok 时真库 677 次请求 0.0%(11-18 查实)
                          count(*) filter (where end_reason in ('ok','completed')) ok
                     from traces
                    where project_id=:p and environment=:e
                      and started_at > now() - (:h || ' hours')::interval""").first()
        费用 = q("""select coalesce(sum(amount),0) 已知,
                          count(*) filter (where amount_known is not true) 未覆盖
                     from usage_ledger
                    where project_id=:p and created_at > now() - (:h || ' hours')::interval
                 """).first()
        任务 = q("""select count(*) filter (where status='失败') 失败
                     from jobs where project_id=:p
                       and created_at > now() - (:h || ' hours')::interval""").first()
        待审 = q("""select count(*) n from release_manifests
                    where project_id=:p and (approval->>'state') = '待审核'""").first()
        评测数 = q("""select count(*) n from evaluations where project_id=:p""").first()
        生产 = q("""select eb.release_manifest_id, eb.updated_at
                      from environment_bindings eb
                     where eb.project_id=:p and eb.environment=:e
                     order by eb.updated_at desc limit 1""").first()

    n = 请求["n"] or 0
    来源 = "traces 表(本后台自己记的)"
    def 卡(名, 值, 分母, 说明, 数据来源=来源, 未知=False):
        return {"名": 名, "值": 值, "未知": 未知, "分母": 分母,
                "时间范围": f"最近 {范围小时} 小时", "环境": 环境,
                "数据来源": 数据来源, "更新时间": time.strftime("%Y-%m-%d %H:%M:%S"),
                "说明": 说明}

    卡片 = [
        卡("当前生产版本", (生产 or {}).get("release_manifest_id") or "未发布", None,
          "环境指针指向的发布清单;**没发布就是没发布,不是「用最新的」**",
          数据来源="environment_bindings 表"),
        卡("请求量", n, None, "按环境和时间范围过滤"),
        卡("请求成功返回率",
          (round((请求["ok"] or 0) * 100 / n, 1) if n else None), f"{n} 次请求",
          "**这是接口层面的成功率,不代表回答对不对**", 未知=(n == 0)),
        # ⚠️ 这一条是规格明确点出来的坑
        卡("业务质量分数", None, f"{评测数['n']} 个评测实验",
          "**尚未评测** —— 不显示 0 分:0 会被读成「质量很差」,而真相是「没测过」。"
          "质量分只能来自评测,不能用 HTTP 成功率代替",
          数据来源="evaluations 表", 未知=True) if not 评测数["n"] else
        卡("业务质量分数", None, f"{评测数['n']} 个评测实验",
          "有评测实验但还没接评分聚合 —— **不编一个数出来**",
          数据来源="evaluations 表", 未知=True),
        卡("已知费用", float(费用["已知"] or 0), None,
          "只算 amount_known 为真的那些", 数据来源="usage_ledger 表"),
        卡("费用未覆盖数量", 费用["未覆盖"] or 0, None,
          "**这些条目的钱是未知,不是 0** —— 外部账单有延迟",
          数据来源="usage_ledger 表"),
        卡("失败任务", 任务["失败"] or 0, None, "去「运行记录」看卡在哪一步(没有单独的任务中心页)",
          数据来源="jobs 表"),
        卡("待审核发布", 待审["n"] or 0, None, "发布要审核才能切生产指针",
          数据来源="release_manifests 表"),
    ]
    return {"卡片": 卡片, "环境": 环境, "范围小时": 范围小时,
            "演示模式": CFG.演示模式()}


# ── Prompt 列表(§8.1)────────────────────────────────────────────
@app.get(前缀 + "/prompts")
def prompt列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置")),
              q: Optional[str] = None, 标签: Optional[str] = None,
              被生产引用: Optional[bool] = None,
              limit: int = Query(20, ge=1, le=100), cursor: Optional[str] = None):
    """**「最新保存版本」和「生产引用版本」并排出现**(§8.1)——
    避免以为保存就上线。这不是 UI 偏好:这个后台的立项痛点之一就是
    「知识更新后不知道何时生效」。
    """
    where, 参 = ["d.project_id = :p"], {"p": project_id, "lim": limit + 1}
    if q:
        where.append("(d.key ilike :q or coalesce(d.messages->>'用途','') ilike :q)")
        参["q"] = f"%{q}%"
    if cursor:
        where.append("(d.updated_at, d.id) < (:cu_t, :cu_i)")
        参["cu_t"], 参["cu_i"] = cursor.split("|", 1)
    if 被生产引用 is not None:
        # 11-18:原来在 limit 之后用 Python 过滤 —— 第一页 20 条全未上线时,「只看已上线」显示成「没有」,
        # 哪怕后面页有。筛选要进 SQL,和下面「生产版本」那个子查询穿的是同一条路(环境指针 → 发布清单 → 版本)。
        where.append(("exists" if 被生产引用 else "not exists") + """ (
            select 1 from environment_bindings eb
              join release_manifests rm on rm.project_id=eb.project_id and rm.id=eb.release_manifest_id
              join prompt_versions pv on pv.project_id=rm.project_id and pv.id=rm.prompt_version_id
             where eb.project_id=d.project_id and eb.environment='production' and pv.key=d.key)""")
    with 连接() as c:
        rows = c.execute(text(f"""
            select d.id, d.key, d.revision, d.updated_at, d.created_by,
                   d.messages->>'用途' as 用途,
                   d.messages->'标签' as 标签,
                   -- 最新保存版本
                   (select max(v.version_no) from prompt_versions v
                     where v.project_id=d.project_id and v.key=d.key) as 最新版本,
                   -- 生产引用版本:**要穿过环境指针 → 发布清单**才算数,
                   -- 不能拿「最新版本」冒充
                   (select pv.version_no
                      from environment_bindings eb
                      join release_manifests rm
                        on rm.project_id=eb.project_id and rm.id=eb.release_manifest_id
                      join prompt_versions pv
                        on pv.project_id=rm.project_id and pv.id=rm.prompt_version_id
                     where eb.project_id=d.project_id and eb.environment='production'
                       and pv.key=d.key
                     order by eb.updated_at desc limit 1) as 生产版本,
                   (select count(*) from evaluations ev
                     where ev.project_id=d.project_id
                       and ev.candidate_ref->>'prompt_key' = d.key) as 评测次数
              from prompt_drafts d
             where {' and '.join(where)}
               and d.archived_at is null
             order by d.updated_at desc, d.id desc
             limit :lim
        """), 参).mappings().all()
    有更多 = len(rows) > limit
    rows = rows[:limit]
    出 = []
    for r in rows:
        d = dict(r)
        d["生产版本显示"] = d["生产版本"] if d["生产版本"] is not None else "未上线"
        d["评测状态"] = "尚未评测" if not d["评测次数"] else f"{d['评测次数']} 次"
        出.append(d)
    下一页 = (f"{rows[-1]['updated_at'].isoformat()}|{rows[-1]['id']}"
             if 有更多 and rows else None)
    # **total 给 None**:没做 count(*) 就别编一个数。§19.1 明确允许 null
    return _列表(出, total=None, next_cursor=下一页)


@app.post(前缀 + "/prompts", status_code=201)
async def 建prompt(project_id: str, request: Request,
                  me: 身份 = Depends(要权限("改 Prompt/知识候选"))):
    体 = await request.json()
    if not isinstance(体, dict) or not isinstance(体.get("key", ""), str):
        raise _错(422, "KEY_REQUIRED", "请填写有效标识", "用文本填写 key")
    _草稿格式检查({k: 体.get(k, "") for k in ("system", "user")}, 体.get("变量", []))
    key = (体.get("key") or "").strip()
    if not key:
        raise _错(422, "KEY_REQUIRED", "要给它一个稳定标识",
                  "填 key(项目内唯一,创建后不随意改) —— 它是被应用引用的那个名字",
                  field_errors={"key": "必填"})
    with 事务() as c:
        重 = c.execute(text("select 1 from prompt_drafts where project_id=:p and key=:k"),
                       {"p": project_id, "k": key}).first()
        if 重:
            raise _错(409, "KEY_TAKEN", f"标识 {key} 已经有了",
                      "换一个标识;要改现有的那条请去它的详情页")
        pid = _新id("pr")
        c.execute(text("""
            insert into prompt_drafts (id, organization_id, project_id, key, messages,
                variable_schema, output_schema, params, revision, created_at, created_by, updated_at)
            values (:i,:o,:p,:k,:m,:vs,:os,:pa, 1, now(), :u, now())
        """), {"i": pid, "o": me.org_id, "p": project_id, "k": key,
               "m": json.dumps({"用途": 体.get("用途", ""), "标签": 体.get("标签", []),
                                "system": 体.get("system", ""),
                                "user": 体.get("user", "")}, ensure_ascii=False),
               "vs": json.dumps(体.get("变量", []), ensure_ascii=False),
               "os": json.dumps(体.get("输出要求", {}), ensure_ascii=False),
               "pa": json.dumps(体.get("参数", {}), ensure_ascii=False), "u": me.user_id})
        _审计(c, me, "prompt.create", {"prompt": pid, "key": key})
    return {"id": pid, "key": key, "revision": 1}


@app.get(前缀 + "/prompts/{pid}")
def prompt详情(project_id: str, pid: str, me: 身份 = Depends(要权限("查看有权配置"))):
    with 连接() as c:
        d = c.execute(text("""select * from prompt_drafts
                             where project_id=:p and id=:i"""),
                      {"p": project_id, "i": pid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条 Prompt",
                      "回列表看看是不是换了项目,或者它被归档了")
        vs = c.execute(text("""select id, version_no, content_hash, created_at, created_by,
                                     messages->>'变更说明' as 变更说明
                                from prompt_versions
                               where project_id=:p and key=:k
                               order by version_no desc"""),
                       {"p": project_id, "k": d["key"]}).mappings().all()
    return {"草稿": dict(d), "版本历史": [dict(x) for x in vs],
            # 前端底部固定区靠这个判断「保存为新版本」能不能点(§8.5)
            "能存版本吗": _能存版本(dict(d))}


def _能存版本(d):
    return _prompt.inspect_draft(d)


def _草稿格式检查(消息, 变量):
    问题 = _prompt.schema_errors(消息, 变量)
    if 问题:
        raise _错(422, "PROMPT_SCHEMA_INVALID", "请核对指令和输入变量", "。".join(问题))


@app.patch(前缀 + "/prompts/{pid}/draft")
async def 改草稿(project_id: str, pid: str, request: Request,
               if_match: str = Header(default=None, alias="If-Match"),
               me: 身份 = Depends(要权限("改 Prompt/知识候选"))):
    """**保存草稿不会修改生产**(实施必须遵守第 1 条)。

    If-Match 必填。不要的话就是「最后写的人赢」,而**输的那个人看不到
    自己的改动被覆盖了** —— 他下次打开看到的是别人的版本,还以为是自己存错了。
    """
    if not if_match:
        raise _错(428 if 428 in ER.状态语义 else 409, "IF_MATCH_REQUIRED",
                  "要带 If-Match", "把详情里的 revision 放进 If-Match 头再提交")
    体 = await request.json()
    with 事务() as c:
        d = c.execute(text("""select * from prompt_drafts
                             where project_id=:p and id=:i for update"""),
                      {"p": project_id, "i": pid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条 Prompt", "回列表重新进入")
        if str(d["revision"]) != str(if_match):
            # 409 要带上**怎么继续** —— 不是让人自己猜
            raise _错(409, "REVISION_CONFLICT",
                      f"这条草稿已经被改过(你拿的是 {if_match},现在是 {d['revision']})",
                      "刷新看一眼别人改了什么再合并;**不要直接覆盖** —— "
                      "覆盖之后对方看不到自己的改动没了",
                      field_errors={"revision": f"当前 {d['revision']}"})
        if not isinstance(体, dict):
            raise _错(422, "PROMPT_SCHEMA_INVALID", "草稿格式错误", "请提交草稿对象")
        if not isinstance(d["messages"], dict):
            raise _错(422, "PROMPT_SCHEMA_INVALID", "旧版消息只可查看", "请按角色整理为新草稿，保留原始记录")
        m = dict(d["messages"])
        for k in ("用途", "标签", "system", "user", "变更说明"):
            if k in 体: m[k] = 体[k]
        _草稿格式检查(m, 体.get("变量", d["variable_schema"]))
        新版 = int(d["revision"]) + 1
        c.execute(text("""
            update prompt_drafts
               set messages=:m,
                   variable_schema=coalesce(:vs, variable_schema),
                   output_schema=coalesce(:os, output_schema),
                   params=coalesce(:pa, params),
                   revision=:r, updated_at=now()
             where project_id=:p and id=:i
        """), {"m": json.dumps(m, ensure_ascii=False),
               "vs": json.dumps(体["变量"], ensure_ascii=False) if "变量" in 体 else None,
               "os": json.dumps(体["输出要求"], ensure_ascii=False) if "输出要求" in 体 else None,
               "pa": json.dumps(体["参数"], ensure_ascii=False) if "参数" in 体 else None,
               "r": 新版, "p": project_id, "i": pid})
        新 = c.execute(text("select * from prompt_drafts where project_id=:p and id=:i"),
                       {"p": project_id, "i": pid}).mappings().first()
    return {"revision": 新版, "updated_at": 新["updated_at"].isoformat(),
            "能存版本吗": _能存版本(dict(新)),
            "note": "草稿已保存。**这不影响任何已保存版本,也不影响生产。**"}


def _核对提示修订(草稿, 期望):
    # 不带 If-Match 的历史调用仍按已保存草稿运行。管理页始终带上打开时的修订。
    if 期望 is not None and str(草稿["revision"]) != str(期望):
        raise _错(409, "REVISION_CONFLICT", "这份草稿已有新修订，本次操作未执行",
                  "请先保留本地改动，刷新并核对最新草稿后重试")


@app.post(前缀 + "/prompts/{pid}/versions", status_code=201)
def 存新版本(project_id: str, pid: str, me: 身份 = Depends(要权限("改 Prompt/知识候选")),
           if_match: str = Header(default=None, alias="If-Match")):
    """从草稿建**不可变**快照(§8.5)。内容不再原地修改。"""
    with 事务() as c:
        d = c.execute(text("""select * from prompt_drafts
                             where project_id=:p and id=:i for update"""),
                      {"p": project_id, "i": pid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条 Prompt", "回列表重新进入")
        _核对提示修订(d, if_match)
        判 = _能存版本(dict(d))
        if not 判["行"]:
            raise _错(422, "NOT_READY", "还不能存成正式版本",
                      "；".join(判["原因"]) or "补齐上面缺的内容",
                      field_errors={"原因": 判["原因"]})
        内容 = {"messages": d["messages"], "变量": d["variable_schema"],
                "输出要求": d["output_schema"], "参数": d["params"]}
        h = _哈希(内容)
        同 = c.execute(text("""select version_no from prompt_versions
                             where project_id=:p and key=:k and content_hash=:h"""),
                       {"p": project_id, "k": d["key"], "h": h}).first()
        if 同:
            # **一字没改就不给发新版本** —— 一串内容相同的版本号,
            # 会让「版本变了」失去含义,而版本号正是发布清单里那个确切引用
            raise _错(409, "NO_CHANGE",
                      f"内容和版本 {同[0]} 一模一样(content_hash 相同)",
                      "先改点东西再存版本;只想记一句说明的话,存草稿就够了")
        下一号 = (c.execute(text("""select coalesce(max(version_no),0)+1
                                  from prompt_versions where project_id=:p and key=:k"""),
                           {"p": project_id, "k": d["key"]}).scalar())
        vid = _新id("pv")
        c.execute(text("""
            insert into prompt_versions (id, organization_id, project_id, key, version_no,
                messages, variable_schema, output_schema, params, content_hash,
                created_at, created_by)
            values (:i,:o,:p,:k,:n,:m,:vs,:os,:pa,:h, now(), :u)
        """), {"i": vid, "o": me.org_id, "p": project_id, "k": d["key"], "n": 下一号,
               "m": json.dumps(d["messages"], ensure_ascii=False),
               "vs": json.dumps(d["variable_schema"], ensure_ascii=False),
               "os": json.dumps(d["output_schema"], ensure_ascii=False),
               "pa": json.dumps(d["params"], ensure_ascii=False), "h": h, "u": me.user_id})
        _审计(c, me, "prompt.version.create",
              {"prompt": pid, "key": d["key"], "version": 下一号}, diff={"content_hash": h})
    return {"id": vid, "version_no": 下一号, "content_hash": h,
            "note": "版本已固化,**内容不再原地修改**。要上生产还得走发布清单 + 审核。"}


# ── 调试运行(§8.4)+ 任务 ────────────────────────────────────────
def _mock生成(prompt, 变量):
    """mock 模型适配器。**记 execution_mode=mock**(§19.4)。

    ⚠️ 它故意**不装得像真的**:回答里明写这是 mock。
    规格 §19.4 要求 mock 和真实实现同一契约 —— 那是为了开发方便;
    而正因为契约相同,**标记必须显眼**,否则一份 mock 跑出来的报告
    和真实报告在数据形状上一模一样。
    """
    _, 展开 = _prompt.render(prompt, 变量 or {})
    return {
        "text": f"【mock 适配器的回答,不是真实模型输出】\n"
                f"收到的展开后模板共 {len(展开)} 字。\n"
                f"变量:{list((变量 or {}).keys()) or '(无)'}",
        "finish_reason": "ok",
        "actual_model": "mock-echo-v0",
        "usage": {"input_tokens": max(1, len(展开) // 4), "output_tokens": 40,
                  "cached_tokens": 0},
        "execution_mode": "mock",
        "展开后模板": 展开,
    }


@app.post(前缀 + "/prompt-runs", status_code=202)
async def 跑一次(project_id: str, request: Request,
               idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
               me: 身份 = Depends(要权限("运行评测"))):
    """返回 **202 + 任务信封**,不直接给答案(§19.1)。

    调试也花钱,所以要过「运行评测」这条权限(编辑角色是「有额度时」)。
    """
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key",
                  "前端为这一次点击生成一个 UUID 放进 Idempotency-Key 头 —— "
                  "网络超时重发时它保证不会跑第二遍(也不会多花一次钱)")
    体 = await request.json()
    if not isinstance(体, dict) or not isinstance(体.get("变量", {}), dict):
        raise _错(422, "VARIABLES_INVALID", "测试输入格式错误", "请按变量名逐个填写")
    pid, 变量 = 体.get("prompt_id"), 体.get("变量", {})
    with 事务() as c:
        老 = c.execute(text("""select id, status, target_ref, snapshot_hash,
                                    config_snapshot from jobs
                             where project_id=:p and idempotency_key=:k"""),
                       {"p": project_id, "k": idempotency_key}).mappings().first()
        d = c.execute(text("select * from prompt_drafts where project_id=:p and id=:i"),
                      {"p": project_id, "i": pid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", "没有这条 Prompt", "先在列表里选一条")

        # **缺变量在调用前拦截**(§8.4)—— 不是跑完再说
        _核对提示修订(d, request.headers.get("If-Match"))
        判 = _prompt.inspect_draft(dict(d), for_version=False)
        if not 判["行"]:
            raise _错(422, "PROMPT_SCHEMA_INVALID", "模板尚不能运行", "。".join(判["原因"]))
        缺 = _prompt.required_missing(d["variable_schema"], 变量)
        if 缺:
            raise _错(422, "MISSING_VARIABLES", f"缺必填变量:{缺}",
                      "在右侧「测试输入」里把这几个填上再跑 —— "
                      "**调用前拦住,比跑完拿一个缺东西的答案强**",
                      field_errors={k: "必填" for k in 缺})

        # ── 提交时固化那份配置(2026-10-03,外部审阅 4.5)────────────────
        #
        # ⚠️ 原来这里只算一个 `snapshot_hash`,而 Worker 执行时按 id
        # **重查 `prompt_drafts`** —— 于是「提交 A → 排队 → 有人改成 B →
        # Worker 跑的是 B」,而那次运行在界面上看起来就是 A 的结果。
        # 而当时这里的注释写着「任务建好之后改 Prompt 不影响它」,**那是假的**。
        #
        # **存一个哈希还原不了内容。** 所以存内容本身,
        # 哈希降级成它的校验和(Worker 执行前比一次)。
        # ⚠️ **请求摘要和快照是两件事,别用同一个哈希比。**
        # 请求摘要 = 这次请求的**内容**(配置 + 输入)。幂等拿它比。
        # 快照 = 请求摘要 + 留痕(从哪条草稿的哪一版固化来的)。Worker 拿它跑。
        #
        # 第一版拿整份快照的哈希做幂等比较 —— 于是「同一个键、同一份配置」
        # 在**草稿 revision 变过**之后也会判成冲突(内容一个字没差,
        # 只是那个计数器动了)。而 revision **不是请求的一部分**。
        # > 一个把「别人碰过这条草稿」当成「你提交了另一份请求」的幂等判断,
        # > 和一个正确的,**在那个 409 上长得一模一样**。
        连接id, 连接来源 = _定调试连接(c, project_id, 体.get("model_connection_id"))
        请求摘要 = {"messages": d["messages"], "variable_schema": d["variable_schema"],
                 "params": d["params"], "变量": 变量,
                 # 连接也算「这次请求的配置」:同一个幂等键换了连接 → 冲突,不是复用
                 "model_connection_id": 连接id}
        快照 = {**请求摘要,
               "模型连接来源": 连接来源,
               # 留痕「这份快照是从哪条草稿的哪一版固化来的」——
               # 只有 id 的话,事后查不出当时它是第几版。
               # ⚠️ `prompt_drafts` 上**没有** `draft_revision` 这一列,
               # 真实列名是 `revision`(查过库才写的 —— 第一版我写的是
               # `draft_revision`,它会永远是 None,于是
               # 「固化自第几版」这件事**看起来记了而其实没记**)。
               "prompt_id": pid, "草稿revision": d.get("revision"),
               "固化于": "POST /prompt-runs"}
        哈 = _哈希(快照)            # 完整性校验和 —— Worker 执行前比它
        摘 = _哈希(请求摘要)         # 幂等比的是这个

        if 老:
            # ⚠️ **同一个键、不同的请求 → 冲突,不是复用**(审阅 4.5 第 4 条)。
            # 原来这里无条件返回原任务 —— 于是
            # 「重发同一次点击」和「拿同一个键提交了另一份配置」走同一条路,
            # 而后者会**把旧任务的结果当成新请求的执行结果**返回。
            # > 一个把别的请求的结果还给你的接口,和一个真的做了幂等的,
            # > **在那次返回上长得一模一样**。
            老摘 = _哈希({k: (老["config_snapshot"] or {}).get(k)
                        for k in 请求摘要}) if 老["config_snapshot"] else None
            if 老摘 and 老摘 != 摘:
                raise _错(409, "IDEMPOTENCY_CONFLICT",
                          "这个 Idempotency-Key 已经用过,而这次提交的配置不一样",
                          "换一个新的 Idempotency-Key —— "
                          "**同一个键只能对应同一次请求**。"
                          "继续复用的话,你会拿到上一次那份配置的运行结果,"
                          "而界面上它看起来就是这一次的结果")
            # 相同键相同请求 → **返回原任务**,不新建(§19.1)
            return _异步(老["id"], (老["target_ref"] or {}).get("run_id"),
                        project_id, status=老["status"])

        job, run, trace = _新id("job"), _新id("run"), _新id("tr")
        c.execute(text("""
            insert into jobs (id, organization_id, project_id, type, target_ref, status,
                attempts, max_attempts, snapshot_hash, config_snapshot,
                idempotency_key, created_at, created_by, updated_at, revision)
            values (:i,:o,:p,'prompt_run',:t,'排队中',0,3,:sh,
                    cast(:cs as jsonb),:k, now(), :u, now(), 1)
        """), {"i": job, "o": me.org_id, "p": project_id,
               "t": json.dumps({"run_id": run, "prompt_id": pid, "变量": 变量},
                               ensure_ascii=False),
               # 快照哈希 = `config_snapshot` 的校验和。Worker 执行前比一次。
               # **「我改了配置所以结果不同」和「同一份配置结果不稳」是两回事** ——
               # 而要分开这两件事,光有哈希不够:**得真的跑提交时那一份**。
               "sh": 哈,
               "cs": json.dumps(快照, ensure_ascii=False),
               "k": idempotency_key, "u": me.user_id})
        c.execute(text("""
            insert into job_events (id, organization_id, project_id, job_id, seq, kind,
                payload, at, created_at, created_by)
            values (:i,:o,:p,:j,1,'已受理', :pl, now(), now(), :u)
        """), {"i": _新id("je"), "o": me.org_id, "p": project_id, "j": job,
               # ⚠️ 这一条是「**已受理**」,不是「开始」——
               # 到这一刻一个模型都还没调。写「开始」的话事件流上会出现两个开始
               # (API 一个、worker 一个),而**读事件的人分不清哪个是真的起点**,
               # 于是「从提交到真的开跑等了多久」这个数就没法算了。
               "pl": json.dumps({"阶段": "排队", "说明": "已受理,等 worker 捞"},
                                ensure_ascii=False), "u": me.user_id})

        # ── Job + Outbox **在同一个事务里** ────────────────────────
        # 规格 §18 / §19.3。如果「写库」和「发队列」是两件独立的事,
        # 它们之间一定有窗口:写库成功但没发出去 → 任务永远不会被跑,
        # 而库里它是「排队中」;发出去但写库回滚 → worker 捞到一个幽灵。
        # **两个方向的错都难查,因为库和队列各自看起来都自洽。**
        import sys as _s4
        _s4.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobs"))
        import outbox as _OB
        _OB.入箱(c, org=me.org_id, 项目=project_id, job_id=job, topic="prompt_run",
                payload={"run_id": run, "prompt_id": pid}, 新id=_新id("ob"))
    # ⚠️ **到这里任务只是「排队中」,一个模型都还没调。**
    # 这正是 202 的含义 —— 规格 §19.1:「异步动作返回 202 与 job_id,
    # **不能返回「已经训练完成」**」。Worker 捞到之后才真的跑。
    信封 = _异步(job, run, project_id, status="排队中")
    # 信封里写明这次绑了哪条连接 / 为什么没绑 —— 没绑的那种**在这里就说会失败**,
    # 别让人盯着「排队中」等一个注定失败的任务(11-18 用户就是这么等的)。
    信封["模型连接"] = 连接id
    信封["模型连接说明"] = 连接来源
    return 信封



@app.get(前缀 + "/jobs/{job_id}")
def 任务详情(project_id: str, job_id: str, me: 身份 = Depends(要权限("查看有权配置"))):
    with 连接() as c:
        j = c.execute(text("select * from jobs where project_id=:p and id=:i"),
                      {"p": project_id, "i": job_id}).mappings().first()
        if not j:
            raise _错(404, "NOT_FOUND", "没有这个任务", "回任务中心看列表")
        ev = c.execute(text("""select seq, kind, payload, at from job_events
                             where project_id=:p and job_id=:i order by seq"""),
                       {"p": project_id, "i": job_id}).mappings().all()
        tr = None
        t = (j["target_ref"] or {})
        if ev and (ev[-1]["payload"] or {}).get("trace_id"):
            tid = ev[-1]["payload"]["trace_id"]
            sp = c.execute(text("""select stage, input_ref, output_ref from spans
                                 where project_id=:p and trace_id=:t order by started_at"""),
                           {"p": project_id, "t": tid}).mappings().all()
            用 = c.execute(text("""select quantity, unit, amount, amount_known, source
                                 from usage_ledger where project_id=:p and trace_id=:t"""),
                           {"p": project_id, "t": tid}).mappings().all()
            # ⚠️ **原文默认脱敏,要专项权限才给**(§8.4 / §15.3)
            看原文 = me.看得到原文吗()
            段 = []
            for s in sp:
                段.append({"阶段": s["stage"],
                           "实际发送": (s["input_ref"] if 看原文 else
                                      {"_": "原文已脱敏 —— 要「查看敏感输入」专项权限"}),
                           "输出": s["output_ref"]})
            tr = {"trace_id": tid, "阶段": 段, "看得到原文": 看原文,
                  "用量": [dict(x) for x in 用],
                  # **未知费用显示「未知」,不用 0 代替**(规格开头的数字约定)
                  # 11-18:真跑(source=live)也会记成未知 —— 原来这句一律说「mock 没计价」,真跑的人看了以为跑的是 mock
                  "费用说明": ("真模型跑的(live):token 记了,金额要等价目表 / 外部账单核对 → 先记为未知,**不是 0**"
                           if any((x["source"] or "") == "live" for x in 用)
                           else "mock 适配器没有真实计价 → 记为未知,**不是 0**")}
    状态 = j["status"]
    return {"id": j["id"], "type": j["type"], "status": 状态,
            "是终态吗": 状态 in ST.找("job")["终态"],
            "attempts": j["attempts"], "target_ref": t,
            "事件": [dict(x) for x in ev], "结果": tr,
            # 失败原因原来只在库里:页面拿到「失败」却不知道为什么(11-18 补)
            "error_code": j["error_code"], "error_detail": j["error_detail"],
            "演示模式": CFG.演示模式()}


@app.get(前缀 + "/jobs/{job_id}/events")
def 任务事件流(project_id: str, job_id: str, from_seq: int = Query(0, ge=0),
             me: 身份 = Depends(要权限("查看有权配置"))):
    """SSE。**按 seq 续传** —— 断线重连把上次收到的最后一个 seq 传进来。

    ⚠️ 为什么不用时间戳当游标:同一毫秒可以有两条事件,而
    **跳过一条和本来就没有那一条,在界面上长得一模一样**。

    ⚠️ 规格 §19.2:「**实时结果重新鉴权**」—— 授权在这个请求上判过一次,
    而流会开着很久。所以每一轮推送前**重新查一次成员记录**:
    权限被撤回之后,一条还开着的流不该继续送数据。
    """
    from fastapi.responses import StreamingResponse
    import sys as _s5, time as _t5
    _s5.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobs"))
    import events as _EV

    def 流():
        seq = int(from_seq)
        止 = _t5.time() + 120                # 上限两分钟,别让连接无限挂着
        while _t5.time() < 止:
            with 连接() as c:
                # **重新鉴权**:成员记录还在吗
                仍然有权 = c.execute(text("""
                    select 1 from memberships
                     where user_id=:u and status='active'
                       and (project_id=:p or project_id is null) limit 1"""),
                    {"u": me.user_id, "p": project_id}).first()
                if not 仍然有权:
                    yield ("event: 无权\ndata: " + json.dumps(
                        {"说明": "权限已被撤回 —— 流到此为止(实时结果要重新鉴权)"},
                        ensure_ascii=False) + "\n\n")
                    return
                批 = _EV.读(c, project_id, job_id, 从seq=seq)
                j = c.execute(text("select status from jobs where project_id=:p and id=:i"),
                              {"p": project_id, "i": job_id}).first()
            for e in 批:
                seq = e["seq"]
                yield ("event: 进度\ndata: " + json.dumps(
                    {"seq": e["seq"], "kind": e["kind"], "payload": e["payload"],
                     "at": str(e["at"])}, ensure_ascii=False) + "\n\n")
            if j and j[0] in ST.找("job")["终态"]:
                yield ("event: 结束\ndata: " + json.dumps(
                    {"status": j[0], "最后seq": seq}, ensure_ascii=False) + "\n\n")
                return
            if not j:
                yield "event: 没有这个任务\ndata: {}\n\n"
                return
            _t5.sleep(0.4)
        yield ("event: 超时\ndata: " + json.dumps(
            {"说明": "流开了两分钟,断开 —— 带上 from_seq 再连,不会丢事件",
             "最后seq": seq}, ensure_ascii=False) + "\n\n")

    return StreamingResponse(流(), media_type="text/event-stream",
                             headers={"cache-control": "no-cache",
                                      "x-accel-buffering": "no"})


# ── 静态页面 ───────────────────────────────────────────────────────
# ⚠️ 少数一层 dirname 就指到 services/apps/web,而 StaticFiles 只会 404 ——
# **「路径算错」和「文件不存在」在 404 上长得一模一样**,所以下面顺带断言目录真的在。
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))      # app → api → services → 项目根
_web = os.path.join(_ROOT, "apps", "web")
if not os.path.isdir(_web):
    print(f"⚠️ 找不到前端目录 {_web} —— 页面会 404(接口不受影响)", file=sys.stderr)
if os.path.isdir(_web):
    app.mount("/static", StaticFiles(directory=_web), name="static")

    @app.get("/")
    def 首页():
        """⚠️ **把 `app.js` 的内容哈希塞进 script 的 URL 里。**

        2026-10-04:修好了 `app.js` 里一个让整页炸掉的 bug,服务端返回的
        确实是新版(ETag 也变了、协商缓存也正常),而**用户那边照旧报同一句错**
        —— 浏览器压根没重新请求那个文件。

        > 一个「浏览器拿的是缓存」的报错,和一个「代码还没修好」的报错,
        > **在那句报错上长得一模一样** —— 而两者的下一步完全不同
        > (刷新 vs 继续查代码),于是排查会往错的方向走。

        ETag 只在浏览器**肯发请求**时才有用。所以这里改成
        **内容寻址的 URL**:文件一变,URL 就变,缓存**绕不过去** ——
        这和仓库里别处「不可变 = 内容寻址」是同一条道理。
        """
        _p = os.path.join(_web, "index.html")
        try:
            # 每个脚本**各按自己的内容**加版本号(2026-10-25 编辑器拆出 wf_graph.js / wf_canvas.js):
            # 只给 app.js 加的话,新 app.js 会配着缓存里的旧画布跑 —— 两份对不上,而报错指向 app.js
            _html = open(_p, encoding="utf-8").read()
            for _名 in ("wf_graph.js", "wf_canvas.js", "app.js"):
                _v = hashlib.sha256(open(os.path.join(_web, _名), "rb").read()).hexdigest()[:12]
                _html = _html.replace(f'src="/static/{_名}"', f'src="/static/{_名}?v={_v}"')
            # ⚠️ **首页本身也不许缓存。** 2026-10-08 用户验收时撞上:
            # app.js 用内容寻址的 `?v=<哈希>`,缓存绕不过去 —— 但那个地址
            # **写在这个 HTML 里**。HTML 被缓存住,就永远拿到旧的 `?v=`,
            # 顺着它拿到旧的 app.js。
            # > 一个「内容寻址所以缓存绕不过去」的方案,和一个「绕不过去、
            # > 但那个地址本身写在一个被缓存的文件里」的,
            # > **在那段设计说明上长得一模一样。**
            # 首页很小,每次重取没有代价,而它是整条链的入口。
            return HTMLResponse(_html, headers={
                "Cache-Control": "no-store, must-revalidate"})
        except Exception:
            # ⚠️ 读不到就原样返回 —— **缓存破不了总比页面打不开强**。
            # 而这条回退要留痕:静默吞掉的话,下次又是「为什么还是旧的」。
            print("⚠️ 给 app.js 加版本号失败,回退到原样返回 index.html",
                  file=sys.stderr)
            return FileResponse(_p)
