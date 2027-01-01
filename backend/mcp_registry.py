# -*- coding: utf-8 -*-
"""MCP 服务与工具管理:总览、体检、三个可配的开关(用户 2026-10-23 拍「做,带配置」)。

外部《MCP 与 Skill 现状核查及建设方案》6.1 列了七个配置区域。**页面上能改的只开三样**,其余只读:

    能改   启用 / 停用某个工具 · 单次调用超时(秒)· 每分钟最多调几次
    只读   服务、工具目录(归哪个领域、读还是写、哪些角色挂着)、最近调用和报错
    不开   身份传递、写入审批、幂等、权限 —— 这些是写口里的业务规则(写入判定、状态机、两人复核),
           页面上一次误配就能让一个人绕过「两个人把关」;改它们走代码提交。同 triage_config 的取舍

**开关在协议层生效**(mcp/protocol.Server):停用的工具 tools/list 不列、tools/call 拒;
超时到点返回错误;超过限流返回错误。三样都只能让工具**更少、更慢地**被用 —— 页面上没有一个开关能放大权限。
没登记过的工具 = 启用、不限时、不限流,和原来一模一样。

⚠️ 超时是「不等了」,不是「停下来」:Python 线程杀不掉,超时那次调用会在后台跑完。
所以只读工具才适合靠它兜住;写工具超时返回错误时**写可能已经落库** —— 返回里写明这一点。
"""
import collections
import json
import hashlib
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
# 库路径走单源(W02 第③步,11-23):LANXIU_DB 优先;服务进程不设它,照旧是 backend/lanxiu.db
from dbpath import 路径 as _库路径   # noqa: E402
DB = _库路径()

可编辑角色 = ("总部运营",)
超时范围 = (1, 600)        # 秒
限流范围 = (1, 600)        # 次 / 分钟


def _now():
    import ops
    return ops.now().strftime("%Y-%m-%d %H:%M:%S")


def 确保表(c):
    c.execute("""CREATE TABLE IF NOT EXISTS mcp_tool_cfg(
        name TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, timeout_s INTEGER, rate_per_min INTEGER,
        version INTEGER NOT NULL DEFAULT 0, updated TEXT, updated_by TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS mcp_tool_cfg_log(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, before TEXT, after TEXT, why TEXT,
        by_no TEXT, by_name TEXT, at TEXT)""")


def 配置(db=None, *, 含版本=False):
    """→ {工具: {启用, 超时, 限流}}。**只读连接;读不到就是空**(= 全部启用、不限时不限流,和原来一样)。
    协议层每几秒读一次,所以这里不能建表、不能写。"""
    try:
        with closing(sqlite3.connect(f"file:{db or DB}?mode=ro", uri=True, timeout=3)) as c:
            if 含版本:
                c.row_factory = sqlite3.Row
                return {r["name"]: dict(启用=bool(r["enabled"]), 超时=r["timeout_s"], 限流=r["rate_per_min"],
                                       版本=dict(r).get("version")) for r in c.execute("SELECT * FROM mcp_tool_cfg")}
            return {r[0]: dict(启用=bool(r[1]), 超时=r[2], 限流=r[3])
                    for r in c.execute("SELECT name, enabled, timeout_s, rate_per_min FROM mcp_tool_cfg")}
    except sqlite3.Error:
        return {}


# ── 总览 ────────────────────────────────────────────────────────────
def _全部工具():
    import api
    return [s["name"] for s in api.SCHEMAS + api.SHOP_SCHEMAS + api.KB_SCHEMAS]


_角色缓存 = {"mtime": None, "值": None}


def 角色挂载():
    """{工具: [挂着它的角色]} —— **现算**,用运维平台的 venv 去问 sdk(后台这边是系统 python,载不进 sdk)。
    按 sdk.py 的修改时间缓存;问不到就返回 None,页面明说「这一栏取不到」,不拿旧快照顶。"""
    sdk = os.path.join(ROOT, "agentsite", "sdk.py")
    py = os.path.join(ROOT, "agentsite", ".venv", "bin", "python")
    try:
        mt = os.path.getmtime(sdk)
    except OSError:
        return None
    if _角色缓存["mtime"] == mt:
        return _角色缓存["值"]
    码 = ("import sys,json;sys.path.insert(0,'agentsite');import sdk;"
          "print(json.dumps({k:sorted({t.split('__',2)[2] for t in sdk._tools_for(k) if t.startswith('mcp__')})"
          " for k in sdk._ROLE_TOOLS},ensure_ascii=False))")
    try:
        r = subprocess.run([py, "-c", 码], cwd=ROOT, capture_output=True, text=True, timeout=60)
        按角色 = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return None
    out = collections.defaultdict(list)
    for 角, ts in 按角色.items():
        for t in ts:
            out[t].append(角)
    _角色缓存.update(mtime=mt, 值=dict(out))
    return _角色缓存["值"]


def 最近调用(尾=6 * 1024 * 1024):
    """只读末尾完整的工具记录。一次工具调用可以补写，按追踪和步骤合并后计数。"""
    import domains

    def 有效时间(x):
        return type(x) in (int, float) and 0 < x < 253402300799

    p = os.path.join(ROOT, ".feynman", "spans.jsonl")
    try:
        with open(p, "rb") as f:
            n = f.seek(0, 2)
            起 = max(0, n - 尾)
            if 起:
                f.seek(起 - 1)
                半行 = f.read(1) != b"\n"
            else:
                f.seek(0)
                半行 = False
            块 = f.read(n - 起).splitlines()[int(半行):]
    except OSError:
        return {}

    调用 = {}
    for i, line in enumerate(块):
        if b'execute_tool' not in line:
            continue
        try:
            r = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            continue
        a = r.get("attr") if isinstance(r, dict) else None
        if not isinstance(a, dict) or a.get("gen_ai.operation.name") != "execute_tool":
            continue
        name = a.get("lanxiu.tool.full_name") or a.get("gen_ai.tool.name")
        if not isinstance(name, str) or not name.strip():
            continue
        t = domains.短名(name)
        if name.startswith("mcp__") and t in domains.归属:
            if name != domains.全名(t) and name.split("__", 2)[1] not in domains.旧服务:
                continue  # 不把第三方同名工具记在本项目的服务上
        start, end = r.get("start"), r.get("end")
        if not 有效时间(start):
            continue
        tid, sid = r.get("trace_id"), r.get("span_id")
        key = (tid, sid) if all(isinstance(x, str) and x for x in (tid, sid)) else i
        输出 = a.get("gen_ai.tool.call.result")
        错 = (r.get("status") == "error" or a.get("error.type") or
              isinstance(输出, str) and 输出.startswith(("参数不对", "没有名为")))
        完结 = r.get("status") not in ("进行中", "未收尾", "unset") and 有效时间(end) and end >= start
        状态 = "报错" if 错 else "已返回" if 完结 else "未收尾"
        调用[key] = (t, start, 状态, (end - start) * 1000 if 完结 else None)

    统 = {}
    for t, start, 状态, 用时 in 调用.values():
        s = 统.setdefault(t, dict(次数=0, 报错=0, 未收尾=0, 总毫秒=0, 计时数=0, 最近=0))
        s["次数"] += 1
        if 状态 in ("报错", "未收尾"):
            s[状态] += 1
        if 用时 is not None:
            s["总毫秒"] += 用时
            s["计时数"] += 1
        if start >= s["最近"]:
            s.update(最近=start, 最近状态=状态)
    for s in 统.values():
        总, 数 = s.pop("总毫秒"), s.pop("计时数")
        s.update(平均毫秒=round(总 / 数) if 数 else None,
                 最近=time.strftime("%m-%d %H:%M", time.localtime(s["最近"])))
    return 统


# 供目录解释常用业务路径，不参与路由、权限判断或执行。相关技能可选，不代表已经调用。
_场景路径 = {
    "派单": ((), (
        ("task_types", "确认任务类型和单据要求", "核对派单方式和完成凭证"),
        ("get_tasks", "查看已有任务或待分配池", "按登录岗位和门店过滤"),
        ("on_shift", "确认负责人排班", "上班不等于空闲"),
        ("assign_task", "新建任务", "店长或总部运营，核对负责人、事项与期限"),
        ("dispatch_task", "已有待分配任务时分派", "店长或总部运营，仅分配无负责人的任务"),
    )),
    "交付": (("deadline-rescue",), (
        ("get_order", "确认订单与进度", "仅查有权限的订单"),
        ("plan_for_event", "有活动日期时评估能否赶上", "评估工期，不承诺交期"),
        ("draft_delivery_notice", "起草标品交付告知", "只读草稿，人工发送"),
        ("record_delivery_notice", "登记已经告知", "核对订单、渠道和实际告知事实，签收另记"),
        ("record_pickup", "顾客签收后登记", "核对实际交付与签收凭证"),
    )),
    "跟进": (("customer-recall", "call-notes"), (
        ("customer_history", "回看近期接触", "仅查授权顾客，避免重复联系"),
        ("call_opportunity", "有通话材料时核对意向", "只使用有权访问的材料"),
        ("recovery_queue", "核对未成交清单", "区分未付订单和失约预约"),
        ("recovery_followup", "创建回访任务", "店长或总部运营，逐行核实是否建成，不代客联系"),
        ("get_tasks", "查看跟进任务状态", "按岗位和门店核对结果"),
    )),
    "报价": (("quote",), (
        ("kb_combo", "核对版型与用料组合", "先判兼容性"),
        ("kb_fit", "核对着装人尺码", "仅按授权量体信息判断"),
        ("kb_bom", "计算用料和物料成本", "最终报价由店长核定"),
        ("get_stock", "核对库存", "查询不锁库存"),
        ("kb_lead", "估算工期范围", "注明备料与产能条件"),
    )),
}


def _标识(data):
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:12]


def _场景台账(工具们, db):
    import skill_registry as skills
    索引 = {t["名称"]: t for t in 工具们}
    已装 = set(skills.装了哪些())
    out = []
    for 名, (技能, 路径) in _场景路径.items():
        项 = dict(场景=名, 步骤=[], 技能=[], 缺失=[], 停用=[])
        for tool, 目的, 边界 in 路径:
            项["步骤"].append(dict(工具=tool, 目的=目的, 边界=边界))
            t = 索引.get(tool)
            if t is None:
                项["缺失"].append(tool)
                continue
            t["适用场景"].append(名)
            if not t["启用"]:
                项["停用"].append(tool)
        for k in 技能:
            detail = dict(名称=k, 状态="未安装", 引用=[])
            if k in 已装:
                try:
                    content, _ = skills._说明(k)
                    dep = skills.依赖(k)
                    detail.update(状态=skills.状态(k, db), 引用=dep["本系统工具"],
                                  文件标识=_标识(content) if content else None,
                                  依赖就绪=bool(content and dep["就绪"]))
                except (OSError, UnicodeError):
                    detail.update(状态="无法读取")
            项["技能"].append(detail)
        out.append(项)
    return out


def 总览(db=None):
    import api, domains, pending_actions
    契约 = {s["name"]: s for s in api.SCHEMAS + api.SHOP_SCHEMAS + api.KB_SCHEMAS}
    配 = 配置(db, 含版本=True)
    角 = 角色挂载()
    用 = 最近调用()
    工具们 = []
    for t in _全部工具():
        c = 配.get(t) or {}
        d = domains.归属.get(t)
        工具们.append(dict(
            适用场景=[], 全名=domains.全名(t), 服务=f"lanxiu-{d}" if d else None,
            服务版本=domains.服务版本 if d else None, 配置版本=c.get("版本") if c else None,
            契约标识=_标识(json.dumps(契约[t], sort_keys=True, ensure_ascii=False)) if t in 契约 else None,
            确认档=pending_actions.档位(t) if t in api.WRITE_TOOLS else None,
            名称=t, 领域=domains.归属.get(t), 领域名=domains.领域说明.get(domains.归属.get(t)),
            读写="写" if t in api.WRITE_TOOLS else "读", 启用=c.get("启用", True),
            超时=c.get("超时"), 限流=c.get("限流"),
            角色=(角 or {}).get(t, []) if 角 is not None else None, 使用=用.get(t)))
    服务们 = [dict(领域=d, 名=domains.领域说明[d], 工具数=len(ts),
                  停用=sum(1 for t in ts if not (配.get(t) or {}).get("启用", True)))
             for d, ts in domains.领域.items()]
    return dict(场景=_场景台账(工具们, db), 服务=服务们, 工具=工具们, 角色取得到=角 is not None,
                说明="调用和报错来自最近一段日志。挂载名单为助手类型，员工权限在执行时另行校验。")


def 体检():
    """真起一遍八个服务:握手、列工具。**不调任何工具**(体检不该有副作用)。"""
    import domains
    out = []
    for d in domains.领域:
        t0 = time.time()
        try:
            p = subprocess.run(
                [sys.executable, os.path.join(ROOT, "mcp", "domain_server.py"), d], cwd=ROOT,
                input="\n".join(json.dumps(x) for x in (
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "体检", "version": "0"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})) + "\n",
                capture_output=True, text=True, timeout=30)
            行 = [json.loads(x) for x in p.stdout.splitlines() if x.strip()]
            名 = next((x["result"]["serverInfo"]["name"] for x in 行 if x.get("id") == 1), None)
            列 = next((x["result"]["tools"] for x in 行 if x.get("id") == 2), None)
            out.append(dict(领域=d, 起得来=bool(名), 服务名=名, 列出工具=len(列 or []),
                            应有=len(domains.领域[d]), 毫秒=round((time.time() - t0) * 1000)))
        except Exception as e:
            out.append(dict(领域=d, 起得来=False, 错误=f"{type(e).__name__}: {e}"[:120]))
    return out


# ── 写 ──────────────────────────────────────────────────────────────
def 改工具(name, 启用, 超时, 限流, 理由, 我, db=None):
    if not 我 or not 我.get("no"):
        return dict(ok=False, reason="没登录 —— 改工具配置要登录,署名用登录的人")
    if 我.get("role") not in 可编辑角色:
        return dict(ok=False, reason=f"只有{'/'.join(可编辑角色)}能改工具配置,你是{我.get('role')}")
    if name not in _全部工具():
        return dict(ok=False, reason=f"没有这个工具:{name}")
    if not (理由 or "").strip():
        return dict(ok=False, reason="改工具配置要写理由 —— 以后有人问「这个工具怎么调不动了」,答案在这里")

    def _数(v, 范, 名):
        if v in (None, "", "不限"):
            return None, None
        try:
            v = int(v)
        except (TypeError, ValueError):
            return None, f"{名}要填整数"
        if not 范[0] <= v <= 范[1]:
            return None, f"{名}只能在 {范[0]}–{范[1]} 之间(不限就留空)"
        return v, None
    t, e1 = _数(超时, 超时范围, "超时(秒)")
    r, e2 = _数(限流, 限流范围, "每分钟次数")
    if e1 or e2:
        return dict(ok=False, reason=e1 or e2)
    新 = dict(启用=bool(启用), 超时=t, 限流=r)
    with closing(sqlite3.connect(db or DB, timeout=10)) as c:
        确保表(c)
        旧行 = c.execute("SELECT enabled, timeout_s, rate_per_min FROM mcp_tool_cfg WHERE name=?", (name,)).fetchone()
        旧 = dict(启用=bool(旧行[0]), 超时=旧行[1], 限流=旧行[2]) if 旧行 else dict(启用=True, 超时=None, 限流=None)
        if 旧 == 新:
            return dict(ok=False, reason="和现在一样,没有要改的")
        c.execute("""INSERT INTO mcp_tool_cfg(name,enabled,timeout_s,rate_per_min,version,updated,updated_by)
                     VALUES(?,?,?,?,1,?,?) ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled,
                     timeout_s=excluded.timeout_s, rate_per_min=excluded.rate_per_min, version=version+1,
                     updated=excluded.updated, updated_by=excluded.updated_by""",
                  (name, int(新["启用"]), t, r, _now(), 我["name"]))
        c.execute("INSERT INTO mcp_tool_cfg_log(name,before,after,why,by_no,by_name,at) VALUES(?,?,?,?,?,?,?)",
                  (name, json.dumps(旧, ensure_ascii=False), json.dumps(新, ensure_ascii=False),
                   理由.strip(), 我["no"], 我["name"], _now()))
        c.commit()
    return dict(ok=True, 从=旧, 到=新, 生效="新开的对话立即生效;已经开着的对话最多 5 秒内跟上")


def 改动记录(name=None, db=None, n=50):
    try:
        with closing(sqlite3.connect(f"file:{db or DB}?mode=ro", uri=True, timeout=3)) as c:
            c.row_factory = sqlite3.Row
            q = "SELECT name,before,after,why,by_name,at FROM mcp_tool_cfg_log"
            rs = c.execute(q + (" WHERE name=?" if name else "") + " ORDER BY id DESC LIMIT ?",
                           ((name, n) if name else (n,))).fetchall()
            return [dict(x) for x in rs]
    except sqlite3.Error:
        return []
