#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台 Worker(规格 §19.3)。

## 它必须是幂等的,而且这不是「尽量」

Outbox 的设计**保证**会有重复投递(规格 §17.1:「重复投递是正常故障场景」)。
所以每个处理器进来第一件事是 **检查现有结果** —— 已经做完的不重做。
把重复投递当异常处理的 worker 一定会出错。

## 心跳在处理过程中打,不是跑完才打

一个只在开始和结束打心跳的 worker,中间那段时间**和卡死没有区别**。
所以处理器每推进一步就 `续租()`,顺便把「有人请求取消吗」读回来。

## 取消:令牌传给执行器,终态由后台确认

规格 §19.3:「取消令牌向执行器传递;后台确认终态。
**强制杀进程不能保证外部任务/费用立即停止**」。
所以这里的取消是**协作式**的:处理器在每个检查点看一眼令牌,自己收尾。
杀进程只会让租约过期、然后被别人接手 —— 那不是取消。

## 怎么跑

    make worker                  # 一直跑，至少保留一个普通进程做全局维护
    python3 workers/worker.py --type workflow_run --dedicated --responsive  # 额外执行器，仅处理指定类型
    python3 workers/worker.py --一轮   # 只跑一轮(测试和 CI 用)
"""
import os
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "services", "api", "app"),
                os.path.join(ROOT, "services", "api", "app", "jobs"),
                os.path.join(ROOT, "services", "api", "app", "contract")]

from sqlalchemy import text
import lease as L
import outbox as OB
import events as EV
from db import 事务, 连接

我是谁 = os.environ.get("WORKER_NAME") or f"worker-{os.getpid()}-{uuid.uuid4().hex[:4]}"


class 取消了(Exception):
    """取消令牌被置上 —— **由处理器自己抛**,不是被外面杀掉。"""


class 干不了(Exception):
    """带错误码的失败。code 决定该不该重试(见 lease.该重试吗)。"""
    def __init__(self, code, 细节=None):
        super().__init__(code)
        self.code, self.细节 = code, 细节


def _新(前缀): return f"{前缀}_{uuid.uuid4().hex[:12]}"


def 产物核验器(c, 项目id):
    """Agent 说它产出了文件 → **真去查**(外部复审 V3.0 4.7,用户 12-02 拍补上)。→ 产物在吗(ref) -> bool。

    原来两处都是 `lambda ref: False`(一律「不在」—— 宁严勿松,不会误报交付,但真产出了也通不过)。
    现在三样都对才算在:① 引用里认得出文档编号(doc_ + 12 位十六进制;下载地址里带着的也认)
    ② workflow_documents 里**同一个项目**有这一份、status='已存'(Markdown 导出那一步回读核过哈希才会到这个状态)
    ③ 现在从存储里再读一遍,哈希还等于登记的 content_hash —— 登记了而文件丢了 / 被改了,照样算不在。
    别的项目的文档、没存成的、读不出来的,一律不在;任何异常也算不在(未知不等于有)。"""
    import re as _re
    import hashlib as _hl

    def 在吗(ref):
        m = _re.search(r"\bdoc_[0-9a-f]{12}\b", ref if isinstance(ref, str) else str((ref or {}).get("document_id") if isinstance(ref, dict) else ref or ""))
        if not m:
            return False
        try:
            r = c.execute(text("""select object_key, content_hash, status from workflow_documents
                                  where project_id=:p and id=:i"""), {"p": 项目id, "i": m.group(0)}).mappings().first()
            if not r or r["status"] != "已存" or not r["object_key"]:
                return False
            import storage as _ST
            return _hl.sha256(_ST.读出(r["object_key"])).hexdigest() == r["content_hash"]
        except Exception:      # noqa: BLE001 —— 查不了就是「不在」,不让核验崩掉整次运行
            return False
    return 在吗


# 每一步的输入输出存多大(10-26)。一个 LLM 步骤读进整份转写稿就可能几万字 ——
# 不设上限的话,一次跑坏的循环能把库撑大。超了就存前一段并**明说没存全**,不静默截断
# (静默截断的输入,和「它真的只收到这么多」长得一模一样)
步骤留痕上限 = 64_000


def _步骤留痕(v):
    import json as _j        # 这个文件的习惯是在函数里各自 import(模块顶层没有 _j)
    if v is None:
        return None
    串 = _j.dumps(v, ensure_ascii=False, default=str)
    if len(串) <= 步骤留痕上限:
        return 串
    return _j.dumps({"__没存全__": f"原文 {len(串)} 字,只存了前 {步骤留痕上限} 字",
                     "前一段": 串[:步骤留痕上限]}, ensure_ascii=False)


# ── 处理器登记表 ────────────────────────────────────────────────────
# ⚠️ **认不出的任务类型不许静默跳过。** 一个被跳过的任务会一直停在「排队中」,
# 而「没人处理」和「排在后面」在界面上长得一模一样。
处理器 = {}


def 处理(类型):
    """登记一个任务处理器。**导入时就核参数名**,别等到 worker 捞到任务。

    ⚠️ 为什么要核:2026-10-03 我在 `@处理("prompt_run")` 和它的函数之间
    插了一个辅助函数 —— **装饰器被那个辅助函数劫走了**。
    它被按 `(c, job, 打点)` 调用,第三个参数当成了别的东西,
    于是报出 `AttributeError: '_打点器' object has no attribute 'get'` ——
    **而那个报错和「快照里某个字段形状不对」长得一模一样**,
    我第一次就按那个方向查错了。

    > **「插在一个 `def` 正上方」看起来是最安全的插入点** ——
    > 而当它上面是装饰器时,这个动作会静默改掉绑定关系。

    核参数名能当场抓住它:被劫走的那个函数签名一定不是 `(c, job, 打点)`。
    这比「以后记得别插在那儿」硬 —— 它在导入时就红,而不是在生产上。
    """
    def 包(f):
        import inspect
        名 = list(inspect.signature(f).parameters)
        if 名[:3] != ["c", "job", "打点"]:
            raise RuntimeError(
                f"`@处理({类型!r})` 挂在 `{f.__name__}` 上,"
                f"而它的参数是 {名} —— 任务处理器的前三个参数必须是 "
                f"`(c, job, 打点)`。\n"
                f"**最常见的原因:有人在装饰器和它原本那个函数之间插了一个新函数**,"
                f"于是装饰器挂到了新函数上(2026-10-03 栽过一次)。")
        处理器[类型] = f
        return f
    return 包


# ⚠️⚠️ **这个函数放在装饰器上面是有原因的。**
#
# 第一版我把它插在 `def _跑一次prompt` 的**正上方** —— 而那一行上面就是
# `@处理("prompt_run")`,于是**装饰器被它劫走了**:注册成 prompt_run 处理器的
# 变成了这个取连接的函数,它被按 `(c, job, 打点)` 调用,
# `快照` 收到的是打点器,`.get()` 当场炸
# (`AttributeError: '_打点器' object has no attribute 'get'`)。
#
# > **「插在一个 `def` 正上方」看起来是最安全的插入点** ——
# > 而当它上面是装饰器时,这个动作会**静默改掉绑定关系**。
#
# 而且报出来的错和「快照里某个字段形状不对」长得一模一样
# (我第一次就按那个方向查错了,还查到了一条**别的测试留下的旧任务**上)。
def _取冻结的模型连接(c, 项目, 快照):
    """这次运行该用哪个模型连接。**没有就返回 None,由 `执行模式.定` 去抛。**

    ⚠️ 为什么不在这里抛:这个函数答的是「有没有」,
    `执行模式.定` 答的是「这种情况下该怎么办」。
    混在一起的话,「没有连接」和「有连接但不许真跑」会走同一条错误路径,
    而它们**要给人看的下一步完全不同**。

    ⚠️ **`探过吗` 判的是 `connection_versions.capabilities` 有没有东西**,
    不是「连接这一行存不存在」。10-03 在另一个闸上栽过:
    提示写着「没探过的和没给的长得一样」,而代码只检查了「连接存在」。
    """
    引 = (快照 or {}).get("model_connection_id")
    if not 引:
        return None
    # ⚠️ **`endpoint` / `secret_ref` 在 `connection_versions` 上,不在
    # `model_connections` 上**(查过库才写的 —— 第一版我按名字猜成了
    # `mc.endpoint` / `mc.secret_ref` / `mc.default_model`,
    # 那三列**一个都不存在**。「凭名字猜列」这族今天第 10 次)。
    # 父表只有 purpose / adapter / display_name / status。
    #
    # ⚠️ 取**最新那一版**:连接是可改对象,而版本是不可变的 ——
    # 「这次运行用的是哪一版」要能事后查得出,所以把版本 id 一起带回去。
    r = c.execute(text("""select cv.connection_id as id, cv.id as 连接版本id,
                                 cv.endpoint, cv.secret_ref,
                                 cv.capabilities is not null as 探过吗,
                                 mc.status, mc.adapter
                            from connection_versions cv
                            join model_connections mc
                              on mc.project_id = cv.project_id
                             and mc.id = cv.connection_id
                           where cv.project_id=:p and cv.connection_id=:i
                           order by cv.created_at desc limit 1"""),
                  {"p": 项目, "i": 引}).mappings().first()
    if not r:
        return None
    return dict(r)


@处理("prompt_run")
def _跑一次prompt(c, job, 打点):
    """调试运行。**先看有没有做过** —— Outbox 保证会有重复投递。"""
    t = job["target_ref"] or {}
    run_id, pid = t.get("run_id"), t.get("prompt_id")
    做过 = c.execute(text("""select id from traces
                           where project_id=:p and session_id=:s limit 1"""),
                     {"p": job["project_id"], "s": run_id}).first()
    if 做过:
        # **幂等**:重复投递时不再跑一遍模型(那会多花一次钱)
        打点("跳过", {"为什么": "这个 run 已经有 trace 了 —— 重复投递,不重跑",
                     "trace_id": 做过[0]})
        return {"trace_id": 做过[0], "幂等命中": True}

    # ── 跑的是**提交时那份配置**,不是现在的草稿(2026-10-03)─────────────
    #
    # ⚠️ 原来这里按 `prompt_id` 重查 `prompt_drafts` —— 于是
    # 「提交 A → 排队 → 有人把草稿改成 B → Worker 跑的是 B」,
    # 而那次运行在界面上看起来就是 A 的结果。
    # (外部审阅 2026-10-03 第 4.5 条;当时提交那一侧的注释还写着
    #  「任务建好之后改 Prompt 不影响它」—— 那句话是假的。)
    #
    # 现在:`jobs.config_snapshot` 是提交时固化的内容,
    # `snapshot_hash` 是它的校验和。
    快照 = job.get("config_snapshot")
    if not 快照:
        # ⚠️ **明确失败,不许退回现查草稿。**
        # 退回去的话,这个任务照样跑完、照样出一份结果 ——
        # 而那份结果和「跑了提交时那一版」在界面上长得一模一样。
        # > 一次悄悄换了输入的运行,比一次失败的运行难查得多。
        # 会走到这儿的只有两种:① 加这一列之前建的老任务
        # ② 提交那条路没存快照(那是 bug)。两种都该停下让人看一眼。
        raise 干不了("SNAPSHOT_MISSING",
                   {"prompt_id": pid, "为什么": "这个任务没有 config_snapshot —— "
                    "要么是 2026-10-03 之前建的老任务,要么提交那一侧没存上。"
                    "**不退回现查草稿**:那会让这次运行用上和提交时不同的配置,"
                    "而结果看起来一样"})

    import main as _api                       # 复用 mock 适配器和哈希,不抄第二份
    真哈 = _api._哈希(快照)
    if job.get("snapshot_hash") and 真哈 != job["snapshot_hash"]:
        # 快照内容和登记的校验和不一致 —— 有人动过这一行,或者写入时就不一致。
        raise 干不了("SNAPSHOT_TAMPERED",
                   {"登记的": job["snapshot_hash"], "现算的": 真哈,
                    "为什么": "快照和它的校验和对不上 —— **不猜哪个是对的**"})

    打点("展开模板", {"阶段": "render", "用的是": "提交时的快照",
                   "快照哈希": job.get("snapshot_hash")})
    if 打点.取消了:
        raise 取消了()

    # ── 这一次跑真模型还是 mock:**一处解析,而且失败不退回 mock** ──────
    #
    # 外部审阅 §5.4:「只有明确选择模拟运行才使用 mock,
    # **真实调用失败不能静默降级为 mock**」。
    # 在这之前这里是硬写的 `_api._mock生成(...)` ——
    # 那不是「选择了 mock」,那是**默认**,而
    # > 一个默认是 mock 的系统,和一个选择了 mock 的系统,
    # > 在那次运行的结果上长得一模一样 —— 而前者没人决定过。
    import 执行模式 as _模式
    连接 = _取冻结的模型连接(c, job["project_id"], 快照)
    try:
        模式, 替身 = _模式.定(连接=连接)
    except _模式.不能跑 as e:
        # ⚠️ **抛,不跑 mock。** 跑了的话这次运行照样出一份答案,
        # 而那份答案和真模型给的在数据形状上一样。
        raise 干不了(e.码, {"为什么": e.细节})
    留痕 = _模式.记一笔(模式, 替身, 入口="Prompt 调试运行")
    打点("定执行模式", 留痕)

    # ⚠️ 变量取**快照里的**,不取 `target_ref` 里的:两处都有的话
    # 它们可能不一致,而「用了哪一份」在结果上看不出来。
    变量 = 快照.get("变量") or t.get("变量") or {}
    if 模式 == _模式.假:
        # `_mock生成` 要的是一个「草稿形状」的东西 —— 快照就是按那个形状存的。
        r = _api._mock生成(dict(快照), 变量)
    else:
        import 真模型 as _真
        m = 快照.get("messages") or {}
        展 = (m.get("user") or m.get("system") or "")
        for k, v in (变量 or {}).items():
            展 = 展.replace("{{" + k + "}}", str(v))
        try:
            r = _真.生成(连接=连接, 系统=m.get("system") if m.get("user") else None,
                       用户=展, 参数=快照.get("params") or {})
        except _真.调不动 as e:
            # ⚠️ 同上:**失败就是失败**。
            raise 干不了(e.码, {"为什么": e.细节, "入口": "Prompt 调试运行",
                             "⚠️": "**没有退回 mock** —— 退回去会出一份"
                                   "看起来正常的答案,而它不是这个模型给的"})
    r["替身清单"] = 替身
    r["整体算真实吗"] = 留痕["整体算真实吗"]

    打点("调模型", {"阶段": "generate", "execution_mode": r["execution_mode"]})
    if 打点.取消了:
        raise 取消了()

    trace = _新("tr")
    c.execute(text("""
        insert into traces (id, organization_id, project_id, session_id, request_id,
            environment, started_at, ended_at, end_reason, created_at, created_by)
        values (:i,:o,:p,:s,:rq,:e, now(), now(), :er, now(), :u)
    """), {"i": trace, "o": job["organization_id"], "p": job["project_id"],
           "s": run_id, "rq": job["id"], "e": os.environ.get("APP_ENV", "development"),
           "er": r["finish_reason"], "u": 我是谁})
    c.execute(text("""
        insert into spans (id, organization_id, project_id, trace_id, stage,
            input_ref, output_ref, started_at, ended_at, created_at, created_by)
        values (:i,:o,:p,:t,'generate',:ir,:orf, now(), now(), now(), :u)
    """), {"i": _新("sp"), "o": job["organization_id"], "p": job["project_id"],
           "t": trace,
           "ir": __import__("json").dumps({"展开后模板": r["展开后模板"]}, ensure_ascii=False),
           "orf": __import__("json").dumps(
               {"text": r["text"], "execution_mode": r["execution_mode"]},
               ensure_ascii=False), "u": 我是谁})
    # 费用:mock 没有真实计价 → **amount_known=false,不写 0**
    # ⚠️ **值为 0 的档不算一档 —— 0 的时候一行都不写。**
    # 2026-09-29 端到端抓到一条 `quantity=0, amount=null` 的账,而它回答不了任何问题:
    # 既不是「花了 0」(mock 本来就不计价),也不是「用了 0 个 token」(那次调用真的发生过)。
    # 账本里多一行说不清的账比少一行糟 —— 按供应商/按模型的报表会把它算进分母。
    # ⚠️ 同一条规矩 `knowledge/usage.py` 里早就有,而 Worker 有**自己的写入口**,
    # 规矩没跟过来 —— **一条只写在一个写入口上的规矩,拦不住第二个写入口**。
    if (r["usage"]["input_tokens"] + r["usage"]["output_tokens"]) or 0:
        c.execute(text("""
            insert into usage_ledger (id, organization_id, project_id, event_key, trace_id,
                resource, quantity, unit, currency, amount, amount_known, source,
                created_at, created_by)
            values (:i,:o,:p,:ek,:t,'generate',:q,'token','CNY', null, false, :src,
                    now(), :u)
            -- ⚠️ 冲突目标是 **(project_id, event_key)**,不是 event_key 单列。
            -- 唯一约束从单列改成带 project_id 之后,这一行 ON CONFLICT 当场编译不过
            -- (PostgreSQL 要求冲突目标**精确匹配**一个唯一约束)——
            -- 那次红是好的:它逼着这个调用点跟着改。
            -- 反过来想:要是当时**加**一条复合约束而**留着**单列那条,
            -- 这里一个字都不用改,而跨项目撞键那个漏一点没修好。
            on conflict (project_id, event_key) do nothing
        """), {"i": _新("ul"), "o": job["organization_id"], "p": job["project_id"],
               "ek": f"{job['id']}:generate", "t": trace,
               "q": r["usage"]["input_tokens"] + r["usage"]["output_tokens"],
               "src": r["execution_mode"], "u": 我是谁})
    return {"trace_id": trace, "execution_mode": r["execution_mode"]}


Agent写审批 = "Agent写操作审批"          # 人工待办的种类(target_ref.种类)—— 桥闸只认这一种上面的决定
Agent审批人 = ["approver", "admin"]      # 用户 11-06 拍「店长批」;和正式项目现有的人工核对一致
Agent审批时限小时 = 24                    # 用户 11-06 拍「24 小时没人处理就作废」(拍脑袋的数,用户知道);到期由 扫过期核对 收成 expired


def _Agent术语段(c, 项目, cfg, 输入, 记事):
    """Agent 选的那一版术语(用户 11-06 拍「每个智能体选一版」)里,**这次任务和输入提到的**那几条 → 拼在指令前面的那一段。
    没选 = ""。选了却查不到 → 抛(不悄悄不带);和工作流 / 聊天站同一个函数(runtime/术语)。"""
    gv = (cfg or {}).get("glossary_version_id")
    if not gv:
        return ""
    条 = c.execute(text("select entries from glossary_versions where project_id=:p and id=:i"), {"p": 项目, "i": gv}).scalar()
    if 条 is None:
        raise 干不了("GLOSSARY_VERSION_NOT_FOUND", {"为什么": f"Agent 选的术语版本 {gv} 在这个项目里找不到 —— 不悄悄不带术语跑"})
    import json as _j
    import 术语 as _T
    return _T.注入(str(cfg.get("task_template") or "") + "\n" + _j.dumps(输入 or {}, ensure_ascii=False), 条, gv, 记事)


def _Agent批准们(c, 项目, run_id):
    """这次运行里,种类为「Agent写操作审批」的人工待办上**店长批准了**的那几条 → [{参数摘要, 处理人}]。
    从库里现查,不从任何模型输出里取 —— 桥闸拿它判 Agent 的写操作能不能记单(runtime/桥闸.Agent批准成立吗)。"""
    return [dict(r) for r in c.execute(text("""
        select h.target_ref->>'参数摘要' as 参数摘要, d.actor as 处理人
          from human_requests h join human_decisions d on d.project_id=h.project_id and d.human_request_id=h.id
         where h.project_id=:p and h.execution_run_id=:r and h.target_ref->>'种类'=:k and d.decision='approved'"""),
        {"p": 项目, "r": run_id, "k": Agent写审批}).mappings()]


def _本轮桥回执(c, project_id, run_id, node_id, checkpoint_seq):
    """按创建桥请求时的同一键取回执，避免上一轮或别的节点的结果被注入。"""
    import run_resume as RR
    return c.execute(text(f"""select bridge_calls.status, bridge_calls.result_output, bridge_calls.error_detail
                             from bridge_calls
                             join execution_runs x on x.project_id=bridge_calls.project_id
                               and x.id=bridge_calls.execution_run_id
                            where x.project_id=:p and x.id=:r and bridge_calls.node_id=:n
                              and x.checkpoint_seq=:seq and {RR.本轮桥条件}"""),
                     {"p": project_id, "r": run_id, "n": node_id, "seq": checkpoint_seq}).mappings().one_or_none()


def _挂起(c, job, r, run_id, 定义, 结果, 记事):
    """跑到要等的那一步:存检查点、记要等的东西(人工待办 / 桥请求),运行停在挂起态,**任务结束**。

    不占着 Worker 干等(§12.4)。等的那件事办完,human_api / bridge_api 调 run_resume.排恢复
    把运行排回队列,Worker 从检查点接着跑。
    """
    import json as _j
    from datetime import datetime, timedelta, timezone
    点 = 结果["检查点"]
    等 = 点["等待"]
    载 = 等["载荷"]
    第几次 = int(r["checkpoint_seq"] or 0) + 1
    if 等["种类"] == "pause":
        # 11-18:按暂停请求停在检查点。pause_requested → paused(状态机允许);pause_requested 归零,
        # 点「继续」(runctl.resume → run_resume.排恢复)从 等["node_id"] 这一步接着跑
        c.execute(text("""
            update execution_runs
               set status='paused', pause_requested=false,
                   resume_snapshot=cast(:snap as jsonb), checkpoint_seq=:seq,
                   current_step_id=:cur, usage_snapshot=cast(:us as jsonb),
                   updated_at=now(), revision=revision+1
             where project_id=:p and id=:i
        """), {"seq": 第几次, "cur": 等["node_id"],
               "snap": _j.dumps({**点, "定义": 定义}, ensure_ascii=False, default=str),
               "us": _j.dumps(结果["用量"], ensure_ascii=False),
               "p": job["project_id"], "i": run_id})
        记事("run.paused", {"node_id": 等["node_id"], "说明": "按暂停请求在这一步之前停下;点「继续」从这一步接着跑,用量和循环计数保留"})
        return {"run_id": run_id, "执行状态": "paused", "停在": 等["node_id"]}
    if 等["种类"] == "human":
        策 = 载.get("expires_at_policy") or {}
        小时 = 策.get("小时") if isinstance(策, dict) else None
        到期 = (datetime.now(timezone.utc) + timedelta(hours=float(小时))) if 小时 else None
        hid = _新("hr")
        # 表单化(四期 4-1,11-20):说明 / 字段 / 按钮随材料一起进 payload_ref 的 __表单(待办详情页按它画控件;human_api 认按钮 id 当决定)
        材料 = dict(载.get("材料") or {})
        if 载.get("表单"):
            材料["__表单"] = 载["表单"]
        # 归哪个门店(11-21,用户拍「店长只看到、只处理本店的单子」):输入 → 材料 → 发起人登记的门店,定不出就空。
        # 口径在 runtime/门店范围.py(接口层筛的时候用同一份);来源记进 target_ref,排查「店长看不到」不用猜
        import 门店范围 as _SS
        输入快照 = r["input_snapshot"] if isinstance(r["input_snapshot"], dict) else (_j.loads(r["input_snapshot"]) if r["input_snapshot"] else {})
        发起人门店 = c.execute(text("""select store_id from memberships where user_id=:u and (project_id=:p or project_id is null)
                                        and status='active' order by (project_id is null) limit 1"""),
                            {"u": r["principal"], "p": job["project_id"]}).scalar() if r["principal"] else None
        门店, 门店来源 = _SS.取门店(输入快照, 材料, 发起人门店)
        c.execute(text("""
            insert into human_requests (id, organization_id, project_id, execution_run_id,
                kind, payload_ref, allowed_fields, candidate_roles, status, expires_at,
                target_ref, risk_note, store_id, created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:r,:k,:pl, cast(:af as jsonb), cast(:cr as jsonb), 'pending', :ex,
                    cast(:t as jsonb), :rn, :sid, now(), :u, now(), 1)
        """), {"i": hid, "o": job["organization_id"], "p": job["project_id"], "r": run_id,
               "k": 载.get("request_kind") or "核对",
               "pl": _j.dumps(材料, ensure_ascii=False),
               "af": _j.dumps(载.get("allowed_fields") or [], ensure_ascii=False),
               "cr": _j.dumps(载.get("candidate_roles") or [], ensure_ascii=False), "ex": 到期,
               "t": _j.dumps({"node_id": 等["node_id"], "运行": run_id, "第几次挂起": 第几次, "门店": 门店, "门店来源": 门店来源,
                              **({"种类": 载["种类"], "参数摘要": 载.get("参数摘要")} if 载.get("种类") else {})},
                             ensure_ascii=False),
               "rn": "工作流里的人工核对:批准 = 按定稿接着走;退回 = 记下理由结束这一路",
               "sid": 门店, "u": 我是谁})
        if 载.get("通知连接"):
            # 飞书通知(四期 4-1,用户 11-15 拍「加」;替代 Dify 的 Email):只写哪条流程 / 哪一步 / 谁该处理 / 截止 / 链接,**不带客户数据**。
            # 推不出去只记事件,不影响运行 —— 通知是提醒,待办本身已经在列表里
            _飞书通知(c, job, run_id, hid, 载, 到期, 记事)
    else:
        import 桥闸
        放行, 为什么不 = 桥闸.放行吗(载.get("工具"), 点.get("节点输出"),
                                 {n["id"]: n["type"] for n in 定义.get("nodes") or []},
                                 # Agent 步骤里店长当场批过的写操作(11-06):批准从库里现查、绑定这一次的参数摘要
                                 Agent批准=_Agent批准们(c, job["project_id"], run_id) if 载.get("参数摘要") else None,
                                 参数摘要=载.get("参数摘要"))
        # **写跟进之前必须有人批过**(用户 10-24 拍「核对即定稿」)—— 判据在 runtime/桥闸.py
        if not 放行:
            c.execute(text("""update execution_runs set status='failed',
                                     completion_reason='WRITE_NEEDS_REVIEW', ended_at=now(),
                                     updated_at=now(), revision=revision+1
                               where project_id=:p and id=:i"""),
                      {"p": job["project_id"], "i": run_id})
            记事("run.failed", {"code": "WRITE_NEEDS_REVIEW", "node_id": 等["node_id"],
                              "为什么": 为什么不})
            return {"run_id": run_id, "执行状态": "failed", "完成原因": "WRITE_NEEDS_REVIEW"}
        c.execute(text("""
            insert into bridge_calls (id, organization_id, project_id, execution_run_id, node_id,
                tool_name, arguments_snapshot, idempotency_key, status,
                created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:r,:n,:t, cast(:a as jsonb), :k, '待执行', now(), :u, now(), 1)
            on conflict (project_id, idempotency_key) do nothing
        """), {"i": _新("bc"), "o": job["organization_id"], "p": job["project_id"], "r": run_id,
               "n": 等["node_id"], "t": 载["工具"],
               "a": _j.dumps(载.get("参数") or {}, ensure_ascii=False, default=str),
               # **(运行, 步骤, 第几次挂起)** —— 澜绣写跟进也按它去重,重复投递写不出第二条
               "k": f"{run_id}:{等['node_id']}:{第几次}", "u": 我是谁})
    c.execute(text("""
        update execution_runs
           set status=:st, resume_snapshot=cast(:snap as jsonb), checkpoint_seq=:seq,
               current_step_id=:cur, usage_snapshot=cast(:us as jsonb),
               updated_at=now(), revision=revision+1
         where project_id=:p and id=:i
    """), {"st": 结果["执行状态"], "seq": 第几次, "cur": 等["node_id"],
           "snap": _j.dumps({**点, "定义": 定义}, ensure_ascii=False, default=str),
           "us": _j.dumps(结果["用量"], ensure_ascii=False),
           "p": job["project_id"], "i": run_id})
    记事("run.suspended", {"node_id": 等["node_id"], "等的是": 等["种类"],
                         "说明": "人工核对" if 等["种类"] == "human" else f"等澜绣执行「{载.get('工具')}」并回执"})
    return {"run_id": run_id, "执行状态": 结果["执行状态"], "停在": 等["node_id"]}


# 连接上记的是协议,价目表按供应商登记。认不出的协议 → None → 这一笔金额记成「算不出」(token 照记),不猜
连接协议到供应商 = {"anthropic-messages": "anthropic"}


def _记这一段的账(c, job, r, run_id, 步骤们, 我是谁):
    """这一段真跑过的 AI 步骤,每步一笔进 usage_ledger(走 knowledge/usage.写进库 —— 账本只有那一个写入口)。
    → 记了几步。mock 步骤不记(没花钱,也没有供应商);没有 token 的不记(0 不是一笔花销)。"""
    import knowledge.usage as _UG
    记了 = 0
    for s in 步骤们 or []:
        出 = s.get("output") or {}
        if s.get("kind") != "llm" or 出.get("execution_mode") != "live" or not 出.get("usage"):
            continue
        try:
            _UG.写进库(c, 组织=job["organization_id"], 项目=job["project_id"], 谁=我是谁,
                      用量=出["usage"], 模型=出.get("actual_model"), 提供方=出.get("提供方") or "未知",
                      资源="generate", 事件键=s["execution_key"], trace_id=r["trace_id"],
                      是mock=False, 调用方="工作流运行", _新id=_新)
            记了 += 1
        except _UG.用量不对:
            continue
    return 记了


def 读上传(c, 项目, 上传id):
    """工作流「文档提取器」(11-12)的 document 适配器:读一份上传。**只查这次运行所在的项目** ——
    别的项目的编号返回 None,执行器当「找不到」报(不说它在别处存在,和 uploads_api._取 同一条)。
    格式 / 状态 / 解码这些判断不在这里,在 runtime/文档提取.py;这里只做两件带 IO 的事:查库、读存储。
    没校验过的不读字节(用不上,也不该碰)。"""
    import storage as OS_
    u = c.execute(text("""select id, file_name, status, content_type, object_key from uploads
                            where project_id=:p and id=:i and archived_at is null"""),
                  {"p": 项目, "i": 上传id}).mappings().first()
    if not u:
        return None
    记录 = dict(u)
    if 记录["status"] == "已校验":
        try:
            记录["字节"] = OS_.读出(记录["object_key"])
        except OS_.存不了:
            记录["字节"] = None        # 库里有、存储里没有 —— 执行器报 DOC_READ_FAILED(服务端不一致,不是文件的错)
    return 记录


def 通知文本(流程名, 步骤名, 角色们, 到期, 链接):
    """飞书群机器人的一句话。纯函数,自测打它:**不带客户数据**,只有流程 / 步骤 / 谁处理 / 截止 / 链接。"""
    谁 = "、".join(str(x) for x in (角色们 or [])) or "有审批权限的人"
    截 = f";截止 {到期:%m-%d %H:%M}" if 到期 else ""
    return f"「{流程名 or '工作流'}」停在「{步骤名 or '人工介入'}」等人处理 —— 请 {谁} 核对{截}。打开:{链接}"


def _飞书通知(c, job, run_id, hid, 载, 到期, 记事):
    """到人工介入这一步推一条到飞书群机器人。连接 = 工具连接(capability_connections):允许的端点登记 hook 的前缀,
    secret_ref 存 hook id(凭据在地址路径里)。发送前核白名单 + 禁区(同 HTTP 请求那套);curl 发(这台机器 Python 的 TLS 会被拦)。
    记录里**不出现 hook id**:地址只记到 /hook 为止。"""
    import json as _j
    import subprocess as _sp
    import sys as _s
    _rt = os.path.join(ROOT, "services", "api", "app", "runtime")
    for _p in (_rt, os.path.join(ROOT, "services", "api", "app")):
        if _p not in _s.path:
            _s.path.insert(0, _p)
    import secretref as _SR
    import 出网策略 as _策略
    cid = 载.get("通知连接")
    连 = c.execute(text("""select name, allowed_endpoints, secret_ref, status from capability_connections
                           where project_id=:p and id=:i and archived_at is null"""), {"p": job["project_id"], "i": cid}).mappings().first()
    if not 连 or 连["status"] not in (None, "active"):
        记事("human.notify_failed", {"human_request_id": hid, "为什么": "通知用的工具连接不在了或已停用", "连接": cid})
        return
    端点 = list(连["allowed_endpoints"] or [])
    if not 端点:
        记事("human.notify_failed", {"human_request_id": hid, "为什么": "通知连接没登记允许的端点", "连接": 连["name"]})
        return
    try:
        hook, _来路 = _SR.路径里的凭据(连["secret_ref"])
    except Exception as e:  # noqa: BLE001
        记事("human.notify_failed", {"human_request_id": hid, "为什么": f"取不到通知连接的凭据:{type(e).__name__}", "连接": 连["name"]})
        return
    地址 = 端点[0].rstrip("/") + "/" + hook
    行, 为 = _策略.白名单里吗(地址, 端点)
    if 行:
        from urllib.parse import urlsplit as _us
        行, 为, _ = _策略.解析并核(_us(地址).hostname)
    if not 行:
        记事("human.notify_failed", {"human_request_id": hid, "为什么": 为[:200], "连接": 连["name"]})
        return
    w = c.execute(text("select name from workflows where project_id=:p and id=:i"),
                  {"p": job["project_id"], "i": ((c.execute(text("select definition_ref from execution_runs where project_id=:p and id=:i"),
                                                              {"p": job["project_id"], "i": run_id}).scalar() or {}).get("id"))}).scalar()
    链接 = f"{os.environ.get('AIMC_PUBLIC_BASE', 'http://127.0.0.1:8801')}/#/human/{hid}"
    文 = 通知文本(w, 载.get("步骤名"), 载.get("candidate_roles"), 到期, 链接)
    体 = _j.dumps({"msg_type": "text", "content": {"text": 文}}, ensure_ascii=False)
    try:
        p = _sp.run(["curl", "-sS", "-m", "8", "-o", "/dev/null", "-w", "%{http_code}", "-X", "POST", "-H", "content-type: application/json",
                     "--data-binary", 体, 地址], capture_output=True, text=True, timeout=12)
        码 = (p.stdout or "").strip()
        if p.returncode == 0 and 码.startswith("2"):
            记事("human.notified", {"human_request_id": hid, "连接": 连["name"], "地址": 端点[0], "状态码": 码})
        else:
            记事("human.notify_failed", {"human_request_id": hid, "连接": 连["name"], "地址": 端点[0], "状态码": 码 or None,
                                         "为什么": (p.stderr or "")[:160] or "飞书没回 2xx"})
    except Exception as e:  # noqa: BLE001
        记事("human.notify_failed", {"human_request_id": hid, "连接": 连["name"], "为什么": f"{type(e).__name__}: {str(e)[:120]}"})


@处理("workflow_run")
def _跑一张工作流(c, job, 打点):
    """跑一次 Workflow。**照 `_跑一次prompt` 的形状**:
    进门第一件事查现有结果(Outbox 保证会有重复投递),每推进一步打点。

    ## 为什么这里不重新校验、不重新编译

    接口层(`workflows_api.发起运行`)已经编译过了 —— 配置错了要**当场**知道,
    而不是排队等一会儿再看到一条「失败」。这里重新编译一次是为了拿到执行计划
    (计划本身没存库),但**校验结论以接口那次为准**:
    execution_runs.definition_hash 记的是那一次的逻辑哈希,
    如果这里算出来不一样,说明**定义在排队期间被改过** —— 那要报出来,
    不能悄悄跑新的那份(§12.3:「继续执行不把暂停期间更新的 Prompt 静默装入旧 Run」,
    同一条道理)。
    """
    import json as _j
    t = job["target_ref"] or {}
    run_id = t.get("run_id")
    r = c.execute(text("""select * from execution_runs
                         where project_id=:p and id=:i for update"""),
                  {"p": job["project_id"], "i": run_id}).mappings().first()
    if not r:
        raise 干不了("RUN_NOT_FOUND", {"run_id": run_id})
    if r["status"] == "cancelled":
        # 11-19:领到任务时运行已经被取消(接口取消和 Worker 领任务撞在同一瞬间:任务先被领走、cancel_requested 后写进来)。
        # 原来和别的终态一起走下面那行 return → 任务收成「已完成」,列表上一次被取消、一步没跑的运行显示成已完成。
        # 抛 取消了 → 外层把任务收成「已取消」(运行那条 update 带 status 条件,已是 cancelled 不会再动)。e2e test_runctl_exec_flow 撞到过
        raise 取消了()
    if r["status"] in ("succeeded", "incomplete", "failed", "expired"):
        # **已经跑完了** —— 重复投递是正常故障场景,不重做
        return {"run_id": run_id, "已经是终态": r["status"]}
    if r["status"] in ("waiting_approval", "waiting_external", "reconciling"):
        # **还挂着**(等人工 / 等澜绣回执)—— 原来那个任务被重复投递到这儿。
        # 不跑:等的那件事没办完,接着跑只会在同一步再挂一次;从头跑会重复取数、重复调模型
        return {"run_id": run_id, "还在挂起": r["status"]}
    快照 = r["resume_snapshot"]          # 有检查点 = 这是一次恢复(不管是哪个任务投递进来的)

    import sys as _s
    _rt = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "services", "api", "app", "runtime")
    _s.path.insert(0, _rt)
    _s.path.insert(0, os.path.join(os.path.dirname(_rt), "contract"))
    import compiler as CP
    import runner as RN

    来源 = r["definition_ref"] or {}
    # 跑法(10-26,方案 §8.1):「连接测试」= 模型真调、澜绣数据真读,**写入类业务动作不发给澜绣**(见 _工具)。
    # 记在运行的来源上,不另加列;恢复时照样从这里读 —— 挂起再恢复不能变成真写
    跑法 = (来源 or {}).get("跑法") or "正常"
    if 快照:
        # **恢复只用挂起时存下的那一版定义**,不重读草稿 —— 挂着的几个小时里草稿可能改了,
        # 拿新图接旧进度,已完成节点的输出可能对不上新图里任何一个节点
        定义 = 快照["定义"]
    elif 来源.get("kind") == "workflow_version":
        v = c.execute(text("""select * from workflow_versions
                             where project_id=:p and id=:i"""),
                      {"p": job["project_id"], "i": 来源["version_id"]}).mappings().first()
        定义 = {"definition_schema_version": v["definition_schema_version"],
                "kind": "workflow", "nodes": v["nodes"], "edges": v["edges"],
                "input_schema": v["input_schema"], "output_schema": v["output_schema"]}
    else:
        d = c.execute(text("""select * from graph_drafts
                             where project_id=:p and workflow_id=:i"""),
                      {"p": job["project_id"], "i": 来源["id"]}).mappings().first()
        定义 = (d["definition"] if d else None) or {}
        if 来源.get("kind") == "step_test":
            # 单步测试(10-26):照受理时同一个函数从草稿拼小图 —— 草稿排队期间改了,下面的哈希比对照样拦。
            # 「写入类业务动作不许单测」在这儿**再查一次**:受理之后有人把这个动作改登记成写入,也不能跑
            import 单步测试 as ST1
            try:
                定义, _ = ST1.拼小图(定义, 来源.get("node_id"), 写入只演练=(来源.get("跑法") in ("连接测试", "评测", "回放")),
                                   工具读写=lambda tv: tv and c.execute(text(
                    "select side_effect_type from tool_versions where project_id=:p and id=:i"),
                    {"p": job["project_id"], "i": tv}).scalar())
            except ST1.不能单测 as e:
                raise 干不了("STEP_TEST_UNSUPPORTED", {"为什么": e.消息, "怎么办": e.建议})
    打点("取到定义", {"来源": 来源})

    try:
        计划 = CP.编译(定义, 依赖存在=lambda 种类, i: True)
    except CP.编译失败 as e:
        raise 干不了("COMPILE_FAILED",
                      {"阻断": [p["code"] for p in e.问题们][:6]})
    if 计划["逻辑哈希"] != r["definition_hash"]:
        # **定义在排队期间被改过。** 不静默跑新的那一份 ——
        # 那会让这次运行的结果和 execution_runs 上记的哈希对不上,
        # 而对不上的那一刻没有任何地方说过为什么。
        raise 干不了("DEFINITION_CHANGED_WHILE_QUEUED",
                      {"受理时": (r["definition_hash"] or "")[:26],
                       "现在": 计划["逻辑哈希"][:26],
                       "怎么办": "重新发起一次运行 —— 旧的这次保留,它记的是受理时那一版"})

    # 11-18:原来不写 started_at,运行记录页「开始」整列空、运行历史的「x 分钟前」是空串,列表按 started_at 排等于没排
    c.execute(text("""update execution_runs set status='running', updated_at=now(),
                             started_at=coalesce(started_at, now())
                      where project_id=:p and id=:i"""),
              {"p": job["project_id"], "i": run_id})
    打点("开始执行", {"节点数": len(计划["节点"])})

    # ── 这张图的 LLM 节点跑真模型还是 mock(外部审阅 §5.4,第二条入口)──────
    #
    # ⚠️ 原来这里**只有** `_mock_llm`,硬写死 —— 那不是「选择了 mock」,
    # 那是默认。照 Prompt 入口那条切片的形状接:一处解析、失败不降级。
    import 执行模式 as _模式
    连接 = _取冻结的模型连接(c, job["project_id"], r["input_snapshot"] or {})
    try:
        # 工作流的模型连接是**每个 AI 步骤自己选的**(段 3),整次那个连接只用来回答
        # 「这个部署是不是明确选了只跑 mock」—— 没有整次连接不是错,真缺连接的在节点上报
        模式, 替身 = _模式.定(连接=连接) if 连接 else (
            (_模式.假, [{"哪一样": "模型", "换成了": "mock 适配器", "为什么": "明确选的:MODEL_ADAPTER=mock"}])
            if __import__("runtime_cfg").模型是mock() else (_模式.真, []))
    except _模式.不能跑 as e:
        raise 干不了(e.码, {"为什么": e.细节, "入口": "Workflow 的 LLM 节点"})
    if r["execution_mode"] == "live" and 模式 == _模式.假:
        # **受理时定成真跑,这台 worker 却明确只跑 mock** —— 不悄悄用 mock 跑完。
        # 那样运行上写着 live、答案却是编的,而两者在数据形状上一模一样
        raise 干不了("RUN_MODE_MISMATCH",
                      {"为什么": "这次运行受理时定成真跑(live),而这台 worker 是 MODEL_ADAPTER=mock",
                       "怎么办": "用真模型模式起 worker 再跑,或者把这一步的模型换成演示连接重新发起"})
    留痕 = _模式.记一笔(模式, 替身, 入口="Workflow 的 LLM 节点")
    打点("定执行模式", 留痕)

    def _mock_llm(cfg, 实参):
        # **mock 适配器**。和真实适配器同一个契约,但 execution_mode=mock ——
        # 一份 mock 跑出来的报告和真实报告在数据形状上一模一样,
        # 唯一的区别就是这个字段(§19.4)。
        文 = f"[mock:{cfg.get('prompt_version_id')}] " + \
             " / ".join(f"{k}={str(v)[:40]}" for k, v in sorted(实参.items()))
        # **按这一步声明的结果字段出形状**(2026-10-24):原来只回 text,于是任何声明了
        # 结构化结果的步骤(提取需求 → 跟进草稿 / 待确认项)在 mock 下下游一律取不到值。
        # 值里带 [mock] —— 一份 mock 跑出来的跟进草稿,不许长得像真模型写的
        出 = {}
        for k, sch in ((cfg.get("output_schema") or {}).get("properties") or {}).items():
            typ = (sch or {}).get("type")
            出[k] = ([f"[mock] {k}"] if typ == "array" else 0 if typ in ("number", "integer")
                     else False if typ == "boolean"
                     # 只能选几个值的(10-24 录音的「类别」):取第一个可选值 —— 出一个不在可选值里的串,
                     # 等于 mock 自己出了一份不合格式的结果,下游的条件分支拿它比较会走进谁都没设计过的那一路
                     else (sch.get("enum") or [None])[0] if (sch or {}).get("enum")
                     else f"[mock] {k}:{文[:80]}")
        return {"text": 文, **出, "lang": "zh", "execution_mode": "mock",
                "usage": {"input_tokens": 12, "output_tokens": 34},
                "finish_reason": "stop"}


    # ── 段 3(2026-10-24):AI 步骤按**它自己选的**模型和处理要求跑 ─────────────────
    # 原来整张图只认 input_snapshot 里那一个连接,节点上的 connection_version_id / prompt_version_id
    # 填了也不读 —— 页面上选了「客户需求提取」,跑的时候模型根本没见过那份要求。
    import re as _re
    连接缓存, 要求缓存 = {}, {}

    def _节点连接(cv):
        if cv not in 连接缓存:
            连接缓存[cv] = c.execute(text("""
                select cv.id 连接版本id, cv.connection_id id, cv.endpoint, cv.secret_ref, cv.capabilities,
                       cv.capabilities is not null 探过吗, mc.status, mc.adapter
                  from connection_versions cv join model_connections mc
                    on mc.project_id=cv.project_id and mc.id=cv.connection_id
                 where cv.project_id=:p and cv.id=:i"""), {"p": job["project_id"], "i": cv}).mappings().first()
        return 连接缓存[cv]

    def _处理要求(pv):
        if pv not in 要求缓存:
            要求缓存[pv] = c.execute(text("""select messages from prompt_versions
                                             where project_id=:p and id=:i"""),
                                     {"p": job["project_id"], "i": pv}).scalar()
        return 要求缓存[pv] or {}

    def _渲染(模板, 实参):
        def 换(m):
            k = m.group(1).strip()
            if k not in 实参:
                return m.group(0)        # 没绑的变量原样留着 —— 填一个空串会让模型以为「这一项是空的」
            v = 实参[k]
            return v if isinstance(v, str) else _j.dumps(v, ensure_ascii=False)
        return _re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", 换, 模板 or "")

    # 术语(11-06,用户拍「每条工作流选一版」):开始节点配置里的 glossary_version_id;没选 = 不带术语
    _术语条 = None
    _选的术语 = next(((n.get("config") or {}).get("glossary_version_id") for n in 定义.get("nodes") or []
                      if n.get("type") == "start"), None)
    if _选的术语:
        _术语条 = c.execute(text("select entries from glossary_versions where project_id=:p and id=:i"),
                            {"p": job["project_id"], "i": _选的术语}).scalar()
        if _术语条 is None:
            raise 干不了("GLOSSARY_VERSION_NOT_FOUND", {"为什么": f"开始节点选的术语版本 {_选的术语} 在这个项目里找不到 —— 不悄悄不带术语跑"})

    def _术语段(文本):
        """这一步提到的术语 → 拼给模型的那一段(和「试一下」、聊天站同一个函数);记一条事件:带了哪几条。"""
        if not _术语条:
            return ""
        import 术语 as _T
        return _T.注入(文本, _术语条, _选的术语, 记事)

    def _这一步的文本(cfg, 实参):
        """拿去匹配术语的那段:渲染后的系统提示 + 用户模板 + 输入的值。**live 和 mock 用同一段**(11-06 深夜自查:
        原来 live 匹配「用户 + 系统」、mock 只匹配输入 —— CI 全跑 mock,验到的不是线上那一支的行为)。"""
        要 = _处理要求(cfg.get("prompt_version_id")) or {}
        值 = "\n".join(v if isinstance(v, str) else _j.dumps(v, ensure_ascii=False) for v in (实参 or {}).values())
        return "\n".join(x for x in (_渲染(要.get("user"), 实参) if 要.get("user") else "", 值,
                                       _渲染(要.get("system"), 实参) or "") if x)

    def _按节点llm(cfg, 实参):
        连 = _节点连接(cfg.get("connection_version_id"))
        if not 连:
            raise RN.节点失败("NO_MODEL_CONNECTION", "这一步选的模型连接在这个项目里找不到",
                            "回「搭建」重新选一个模型")
        if 连["status"] != "active":
            raise RN.节点失败("MODEL_CONNECTION_DISABLED", "这一步选的模型连接已停用",
                            "换一个,或者请管理员在「模型与连接」里启用")
        if (连["capabilities"] or {}).get("execution_mode") == "mock" or r["execution_mode"] != "live":
            # 选的就是演示连接,或者这次运行受理时就定成了 mock —— 都是**明确的选择**。
            # 看的是**运行上记的模式**,不是这台 worker 的环境:模式在受理那一刻定,跑的人不许改
            # 术语照样匹配、记事件(mock 那一端不收提示词,但「这一步会带哪几条」要在 CI 的 mock 跑法里也验得到)
            _术语段(_这一步的文本(cfg, 实参))
            return _mock_llm(cfg, 实参)
        if not 连["探过吗"]:
            raise RN.节点失败("MODEL_CONNECTION_UNPROBED",
                            "这一步选的模型连接从没探测过 —— 没探过的和配错了的长得一模一样",
                            "去「模型与连接」探一次再跑。**不退回 mock**")
        要 = _处理要求(cfg.get("prompt_version_id"))
        props = ((cfg.get("output_schema") or {}).get("properties") or {})
        结构化 = bool(set(props) - {"text"})
        用户 = _渲染(要.get("user"), 实参) if 要.get("user") else \
            "\n\n".join(f"{k}:\n{v if isinstance(v, str) else _j.dumps(v, ensure_ascii=False)}"
                         for k, v in sorted(实参.items()))
        if 要.get("user"):
            # ⚠️ 绑定了、处理要求的模板里却没写 {{它}} 的数据,原来**静默丢掉** —— 模型看不见,而配置上它「用到了」。
            # 10-27 经营报告改循环时撞到:店长退回的意见绑给「写报告正文」,模板没写它,重写就成了瞎写。
            # 现在有值的照「名字:内容」接在后面(空的不接,免得模型以为「这一项是空的」)
            用到 = set(_re.findall(r"\{\{\s*([^{}]+?)\s*\}\}", (要.get("user") or "") + (要.get("system") or "")))
            补 = [(k, v) for k, v in sorted(实参.items()) if k not in 用到 and v not in (None, "", [], {})]
            if 补:
                用户 += "\n\n" + "\n\n".join(f"{k}:\n{v if isinstance(v, str) else _j.dumps(v, ensure_ascii=False)}"
                                              for k, v in 补)
        if 结构化:
            # 「引原话用「」」(用户 11-02 拍):录音跟进连接测试 9 次坏 2 次(OUTPUT_NOT_JSON);成功那几次模型都拿英文双引号引客户原话、
            # 靠转义才合法 —— 🔮 推断哪次忘了转义就整段解析不了(失败那两次原文当时没存,所以只是推断;下面起失败也存原文)
            用户 += ("\n\n只输出一个 JSON 对象,不要别的文字。键:" + "、".join(props)
                     + "。没提到的写「没提到」,列表类的没有就写 []。"
                     + "字符串里要引用原话时用「」,不要用英文双引号。")
        import 真模型 as _真
        # 默认上限 1500 → 4000(10-25 聊天接管实测:真模型写一份周报的 JSON 写不完,被截断)。
        # 不在模板里写 max_output_tokens:定义冻结时的密钥扫描按键名里有没有 token 判,会把它当成密钥拒掉(已报给用户)
        参 = {"max_tokens": cfg.get("max_output_tokens") or 4000, **(cfg.get("sampling_params") or {})}
        try:
            系统 = _渲染(要.get("system"), 实参) or None
            段 = _术语段(_这一步的文本(cfg, 实参))
            if 段:
                # 术语(11-06):只带这一步提到的那几条,拼在系统提示前面(用户拍「只带这次提到的」;算法以代码为准,术语是说明)
                系统 = 段 + ("\n\n" + 系统 if 系统 else "")
            出 = _真.生成(连接=dict(连), 系统=系统, 用户=用户, 参数=参)
        except _真.调不动 as e:
            raise RN.节点失败(e.码, str(e.细节)[:200], "看「模型与连接」那条连接还通不通;**不退回 mock**")
        结果 = {"text": 出["text"], "lang": "zh", "execution_mode": "live", "usage": 出["usage"],
                "finish_reason": 出["finish_reason"], "actual_model": 出["actual_model"],
                # 记账要查价目表,价目表按「供应商」登记(anthropic),连接上记的是协议(anthropic-messages)
                "提供方": 连接协议到供应商.get(连["adapter"])}
        if 结构化:
            # 被输出上限掐断的,先说清是掐断 —— 截了一半的 JSON 解析不了,报「没按要求输出 JSON」会让人去改提示词(10-25 实测踩过)
            if 出.get("finish_reason") in ("max_tokens", "length"):
                raise RN.节点失败("OUTPUT_TRUNCATED", f"模型写到输出上限({参['max_tokens']} token)被截断了,结果不完整",
                                "把这一步的「最大输出」调大(max_output_tokens),或者让处理要求写短一点")
            # 解析不了重问一次、两次用量相加、还不行带着两次原文失败 —— 整段在 runtime/结构化输出.py(用户 11-02 拍)
            import 结构化输出 as _结

            def _重问():
                try:
                    return _真.生成(连接=dict(连), 系统=_渲染(要.get("system"), 实参) or None,
                                   用户=用户 + "\n\n(注意:上一次的回答不是一个能解析的 JSON 对象。这次只输出 JSON 对象本身。)",
                                   参数=参)
                except _真.调不动 as e:     # 和第一次同一个处理:报连接的问题,不退回 mock
                    raise RN.节点失败(e.码, str(e.细节)[:200], "看「模型与连接」那条连接还通不通;**不退回 mock**")
            解, 出, 用, 重问过 = _结.要JSON(出, _重问)
            if 重问过:
                结果.update({"text": 出["text"], "usage": 用, "finish_reason": 出["finish_reason"],
                             "actual_model": 出["actual_model"], "重问过": True})
            缺 = [k for k in ((cfg.get("output_schema") or {}).get("required") or []) if k not in 解]
            if 缺:
                raise RN.节点失败("OUTPUT_FIELD_MISSING", f"模型的结果里缺必填字段:{缺}",
                                "**「跑完了」和「结果齐了」是两件事** —— 改处理要求,把这几个字段说清")
            结果.update({k: 解[k] for k in props if k in 解})
        return 结果

    # 工作流:按节点;别的入口(Agent Loop / Prompt 调试)照旧按整次的连接
    _llm = _按节点llm

    桥工具名 = {}

    _回放池 = []          # 源运行的桥请求(按发生顺序),第一次用到时读;[0] 放「读过没有」

    def _回放快照(名, 实参):
        """场景回放(12-04,复审 V3 第 5.7 条;用户 12-03 拍「连数据快照一起做」):读工具不发给澜绣,
        喂回**源运行里同一个工具、同样参数**那一次的返回 —— 形状和回执恢复时一样。
        按「工具名 + 参数」认,不按节点号:适配器拿不到节点号,而且流程改过节点号之后,同样的取数仍然应该对得上。
          · 源运行用同样的参数取过 → 用那一次的(同样参数取过几次的,按顺序一次用一个,用完了沿用最后一次);
          · 取过这个工具、参数不一样 → 这一步失败 REPLAY_READ_ARGS_CHANGED(现在这一版要的数据和当时不一样,这是一条出入);
          · 压根没取过 → SNAPSHOT_MISSING(没有快照,这一条没法比)。**不拿今天的数据顶上** —— 那就不是回放了。"""
        if not _回放池:
            _回放池.append(True)
            _回放池.extend(dict(x, 用过=False) for x in c.execute(text("""
                select tool_name, arguments_snapshot, status, result_output, error_detail from bridge_calls
                 where project_id=:p and execution_run_id=:r and status in ('已执行', '执行失败')
                 order by created_at, id"""), {"p": job["project_id"], "r": 来源.get("回放源")}).mappings())
        规 = lambda a: _j.dumps(a or {}, ensure_ascii=False, sort_keys=True, default=str)
        同名 = [x for x in _回放池[1:] if x["tool_name"] == 名]
        同参 = [x for x in 同名 if 规(x["arguments_snapshot"]) == 规(实参)]
        if not 同参:
            if 同名:
                raise RN.节点失败("REPLAY_READ_ARGS_CHANGED",
                                f"「{名}」这次要取的和源运行当时取的不一样:当时 {规(同名[0]['arguments_snapshot'])[:200]},现在 {规(实参)[:200]}",
                                "现在这一版取数的参数变了 —— 回放只有当时那份数据的快照,这一条记成「有出入」")
            raise RN.节点失败("SNAPSHOT_MISSING", f"源运行里没有「{名}」的取数记录,没有快照可用",
                            "这一条没法比:源运行没走到这一步,或者流程在那之后加了新的取数")
        中 = next((x for x in 同参 if not x["用过"]), 同参[-1])
        中["用过"] = True
        记事("node.replay_snapshot", {"工具": 名, "说明": "场景回放:用的是源运行当时的返回,没有向澜绣取数"})
        if 中["status"] != "已执行":
            f = 中["error_detail"] or {}
            raise RN.节点失败(f.get("code") or "EXTERNAL_FAILED", f.get("消息") or "源运行当时这一步就没取成", "回放照当时的结果走:当时失败,现在也失败")
        return dict(中["result_output"] or {}, execution_mode="live")

    def _工具(cfg, 实参):
        """工具步骤。**只接澜绣桥**:名单在 runtime/桥工具.py(10-24 扩到六条流程要的能力),别的照旧缺适配器。

        澜绣的工具在后台有两种登记:早先专门做的 `lanxiu_bridge`(取转写 / 写跟进),和从澜绣导入的
        业务工具(adapter = lanxiu-shop / lanxiu-kb / lanxiu-task,名字就是 api.py 里的工具名)。
        两种都按**名字在不在桥名单里**判,不按适配器放 —— 导入了 97 个,桥只接名单里那 26 个。

        桥工具不在这里执行:抛 `需要等待`,运行挂起;挂起时在下面记一张桥请求,
        澜绣拉回去用它自己的函数执行、回执,再恢复。
        """
        tv = cfg.get("tool_version_id")
        if tv not in 桥工具名:
            行 = c.execute(text("""select td.name, td.adapter from tool_versions tv
                                     join tool_definitions td on td.project_id=tv.project_id
                                      and td.id=tv.tool_definition_id
                                    where tv.project_id=:p and tv.id=:i"""),
                           {"p": job["project_id"], "i": tv}).mappings().first()
            import 桥工具 as _桥
            桥工具名[tv] = (行["name"] if 行 and (行["adapter"] == "lanxiu_bridge"
                                               or str(行["adapter"] or "").startswith("lanxiu-"))
                         and _桥.种类(行["name"]) else None)
        名 = 桥工具名[tv]
        if not 名:
            raise RN.节点失败("ADAPTER_MISSING", f"工具版本 {tv} 没有可用的执行通道",
                            "工作流里的工具步骤只接澜绣桥名单里的(runtime/桥工具.py);"
                            "**缺适配器要报出来,不能当成这一步不需要做**")
        if 跑法 == "集成验证":
            # 集成验证(10-26):写入真发给澜绣,但**只许写测试客户** —— 发出前在这里核一次,澜绣执行前再核一次
            import dsl as _DS
            import 执行模式 as _EM
            _se = c.execute(text("select side_effect_type from tool_versions where project_id=:p and id=:i"),
                            {"p": job["project_id"], "i": tv}).scalar()
            if _se != _DS.只读:          # 读写登记不明的按写入处理(和连接测试同一条)
                _ok, _目标, _为什么 = _EM.集成验证放行吗(名, 实参)
                if not _ok:
                    raise RN.节点失败("INTEGRATION_TARGET_NOT_TEST", _为什么,
                                    "集成验证只用来验「真写进澜绣」这条路 —— 输入里换成测试客户(IT- 开头,每家店一个)再跑")
        if 跑法 in ("连接测试", "评测", "回放"):
            # 回放(12-04)也走这一条:写入只演练。评测(11-05,DF-05)和连接测试同一条:模型真调、数据真读,**写入只演练** —— 评测一道题跑四遍,真写就是写四次
            import dsl as _DS
            tvr = c.execute(text("select side_effect_type, output_schema from tool_versions where project_id=:p and id=:i"),
                            {"p": job["project_id"], "i": tv}).mappings().first() or {}
            # 读写登记不明的按写入处理 —— 偏错的代价朝「少读一次」,不朝「多写一条真记录」(和单步测试同一条)
            if tvr.get("side_effect_type") != _DS.只读:
                import 执行模式 as _EM
                return _EM.连接测试替身(名, 实参, tvr.get("output_schema"))
            if 跑法 == "回放":
                # 读工具不发给澜绣:喂回源运行这一步当时的返回(数据快照)—— 回放比的是「同样的数据,现在这一版会怎么做」
                return _回放快照(名, 实参)
        raise RN.需要等待("external", {"工具": 名, "参数": 实参, "tool_version_id": tv})

    def _agent(cfg, 包):
        """工作流里的 Agent 步骤(11-06,用户拍「现在就把执行器做出来」)。

        跑的是这一步选的 **Agent 版本**(确切版本),上限取三者里最严的:Agent 版本自己的 / 这一步的 sub_limits /
        父流程还剩的回合(§13.2:嵌套不能重新拿一份完整预算);工具 = Agent 版本的 ∩ 这一步 allowed_capabilities(给了才收窄)。
        模型:这次运行受理时定的 mock / live(live 走 真模型.Agent模型,钉的是 Agent 版本的那条连接)。
        澜绣桥的工具交给桥:Agent 循环抛 要等 → 这里抛 需要等待("external"),**整条工作流挂起**(和工具步骤同一条路,
        桥闸照旧管批准)—— 载荷里带着 Agent 自己的检查点;回执一到,runner 把「检查点 + 回执」交回这里接着跑。
        连接测试 / 评测跑法里的写工具照旧只演练(和工具步骤同一条)。"""
        import json as _jj
        import agent_loop as _AL
        import agents_api as _AA
        import tool_gateway as _TG
        import 桥工具 as _桥
        import dsl as _DS
        v = c.execute(text("select * from agent_versions where project_id=:p and id=:i"),
                      {"p": job["project_id"], "i": cfg.get("agent_version_id")}).mappings().first()
        if not v:
            raise RN.节点失败("AGENT_VERSION_NOT_FOUND", "这一步选的 Agent 版本在这个项目里找不到", "回「搭建」重新选一个 Agent 版本")
        acfg = {k: v[k] for k in ("prompt_version_id", "connection_version_id", "task_template", "tools", "context_policy",
                                   "limits", "output_schema", "completion_criteria", "incomplete_strategy",
                                   "execution_strategy", "input_schema", "glossary_version_id")}
        pv = c.execute(text("select messages from prompt_versions where project_id=:p and id=:i"),
                       {"p": job["project_id"], "i": acfg.get("prompt_version_id")}).scalar()
        acfg["instructions"] = ((pv or {}).get("system") if pv else "") or ""
        if 包.get("任务"):
            acfg["task_template"] = 包["任务"] if isinstance(包["任务"], str) else _jj.dumps(包["任务"], ensure_ascii=False)
        # 术语要在**换上这一步的任务之后**再匹配(11-06 自查:原来排在前面,匹配的是 Agent 版本里写的任务模板,
        # 而工作流交下来的任务里提到的术语一条都带不上)
        _段 = _Agent术语段(c, job["project_id"], acfg, 包.get("输入"), lambda k, x: 记事(k, dict(x or {}, node_id=包.get("node_id"))))
        if _段:
            acfg["instructions"] = _段 + "\n\n" + acfg["instructions"]
        # 工具:Agent 版本的 ∩ allowed_capabilities(给了才收窄 —— 有效权限取交集,§6.1)
        允许 = cfg.get("allowed_capabilities")
        acfg["tools"] = [t for t in (acfg.get("tools") or [])
                         if not 允许 or (t.get("tool_version_id") if isinstance(t, dict) else t) in 允许]
        # 上限:三者取最严
        限 = dict(acfg.get("limits") or {})
        for k in ("max_model_turns", "max_tool_attempts"):
            候 = [x for x in (限.get(k), (cfg.get("sub_limits") or {}).get(k),
                             包.get("父流程剩余回合") if k == "max_model_turns" else None) if isinstance(x, (int, float))]
            if 候:
                限[k] = int(min(候))
        acfg["limits"] = 限
        目录 = _AA._工具目录(c, job["project_id"], acfg.get("tools") or [])
        错 = _TG.校验Schema(包.get("输入") or {}, acfg.get("input_schema") or {})
        if 错 and not 包.get("续"):
            raise RN.节点失败("AGENT_INPUT_INVALID", f"交给 Agent 的输入不合它的输入格式:{'; '.join(错[:3])}",
                            "在右侧「用到的数据」里把输入映射对上 Agent 版本的输入格式")
        # 模型
        回合用量 = []
        if r["execution_mode"] == "live":
            连 = c.execute(text("""select cv.endpoint, cv.secret_ref, cv.capabilities is not null as 探过吗, mc.status, mc.adapter
                                    from connection_versions cv join model_connections mc
                                      on mc.project_id=cv.project_id and mc.id=cv.connection_id
                                   where cv.project_id=:p and cv.id=:i"""),
                           {"p": job["project_id"], "i": acfg.get("connection_version_id")}).mappings().first()
            if not 连:
                raise RN.节点失败("NO_MODEL_CONNECTION", "这个 Agent 版本钉的模型连接找不到", "回 Agent 页重新选一条连接再冻一版")
            if 连["status"] != "active":
                raise RN.节点失败("MODEL_CONNECTION_DISABLED", "这个 Agent 版本钉的模型连接已停用", "换一个,或者请管理员启用")
            if not 连["探过吗"]:
                raise RN.节点失败("MODEL_CONNECTION_UNPROBED", "这个 Agent 版本钉的模型连接从没探测过", "去「模型与连接」探一次。**不退回 mock**")
            import 真模型 as _真
            _模 = _真.Agent模型(dict(连), 输出Schema=acfg.get("output_schema"))

            def _模型(消息们, 工具定义们):
                try:
                    出 = _模(消息们, 工具定义们)
                except _真.调不动 as e:
                    raise RN.节点失败(e.码, str(e.细节)[:200], "看「模型与连接」那条连接还通不通;**不退回 mock**")
                回合用量.append(出)
                return 出
        else:
            def _填(sch):
                t = (sch or {}).get("type")
                if t == "object":
                    return {k: _填(x) for k, x in ((sch or {}).get("properties") or {}).items()}
                return [] if t == "array" else 0 if t in ("integer", "number") else False if t == "boolean" else "[mock]"
            def _模型(消息们, 工具定义们):
                # mock:脚本化,**自己说自己是 mock** —— 对话里还没有工具结果就调第一个工具(有的话),有了就按输出格式交一份 [mock] 结果。
                # ⚠️ 看对话、不数轮次(11-06 e2e 第一次跑 mock 那一支就撞到):续跑时这个适配器是新建的,轮次计数从 1 重来 ——
                # 于是又去调同一个工具、又挂起,**永远交不了卷**。对话是跟着检查点存下来的,它才是「跑到哪了」的真相
                if 工具定义们 and not any(m.get("role") == "tool" for m in 消息们 or []):
                    return {"tool_calls": [{"id": "mock_1", "name": 工具定义们[0]["name"], "arguments": {}}],
                            "usage": {"input_tokens": 1, "output_tokens": 1}, "execution_mode": "mock"}
                return {"finish": _填(acfg.get("output_schema") or {"type": "object"}),
                        "usage": {"input_tokens": 1, "output_tokens": 1}, "execution_mode": "mock"}
        适 = {"model": _模型}
        for 契 in 目录.values():
            if not (_桥.种类(契["name"]) and (契["adapter"] == "lanxiu_bridge" or str(契["adapter"] or "").startswith("lanxiu-"))):
                continue
            if 跑法 in ("连接测试", "评测", "回放") and 契["side_effect_type"] != _DS.只读:
                import 执行模式 as _EM
                适[契["name"]] = (lambda 名, sch: lambda 实参: _EM.连接测试替身(名, 实参, sch))(契["name"], 契.get("output_schema"))
            elif 跑法 == "回放":
                # Agent 步骤里的读工具同一条:按工具名 + 参数找源运行当时的返回
                适[契["name"]] = (lambda 名: lambda 实参: _回放快照(名, 实参))(契["name"])
            else:
                适[契["name"]] = (lambda 名: lambda 实参: (_ for _ in ()).throw(_TG.要等({"工具": 名, "参数": 实参})))(契["name"])
                # 走桥的写操作**查得到外部状态**:每一次都有一张 bridge_calls(待执行 / 已执行 / 执行失败),澜绣按幂等键去重 ——
            # 网关对写入级要求合同声明 external_status_lookup(崩溃恢复时能核实做没做),桥工具的登记里没写(工作流工具步骤不过网关,
            # 一直没暴露;11-06 当场审批 e2e 撞到)。只给这次运行里接了桥的工具补,不改库里登记的合同
            契["external_status_lookup"] = 契.get("external_status_lookup") or {"supported": True, "怎么查": "bridge_calls 回执 + 澜绣按幂等键去重"}
        续 = 包.get("续")
        前回合 = int(((续 or {}).get("检查点") or {}).get("回合") or 0)
        前工具 = int(((续 or {}).get("检查点") or {}).get("工具尝试") or 0)
        结果 = _AL.跑一个agent(acfg, 包.get("输入") or {}, 适配器=适, 工具目录=目录,
                             有效范围={"paths": [], "hosts": [], "ids": []}, 账本=None,
                             记事=lambda k, x: 记事(k, dict(x or {}, node_id=包.get("node_id"))),
                             产物在吗=产物核验器(c, job["project_id"]), 批准查询=None,
                             run_id=f"{run_id}:{包.get('node_id')}", 恢复=续,
                             # 澜绣桥里「要批准」的写工具 → 当场审批(用户 11-06 拍)
                             # 回放(12-04)里写工具只演练,没有东西要人批;停下等批的话这一条永远跑不完
                             要人批=lambda 调, 摘, 契: 跑法 != "回放" and _桥.种类(契.get("name")) == "要批准")
        # 真跑的每一回合进用量账(走唯一写入口;挂起也记 —— 那几回合的钱已经花了)
        if 回合用量:
            import knowledge.usage as _UG
            for 序, 出 in enumerate(回合用量, 1):
                if not (出.get("usage") or {}).get("input_tokens"):
                    continue
                try:
                    _UG.写进库(c, 组织=job["organization_id"], 项目=job["project_id"], 谁=我是谁, 用量=出["usage"],
                              模型=出.get("actual_model"), 提供方=连接协议到供应商.get(连["adapter"]) or "未知",
                              资源="generate", 事件键=f"{run_id}:{包.get('node_id')}:{出.get('响应id') or 序}",
                              trace_id=r["trace_id"], 是mock=False, 调用方="工作流 Agent 步骤", _新id=_新)
                except _UG.用量不对:
                    continue
        本段 = {"模型回合": 结果["usage"]["模型回合"] - 前回合, "工具尝试": 结果["usage"]["工具尝试"] - 前工具}
        if 结果["execution_status"] == "waiting_external":
            载 = 结果["等待"]["载荷"]
            raise RN.需要等待("external", {"工具": 载.get("工具"), "参数": 载.get("参数"),
                                          "agent检查点": 结果["检查点"], "本段用量": 本段,
                                          "参数摘要": 载.get("参数摘要"), "批准人": 载.get("批准人")})
        if 结果["execution_status"] == "waiting_approval":
            # 当场审批:整条工作流挂起成一条人工核对(店长、24 小时、**只能批或退回**:allowed_fields 为空)
            载 = 结果["等待"]["载荷"]
            raise RN.需要等待("human", {"request_kind": Agent写审批, "candidate_roles": Agent审批人, "allowed_fields": [],
                                       "expires_at_policy": {"小时": Agent审批时限小时},
                                       "材料": {"摘要": f"Agent 要执行「{载.get('工具')}」", "工具": 载.get("工具"),
                                                "参数": 载.get("参数"), "说明": "批准 = 按这一份执行;要改就退回并写理由(批了不能改)"},
                                       "种类": Agent写审批, "参数摘要": 载.get("参数摘要"),
                                       "agent检查点": 结果["检查点"], "本段用量": 本段})
        if 结果["execution_status"] != "succeeded":
            raise RN.节点失败("AGENT_" + str(结果["completion_reason"] or "incomplete").upper(),
                            f"Agent 没完成(停在「{结果['completion_reason']}」):{'; '.join(结果['validation_results'][:2])}",
                            "看这一步的事件:回合 / 工具上限够不够、输出核验差了什么")
        return dict(结果["output"] or {}, execution_mode=r["execution_mode"], 本段用量=本段)

    恢复 = None
    if 快照:
        等 = 快照.get("等待") or {}
        if 等.get("种类") == "human":
            hr = c.execute(text("""select id, payload_ref, status from human_requests
                                    where project_id=:p and execution_run_id=:r
                                      and target_ref->>'node_id' = :n
                                    order by created_at desc limit 1"""),
                           {"p": job["project_id"], "r": run_id, "n": 快照["从"]}).mappings().first()
            材料 = (_j.loads(hr["payload_ref"]) if hr and hr["payload_ref"] else {}) or {}
            # 表单化(四期 4-1):配了按钮的待办,决定记的是按钮 id;恢复时认 approved / rejected / 这条待办自己的按钮 id
            按钮们 = [a.get("id") for a in ((材料.get("__表单") or {}).get("按钮") or []) if isinstance(a, dict) and a.get("id")]
            if hr and hr["status"] == "expired":
                # 到期走「超时」出口(11-21):没有决定行,结果就是「超时」—— runner 只认这个决定走 timeout 口,没接线就在那一步失败
                结果 = {"决定": "__timeout__", "超时": True, "定稿": 材料.get("摘要"), "理由": "过了截止时间没人处理",
                        "处理人": None, "改了": [], "__action_id": "__timeout__"}
                恢复 = {**快照, "结果": 结果}
                打点("从检查点恢复", {"从": 快照["从"], "等的是": "human(到期走超时出口)"})
            else:
                dec = hr and c.execute(text("""select actor, decision, reason,
                                                      cast(edited_fields as text) ed
                                                 from human_decisions
                                                where project_id=:p and human_request_id=:h
                                                  and (decision in ('approved', 'rejected') or decision = any(:ids))
                                                order by at desc, id desc limit 1"""),
                                       {"p": job["project_id"], "h": hr["id"], "ids": 按钮们}).mappings().first()
                if not dec:
                    raise 干不了("RESUME_WITHOUT_DECISION",
                                  {"为什么": "运行被排回队列,但停着的那一步还没有批准 / 退回的决定 —— 不猜"})
                改 = _j.loads(dec["ed"]) if dec["ed"] else {}
                自定义 = dec["decision"] not in ("approved", "rejected")
                结果 = {"决定": dec["decision"] if 自定义 else ("approve" if dec["decision"] == "approved" else "reject"),
                        # 定稿 = 人改过的那一版;没改就是给他看的那份摘要
                        "定稿": 改.get("定稿", 材料.get("摘要")),
                        "理由": dec["reason"] or "", "处理人": dec["actor"], "改了": sorted(改),
                        "__action_id": dec["decision"]}   # 照 Dify 的输出名:人点的那个按钮
                # 核对人填的**其余字段**也往下传(10-24 录音加回电:「派回电 / 回电负责人 / 回电截止」)——
                # 原来只传定稿,勾了回电、填了负责人,下游一样都拿不到。哪些能填由请求的 allowed_fields 管(human_api 查编辑);
                # 决定 / 处理人 / 理由这几个保留键不许被覆盖 —— 否则核对人能在编辑里写一个「决定: approve」
                for _k, _v in 改.items():
                    if _k not in 结果 and _k != "定稿":
                        结果[_k] = _v
        elif 等.get("种类") == "pause":
            结果 = None          # 暂停没有外部结果;runner 看到 pause 不注入,从那一步重新跑
        else:
            bc = _本轮桥回执(c, job["project_id"], run_id, 快照["从"], r["checkpoint_seq"])
            if not bc or bc["status"] == "待执行":
                raise 干不了("RESUME_WITHOUT_RECEIPT",
                              {"为什么": "运行被排回队列,但桥请求还没有回执 —— 不猜"})
            结果 = (dict(bc["result_output"] or {}, execution_mode="live")
                    if bc["status"] == "已执行" else {"失败": bc["error_detail"] or {}})
        恢复 = {**快照, "结果": 结果}
        打点("从检查点恢复", {"从": 快照["从"], "等的是": 等.get("种类")})

    # 事件序号接着已有的往后排(恢复时这次运行已经有一批事件了)
    def 记事(种类, 载荷):
        # 11-18:原来 seq 是进程里的计数器(开跑时读一次 max)。worker 改成节点边界提交之后,runctl 的暂停 / 取消会在中途
        # 往同一次运行写 run_events(seq 用库里 max+1),两边各自算的 seq 撞车、各等对方提交 → **死锁**(e2e 抓到 DeadlockDetected,
        # 任务崩了重跑,检查点落到了 start)。现在和 runctl 同一个顺序:先锁这次运行那一行,再从库里现算 seq —— 两边排队,谁都不会
        # 既持着自己的事件行又等对方的运行行。锁在下一次节点边界提交时放开
        c.execute(text("select 1 from execution_runs where project_id=:p and id=:r for update"),
                  {"p": job["project_id"], "r": run_id})
        c.execute(text("""
            insert into run_events (id, organization_id, project_id, execution_run_id,
                seq, event_type, payload, occurred_at, created_at, created_by)
            values (:i,:o,:p,:r,
                    coalesce((select max(seq)+1 from run_events where project_id=:p and execution_run_id=:r), 1),
                    :k,:pl, now(), now(), :u)
        """), {"i": _新("re"), "o": job["organization_id"], "p": job["project_id"],
               "r": run_id, "k": 种类,
               "pl": _j.dumps(载荷, ensure_ascii=False, default=str), "u": 我是谁})

    样例 = None
    if 跑法 == "样例预览":
        # 每一步取这条流程**这一步最近一次成功的输出**。不算样例的:样例预览自己跑出来的(越抄越旧)、
        # 当时太大没存全的(存的是「前一段」,不是真输出 —— 拿它往下跑会在下游错得莫名其妙)
        样例 = {}
        for 行 in c.execute(text("""
                select distinct on (s.node_id) s.node_id, s.output_ref
                  from run_steps s join execution_runs x on x.project_id=s.project_id and x.id=s.execution_run_id
                 where s.project_id=:p and x.definition_ref->>'id' = :w and s.status='succeeded'
                   and s.output_ref is not null and coalesce(x.definition_ref->>'跑法', '正常') <> '样例预览'
                 order by s.node_id, s.ended_at desc nulls last"""),
                {"p": job["project_id"], "w": 来源.get("id")}).mappings():
            try:
                v = _j.loads(行["output_ref"])
            except Exception:
                continue
            if isinstance(v, dict) and "__没存全__" not in v:
                样例[行["node_id"]] = v
        打点("样例预览:取到样例", {"有样例的步骤": sorted(样例)})
    def _文档(上传id):
        return 读上传(c, job["project_id"], 上传id)

    def _http(cfg, 实参):
        """HTTP 请求步骤(三期 3-1)。**不自己发**:拿连接合成只读契约经 tool_gateway.执行(六道闸、记事照旧),
        真发送在 runtime/HTTP请求.py。mock 运行 / 连接测试 / 评测:一个字节都不出去,交一份替身(execution_mode=mock)。
        节点配置里的 path / query / headers 是底,绑定来的同名值盖上去;凭据只从连接来,节点带的凭据头在 HTTP请求.发送 里丢掉。"""
        import HTTP请求 as _H
        import tool_gateway as _G
        cid = cfg.get("connection_id")
        行 = c.execute(text("""select id, name, adapter, allowed_endpoints, secret_ref, auth, status from capability_connections
                               where project_id=:p and id=:i and archived_at is null"""),
                       {"p": job["project_id"], "i": cid}).mappings().first()
        if not 行:
            raise RN.节点失败("HTTP_CONNECTION_NOT_FOUND", "这一步选的工具连接在这个项目里找不到(被删、归档或不属于本项目)",
                            "回「搭建」重新选一条工具连接;没有就先到「工具连接」里登记")
        连接 = dict(行)
        连接["allowed_endpoints"] = list(连接.get("allowed_endpoints") or [])
        连接["auth"] = dict(连接.get("auth") or {})   # 鉴权方式(capability_connections.auth,11-16):无 / 令牌 / 自定义头;老连接为空 = 无
        合 = {k: cfg.get(k) for k in ("path", "query", "headers") if cfg.get(k) not in (None, "")}
        合.update({k: v for k, v in (实参 or {}).items() if v is not None})
        if r["execution_mode"] != "live" or 跑法 in ("连接测试", "评测", "回放"):
            try:
                url = _H.拼地址(连接["allowed_endpoints"], 合.get("path"), 合.get("query"), cfg.get("endpoint_index") or 0)
            except _H.请求被拒 as e:
                raise RN.节点失败(e.code, e.为什么, "先到「工具连接」里把允许的端点登记好")
            return {"status_code": 200, "headers": {}, "body": "", "json": {}, "url": url,
                    "请求头": {}, "凭据来路": None, "execution_mode": "mock"}
        try:
            return _H.跑节点(cfg, 合, 连接=连接, 执行=_G.执行, 记事=记事)
        except (_H.请求被拒, _H.请求失败) as e:
            raise RN.节点失败(e.code, e.为什么, "核对连接的白名单 / 凭据和这一步的路径;「被拒」那一类一个字节都没发出去")
        except _G.拒绝 as e:
            raise RN.节点失败(e.code, str(e), "参数被网关拒了:服务端绑定的键(方法 / 白名单 / 凭据)不许覆盖,没登记的键不收")

    def _subworkflow(cfg, 包):
        """子工作流步骤(11-16 三期 3-3 一期):在这一步里**同步**跑完引的那一版子流程,用的是同一套适配器(模型 / 工具 / HTTP 照旧按
        这次运行的 mock / live 和跑法走)。规则在 runtime/子工作流.py:只引冻结版、动态深度上限、额度取「这一步配的」和「父流程还剩的」更严的;
        子流程要停下等人 / 等外部 → 这一步失败(一期没有子流程自己的检查点),**不冒充成功**;子流程里每一步折成摘要进这一步的输出。"""
        import 子工作流 as _SW
        深 = int(包.get("深度") or 1)
        if 深 > _SW.深度上限:
            raise RN.节点失败("SUBWORKFLOW_TOO_DEEP", f"子流程套到第 {深} 层了(上限 {_SW.深度上限})", "少套一层;静态检查没拦住说明有人改了子流程的新版本再被引,核对那几版")
        vid = cfg.get("workflow_version_id")
        v = c.execute(text("""select id, workflow_id, definition_schema_version, nodes, edges, input_schema, output_schema
                              from workflow_versions where project_id=:p and id=:i"""), {"p": job["project_id"], "i": vid}).mappings().first()
        if not v:
            raise RN.节点失败("SUBWORKFLOW_VERSION_NOT_FOUND", "这一步引的子流程版本在这个项目里找不到", "回「搭建」重新选一版子流程")
        子定义 = {"definition_schema_version": v["definition_schema_version"], "kind": "workflow", "nodes": v["nodes"] or [], "edges": v["edges"] or [],
                 "input_schema": v["input_schema"] or {}, "output_schema": v["output_schema"] or {}}
        try:
            子计划 = CP.编译(子定义, 依赖存在=lambda 种类, i: True)
        except CP.编译失败 as e:
            raise RN.节点失败("SUBWORKFLOW_INVALID", f"引的子流程这一版配置有问题,编译不过:{str(e)[:160]}", "到那条子流程里「检查配置」,修好再冻一版")
        子上限 = _SW.合上限(cfg.get("sub_limits"), 包.get("父流程剩余"))
        子 = RN.跑一张图(子计划, 包.get("输入") or {}, 适配器=适配器们,
                       记事=lambda k, x: 记事(k, dict(x or {}, 子流程=vid, 父步骤=包.get("node_id"))),
                       run_id=f"{run_id}/{包.get('node_id')}", 上限=子上限,
                       系统={"project_id": job["project_id"], "子流程深度": 深})
        摘要 = _SW.步骤摘要(子.get("步骤") or [])
        if 子.get("检查点"):
            e = RN.节点失败("SUBWORKFLOW_WAIT_UNSUPPORTED", "子流程跑到一半要停下等人 / 等外部 —— 一期子流程在这一步里同步跑完,等不了",
                          "把等人的那一步挪到这条流程里来,或换一版没有它的子流程(检查配置本该拦住;没拦说明子流程换了版本)")
            e.出 = 摘要
            raise e
        if 子.get("执行状态") != "succeeded":
            码 = str(子.get("完成原因") or "")
            # 子流程里更深一层报的「套太深 / 绕回来 / 等不了」原码往上传 —— 不然四层嵌套的根因会被三层「子流程失败」包住看不见
            if 码.startswith("SUBWORKFLOW_"):
                e = RN.节点失败(码, f"子流程里更深一层报的:{码}", "看这一步输出里的「子流程步骤」摘要,顺着往里找")
            else:
                e = RN.节点失败("SUBWORKFLOW_FAILED", f"子流程没跑成(停在「{码 or 子.get('执行状态')}」)",
                              "看这一步输出里的「子流程步骤」摘要,哪一步失败就去那条子流程里修")
            e.出 = 摘要
            raise e
        return {"输出": 子.get("输出") or {}, "本段用量": 子.get("用量") or {}, "execution_mode": r["execution_mode"], **摘要}

    def _retrieve(cfg, 实参):
        """知识检索步骤(三期 3-5,11-20 做通 —— 此前 dsl 标「已实现」而这里没有适配器,跑到就 ADAPTER_MISSING,面板里也选不了资料库)。
        真检索走 knowledge/retrieval.检索,和「召回测试」「chat 问知识库」同一条路:只在「已就绪」的索引上查;
        语料权限按**发起这次运行的人的角色**过滤(服务端强制,§6.1;查不到角色就不查,不默认放开);
        花了钱的步骤记账、照召回测试存一条记录(来源「工作流」),召回记录页能看到。
        演示运行 / 连接测试 / 评测:不真检索,交一份空替身(execution_mode=mock)—— 和 HTTP 请求同一条规矩。"""
        import types as _types
        问题 = str((实参 or {}).get("问题") or "").strip()
        if not 问题:
            raise RN.节点失败("RETRIEVE_QUERY_EMPTY", "要查的问题是空的",
                            "在右侧「用到的数据」里把「问题」绑到开始的某一项,或前面某一步产出的文本")
        kb, 构建id = cfg.get("knowledge_base_id"), cfg.get("index_build_id")
        if not 构建id and kb:
            行 = c.execute(text("""select id from index_builds where project_id=:p and knowledge_base_id=:k and status='已就绪'
                                   order by updated_at desc nulls last, created_at desc limit 1"""),
                          {"p": job["project_id"], "k": kb}).first()
            构建id = 行[0] if 行 else None
        if not 构建id:
            raise RN.节点失败("RETRIEVE_NO_READY_INDEX", "这个资料库没有「已就绪」的索引,查不了",
                            "先到「知识库」页给它建一次索引;不在没建好的索引上检索 —— 结果会不完整,而那和「库里就这么点」长得一样")
        if r["execution_mode"] != "live" or 跑法 in ("连接测试", "评测"):
            return {"片段": [], "证据": "", "召回数": 0, "选了几片": 0, "原问": 问题, "改写": None, "试跑id": None,
                    "execution_mode": "mock", "说明": "演示运行不真检索(不花钱、不进召回记录)"}
        角色 = c.execute(text("""select role from memberships where user_id=:u and (project_id=:p or project_id is null) and status='active'
                                 order by (project_id is null) limit 1"""),
                       {"u": r["created_by"], "p": job["project_id"]}).scalar()
        if not 角色:
            raise RN.节点失败("RETRIEVE_NO_ROLE", "查不到发起这次运行的人在这个项目里的角色",
                            "语料权限按角色过滤,没有角色就不检索(不默认放开);让管理员在「成员与权限」里把这个人加进项目")
        _kp = os.path.join(ROOT, "services", "api", "app", "knowledge")
        if _kp not in sys.path:
            sys.path.insert(0, _kp)
        import retrieval as _RT
        import knowledge_api as _KA
        # 精排跟着这个索引用的检索配置走(配了 rerank 才精排 —— 精排要多调一次模型,配置没要就不花这笔钱);今天库里的配置全没配
        精排配置 = c.execute(text("""select rc.rerank from index_builds ib
                                    left join retrieval_config_versions rc on rc.project_id=ib.project_id and rc.id=ib.retrieval_config_version_id
                                   where ib.project_id=:p and ib.id=:i"""), {"p": job["project_id"], "i": 构建id}).scalar()
        try:
            链 = _RT.检索(c, 项目=job["project_id"], 构建id=构建id, 问题=问题, 这个人的角色们=[角色], 要精排=bool(精排配置), 要生成=False)
        except _RT.检索不了 as e:
            raise RN.节点失败("RETRIEVE_FAILED", str(e)[:300], "到「知识库」页看这个索引的状态和检索配置")
        我 = _types.SimpleNamespace(user_id=r["created_by"])
        链["记账"] = _KA.记这次检索的账(job["project_id"], 我, 链)
        存 = _KA.记一次试跑(job["project_id"], 我, 链, 构建id=构建id, 来源="工作流")
        选 = 链.get("选片") or []
        return {"片段": [{"id": x.get("id"), "文": x.get("文"), "相似度": x.get("相似度"), "分数": x.get("分数"), "证据": x.get("证据")} for x in 选],
                "证据": "\n\n".join(str(x.get("证据") or "") for x in 选),
                "召回数": 链.get("召回数"), "选了几片": 链.get("选了几片"), "原问": 链.get("原问"), "改写": 链.get("改写"),
                "试跑id": 存.get("试跑id"), "execution_mode": "live",
                **({"存档说明": 存.get("为什么")} if not 存.get("存了吗") else {})}   # 没存上召回记录要看得见,不吞

    def _markdown_export(cfg, 实参):
        """「Markdown 导出」步骤(11-21,用户拍第一个业务定时任务 = 经营日报草稿 + Markdown 导出)。
        正文 → UTF-8 字节 → 对象存储(storage.写入,先临时文件再改名)→ **回读再算一次哈希** → 记 workflow_documents(status=已存)。
        回读对不上 → 这一步失败(不记成已存);文档归哪个门店照人工待办同一份口径(输入 / 材料 / 发起人)。
        演示运行照样写(是我们自己的存储,不出系统、不花钱),只是 execution_mode 照记。"""
        import 文档导出 as _X
        import storage as _ST
        import 门店范围 as _SS
        from datetime import datetime, timezone
        正文 = 实参.get("正文")
        if 正文 is None or (isinstance(正文, str) and not 正文.strip()):
            raise RN.节点失败("MARKDOWN_BODY_EMPTY", "要导出的正文是空的", "前面产出正文的那一步这次没给内容;看它的详情")
        文本 = _X.正文转文本(正文)
        字节, 哈, 字数 = _X.字节与哈希(文本)
        期 = _X.统计期(实参)
        标题 = str(实参.get("标题") or cfg.get("title") or 来源.get("名") or "文档")[:120]
        发起人门店 = c.execute(text("""select store_id from memberships where user_id=:u and (project_id=:p or project_id is null)
                                        and status='active' order by (project_id is null) limit 1"""),
                            {"u": r["principal"], "p": job["project_id"]}).scalar() if r["principal"] else None
        门店, _ = _SS.取门店({"门店": 实参.get("门店")}, None, 发起人门店)
        did = _新("doc")
        名 = _X.文件名(cfg.get("file_prefix") or 标题, 门店, 期.get("起") or datetime.now(timezone.utc).date().isoformat(), _X.运行短号(run_id))
        键 = _ST.建键(项目id=job["project_id"], 上传id=did, 文件名=名, 年月=datetime.now(timezone.utc).strftime("%Y%m"))
        生成于 = datetime.now(timezone.utc)
        c.execute(text("""insert into workflow_documents (id, organization_id, project_id, execution_run_id, node_id, workflow_version_id, kind, title,
                              file_name, content_type, byte_count, content_hash, object_key, status, period_detail, template_version, owner, store_id,
                              generated_at, created_at, created_by, updated_at, revision)
                          values (:i,:o,:p,:r,:n,:v,'markdown',:t,:f,:ct,:b,:h,:k,'生成',cast(:pd as jsonb),:tv,:ow,:sid,:g, now(), :u, now(), 1)"""),
                  {"i": did, "o": job["organization_id"], "p": job["project_id"], "r": run_id, "n": 实参.get("__node_id") or cfg.get("__node_id"),
                   "v": 来源.get("version_id"), "t": 标题, "f": 名, "ct": _X.媒体类型, "b": 字数, "h": 哈, "k": 键,
                   "pd": _j.dumps(期, ensure_ascii=False), "tv": cfg.get("template_version"), "ow": r["principal"], "sid": 门店, "g": 生成于, "u": 我是谁})
        try:
            _ST.写入(键, 字节)
            回 = _ST.读出(键)
        except _ST.存不了 as e:
            raise RN.节点失败("DOCUMENT_STORE_FAILED", f"文件没存成:{str(e)[:160]}", "看存储目录权限 / 磁盘;这一步没有产出文件,不是产出了一份坏的")
        import hashlib as _hl
        if _hl.sha256(回).hexdigest() != 哈:
            raise RN.节点失败("DOCUMENT_HASH_MISMATCH", "写进去再读出来的内容和算好的哈希对不上", "存储那边有问题;这一步按失败算,不给一份对不上的文件")
        c.execute(text("""update workflow_documents set status='已存', stored_at=now(), updated_at=now(), revision=revision+1
                          where project_id=:p and id=:i"""), {"p": job["project_id"], "i": did})
        记事("document.stored", {"document_id": did, "file_name": 名, "byte_count": 字数, "content_hash": 哈, "门店": 门店, "统计期": 期})
        return {"document_id": did, "file_name": 名, "content_hash": 哈, "byte_count": 字数, "title": 标题, "门店": 门店,
                "下载": f"/api/v1/projects/{job['project_id']}/workflow-documents/{did}/download", "execution_mode": r["execution_mode"]}

    # 场景回放:人工核对照源运行当时的决定走(用户 12-03 拍)。源运行每个人工步骤成功那一次的输出就是当时的决定
    # (决定 / 定稿 / 核对人填的字段);没存全的不用 —— 拿半截定稿往下走会在下游错得莫名其妙
    _回放决定 = None
    if 跑法 == "回放":
        _回放决定 = {}
        for 行 in c.execute(text("""select node_id, output_ref from run_steps
                                    where project_id=:p and execution_run_id=:r and kind='human' and status='succeeded'
                                    order by started_at nulls last, created_at, id"""),
                           {"p": job["project_id"], "r": 来源.get("回放源")}).mappings():
            try:
                v = _j.loads(行["output_ref"]) if 行["output_ref"] else None
            except Exception:
                v = None
            if isinstance(v, dict) and "__没存全__" not in v:
                _回放决定.setdefault(行["node_id"], []).append(v)

    适配器们 = {"llm": _llm, "tool": _工具, "agent": _agent, "document": _文档, "http_request": _http, "subworkflow": _subworkflow,
             "retrieve": _retrieve, "markdown_export": _markdown_export}
    结果 =RN.跑一张图(计划, r["input_snapshot"] or {}, 适配器=适配器们,
                    记事=记事, run_id=run_id, 上限=r["limits"] or {},
                    系统={"project_id": job["project_id"]}, 恢复=恢复, 样例=样例,
                    要暂停吗=打点.要暂停吗, 回放决定=_回放决定)          # 11-18:节点边界读暂停 / 取消令牌
    打点("执行完", {"状态": 结果["执行状态"]})

    for s in 结果["步骤"]:
        c.execute(text("""
            insert into run_steps (id, organization_id, project_id, execution_run_id,
                node_id, kind, iteration_path, attempt, execution_key, status,
                branch_key, skipped_reason, error_code, error_detail, input_ref, output_ref,
                started_at, ended_at, created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:r,:n,:k,'/',:a,:ek,:st,:bk,:sr,:ec,:ed,:ir,:or,
                    now(), case when :st='reconciling' then null else now() end, now(), :u, now(), 1)
            on conflict (project_id, execution_key) do update
               set status=excluded.status, branch_key=excluded.branch_key,
                   error_code=excluded.error_code, error_detail=excluded.error_detail,
                   -- 挂起那一行在挂起时记下了「收到了什么」;恢复时执行器只知道结果 —— 别拿空值把它盖掉
                   input_ref=coalesce(excluded.input_ref, run_steps.input_ref),
                   output_ref=excluded.output_ref,
                   ended_at=excluded.ended_at, updated_at=now(), revision=run_steps.revision+1
             -- 只有挂起的那一行会被改成结果;已经有结论的行不许被覆盖(每次 attempt 一行)
             where run_steps.status in ('waiting_human', 'waiting_external')
        """), {"i": _新("rs"), "o": job["organization_id"], "p": job["project_id"],
               "r": run_id, "n": s["node_id"], "k": s["kind"], "a": s.get("attempt", 1),
               "ek": s["execution_key"], "st": s["status"],
               "bk": s.get("branch_key"), "sr": s.get("skipped_reason"),
               "ec": s.get("error_code"),
               "ed": _j.dumps(s.get("error_detail"), ensure_ascii=False)
                     if s.get("error_detail") else None,
               "ir": _步骤留痕(s.get("input")), "or": _步骤留痕(s.get("output")),
               "u": 我是谁})
    # 费用(11-03,访问 API 要按金额封顶,用户拍「先补记账」):**每个真跑的 AI 步骤一笔**,按实际型号查价目表算钱。
    # 放在挂起之前:停在人工核对的运行,前面那几步的钱已经花了。事件键 = 这一步的执行键 ——
    # 恢复之后只会带回新走的步骤,已记过的不会再来;万一重来,`on conflict do nothing` 也不会多记
    真记了 = _记这一段的账(c, job, r, run_id, 结果["步骤"], 我是谁)
    if 结果.get("检查点"):
        return _挂起(c, job, r, run_id, 定义, 结果, 记事)
    c.execute(text("""
        update execution_runs
           set status=:st, completion_reason=:cr, output_ref=:out,
               usage_snapshot=:us, ended_at=case when :st='reconciling' then null else now() end,
               updated_at=now(), revision=revision+1
         where project_id=:p and id=:i
    """), {"st": 结果["执行状态"], "cr": 结果["完成原因"],
           "out": _j.dumps(结果["输出"], ensure_ascii=False),
           "us": _j.dumps(结果["用量"], ensure_ascii=False),
           "p": job["project_id"], "i": run_id})
    # 费用:mock 没有真实计价 → **amount_known=false,不写 0**
    # ⚠️ **值为 0 的档不算一档 —— 0 的时候一行都不写。**
    # 2026-09-29 端到端抓到一条 `quantity=0, amount=null` 的账,而它回答不了任何问题:
    # 既不是「花了 0」(mock 本来就不计价),也不是「用了 0 个 token」(那次调用真的发生过)。
    # 账本里多一行说不清的账比少一行糟 —— 按供应商/按模型的报表会把它算进分母。
    # ⚠️ 同一条规矩 `knowledge/usage.py` 里早就有,而 Worker 有**自己的写入口**,
    # 规矩没跟过来 —— **一条只写在一个写入口上的规矩,拦不住第二个写入口**。
    # 只剩 mock 步骤的运行才写这一行「调了几次、金额不知道」;真跑过的已经按步骤记了带金额的账,
    # 再写这一行会让同一次运行在「调用次数」上记两遍
    if ((结果["用量"]["模型调用"]) or 0) and not 真记了:
        c.execute(text("""
            insert into usage_ledger (id, organization_id, project_id, event_key, trace_id,
                resource, quantity, unit, currency, amount, amount_known, source,
                created_at, created_by)
            values (:i,:o,:p,:ek,:t,'generate',:q,'call','CNY', null, false, 'mock',
                    now(), :u)
            on conflict (project_id, event_key) do nothing
        """), {"i": _新("ul"), "o": job["organization_id"], "p": job["project_id"],
               "ek": f"{run_id}:workflow", "t": r["trace_id"],
               "q": 结果["用量"]["模型调用"], "u": 我是谁})
    return {"run_id": run_id, "执行状态": 结果["执行状态"],
            "走过的路径": 结果["走过的路径"], "跳过的节点": 结果["跳过的节点"]}


# 一批多少个片段。**不是随便定的**:批是检查点的粒度 ——
# 批大一点省往返,批小一点崩溃时少重算。20 个片段(真语料一批约 1.2 万字)
# 在 mock 下毫秒级,接真 Embedding API 时也在单次请求的常见上限内。
索引批大小 = 20


@处理("index_build")
def _建一次索引(c, job, 打点):
    """建一次向量索引(规格 §19.3)。

    ## ⚠️⚠️ 这个处理器和别的三个不一样:**片段的写入走独立事务**

    `跑一轮()` 把处理器整个包在**一个** `with 事务() as c:` 里。
    对秒级的任务(prompt_run / workflow_run / agent_run)那样正好;
    但对这个任务,那意味着 **写了 100 个向量然后崩了,全部回滚** ——
    `index_members` 在崩溃后是空的,于是 `index_plan.算待做()`
    永远算出「全部待做」。

    > **判据对、代码对,而整件事不成立。检查点的前提是它能被提交。**

    所以向量和成员用 `事务()` 开**独立连接**,每批提交一次。
    代价必须先说清:

      · **「job 失败」和「库里没东西」不再等价** —— 一个失败的构建会留下
        已经算好的向量。**那正是检查点**,不是垃圾。任何清理逻辑、
        任何「重跑前先清干净」的假设都得知道这件事。
      · 独立事务**只碰 `embeddings` 和 `index_members`,绝不碰 `index_builds`** ——
        外层事务对 `index_builds` 那一行持有 `for update` 锁,
        独立连接去改它会死锁。构建状态一律走外层的 `c`。

    ## 检查点是 `index_members` 本身,不是计数器

    没有「已完成片段数」这种列。计数器和产物会漂(写了 100 条成员而计数停在 80),
    **而漂了不报错**。`index_members` 里的行就是真相。

    ## 跨构建复用向量

    向量的身份是 `(project_id, text_hash, model_id)`(唯一约束钉着)。
    所以「检索配置改了 → 新建构建」那次新建**一个向量都不用重算** ——
    这里在 Embedding 之前先按 text_hash 查一次。
    """
    import sys as _s
    _kn = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "services", "api", "app", "knowledge")
    if _kn not in _s.path:
        _s.path.insert(0, _kn)
    import index_plan as IP
    import adapters as AD

    t = job["target_ref"] or {}
    build_id = t.get("index_build_id")
    # ⚠️⚠️ **这里不能加 `for update`。** 踩过,而且表现是**永久挂起而不是报错**:
    #
    # 外层事务对 `index_builds` 那一行加排他锁之后,下面分批写入用的独立事务
    # 插 `index_members` 时,**外键检查要对父行加 `FOR KEY SHARE` 锁** ——
    # 于是它被**我自己的外层事务**阻塞,谁也动不了。
    #
    # 我在这个函数的文档里写了「独立事务绝不碰 `index_builds`」,以为够了 ——
    # **但外键让它间接碰了。**「不碰那张表」和「不碰那一行」是两件事,
    # 而外键把后者变成了前者管不住的。
    #
    # 而 `for update` 在这里本来就是多余的:同一个构建不会被两个 Worker
    # 同时处理 —— **那个保护由 job 租约提供**(`lease.取一个` 的
    # `for update skip locked` + `lease_owner` 条件更新)。
    # (`_跑一张工作流` 也用了 `for update`,那条留着:它不开独立事务,
    #  不会有这个交互。改它没有收益,而无谓的改动会带来无谓的风险。)
    b = c.execute(text("""select * from index_builds
                          where project_id=:p and id=:i"""),
                  {"p": job["project_id"], "i": build_id}).mappings().first()
    if not b:
        raise 干不了("NOT_FOUND", {"index_build_id": build_id})
    if b["status"] in ("已就绪", "失败", "已取消"):
        # **已经跑完了** —— 重复投递是正常故障场景,不重做
        return {"index_build_id": build_id, "已经是终态": b["status"]}

    模型 = b["embedding_model_id"] or "emb-mock"
    # ⚠️ **按模型 id 选适配器,认不出的当场抛,不退回 mock。**
    # 退回 mock 会把「模型没配好」翻译成「效果不好」——
    # 后者让人去调参数,而根因在配置上。
    # 维度也在这儿核:构建声明的和适配器实际产的必须一致
    # (不核的话向量会被 PostgreSQL 拒,而那时错误里只有维度、没有模型名)。
    try:
        EMB = AD.选(模型, 期望维度=b["embedding_dim"])
    except (AD.认不出这个模型, AD.维度对不上) as e:
        raise 干不了("EMBEDDER_UNAVAILABLE", {"模型": 模型, "为什么": str(e)[:300]})
    维度 = b["embedding_dim"] or EMB.维度

    # ── ① 输入:知识库下**每篇文档的最新版本**的片段 ────────────────────
    # 为什么是最新版本:旧版本的片段留着做历史证据链(片段绑文档版本),
    # 但索引只索引当前内容 —— 否则同一段话的两个版本会在检索里各占一个名额。
    片段们 = c.execute(text("""
        with latest as (
            select dv.document_id as doc, max(dv.revision) as rev
              from document_versions dv
              join documents d on d.project_id = dv.project_id
                              and d.id = dv.document_id
             where dv.project_id = :p and d.knowledge_base_id = :kb
               and d.disabled_at is null
             group by dv.document_id
        )
        select ch.id, ch.text, ch.text_hash, ch.section_path, ch.ordinal,
               ch.document_version_id, ch.chunker_version, ch.parser_version
          from chunks ch
          join document_versions dv on dv.project_id = ch.project_id
                                   and dv.id = ch.document_version_id
          join latest l on l.doc = dv.document_id and l.rev = dv.revision
         where ch.project_id = :p
         order by ch.document_version_id, ch.ordinal
    """), {"p": job["project_id"], "kb": b["knowledge_base_id"]}).mappings().all()
    if not 片段们:
        # **不静默成功。** 一个 0 个片段的「已就绪」索引,检索时永远返回空,
        # 而界面上它和「知识库里就这么点东西」长得一模一样。
        raise 干不了("NO_CHUNKS",
                      {"knowledge_base_id": b["knowledge_base_id"],
                       "怎么办": "先导入文档并切片(tools/ingest_lanxiu.py),"
                                "再发起构建 —— **0 个片段的索引不算建成了**"})
    打点("取到输入", {"阶段": "collect", "片段数": len(片段们)})

    # ── ② 版本一致性:**混着切的片段不许进同一个索引** ──────────────────
    # 片段记着切它的版本(`chunks.chunker_version`)。一批 seg-1 一批 seg-2
    # 混在一个索引里,边界不一样 —— 检索照样跑,只是答得怪,**而且不报错**。
    切版本 = {x["chunker_version"] for x in 片段们}
    解版本 = {x["parser_version"] for x in 片段们}
    if len(切版本) > 1 or len(解版本) > 1:
        raise 干不了("MIXED_CHUNKER_VERSION",
                      {"切片器版本": sorted(map(str, 切版本)),
                       "解析器版本": sorted(map(str, 解版本)),
                       "怎么办": "把这些文档版本重新切一遍(同一个版本),再建索引 —— "
                                "**边界不一样的片段混在一个索引里,检索答得怪而不报错**"})
    if None in 切版本 or None in 解版本:
        # 空不等于「和当前一样」。见 chunks 的契约注释:填错的版本号比空的更糟,
        # 而空的这里要当场拦住,不猜一个。
        raise 干不了("CHUNKER_VERSION_MISSING",
                      {"怎么办": "这些片段没记下切它的版本 —— **不猜一个当前值**:"
                                "猜错会让指纹说「输入没变」而实际边界已经不同。"
                                "重新切一遍(导入脚本现在会记)"})

    # ── ③ 输入指纹 → 续做还是新建(§19.3)────────────────────────────
    # ⚠️ **`文档版本id们` 要和接口那边同一个口径。** 2026-10-08 修(业务拍的 B 方案):
    # 原来这里用的是 `{x["document_version_id"] for x in 片段们}` ——
    # **只有切出片段的版本**;而接口(`knowledge_api.建索引`)取的是
    # **每篇文档的最新版本**(不管有没有片段)。
    # 只要有一个最新版没片段,两边指纹就必然不同,Worker 当场报
    # `INPUT_CHANGED_WHILE_QUEUED` —— **而那条错的「怎么办」写着「发起一次新的构建」,
    # 照着重试会拿到一模一样的指纹、一模一样的错。**
    # > 一次「输入真的变了」和一次「两边算指纹的方式不同」,
    # > **在那条错误上长得一模一样** —— 前者重试能解决,后者重试一万次都一样。
    #
    # 实测(project_demo_a):最新版 10 个、其中有片段的只有 6 个 → 永远建不成;
    # 而 project_lanxiu 19 个版本个个有片段,所以它一直是好的。
    # 这个 bug 一直没被发现,是因为**测试数据里每个版本都有片段** ——
    # 只有真实数据才有「有版本而没切出片段」这种情况。
    #
    # 业务 2026-10-08 拍 **B**:按「这个知识库声明了哪些内容」算,
    # 而不是「实际切出了什么」—— 代价是没片段的版本变化也会触发重建,
    # 收益是它能发现「有版本但没切片」这种异常(那 4 个正是这么露出来的)。
    _版本们 = sorted({x["document_version_id"] for x in c.execute(text("""
        select dv.id document_version_id from document_versions dv
          join documents d on d.project_id=dv.project_id and d.id=dv.document_id
         where dv.project_id=:p and d.knowledge_base_id=:k
           and d.archived_at is null and dv.archived_at is null
           and d.disabled_at is null
           and dv.revision = (select max(dv2.revision) from document_versions dv2
                               where dv2.project_id=dv.project_id
                                 and dv2.document_id=dv.document_id
                                 and dv2.archived_at is null)
    """), {"p": job["project_id"], "k": b["knowledge_base_id"]}).mappings()})
    指纹 = IP.输入指纹(
        知识库id=b["knowledge_base_id"],
        文档版本id们=_版本们,
        检索配置版本id=b["retrieval_config_version_id"],
        embedding模型id=模型, embedding维度=维度,
        # **从片段实际记的版本读**,不从代码常量读 —— 后者隐含
        # 「库里的片段是当前版本切的」这个假设,而它失效时不报错。
        切片器版本=切版本.pop(), 解析器版本=解版本.pop())
    动作, 为什么 = IP.该新建还是续做(
        构建=dict(输入指纹=b["input_hash"], status=b["status"]),
        现在的指纹=指纹)
    打点("续做判定", {"阶段": "fingerprint", "动作": 动作, "为什么": 为什么})
    if 动作 == "新建" and b["input_hash"]:
        # 指纹变过 = 输入在排队期间被改过。**不静默跑新的那一份** ——
        # 那会让这个构建的结果和它记的指纹对不上,而对不上的那一刻
        # 没有任何地方说过为什么(和 workflow 那条 DEFINITION_CHANGED 同一道理)。
        raise 干不了("INPUT_CHANGED_WHILE_QUEUED",
                      {"受理时": (b["input_hash"] or "")[:26], "现在": 指纹[:26],
                       "为什么": 为什么,
                       "怎么办": "发起一次新的构建 —— 旧的这次保留,它记的是受理时那一版"})
    if not b["input_hash"]:
        c.execute(text("""update index_builds set input_hash=:h, updated_at=now(),
                          revision=coalesce(revision,0)+1
                          where project_id=:p and id=:i"""),
                  {"h": 指纹, "p": job["project_id"], "i": build_id})

    # ── ④ 已经做完的跳过(检查点)────────────────────────────────────
    成员行 = c.execute(text("""
        select im.chunk_id, im.embedding_id, e.dim as 维
          from index_members im
          left join embeddings e on e.project_id = im.project_id
                                and e.id = im.embedding_id
         where im.project_id = :p and im.index_build_id = :b
    """), {"p": job["project_id"], "b": build_id}).mappings().all()
    计划 = IP.算待做(
        目标片段们=[dict(id=x["id"], text_hash=x["text_hash"]) for x in 片段们],
        成员们=[dict(chunk_id=m["chunk_id"], embedding_id=m["embedding_id"],
                    **{"embedding维度": m["维"]}) for m in 成员行],
        期望维度=维度)
    打点("算出待做", {"阶段": "plan", "待做": len(计划["待做"]),
                   "已完成": len(计划["已完成"]), "要重做": len(计划["要重做"]),
                   "指纹体检": 计划["指纹体检"]})
    if 计划["陈旧成员"]:
        # 指纹自己的体检红了 —— **不继续**。索引里有不属于这一版输入的片段,
        # 说明指纹漏了一项真实输入,而那正是混血索引的入口。
        raise 干不了("FINGERPRINT_INCOMPLETE",
                      {"陈旧片段": 计划["陈旧成员"][:5],
                       "说明": 计划["指纹体检"]})

    文本表 = {x["id"]: x["text"] for x in 片段们}
    哈希表 = {x["id"]: x["text_hash"] for x in 片段们}
    待做 = 计划["待做"]
    c.execute(text("""update index_builds set status='向量化中', updated_at=now(),
                      revision=coalesce(revision,0)+1
                      where project_id=:p and id=:i"""),
              {"p": job["project_id"], "i": build_id})

    # ── ⑤ 分批:算向量 → **独立事务写入并提交** → 打点 ──────────────────
    写了, 复用了 = 0, 0
    for 起 in range(0, len(待做), 索引批大小):
        批 = 待做[起:起 + 索引批大小]
        if 打点.取消了:
            # 已经提交的那些批**留着** —— 那是检查点,不是垃圾。
            raise 取消了()
        # ⚠️ `用途="文档"` —— BGE 是**非对称**的:查询端要加前缀、文档端不加,
        # 而搞错**效果明显下降而不报任何错**。检索那头传的是 `用途="查询"`。
        向量们 = EMB.算([文本表[x["id"]] for x in 批], 用途="文档",
                      模型id=模型, 期望维度=维度)
        with 事务() as c2:          # ← 独立连接,提交后就是检查点
            for 片, v in zip(批, 向量们):
                # 跨构建复用:同一段文本 + 同一个模型只算一次
                eid = c2.execute(text("""select id from embeddings
                                         where project_id=:p and text_hash=:h
                                           and model_id=:m"""),
                                 {"p": job["project_id"], "h": v["text_hash"],
                                  "m": 模型}).scalar()
                if eid:
                    复用了 += 1
                else:
                    eid = _新("emb")
                    c2.execute(text("""
                        insert into embeddings (id, organization_id, project_id,
                            text_hash, model_id, dim, embedding,
                            created_at, created_by, revision)
                        values (:i,:o,:p,:h,:m,:d, cast(:v as vector), now(), :u, 1)
                        on conflict (project_id, text_hash, model_id) do nothing
                    """), {"i": eid, "o": job["organization_id"],
                           "p": job["project_id"], "h": v["text_hash"], "m": 模型,
                           "d": v["维度"], "v": EMB.成SQL文本(v["向量"]), "u": 我是谁})
                    # on conflict 命中时上面那条什么都没插 —— 把真正在库里的那个 id 读回来。
                    # (并发的另一个 Worker 可能刚插了同一段文本。)
                    eid = c2.execute(text("""select id from embeddings
                                             where project_id=:p and text_hash=:h
                                               and model_id=:m"""),
                                     {"p": job["project_id"], "h": v["text_hash"],
                                      "m": 模型}).scalar()
                    写了 += 1
                c2.execute(text("""
                    insert into index_members (id, organization_id, project_id,
                        index_build_id, chunk_id, embedding_id, created_at, created_by)
                    values (:i,:o,:p,:b,:c,:e, now(), :u)
                    on conflict (project_id, index_build_id, chunk_id) do nothing
                """), {"i": _新("im"), "o": job["organization_id"],
                       "p": job["project_id"], "b": build_id, "c": 片["id"],
                       "e": eid, "u": 我是谁})
        # 打点在批**提交之后** —— 报的是已经落地的数,不是打算做的数
        打点("一批写完", {"阶段": "embed", "这批": len(批),
                       "累计新算": 写了, "累计复用": 复用了})

    # ── ⑥ 收尾:成员数要和目标片段数一致 ─────────────────────────────
    c.execute(text("""update index_builds set status='写索引中', updated_at=now(),
                      revision=coalesce(revision,0)+1
                      where project_id=:p and id=:i"""),
              {"p": job["project_id"], "i": build_id})
    最终 = c.execute(text("""select count(*) from index_members
                            where project_id=:p and index_build_id=:b"""),
                    {"p": job["project_id"], "b": build_id}).scalar()
    if 最终 != len(片段们):
        # **集合相等判据,不是「至少写了一条」。** 少了就是有片段检索不到,
        # 多了说明写重了(而唯一约束应该已经拦住)—— 两种都不该报成功。
        raise 干不了("INDEX_INCOMPLETE",
                      {"片段数": len(片段们), "成员数": 最终,
                       "说明": "成员数和片段数不一致 —— **少了就有内容检索不到**,"
                              "而那在界面上和「知识库里就这么点」长得一样"})
    c.execute(text("""update index_builds set status='已就绪', updated_at=now(),
                      revision=coalesce(revision,0)+1
                      where project_id=:p and id=:i"""),
              {"p": job["project_id"], "i": build_id})
    return {"index_build_id": build_id, "片段数": len(片段们), "成员数": 最终,
            "新算向量": 写了, "复用向量": 复用了, "输入指纹": 指纹[:26],
            # ⚠️ **别写死 True。** 上一版这里是字面量 `True`,而那会在接上
            # 真模型之后**继续报「是 mock」** —— 一个说自己是假的真结果,
            # 和一个说自己是真的假结果一样糟:两种都让人不再相信这个字段。
            "模型": 模型, "是mock": not AD.是真的吗(模型)}


@处理("agent_run")
def _跑一个agent(c, job, 打点):
    """跑一次 Agent。**照 `_跑一张工作流` 的形状** —— 进门先看是不是已经终态。

    ## 这里和 Workflow 那条最大的不同:**账本落在 tool_invocations 表上**

    §17.3 要的是「每次写动作**先登记 intent**……收到响应后登记结果」。
    执行器和网关都只认一个**很小的账本接口**(查 / 登记意图 / 标已提交 / 登记结果),
    所以这里给它一个贴着 `tool_invocations` 表的实现。
    夹具测试给的是内存版 —— **同一个接口两个实现**,而测试那一份和运行时是两份记录。
    """
    import json as _j
    t = job["target_ref"] or {}
    run_id = t.get("run_id")
    r = c.execute(text("""select * from execution_runs
                         where project_id=:p and id=:i for update"""),
                  {"p": job["project_id"], "i": run_id}).mappings().first()
    if not r:
        raise 干不了("RUN_NOT_FOUND", {"run_id": run_id})
    if r["status"] == "cancelled":
        raise 取消了()          # 同 _跑一张工作流:领到时已被取消 → 任务收成已取消,不是已完成(11-19)
    if r["status"] in ("succeeded", "incomplete", "failed", "expired"):
        return {"run_id": run_id, "已经是终态": r["status"]}
    if r["status"] in ("waiting_approval", "waiting_external", "reconciling"):
        # 正常恢复已由 run_resume 排回 queued。旧任务重复投递时不得从头发起写入。
        return {"run_id": run_id, "还在挂起": r["status"]}
    # 断点续跑(11-06):调澜绣工具时挂起过、桥回执之后 run_resume.排恢复 把它排回来 —— 取回执,带着检查点接着跑
    恢复 = None
    _快 = r["resume_snapshot"] or {}
    if t.get("恢复") and _快.get("检查点") and (_快.get("等待") or {}).get("种类") == "human":
        # 等的是店长当场审批(11-06):取这次挂起那条待办上的决定
        dec = c.execute(text("""select d.actor, d.decision, d.reason from human_requests h
                                  join human_decisions d on d.project_id=h.project_id and d.human_request_id=h.id
                                 where h.project_id=:p and h.execution_run_id=:r and h.target_ref->>'node_id'='agent'
                                   and d.decision in ('approved', 'rejected')
                                 order by h.created_at desc, d.at desc limit 1"""),
                        {"p": job["project_id"], "r": run_id}).mappings().first()
        if not dec:
            raise 干不了("RESUME_WITHOUT_DECISION", {"为什么": "Agent 被排回队列,但店长还没有批准 / 退回 —— 不猜"})
        恢复 = {"检查点": _快["检查点"],
                "结果": {"决定": "approve" if dec["decision"] == "approved" else "reject",
                         "处理人": dec["actor"], "理由": dec["reason"] or ""}}
    elif t.get("恢复") and _快.get("检查点"):
        bc = _本轮桥回执(c, job["project_id"], run_id, "agent", r["checkpoint_seq"])
        if not bc or bc["status"] == "待执行":
            raise 干不了("RESUME_WITHOUT_RECEIPT", {"为什么": "Agent 被排回队列,但桥请求还没有回执 —— 不猜"})
        恢复 = {"检查点": _快["检查点"],
                "结果": (dict(bc["result_output"] or {}) if bc["status"] == "已执行"
                         else {"失败": bc["error_detail"] or {}})}

    import sys as _s
    _rt = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "services", "api", "app", "runtime")
    _app = os.path.dirname(_rt)
    for _p in (_rt, os.path.join(_app, "contract"), _app,
               os.path.join(_app, "jobs")):
        _s.path.insert(0, _p)
    import agent_loop as AL
    import tool_gateway as TG
    import agents_api as AA
    import dsl as _DS

    来源 = r["definition_ref"] or {}
    if 来源.get("kind") == "agent_version":
        v = c.execute(text("""select * from agent_versions
                             where project_id=:p and id=:i"""),
                      {"p": job["project_id"], "i": 来源["version_id"]}).mappings().first()
        cfg = {k: v[k] for k in ("prompt_version_id", "connection_version_id",
                                 "task_template", "tools", "context_policy", "limits",
                                 "output_schema", "completion_criteria",
                                 "incomplete_strategy", "execution_strategy",
                                 "input_schema", "glossary_version_id")}
    else:
        d = c.execute(text("""select * from graph_drafts
                             where project_id=:p and agent_id=:i"""),
                      {"p": job["project_id"], "i": 来源["id"]}).mappings().first()
        cfg = (d["definition"] if d else None) or {}
    if _DS.逻辑哈希(cfg) != r["definition_hash"]:
        # **配置在排队期间被改过** —— 不静默跑新的那一份(和 Workflow 同一条道理)
        raise 干不了("DEFINITION_CHANGED_WHILE_QUEUED",
                   {"受理时": (r["definition_hash"] or "")[:26],
                    "现在": _DS.逻辑哈希(cfg)[:26],
                    "怎么办": "重新发起一次运行 —— 旧的这次保留,它记的是受理时那一版"})

    # 指令:Agent 版本引用的是 Prompt 的**确切版本**
    pv = c.execute(text("""select messages from prompt_versions
                         where project_id=:p and id=:i"""),
                   {"p": job["project_id"], "i": cfg.get("prompt_version_id")}
                   ).mappings().first()
    cfg = dict(cfg, instructions=((pv["messages"] or {}).get("system") if pv else "")
                                 or cfg.get("instructions") or "")

    # ⚠️ 目录按**版本 ID** 建键 —— 因为 `cfg["tools"]` 里就是版本 ID(§16.3:
    # Agent 版本引用工具的**确切版本**)。「版本 ID → 名字」的换算在 agent_loop
    # 里做,那里也查同名撞车。
    # 第一版这里按名字建键,于是 agent_loop 拿版本 ID 一个都查不到 ——
    # 表现是 **Agent 一个工具都不用**,而人会去改提示词、换模型、调温度。
    # 抓到它的是 agent_loop 里那条 `agent.tool_missing` 事件(它**没有静默跳过**)。
    目录 = AA._工具目录(c, job["project_id"], cfg.get("tools") or [])
    工具名们 = sorted(契["name"] for 契 in 目录.values())

    # ── 🔑 Run 真开始那一刻:**再解析一次执行策略,和受理时那份比** ──────
    #
    # 业务 2026-10-06 拍的:**两个都存,不一致就停**(三个选项里的第三个)。
    # 这一段和上面 `DEFINITION_CHANGED_WHILE_QUEUED` 是同一个形状 ——
    # 配置在排队期间被改过,**不静默跑新的那一份**。
    #
    # ⚠️ 解析**调的是 `agents_api._本次策略`,不是这儿再写一套**:
    # > 一个「两处各写一套解析」的实现,和一个真共用的,
    # > **在那两列快照上长得一模一样** —— 而前者的「不一致」可能来自
    # > 两套代码的差别,于是运维被叫起来看一个**永远对不上**的东西。
    # 判定在 `runtime/采用快照.判两份`,**这儿一条判据都没有** ——
    # 内联的 if 没法单独测,而「它跑对的那一次」和「它改坏了」长得一样。
    import 采用快照 as _AS
    现的 = AA._本次策略(c, job["project_id"])
    要停, 策略码, 策略细 = _AS.判两份(受理时=r["policy_snapshot"], 现在的=现的)
    if 要停:
        raise 干不了(策略码, 策略细)
    if 策略码 == _AS.受理时没存:
        # ⚠️ **不停,但要显形。** 老数据不该被新列拦住,
        # 而这一批运行回答不了「排队期间上限有没有被改过」——
        # 不打点的话它们会被当成「验过了」。
        打点("策略快照没得比", 策略细)
    c.execute(text("""update execution_runs
                         set status='running', adopted_policy_snapshot=:ap,
                             updated_at=now()
                       where project_id=:p and id=:i"""),
              {"p": job["project_id"], "i": run_id,
               "ap": _j.dumps(现的, ensure_ascii=False)})
    打点("开始执行", {"工具": 工具名们, "上限": cfg.get("limits"),
                  "上限来源": 现的.get("来源"),
                  # ⚠️ 兜底的数字**不是业务配的**,这一栏要跟着走 ——
                  # 一次兜底和一次正常采用在界面上长得一模一样
                  "⚠️": (现的["细节"].get("兜底用的", {}).get("⚠️")
                        if 现的["状态"].startswith("内置兜底") else None)})

    # ── 账本:贴着 tool_invocations 表 ─────────────────────────────
    class 表账本:
        def __init__(self):
            self.条目, self.顺序 = {}, []
            self.步骤id = _新("rs")
            c.execute(text("""
                insert into run_steps (id, organization_id, project_id,
                    execution_run_id, node_id, kind, iteration_path, attempt,
                    execution_key, status, started_at, created_at, created_by,
                    updated_at, revision)
                values (:i,:o,:p,:r,'agent','agent','/',1,:ek,'running',
                        now(), now(), :u, now(), 1)
                on conflict (project_id, execution_key) do nothing
            """), {"i": self.步骤id, "o": job["organization_id"],
                   "p": job["project_id"], "r": run_id,
                   "ek": f"{run_id}:agent:/:1", "u": 我是谁})
            # 续跑时那一行已经在(上面那句什么都没插)—— 账要挂在**原来那一行**上,不是这次新起的 id
            self.步骤id = c.execute(text("""select id from run_steps where project_id=:p and execution_key=:ek"""),
                                  {"p": job["project_id"], "ek": f"{run_id}:agent:/:1"}).scalar() or self.步骤id

        def 查(self, aid):
            r2 = c.execute(text("""select * from tool_invocations
                                  where project_id=:p and logical_action_id=:a"""),
                           {"p": job["project_id"], "a": aid}).mappings().first()
            if not r2:
                return None
            return dict(状态=r2["status"], 工具=r2["outcome"],
                        参数摘要=r2["arguments_hash"], 幂等键=r2["idempotency_key"],
                        结果=r2["result_ref"] and _j.loads(r2["result_ref"]))

        def 登记意图(self, aid, *, 工具, 参数摘要, 幂等键):
            c.execute(text("""
                insert into tool_invocations (id, organization_id, project_id,
                    run_step_id, side_effect_type, arguments_hash, idempotency_key,
                    logical_action_id, outcome, status, execution_mode, intent_at,
                    created_at, created_by, updated_at, revision)
                values (:i,:o,:p,:s,null,:h,:k,:a,:t,'intent_registered','mock',
                        now(), now(), :u, now(), 1)
                on conflict (project_id, logical_action_id) do nothing
            """), {"i": _新("ti"), "o": job["organization_id"], "p": job["project_id"],
                   "s": self.步骤id, "h": 参数摘要, "k": 幂等键, "a": aid, "t": 工具,
                   "u": 我是谁})
            self.顺序.append(aid)
            self.条目[aid] = dict(状态="intent_registered", 工具=工具,
                                参数摘要=参数摘要, 幂等键=幂等键, 结果=None)
            return True

        def 标已提交(self, aid):
            c.execute(text("""update tool_invocations set status='submitted',
                                  updated_at=now()
                              where project_id=:p and logical_action_id=:a"""),
                      {"p": job["project_id"], "a": aid})

        def 登记结果(self, aid, *, 状态, 结果=None, 错误码=None):
            c.execute(text("""
                update tool_invocations
                   set status=:st, result_ref=:rr, error_code=:ec,
                       needs_human_check=:nh, responded_at=now(), updated_at=now()
                 where project_id=:p and logical_action_id=:a
            """), {"st": 状态,
                   "rr": _j.dumps(结果, ensure_ascii=False) if 结果 else None,
                   "ec": 错误码,
                   # **待核实 ≠ 终态**:标成需要人看,但不写成失败
                   "nh": (状态 == "needs_verification"),
                   "p": job["project_id"], "a": aid})
            if aid in self.条目:
                self.条目[aid]["状态"] = 状态
                self.条目[aid]["结果"] = 结果

    账 = 表账本()
    # 事件序号接着已有的往后排(续跑时这次运行已经有一批事件了;和工作流那条同一个写法)
    def 记事(种类, 载荷):
        # 11-18:原来 seq 是进程里的计数器(开跑时读一次 max)。worker 改成节点边界提交之后,runctl 的暂停 / 取消会在中途
        # 往同一次运行写 run_events(seq 用库里 max+1),两边各自算的 seq 撞车、各等对方提交 → **死锁**(e2e 抓到 DeadlockDetected,
        # 任务崩了重跑,检查点落到了 start)。现在和 runctl 同一个顺序:先锁这次运行那一行,再从库里现算 seq —— 两边排队,谁都不会
        # 既持着自己的事件行又等对方的运行行。锁在下一次节点边界提交时放开
        c.execute(text("select 1 from execution_runs where project_id=:p and id=:r for update"),
                  {"p": job["project_id"], "r": run_id})
        c.execute(text("""
            insert into run_events (id, organization_id, project_id, execution_run_id,
                seq, event_type, payload, occurred_at, created_at, created_by)
            values (:i,:o,:p,:r,
                    coalesce((select max(seq)+1 from run_events where project_id=:p and execution_run_id=:r), 1),
                    :k,:pl, now(), now(), :u)
        """), {"i": _新("re"), "o": job["organization_id"], "p": job["project_id"],
               "r": run_id, "k": 种类,
               "pl": _j.dumps(载荷, ensure_ascii=False, default=str), "u": 我是谁})

    # ── 这条入口跑真模型还是 mock(外部审阅 §5.4,第三条入口)───────────
    #
    # ⚠️⚠️ **这条入口的真适配器还没实现,而「没实现」要明说,不能悄悄跑 mock。**
    #
    # 它的契约和前两条不一样:Agent Loop 要的是**工具调用循环**
    # (收 `消息们` + `工具定义们`,回 `tool_calls` 或 `finish`),
    # 而 `runtime/真模型.py` 只做单次生成。接通它要实现工具使用协议 ——
    # 那是另一块工程,不在这次切片里。
    #
    # 审阅 §5.4 对这种情况的要求很具体:
    # 「**连接缺失、能力不支持时返回具体错误;只有明确选择模拟运行才使用 mock**」
    # 以及「补齐目前明确未实现的编排端到端入口,**真实联调缺配置时记未验证/跳过,
    # 不计为通过**」。
    #
    # 所以:选了 mock → 跑 mock 并记替身;要真跑 → **抛一个点名的错**,
    # 而不是「反正有个 mock 在手边」。
    # > 一个在「要真跑」时跑了 mock 的入口,和一个真接通了的,
    # > **在那次运行出的报告上长得一模一样**。
    import 执行模式 as _模式
    # 用哪条连接:**Agent 版本钉的那一版**(受理时定 mock / live 看的也是它);没钉才退到运行快照里的那条
    钉的 = None
    if cfg.get("connection_version_id"):
        钉的 = c.execute(text("""select cv.connection_id as id, cv.id as 连接版本id, cv.endpoint, cv.secret_ref,
                                      cv.capabilities is not null as 探过吗, mc.status, mc.adapter
                                 from connection_versions cv join model_connections mc
                                   on mc.project_id=cv.project_id and mc.id=cv.connection_id
                                where cv.project_id=:p and cv.id=:i"""),
                         {"p": job["project_id"], "i": cfg["connection_version_id"]}).mappings().first()
        钉的 = dict(钉的) if 钉的 else None
    连 = 钉的 or _取冻结的模型连接(c, job["project_id"], r["input_snapshot"] or {})
    try:
        # 按**这次运行受理时记的模式**定,不按这台 worker 的环境(10-27):和工作流那条入口同一个口径。
        模式, 替身 = _模式.定(连接=连,
            允许mock=(r["execution_mode"] == "mock") if r["execution_mode"] in ("mock", "live") else None)
    except _模式.不能跑 as e:
        raise 干不了(e.码, {"为什么": e.细节, "入口": "后台 Agent Loop"})
    if 模式 == _模式.真 and (连 or {}).get("status") != "active":
        raise 干不了("MODEL_CONNECTION_DISABLED", {"入口": "后台 Agent Loop",
                    "为什么": "钉的模型连接已停用 —— **不退回 mock**", "怎么办": "换一个,或者请管理员在「模型与连接」里启用"})

    # ── mock 模型:**脚本化的,而且它自己说自己是 mock** ─────────────
    轮 = [0]

    def _mock模型(消息们, 工具定义们):
        轮[0] += 1
        只读的 = [t["name"] for t in 工具定义们
                 if t.get("side_effect_type") == _DS.只读]
        if 轮[0] == 1 and 只读的:
            return {"tool_calls": [{"id": f"call_{轮[0]}", "name": 只读的[0],
                                    "arguments": {"q": "官方资料"}}],
                    "usage": {"input_tokens": 20, "output_tokens": 30}}
        return {"finish": {"report": "[mock] 这是一份合成报告,**不代表真实智能能力**",
                           "evidence_refs": ["https://example.com/official"],
                           "unknown_items": ["价格(mock 没有真实来源)"]},
                "usage": {"input_tokens": 20, "output_tokens": 40}}

    def _mock只读工具(参数):
        return {"items": [{"title": "官方页", "url": "https://example.com/official"}],
                "execution_mode": "mock"}

    def _mock适配器():
        """mock 跑法(原来那一套,原样):模型是脚本化的 mock,只读工具接 mock 实现,写工具不接。"""
        nonlocal 替身
        适配器 = {"model": _mock模型}
        for 名, 契 in 目录.items():
            # 只给只读工具接 mock 实现;**写工具默认不接** ——
            # §14.1:「对有写能力的测试,**默认替换模拟适配器并显示替换清单**」。
            # 这里更保守:干脆不接,于是网关会报 ADAPTER_MISSING,**而那是要被看见的**。
            if 契["side_effect_type"] == _DS.只读:
                适配器[契["adapter"]] = _mock只读工具
        # ⚠️ 把**模型的替身**也并进这条留痕 —— 原来它只报工具那一半,
        # 于是一次「模型是 mock、工具也是 mock」的运行,
        # 和一次「模型真、工具是 mock」的运行,在这条事件上长得一样。
        # 审阅 §5.4:混合运行**必须逐项显示替换清单**,不能整体标成真实。
        替身 = list(替身) + [
            {"哪一样": f"工具 {契['adapter']}", "换成了": "只读 mock 实现",
             "为什么": "这条入口现在只给只读工具接 mock"}
            for 契 in 目录.values() if 契["side_effect_type"] == _DS.只读]
        记事("agent.adapters", {
            **_模式.记一笔(模式, 替身, 入口="后台 Agent Loop"),
            "接了": [k for k in 适配器 if k != "model"],
            "没接": [契["adapter"] for 契 in 目录.values()
                    if 契["side_effect_type"] != _DS.只读],
            "为什么": "**写工具默认不接 mock 实现** —— 网关会报 ADAPTER_MISSING,"
                     "而那是要被看见的(§14.1:写动作测试要显示替换清单)"})
        return 适配器

    回合用量 = []        # 真跑时每一回合的用量(记账用)
    if 模式 == _模式.真:
        # ── 真跑(11-06):模型走 真模型.Agent模型(工具调用协议);澜绣桥名单上的工具一律**交给桥**
        # (抛 要等 → 挂起、等澜绣执行回执 → 从断点接着),和工作流同一条路:澜绣自己执行、桥闸管批准。
        # 名单外的不接 —— 网关照样报 ADAPTER_MISSING,而那是要被看见的
        import 真模型 as _真
        import 桥工具 as _桥
        _真模 = _真.Agent模型(dict(连), 输出Schema=cfg.get("output_schema"))

        def _真模型(消息们, 工具定义们):
            try:
                出 = _真模(消息们, 工具定义们)
            except _真.调不动 as e:
                raise 干不了(e.码, {"为什么": str(e.细节)[:200], "入口": "后台 Agent Loop", "⚠️": "**不退回 mock**"})
            回合用量.append(出)
            return 出

        适配器 = {"model": _真模型}
        for 契 in 目录.values():
            if _桥.种类(契["name"]) and (契["adapter"] == "lanxiu_bridge" or str(契["adapter"] or "").startswith("lanxiu-")):
                # 按**工具名**接,不按 adapter 名:同一个 adapter(lanxiu_bridge)底下有好几个工具,网关先查 adapter 名、再查工具名
                适配器[契["name"]] = (lambda 名: lambda 实参: (_ for _ in ()).throw(
                    TG.要等({"工具": 名, "参数": 实参})))(契["name"])
                # 走桥的写操作**查得到外部状态**:每一次都有一张 bridge_calls(待执行 / 已执行 / 执行失败),澜绣按幂等键去重 ——
                # 网关对写入级要求合同声明 external_status_lookup(崩溃恢复时能核实做没做),桥工具的登记里没写(工作流工具步骤不过网关,
                # 一直没暴露;11-06 当场审批 e2e 撞到)。只给这次运行里接了桥的工具补,不改库里登记的合同
                契["external_status_lookup"] = 契.get("external_status_lookup") or {"supported": True, "怎么查": "bridge_calls 回执 + 澜绣按幂等键去重"}
        记事("agent.adapters", {
            **_模式.记一笔(模式, 替身, 入口="后台 Agent Loop"),
            "接了": [k for k in 适配器 if k != "model"],
            "没接": [契["name"] for 契 in 目录.values() if 契["name"] not in 适配器],
            "为什么": "真跑:澜绣工具**交给桥**(挂起等回执);名单外的不接,网关会报 ADAPTER_MISSING —— 那是要被看见的"})
    else:
        适配器 = _mock适配器()

    # 术语(11-06,用户拍「每个智能体选一版」):这次任务和输入提到的那几条拼在指令前面(放在这里是因为 记事 在上面才定义)
    _段 = _Agent术语段(c, job["project_id"], cfg, r["input_snapshot"] or {}, 记事)
    if _段:
        cfg = dict(cfg, instructions=_段 + "\n\n" + (cfg.get("instructions") or ""))
    结果 = AL.跑一个agent(
        cfg, r["input_snapshot"] or {}, 适配器=适配器, 工具目录=目录,
        有效范围={"paths": [], "hosts": ["*.example.com"], "ids": []},
        账本=账, 记事=记事,
        # **产物在不在由调用方判**(12-02 接上,外部复审 V3.0 4.7):去 workflow_documents + 存储里真查,
        # 同项目、已存、回读哈希对得上才算在 —— 见 产物核验器。原来一律「不在」。
        产物在吗=产物核验器(c, job["project_id"]),
        # ── 🔑 把这次采用的执行策略递进去 ────────────────────────────
        # 上面已经解析过一次(`现的`)并写进了 `adopted_policy_snapshot` ——
        # **递的是同一份**,不再解析第二次。
        # > 一份「写进运行记录的策略」和一份「执行时真用的」,
        # > **在那一列快照上长得一模一样** —— 而解析两次就可能是两份。
        #
        # ⚠️ 不递的话 `agent_loop` 会落到它自己的内联默认值(8 / 12),
        # 并记一笔 `agent.limits_inline` 说「组织级护栏这一次没参与」——
        # 那条记录是**这件事唯一看得见的地方**。
        执行策略=现的,
        批准查询=None, run_id=run_id, 恢复=恢复,
        # 真跑时,澜绣桥里「要批准」的写工具走当场审批(用户 11-06 拍:每次写都当场审批、店长批)
        要人批=(lambda 调, 摘, 契: __import__("桥工具").种类(契.get("name")) == "要批准") if 模式 == _模式.真 else None)
    打点("执行完", {"状态": 结果["execution_status"]})

    # 真跑的每一回合各记一笔(挂起也记 —— 那几回合的钱已经花了);走 knowledge/usage.写进库,账本只有那一个写入口
    if 回合用量:
        import knowledge.usage as _UG
        for 序, 出 in enumerate(回合用量, 1):
            if not 出.get("usage") or not 出["usage"].get("input_tokens"):
                continue
            try:
                _UG.写进库(c, 组织=job["organization_id"], 项目=job["project_id"], 谁=我是谁,
                          用量=出["usage"], 模型=出.get("actual_model"),
                          提供方=连接协议到供应商.get((连 or {}).get("adapter")) or "未知",
                          资源="generate", 事件键=f"{run_id}:agent:{出.get('响应id') or 序}",
                          trace_id=r["trace_id"], 是mock=False, 调用方="Agent 运行", _新id=_新)
            except _UG.用量不对:
                continue

    if 结果["execution_status"] == "waiting_approval":
        # 当场审批(用户 11-06 拍):记一条人工待办(店长、24 小时、**只能批或退回**:allowed_fields 为空)、存检查点、
        # 运行停在 waiting_approval,任务结束。店长决定后 human_api → run_resume.排恢复(按 kind 排回 agent_run)接着跑;
        # 24 小时没人处理由 扫过期核对 收成 expired(按未完成收尾,什么都不写)
        from datetime import datetime, timedelta, timezone
        载 = 结果["等待"]["载荷"]
        第几次 = int(r["checkpoint_seq"] or 0) + 1
        c.execute(text("""
            insert into human_requests (id, organization_id, project_id, execution_run_id,
                kind, payload_ref, allowed_fields, candidate_roles, status, expires_at,
                target_ref, risk_note, created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:r,:k,:pl, cast('[]' as jsonb), cast(:cr as jsonb), 'pending', :ex,
                    cast(:t as jsonb), :rn, now(), :u, now(), 1)
        """), {"i": _新("hr"), "o": job["organization_id"], "p": job["project_id"], "r": run_id, "k": Agent写审批,
               "pl": _j.dumps({"摘要": f"Agent 要执行「{载.get('工具')}」", "工具": 载.get("工具"), "参数": 载.get("参数"),
                               "说明": "批准 = 按这一份执行;要改就退回并写理由(批了不能改)"}, ensure_ascii=False),
               "cr": _j.dumps(Agent审批人), "ex": datetime.now(timezone.utc) + timedelta(hours=Agent审批时限小时),
               "t": _j.dumps({"node_id": "agent", "运行": run_id, "第几次挂起": 第几次, "种类": Agent写审批,
                              "参数摘要": 载.get("参数摘要")}, ensure_ascii=False),
               "rn": "Agent 的写操作:批准就按这一份执行,退回会告诉 Agent 换办法", "u": 我是谁})
        c.execute(text("""
            update execution_runs
               set status='waiting_approval', resume_snapshot=cast(:snap as jsonb), checkpoint_seq=:seq,
                   current_step_id='agent', usage_snapshot=cast(:us as jsonb), updated_at=now(), revision=revision+1
             where project_id=:p and id=:i
        """), {"snap": _j.dumps({"从": "agent", "检查点": 结果["检查点"], "等待": 结果["等待"]}, ensure_ascii=False, default=str),
               "seq": 第几次, "us": _j.dumps(结果["usage"], ensure_ascii=False), "p": job["project_id"], "i": run_id})
        记事("run.suspended", {"node_id": "agent", "等的是": "human", "说明": f"等店长批「{载.get('工具')}」", "第几次挂起": 第几次})
        return {"run_id": run_id, "执行状态": "waiting_approval", "停在": "agent", "等": 载.get("工具")}

    if 结果["execution_status"] == "waiting_external":
        # 调澜绣工具 → 交给桥:记一张桥请求、存检查点、运行停在挂起态,**任务结束**(不占着 Worker 干等,§12.4)。
        # 回执一到 bridge_api → run_resume.排恢复(按 kind 排回 agent_run)→ 这里带着检查点接着跑
        import 桥闸
        载 = 结果["等待"]["载荷"]
        放行, 为什么不 = 桥闸.放行吗(载.get("工具"), {}, {},
                                 Agent批准=_Agent批准们(c, job["project_id"], run_id) if 载.get("参数摘要") else None,
                                 参数摘要=载.get("参数摘要"))
        if not 放行:
            # Agent 没有人工节点 → 要批准的桥工具在这里拒(写工具在网关那道「要确认」通常已经先拒了)
            c.execute(text("""update execution_runs set status='failed', completion_reason='WRITE_NEEDS_REVIEW',
                                     ended_at=now(), updated_at=now(), revision=revision+1
                               where project_id=:p and id=:i"""), {"p": job["project_id"], "i": run_id})
            记事("run.failed", {"code": "WRITE_NEEDS_REVIEW", "为什么": 为什么不})
            return {"run_id": run_id, "执行状态": "failed", "完成原因": "WRITE_NEEDS_REVIEW"}
        第几次 = int(r["checkpoint_seq"] or 0) + 1
        c.execute(text("""
            insert into bridge_calls (id, organization_id, project_id, execution_run_id, node_id,
                tool_name, arguments_snapshot, idempotency_key, status,
                created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:r,'agent',:t, cast(:a as jsonb), :k, '待执行', now(), :u, now(), 1)
            on conflict (project_id, idempotency_key) do nothing
        """), {"i": _新("bc"), "o": job["organization_id"], "p": job["project_id"], "r": run_id,
               "t": 载["工具"], "a": _j.dumps(载.get("参数") or {}, ensure_ascii=False, default=str),
               "k": f"{run_id}:agent:{第几次}", "u": 我是谁})
        c.execute(text("""
            update execution_runs
               set status='waiting_external', resume_snapshot=cast(:snap as jsonb), checkpoint_seq=:seq,
                   current_step_id='agent', usage_snapshot=cast(:us as jsonb), updated_at=now(), revision=revision+1
             where project_id=:p and id=:i
        """), {"snap": _j.dumps({"从": "agent", "检查点": 结果["检查点"], "等待": 结果["等待"]},
                                ensure_ascii=False, default=str),
               "seq": 第几次, "us": _j.dumps(结果["usage"], ensure_ascii=False),
               "p": job["project_id"], "i": run_id})
        记事("run.suspended", {"node_id": "agent", "等的是": "external",
                             "说明": f"等澜绣执行「{载.get('工具')}」并回执", "第几次挂起": 第几次})
        return {"run_id": run_id, "执行状态": "waiting_external", "停在": "agent", "等": 载.get("工具")}

    步态 = 结果["execution_status"]
    c.execute(text("""update run_steps set status=:st,
                      ended_at=case when :st='reconciling' then null else now() end,
                      error_code=case when :st='reconciling' then 'NEEDS_VERIFICATION' else error_code end,
                      updated_at=now()
                      where project_id=:p and execution_run_id=:r and node_id='agent'"""),
              {"st": 步态 if 步态 in ("succeeded", "reconciling") else "failed",
               "p": job["project_id"], "r": run_id})
    c.execute(text("""
        update execution_runs
           set status=:st, completion_reason=:cr, output_ref=:out, usage_snapshot=:us,
               ended_at=case when :st='reconciling' then null else now() end,
               updated_at=now(), revision=revision+1
         where project_id=:p and id=:i
    """), {"st": 结果["execution_status"], "cr": 结果["completion_reason"],
           "out": _j.dumps(结果["output"], ensure_ascii=False),
           "us": _j.dumps(结果["usage"], ensure_ascii=False),
           "p": job["project_id"], "i": run_id})
    # ⚠️ **值为 0 的档不算一档 —— 0 的时候一行都不写。**
    # 2026-09-29 端到端抓到一条 `quantity=0, amount=null` 的账,而它回答不了任何问题:
    # 既不是「花了 0」(mock 本来就不计价),也不是「用了 0 个 token」(那次调用真的发生过)。
    # 账本里多一行说不清的账比少一行糟 —— 按供应商/按模型的报表会把它算进分母。
    # ⚠️ 同一条规矩 `knowledge/usage.py` 里早就有,而 Worker 有**自己的写入口**,
    # 规矩没跟过来 —— **一条只写在一个写入口上的规矩,拦不住第二个写入口**。
    if 模式 != _模式.真 and ((结果["usage"]["模型回合"]) or 0):
        c.execute(text("""
            insert into usage_ledger (id, organization_id, project_id, event_key, trace_id,
                resource, quantity, unit, currency, amount, amount_known, source,
                created_at, created_by)
            values (:i,:o,:p,:ek,:t,'generate',:q,'call','CNY', null, false, 'mock',
                    now(), :u)
            on conflict (project_id, event_key) do nothing
        """), {"i": _新("ul"), "o": job["organization_id"], "p": job["project_id"],
               "ek": f"{run_id}:agent", "t": r["trace_id"],
               "q": 结果["usage"]["模型回合"], "u": 我是谁})
    return {"run_id": run_id, "执行状态": 结果["execution_status"],
            "停止原因": 结果["completion_reason"], "用量": 结果["usage"],
            "核验问题": 结果["validation_results"][:3]}


class _打点器:
    """每一步:写事件 + 续租 + 把取消令牌读回来。"""
    def __init__(self, c, job):
        self.c, self.job, self.取消了, self.暂停了, self.n = c, job, False, False, 0

    def 刷新令牌(self, 阶段=None):
        """续租 + 读回取消令牌;**顺手读这次运行自己的 pause_requested / cancel_requested**(11-18)。
        原来只读 jobs.cancel_requested —— runctl 的暂停 / 取消写在 execution_runs 上,执行侧一个字都读不到。"""
        好, 取消 = L.续租(self.c, self.job["project_id"], self.job["id"], 我是谁,
                        阶段=阶段, 已处理=self.n)
        if not 好:
            # 租约不在我手上了 —— **立刻停手**,别再往下写
            raise 干不了("LEASE_LOST", {"说明": "租约过期或被接手,停手不覆盖"})
        self.取消了 = self.取消了 or 取消
        t = self.job.get("target_ref")
        rid = (t or {}).get("run_id") if isinstance(t, dict) else None
        if rid:
            行 = self.c.execute(text("""select pause_requested, cancel_requested from execution_runs
                                       where project_id=:p and id=:i"""),
                               {"p": self.job["project_id"], "i": rid}).first()
            if 行:
                self.暂停了 = bool(行[0])
                if 行[1]:
                    self.取消了 = True
        # 运行类任务在这儿提交一次(见 跑一轮 里那段说明):放开 execution_runs / jobs 的行锁,API 的暂停 / 取消才写得进来。
        # 只对 workflow_run / agent_run 做 —— prompt_run 靠「有 trace 就当做过」去重,半截提交会让重试误判成幂等命中
        if self.job.get("type") in ("workflow_run", "agent_run"):
            try:
                self.c.commit()
            except Exception:            # noqa: BLE001 —— 不在事务里(比如调用方传的是 事务() 的连接且已结束)就算了
                pass

    def 要暂停吗(self):
        """给 runner 在每个节点边界问的:先刷令牌;取消就在这儿抛(走 except 取消了 那条收尾),否则答要不要停。"""
        self.刷新令牌()
        if self.取消了:
            raise 取消了()
        return self.暂停了

    def __call__(self, kind, payload=None):
        self.n += 1
        EV.记一条(self.c, org=self.job["organization_id"], 项目=self.job["project_id"],
                 job_id=self.job["id"], kind=kind, payload=payload or {},
                 新id=_新("je"))
        self.刷新令牌(阶段=(payload or {}).get("阶段"))


def 跑一轮(类型=None, 项目=None):
    """捞一条跑完。返回一句人话(没活干就返回 None)。

    ## ⚠️ 只捞自己认得的类型(2026-09-27 改)

    在这之前,一个**旧 Worker** 捞到它不认识的类型会判「没有处理器」→
    **失败(终态)**,于是它能毒死新类型的任务。今天咬了两次,
    第二次毒的是一个**完全无关**的 `prompt_run`
    (`uploads_api.py` 顶上一句模块级 `ST.找("upload")`,
     而旧进程里的 `states.py` 没有那个状态机)。

    改成捞的时候就过滤,而**另一半照样要报** —— 见下面那段:
    光过滤不报,就回到了「没人处理」和「排在后面」长得一样。
    """
    with 事务() as c:
        job = L.取一个(c, 我是谁, 类型=类型, 项目=项目,
                    能处理的类型们=sorted(处理器))
        # ⚠️ **不毒死,但要说清有活干不了。** 这一句和上面那行过滤是一对,
        # 少了它这个改动就是「静默跳过」——正是当初选「判失败」要避免的。
        没人认领 = L.排队里没人认领的类型(c, sorted(处理器), 项目=项目)
    if 没人认领:
        print(f"  ⚠️ 排队里有我**处理不了**的类型:"
              f"{', '.join(f'{t}×{n}' for t, n in 没人认领)} —— "
              f"我认得的是 {sorted(处理器)}。"
              f"**它们没被判失败**(留给认得的 Worker),但如果一直没人捞,"
              f"就是没有哪个 Worker 认得它 —— 那要人看")
    if not job:
        return None
    名 = f"{job['type']}#{job['id'][-8:]}"
    f = 处理器.get(job["type"])
    if f is None:
        # 走到这里说明**过滤和字典不一致** —— 按上面那句过滤,这不该发生。
        # 保留这一支并且点名这件事:它不再是「旧 Worker 捞到新类型」,
        # 而是代码自己矛盾了。
        with 事务() as c:
            EV.记一条(c, org=job["organization_id"], 项目=job["project_id"],
                     job_id=job["id"], kind="没有处理器",
                     payload={"type": job["type"], "已登记的": sorted(处理器),
                              "说明": "捞的时候按能处理的类型过滤过了,"
                                      "所以走到这里是代码自己矛盾"},
                     新id=_新("je"))
            L.收尾(c, job["project_id"], job["id"], 我是谁, "失败",
                  error_code="INCOMPATIBLE",
                  error_detail={"说明": f"没有 {job['type']} 的处理器,"
                                       f"而捞的时候已经按类型过滤过了 —— "
                                       f"这是代码矛盾,不是滚动升级"})
        return f"{名}:没有处理器 → 失败(**而且这不该发生**:捞的时候过滤过了)"

    try:
        # 11-18:原来整次执行裹在一个 事务() 里 —— execution_runs 写成 running **不提交**,外面读到的永远是 queued;
        # runctl 的 pause / cancel 要 for update 那一行,被 worker 的行锁挡到跑完才回 409(e2e 用 8 秒的假模型接口量到的)。
        # 所以运行类任务(workflow_run / agent_run)改成**节点边界提交**:打点器的 刷新令牌 每次提交到此为止的东西,
        # 行锁随之放开,API 的暂停 / 取消写得进去,下一次刷令牌就读得到。连接用 连接()(autobegin),最后一笔显式 commit;
        # 中途抛异常 → 连接关闭回滚**最后那一段**,已提交的事件 / 步骤留着(它们是真发生过的),失败状态由下面 except 各自开事务写。
        with 连接() as c:
            打点 = _打点器(c, job)
            打点("开始", {"阶段": "start", "worker": 我是谁})
            出 = f(c, job, 打点)
            打点("完成", dict(出 or {}))
            ok, 说 = L.收尾(c, job["project_id"], job["id"], 我是谁, "已完成")
            if not ok:
                raise 干不了("LEASE_LOST", {"说明": 说})
            c.commit()
        return f"{名}:已完成 {出}"
    except 取消了:
        with 事务() as c:
            EV.记一条(c, org=job["organization_id"], 项目=job["project_id"],
                     job_id=job["id"], kind="收到取消,停手", payload={}, 新id=_新("je"))
            # 11-18:任务收成已取消的同时,把它名下的运行也收成 cancelled —— 原来运行停在 cancel_requested 永远不动
            _t = job.get("target_ref")
            _rid = (_t or {}).get("run_id") if isinstance(_t, dict) else None
            if _rid:
                c.execute(text("""update execution_runs
                                     set status='cancelled', cancel_requested=true,
                                         completion_reason=coalesce(completion_reason,'CANCELLED'),
                                         ended_at=now(), updated_at=now(), revision=revision+1
                                   where project_id=:p and id=:i
                                     and status in ('running','cancel_requested','pause_requested','queued')"""),
                          {"p": job["project_id"], "i": _rid})
            # 先进「取消请求中」再到「已取消」—— 状态机不许直接跳
            c.execute(text("""update jobs set status='取消请求中', updated_at=now(),
                              revision=revision+1
                              where project_id=:p and id=:i and lease_owner=:me"""),
                      {"p": job["project_id"], "i": job["id"], "me": 我是谁})
            L.收尾(c, job["project_id"], job["id"], 我是谁, "已取消")
        return f"{名}:按取消令牌停手了"
    except 干不了 as e:
        with 事务() as c:
            EV.记一条(c, org=job["organization_id"], 项目=job["project_id"],
                     job_id=job["id"], kind="失败",
                     payload={"code": e.code, "细节": e.细节}, 新id=_新("je"))
            ok, 说 = L.退回重试(c, job["project_id"], job["id"], 我是谁, e.code, e.细节)
        return f"{名}:{e.code} —— {说}"
    except Exception as e:
        # 没预料到的异常:**当成可重试的瞬时故障,但记清是什么** ——
        # 不记的话,重试三次之后只剩一个「失败」,原因追不回来
        with 事务() as c:
            EV.记一条(c, org=job["organization_id"], 项目=job["project_id"],
                     job_id=job["id"], kind="崩了",
                     payload={"异常": f"{type(e).__name__}: {e}"}, 新id=_新("je"))
            L.退回重试(c, job["project_id"], job["id"], 我是谁, "TRANSIENT",
                      {"异常": f"{type(e).__name__}: {e}"})
        return f"{名}:崩了 {type(e).__name__}: {e}"


def 扫过期核对(c):
    """工作流里的人工核对过了截止时间没人处理 → **这次运行结束,记「已过期」**(用户 10-24 拍)。

    原来到期只是「不能再批」,运行却一直挂在等待审批 —— 运行列表里会攒一堆永远挂着的,
    而「在等人」和「没人会来了」长得一模一样。现在到点就收:待办标过期、运行进终态 expired、
    停着的那一步记失败(HUMAN_REVIEW_EXPIRED)。不写任何东西;想补就重新发起一次。

    `for update skip locked`:两个 worker 同时扫,同一条只被收一次。返回收了几条。

    11-21 用户拍(照 Dify 的超时出口):停着的那一步在图里**接了「超时」出口**的,到期不结束运行 —— 待办记「已过期」,
    运行排回队列,runner 从「超时」口接着走(决定 = __timeout__);没接线的照旧收成 expired。看的是挂起时存下的那份定义(resume_snapshot.定义),
    不是草稿:挂起后图被改了也按当时那份走。
    """
    import json as _j
    import run_resume as _RR
    rs = c.execute(text("""
        select h.project_id, h.organization_id, h.id hid, h.execution_run_id rid,
               h.target_ref->>'node_id' node, r.resume_snapshot snap
          from human_requests h
          join execution_runs r on r.project_id=h.project_id and r.id=h.execution_run_id
         where h.status='pending' and h.expires_at is not null and h.expires_at < now()
           and r.status='waiting_approval'
         for update of h, r skip locked""")).mappings().all()
    for x in rs:
        p = {"p": x["project_id"], "h": x["hid"], "r": x["rid"], "n": x["node"]}
        c.execute(text("""update human_requests set status='expired', updated_at=now(), revision=revision+1
                           where project_id=:p and id=:h"""), p)
        snap = x["snap"] if isinstance(x["snap"], dict) else (_j.loads(x["snap"]) if x["snap"] else {})
        边们 = ((snap or {}).get("定义") or {}).get("edges") or []
        if any(e.get("source") == x["node"] and e.get("port") == "timeout" for e in 边们):
            seq = c.execute(text("""select coalesce(max(seq), 1) + 1 from run_events
                                     where project_id=:p and execution_run_id=:r"""), p).scalar()
            c.execute(text("""insert into run_events (id, organization_id, project_id, execution_run_id, seq,
                                  event_type, payload, occurred_at, created_at, created_by)
                              values (:i, :o, :p, :r, :s, 'human.timeout', cast(:pl as jsonb), now(), now(), :u)"""),
                      {**p, "i": _新("re"), "o": x["organization_id"], "s": seq, "u": 我是谁,
                       "pl": _j.dumps({"node_id": x["node"], "待办": x["hid"], "为什么": "人工核对过了截止时间没人处理 —— 这一步接了「超时」出口,从那条线接着走;待办记「已过期」,什么都没写"},
                                        ensure_ascii=False)})
            _RR.排恢复(c, project_id=x["project_id"], run_id=x["rid"], 为什么=f"人工核对 {x['hid']} 到期,走「超时」出口", 谁=我是谁)
            continue
        c.execute(text("""update execution_runs set status='expired', completion_reason='HUMAN_REVIEW_EXPIRED',
                                 ended_at=now(), updated_at=now(), revision=revision+1
                           where project_id=:p and id=:r"""), p)
        c.execute(text("""update run_steps set status='failed', error_code='HUMAN_REVIEW_EXPIRED',
                                 ended_at=now(), updated_at=now(), revision=revision+1
                           where project_id=:p and execution_run_id=:r and node_id=:n
                             and status='waiting_human'"""), p)
        seq = c.execute(text("""select coalesce(max(seq), 1) + 1 from run_events
                                 where project_id=:p and execution_run_id=:r"""), p).scalar()
        c.execute(text("""insert into run_events (id, organization_id, project_id, execution_run_id, seq,
                              event_type, payload, occurred_at, created_at, created_by)
                          values (:i, :o, :p, :r, :s, 'run.expired', cast(:pl as jsonb), now(), now(), :u)"""),
                  {**p, "i": _新("re"), "o": x["organization_id"], "s": seq, "u": 我是谁,
                   "pl": _j.dumps({"为什么": "人工核对过了截止时间没人处理 —— 这次运行结束,什么都没写;要补就重新发起"},
                                    ensure_ascii=False)})
    return len(rs)


def 扫定时(现在=None):
    """到点的定时发起最近一期(10-26)。口径在 runtime/定时.py,发起走接口层同一个 `_受理运行` —— 这里不抄第二份。

    **扫挂了不许把 worker 一起带走**:定时出错只少发一期(且记在日志里),而 worker 停了是所有任务都没人跑。"""
    from datetime import datetime, timezone
    话 = []
    try:
        import workflows_api as WA
        with 事务() as c:
            话 += WA.定时扫一遍(c, 现在 or datetime.now(timezone.utc))
    except Exception as e:
        话.append(f"⚠️ 这一遍扫定时出错了,下一分钟再扫:{type(e).__name__}: {str(e)[:200]}")
    # 员工定时 agent 任务(11-22,台账第九十条):到点的排一条、排队的逐条执行(调聊天站,一轮几十秒,自己管事务不在锁里等)。
    # 和工作流定时分开 try:一边挂了不连带另一边
    try:
        import chat_tasks_api as CT
        话 += CT.员工任务扫一遍(现在 or datetime.now(timezone.utc))
    except Exception as e:
        话.append(f"⚠️ 这一遍扫员工定时出错了,下一分钟再扫:{type(e).__name__}: {str(e)[:200]}")
    return 话


def 轮询等待(空转, 快速):
    """忙时缩短排队，连续空闲后恢复原退避上限。普通进程的间隔不变。"""
    if 快速 and 0 <= 空转 < 4:
        return (0.01, 0.025, 0.05, 0.1)[空转]
    return min(5.0, 0.2 * 空转) if 空转 else 0.05


def main():
    import argparse
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--一轮", action="store_true", help="处理可领取的任务后退出")
    parser.add_argument("--type", action="append", choices=sorted(处理器), help="只领取指定类型")
    parser.add_argument("--dedicated", action="store_true", help="附加执行器，跳过全局维护，须另保留普通进程")
    parser.add_argument("--responsive", action="store_true", help="专用执行器繁忙时缩短等待")
    args = parser.parse_args()
    if args.type and len(args.type) != 1:
        parser.error("只能指定一个任务类型")
    if args.dedicated and not args.type:
        parser.error("专用执行器需要指定 --type")
    if args.responsive and not args.dedicated:
        parser.error("快速轮询需要 --dedicated 和 --type")
    一轮 = args.一轮
    类型 = args.type[0] if args.type else None
    # ⚠️ **整个 stdout 钉成行缓冲,不是「每个 print 都记得加 flush=True」。**
    #
    # 原来只有下面那一行就绪信号带了 `flush=True`,理由写在这儿:输出重定向到
    # 文件时 Python 会块缓冲 stdout,于是**就绪信号存在,却观测不到**;
    # 代价很具体 —— `make progress` 原来只等「进程在不在」,而进程在 ≠ 已经在收活,
    # 于是第一个端到端里 Worker 那组间歇性地挂,而**报告照样生成**
    # (那一轮「验过」少算 5 条,报告自己看起来完全正常)。
    #
    # 但那次只修了**那一行**。2026-09-29 查另一件事的时候撞上后果:
    # `tools/dev.sh` 把 Worker 重定向到 `/tmp/aimc-worker.log`,而常驻 Worker
    # 活了快两小时、处理了上百条任务,**日志里只有两行** ——
    # 「我干了什么」和那两条 ⚠️ 警告全躺在缓冲区里。
    # 其中一条警告(「排队里有我处理不了的类型」)正是 `跑一轮()` 注释里
    # 指望的那「不静默」的一半:
    #   > 光过滤不报,就回到了「没人处理」和「排在后面」长得一样。
    # 报了,但报到了一个读不出来的地方。
    # **一条写得下却读不出的审计,在出事那天和没有审计是一回事。**
    #
    # 所以这里改成约束而不是判据:钉住 stdout 的缓冲策略,
    # 下一个人新加的 print 不需要记得这件事 ——
    # **一条要靠人人记得的规矩,拦不住第二个写入口。**
    sys.stdout.reconfigure(line_buffering=True)
    print(f"worker 起来了:{我是谁}" + (f"(只跑 {类型})" if 类型 else ""), flush=True)
    if args.dedicated:
        print("专用执行器，跳过全局维护，快速轮询" + ("开" if args.responsive else "关"), flush=True)
    空转 = 0
    上次定时 = 0.0
    while True:
        if not args.dedicated and time.monotonic() - 上次定时 >= 60:
            上次定时 = time.monotonic()
            for x in 扫定时():
                print("  定时:" + x)
            try:
                import orphan_sweep as _ORPH   # 孤儿运行(W06,11-16):任务全结束、没待办没待回执的 running → incomplete;出错只打日志,不拖垮 worker
                for x in _ORPH.扫孤儿(我是谁=我是谁):
                    print("  孤儿运行:" + x)
            except Exception as e:
                print(f"  ⚠️ 扫孤儿运行出错({type(e).__name__}: {e})—— 下一轮再扫")
            try:
                import issue_observe as _OBS   # 问题单观察期(复审 V3 · 4.8,用户 12-02 拍 7 天自动关):复发自动回处理中、满期自动关;出错只打日志
                for x in _OBS.扫观察期():
                    print("  观察期:" + x)
            except Exception as e:
                print(f"  ⚠️ 扫观察期出错({type(e).__name__}: {e})—— 下一轮再扫")
            try:
                import alerts_api as _ALR   # 告警(11-04):每 60 秒扫一次,规则自己 5 分钟评一次;出错只打日志,不拖垮 worker
                for x in _ALR.扫告警():
                    print("  告警:" + x)
            except Exception as e:
                print(f"  ⚠️ 告警扫描出错({type(e).__name__}: {e})—— 下一轮再扫")
            try:
                import log_policy_api as _LOGP   # 日志到期清理(11-14,拍板第四十条):只清「到期清理」开着的项目;出错只打日志
                for x in _LOGP.扫到期():
                    print("  日志清理:" + x)
            except Exception as e:
                print(f"  ⚠️ 日志到期清理出错({type(e).__name__}: {e})—— 下一轮再清")
            try:
                import eval_dispatch as _EVD   # 评测派发(11-05):收子运行结果、判超时 / 超费用 / 收齐;出错只打日志
                for x in _EVD.收一遍():
                    print("  评测:" + x)
            except Exception as e:
                print(f"  ⚠️ 收评测出错({type(e).__name__}: {e})—— 下一轮再收")
            try:
                import eval_dispatch as _EVD   # 判对规则 C(用户 11-05 拍):只写了期望说明的题交模型评审;出错只打日志
                for sid, 结 in _EVD.评审一遍():
                    print(f"  评测评审:{sid} → {结}")
            except Exception as e:
                print(f"  ⚠️ 评测评审出错({type(e).__name__}: {e})—— 下一轮再评")
            try:
                import replay_judge as _RPJ   # 场景回放的模型判官(12-04):跑完的回放,两段文字交模型判意思变没变;出错只打日志
                for rid, 结 in _RPJ.判一遍():
                    print(f"  回放判官:{rid} → {结}")
            except Exception as e:
                print(f"  ⚠️ 回放判官出错({type(e).__name__}: {e})—— 下一轮再判")
        if not args.dedicated:
            with 事务() as c:
                发, 卡 = OB.发布一批(c)
            with 事务() as c:
                过 = 扫过期核对(c)
            if 过:
                print(f"  人工核对到期没人处理:{过} 次运行记成「已过期」")
            if 卡:
                print(f"  ⚠️ 发件箱里有 {卡} 条到了尝试上限还没发出去 —— **人要看一眼**:"
                      f"一条永远发不出去的消息会把发布器卡住,而卡住的发布器"
                      f"看起来只是「最近没有新任务」")
        话 = 跑一轮(类型=类型)
        if 话:
            print("  " + 话); 空转 = 0
        else:
            空转 += 1
        if 一轮:
            # 一轮模式:把当前能捞到的都跑完再退,方便测试和 CI
            if 话 is None:
                break
            continue
        time.sleep(轮询等待(空转, args.responsive))


if __name__ == "__main__":
    main()
