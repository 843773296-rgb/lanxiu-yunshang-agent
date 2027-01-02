#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编排端到端 —— **把「我手敲 curl 验过」变成可重跑的断言**。

## 为什么非写这一份

`docs/实现进度.md`(运行时记账生成的)第一次跑出来就抓到:
工作流和智能体那 12 条接口里,**只有 2 条被自动化测试打过**。

其余 10 条我确实验过 —— **但是手敲 curl 验的**。那种验证:
· 不留痕(下一个人看不到它被验过)
· 不可重跑(改坏了没人会发现)
· 换台机器就没了

而我在提交信息里写过「整条链在真库上走通」——那句话是真的,
**但没人能再跑一遍它**。规格 §20 分「已实现且验证 / 已实现未验证」正是为了这个,
而我一直把自己手工跑过的算成了「验过」。

> **一次没留下可重跑证据的验证,和没验证之间的差别,只存在于验的人脑子里。**

## 这一份和 test_api_flow 的分工

`test_api_flow.py` 测的是主规格那一层(Prompt / 任务 / 脱敏 / 跨项目)。
这一份专测编排:建图 → 校验 → 冻结 → 试运行 → Worker,以及 Agent 那一条。
**每一步都断言「服务端说了什么」,不只断言 HTTP 200。**
"""
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import uuid

基址 = os.environ.get("AIMC_BASE", "http://127.0.0.1:8801")
项目 = os.environ.get("AIMC_PROJECT", "project_demo_a")
P = f"/api/v1/projects/{项目}"
根 = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY = os.path.join(根, ".venv", "bin", "python")

过, 挂 = [], []


def ck(名, 真, 补=""):
    print(f"  {'✅' if 真 else '❌'} {名}{('  ' + str(补)[:170]) if 补 else ''}")
    (过 if 真 else 挂).append(名)


def _确认环境(地址, 环境):
    code, data = 打("GET", P + 地址, "U001")
    assert code == 200
    item = data["各环境"][环境]
    return {"环境revision": 0 if item["revision"] is None else item["revision"], "绑定id": item.get("绑定id")}


def 打(方法, 路, 谁="U002", 体=None, 头=None):
    req = urllib.request.Request(基址 + 路, method=方法,
                                data=json.dumps(体).encode() if 体 is not None else None)
    req.add_header("X-Dev-User", 谁)
    if 体 is not None:
        req.add_header("content-type", "application/json")
    for k, v in (头 or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except Exception:
            return e.code, None


def 跑worker():
    """跑一轮 = **处理一个任务**(worker.py --一轮 的语义)。"""
    subprocess.run([PY, os.path.join(根, "workers", "worker.py"), "--一轮"],
                   capture_output=True, text=True, timeout=180, cwd=根)


def 等到终态(rid, 谁="U004", 最多=8):
    """反复跑 worker 直到这个 Run 进终态。**不用 sleep 猜。**

    ⚠️ 两次栽在这儿,两次的表现都是「看到『排队中』,以为 Worker 没接」:
      ① 第一次用 `sleep 5` —— 而 Agent 要两个模型回合 + 一次工具调用,5 秒不够;
      ② 第二次改成跑一轮 worker —— 而 `--一轮` 是**处理一个任务**,
         队列里有两个(工作流 + Agent)时它只吃掉第一个。
    **靠「等一会儿」或「跑一次」的测试,会在时序变一点的那天变红,
    而报的理由完全指错方向**(它说「功能没做完」,真相是「还没跑」)。

    所以判据换成「**跑到这个 Run 自己说它是终态**」——
    和队列里有几个任务、每个跑多久都无关。
    """
    for _ in range(最多):
        c, r = 打("GET", P + f"/execution-runs/{rid}", 谁)
        if c == 200 and r.get("是终态吗"):
            return r
        跑worker()
    c, r = 打("GET", P + f"/execution-runs/{rid}", 谁)
    return r


print("▸ 工作流:建 → 校验 → 补引用 → 再校验 → 冻结 → 试运行 → Worker → 详情")
c, w = 打("POST", P + "/workflows", 体={"名称": f"e2e 编排 {uuid.uuid4().hex[:6]}",
                                     "模板": "文本处理"})
ck("**建工作流**返回 201 和 id,而且明说「和生产没有任何关系」",
   c == 201 and w.get("id") and "生产" in (w.get("note") or ""), f"{c} {w.get('id')}")
wid = w["id"]

c, b = 打("POST", P + f"/workflows/{wid}/validate")
阻 = [p for p in (b or {}).get("问题", []) if p["级别"] == "blocking"]
ck("**模板刚建出来是过不了校验的**(模板只预填草稿,不替你选连接和 Prompt 版本)",
   c == 200 and not b["通过"] and {p["code"] for p in 阻} == {"NODE_MISSING_CONFIG"},
   f"{c} 阻断 {[p['field_path'] for p in 阻]}")
ck("而且每条阻断都带 node_id 和 field_path(点着能定位,§17.1)",
   all(p["node_id"] and p["field_path"] for p in 阻), 阻[:1])

c, d = 打("GET", P + f"/workflows/{wid}")
ck("**详情给出节点库,并标出哪些节点不可用**(未实现的不摆空按钮;11-20 代码执行最小版也做了 → 现在一个不可用的都没有,这条盯的是「可用」字段在、且没有谁被错标成不可用)",
   c == 200 and all("可用" in n for n in d["节点库"])
   and {n["中文"] for n in d["节点库"] if not n["可用"]} == set(),   # 有界循环 10-27 / 列表迭代 11-12 / 并行与汇总 · 子工作流 11-16 / 代码执行 11-20
   [n["中文"] for n in d["节点库"] if not n["可用"]])
缺配置 = [n["名"] for n in d["节点库"]
         if not n.get("配置") or not set(n["必填"]) <= set(n["配置"])]
ck("**节点库带出每个节点的配置字段,且必填都在里面**(2026-10-24:原来详情没给「配置」,"
   "面板写着「3 项必填」却一个输入框都没有)",
   c == 200 and len(d["节点库"]) >= 10 and not 缺配置, 缺配置)
rev = d["草稿"]["revision"]
定义 = d["草稿"]["定义"]
for n in 定义["nodes"]:
    if n["type"] == "llm":
        n["config"]["connection_version_id"] = "cv_mock_" + 项目
        n["config"]["prompt_version_id"] = "pv_seed_article_summary"

c, b = 打("PATCH", P + f"/workflows/{wid}/draft", 体={"定义": 定义},
         头={"If-Match": "999"})
ck("**拿错 revision 改草稿 → 409,而且告诉你别直接覆盖**",
   c == 409 and "不要直接覆盖" in ((b or {}).get("advice") or ""),
   f"{c} {(b or {}).get('code')}")

c, b = 打("PATCH", P + f"/workflows/{wid}/draft", 体={"定义": 定义},
         头={"If-Match": str(rev)})
ck("改草稿成功,revision 前进一格,并且校验状态被作废",
   c == 200 and b["revision"] == rev + 1 and "没再校验" in b["校验状态"],
   f"r{rev} → r{b.get('revision')} · {b.get('校验状态')}")

c, b = 打("POST", P + f"/workflows/{wid}/validate")
ck("补上连接和 Prompt 版本之后 → **校验通过**", c == 200 and b["通过"],
   f"{c} 阻断 {b.get('阻断数')}")
ck("而且报告里写明「过了也只说明定义合法」(附录 A-1 的局限)",
   "定义" in b["说明"] and ("模型" in b["说明"] or "外部" in b["说明"]))

c, b = 打("POST", P + f"/workflows/{wid}/versions", 体={"变更说明": ""})
ck("**变更说明空着 → 422**(它是版本对比时唯一能说清意图的东西)",
   c == 422 and (b or {}).get("code") == "CHANGE_NOTE_REQUIRED", c)

c, v = 打("POST", P + f"/workflows/{wid}/versions", 体={"变更说明": "e2e 第一版"})
ck("**冻结 v1**,带逻辑哈希和确切依赖清单",
   c == 201 and v["版本"] == "v1" and v["逻辑哈希"].startswith("sha256:")
   and len(v["依赖"]) == 2, f"{c} {v.get('版本')} 依赖 {len(v.get('依赖') or [])}")
ck("冻结的响应明说**没发布**(生产指针没变)", "没发布" in (v.get("note") or ""))

c, b = 打("POST", P + f"/workflows/{wid}/versions", 体={"变更说明": "一字没改再冻一次"})
ck("**内容一字没改再冻 → 409 NO_SEMANTIC_CHANGE**"
   "(两个逻辑相同的版本会让「生产引用哪一版」失去意义)",
   c == 409 and (b or {}).get("code") == "NO_SEMANTIC_CHANGE", c)

c, d2 = 打("GET", P + f"/workflows/{wid}")
布局 = dict(d2["草稿"]["布局"])
布局[list(布局)[0]] = {"x": 999, "y": 7}
c, b = 打("PATCH", P + f"/workflows/{wid}/draft", 体={"布局": 布局},
         头={"If-Match": str(d2["草稿"]["revision"])})
ck("**只挪坐标 → 响应明说不影响执行语义**(附录 A-9:坐标不进逻辑哈希)",
   c == 200 and "不影响执行语义" in (b.get("note") or ""), b.get("note", "")[:40])

c, b = 打("POST", P + "/execution-runs",
         体={"workflow_id": wid, "输入": {"article": "e2e 用的一段正文"}})
ck("**试运行没带幂等键 → 409**(超时重发一次就是跑第二遍)",
   c == 409 and (b or {}).get("code") == "IDEMPOTENCY_KEY_REQUIRED", c)

键 = str(uuid.uuid4())
c, r = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": 键},
         体={"workflow_id": wid, "输入": {"article": "e2e 用的一段正文"}})
ck("**试运行返回 202 排队中,一个模型都还没调**",
   c == 202 and r["status"] == "排队中" and r["trace_id"] is None, f"{c} {r.get('status')}")
rid = r["resource_id"]
c, r2 = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": 键},
          体={"workflow_id": wid, "输入": {"article": "e2e 用的一段正文"}})
ck("**同一个幂等键再打一次 → 返回原任务,不新建**",
   r2.get("resource_id") == rid, f"{r2.get('resource_id')} vs {rid}")

c, b = 打("POST", P + "/execution-runs", "U003", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"workflow_id": wid, "输入": {"article": "x"}})
ck("**查看者(U003)试运行 → 403**(调试也花钱,要过额度那条权限)",
   c == 403 and (b or {}).get("code") == "FORBIDDEN", c)

run = 等到终态(rid)
ck("Worker 跑完 → **已完成,而且是终态**",
   run["执行状态"] == "succeeded" and run["是终态吗"],
   f"{run.get('执行状态')} 终态={run.get('是终态吗')}")
ck("**业务结果用人话说**:跑完了的这次是「已完成」(方案 §8.2,10-26)",
   (run.get("业务结果") or {}).get("结论") == "已完成", run.get("业务结果"))
ck("**执行状态和任务达标分两栏**,达标默认「未评」"
   "(succeeded 不代表里面的事实对)",
   run["任务达标"] == "未评" and "不等于" in (run.get("达标说明") or ""))
ck("每一步都带**执行键**(Run/node/循环路径/尝试次数)",
   all(s["执行键"] and s["执行键"].startswith(rid) for s in run["步骤"]),
   [s["执行键"] for s in run["步骤"]][:1])
ck("事件按 seq 连续没断号(SSE 续传靠它)",
   [e["seq"] for e in run["事件"]] == list(range(1, len(run["事件"]) + 1)),
   [e["seq"] for e in run["事件"]])

c, 脱 = 打("GET", P + f"/execution-runs/{rid}", "U002")
ck("**U002 看不到输出原文(脱敏),U004 有专项授权看得到**",
   "***" in str(脱["输出"]) and "***" not in str(run["输出"]),
   f"U002:{str(脱['输出'])[:24]} / U004:{str(run['输出'])[:24]}")

# ── 每一步的输入输出(10-26):真写进库、有授权看原文、没授权只给形状、原始日志 / 导出同口径 ──────
走过 = [s for s in run["步骤"] if s["状态"] == "succeeded"]
ck("**走过的每一步都带输出**(Worker 真的把它写进了库,不是只在内存里)",
   走过 and all(s.get("输出") is not None for s in 走过), [(s["节点"], s.get("输出") is not None) for s in 走过])
起 = [s for s in 走过 if s["类型"] == "start"]
ck("开始那一步记的输入 = 这次运行的输入快照(U004 有授权,看到原文)",
   起 and 起[0].get("输入") == run["输入快照"] and run.get("看得到原文") is True,
   起 and [起[0].get("输入"), run["输入快照"]])
# 只拿内容类的值来查「漏没漏」:execution_mode 这种系统字段(「mock」)本来就会出现在事件里,算它会假红
原值 = [v for s in 走过 for side in ("输入", "输出") if isinstance(s.get(side), dict)
        for k, v in s[side].items() if k != "execution_mode" and isinstance(v, str) and len(v) >= 6]
脱串 = json.dumps(脱["步骤"], ensure_ascii=False)
ck("**U002 没授权:步骤的输入输出只有形状,原文一个字都不出现**",
   原值 and 脱.get("看得到原文") is False and not [v for v in 原值 if v in 脱串]
   and all(s.get("输出") is not None for s in 脱["步骤"] if s["状态"] == "succeeded"),
   [v for v in 原值 if v in 脱串][:3])
c, 日 = 打("GET", P + f"/execution-runs/{rid}/raw-log", "U002")
步日 = [e for e in (日 or {}).get("条目", []) if e["来源"] == "步骤尝试" and e["原件"].get("output_ref")]
ck("**原始日志里 U002 看到的步骤输入输出也打了码**(换个页面不许就看得到)",
   c == 200 and 步日 and all("***" in str(e["原件"]["output_ref"]) and e["是打码副本"] for e in 步日)
   and not [v for v in 原值 if v in json.dumps(日, ensure_ascii=False)],
   [c, len(步日)])

# ── 单步测试(10-26):只跑草稿里的某一步,走试运行同一个受理口 ─────────────────
模型步 = next(n for n in 定义["nodes"] if n["type"] == "llm")
要填 = [k for k, r in (模型步["config"].get("bindings") or {}).items()
        if not (isinstance(r, dict) and r.get("source") in ("constant", "system"))]
单测路 = P + f"/workflows/{wid}/steps/{模型步['id']}/test-runs"
c, b = 打("POST", 单测路, "U004", {"输入": {}})
ck("单步测试**不带幂等键 → 409**(和试运行同一条规矩)", c == 409 and (b or {}).get("code") == "IDEMPOTENCY_KEY_REQUIRED", c)
c, b = 打("POST", 单测路, "U004", {"输入": {}}, 头={"Idempotency-Key": uuid.uuid4().hex})
ck("没填要填的项 → 422,而且没开始运行", (not 要填) or (c == 422 and (b or {}).get("code") == "VALIDATION"),
   [c, 要填, (b or {}).get("message")])
单入 = {k: "单测用的一段正文" for k in 要填}
c, b = 打("POST", 单测路, "U004", {"输入": 单入}, 头={"Idempotency-Key": uuid.uuid4().hex})
ck("**单步测试 → 202 排队**(和试运行一样,一个模型都还没调)", c == 202 and (b or {}).get("resource_id"), [c, b])
单 = 等到终态(b["resource_id"]) if c == 202 else {}
单步 = {s["节点"]: s for s in 单.get("步骤", [])}
ck("跑完是成功,而且**这次运行里只有这一步**(加上拼出来的开始 / 结束),前后的步骤一个都没跑",
   单.get("执行状态") == "succeeded" and 模型步["id"] in 单步
   and {k for k in 单步 if not k.startswith("__单测")} == {模型步["id"]}, [单.get("执行状态"), list(单步)])
ck("这一步记下的输入就是填进去的那几项,输出也记下了(结果就看它)",
   单步.get(模型步["id"], {}).get("输入", {}) == {**单入, **{k: r.get("value") for k, r in
       (模型步["config"].get("bindings") or {}).items() if isinstance(r, dict) and r.get("source") == "constant"}}
   and 单步.get(模型步["id"], {}).get("输出") is not None,
   单步.get(模型步["id"], {}).get("输入"))
ck("运行上标着它是单步测试、测的是哪一步(运行记录里分得清)",
   (单.get("定义来源") or {}).get("kind") == "step_test" and (单.get("定义来源") or {}).get("node_id") == 模型步["id"],
   单.get("定义来源"))
起步 = next(n for n in 定义["nodes"] if n["type"] == "start")
c, b = 打("POST", P + f"/workflows/{wid}/steps/{起步['id']}/test-runs", "U004", {"输入": {}},
          头={"Idempotency-Key": uuid.uuid4().hex})
ck("不能单测的步骤(开始)→ 422,并说清为什么、该怎么办",
   c == 422 and (b or {}).get("code") == "STEP_TEST_UNSUPPORTED" and (b or {}).get("advice"), [c, (b or {}).get("message")])

# ── DF-01 §5.2(11-05):结果对着哪份图、第几次、耗时 / 费用;改了流程旧结果失效;发布判定只认哈希一致的 ──
print("▸ DF-01 单步测试的调试信息与失效")
调 = 单.get("调试") or {}
ck("**单步测试记下了它对着哪份草稿**,草稿没改过 → 还算数",
   调.get("还算数") is True and str(调.get("对着的图") or "").startswith("sha256:")
   and 调.get("对着的图") == 调.get("现在的草稿") == v["逻辑哈希"], 调)
ck("带第几次测这一步(每次都是新的一条运行)", isinstance(调.get("第几次"), int) and 调["第几次"] >= 1, 调.get("第几次"))
ck("这一步带开始 / 结束时间和耗时", (单步.get(模型步["id"]) or {}).get("耗时毫秒") is not None
   and (单步.get(模型步["id"]) or {}).get("开始于"), 单步.get(模型步["id"]))
ck("费用照实写:演示模型 → 「不花钱」,不是空着", 单.get("模式") != "mock" or (调.get("费用") or {}).get("状态") == "演示模型,不花钱",
   [单.get("模式"), 调.get("费用")])
c, b = 打("POST", 单测路, "U004", {"输入": 单入}, 头={"Idempotency-Key": uuid.uuid4().hex})
单2 = 等到终态(b["resource_id"]) if c == 202 else {}
ck("**再测一次 → 新的一条运行、第几次 +1**,上一次那条原样还在",
   单2.get("id") and 单2["id"] != 单["id"] and (单2.get("调试") or {}).get("第几次") == 调.get("第几次", 0) + 1
   and 打("GET", P + f"/execution-runs/{单['id']}", "U004")[1].get("执行状态") == "succeeded",
   [(单2.get("调试") or {}).get("第几次"), 调.get("第几次")])

c, d3 = 打("GET", P + f"/workflows/{wid}")
布局3 = dict(d3["草稿"]["布局"])
布局3[list(布局3)[0]] = {"x": 123, "y": 45}
打("PATCH", P + f"/workflows/{wid}/draft", 体={"布局": 布局3}, 头={"If-Match": str(d3["草稿"]["revision"])})
ck("**只挪位置 → 旧结果照样算数**(比的是逻辑哈希,不是草稿 revision;挪一下就全判过期会让人不再信这个标记)",
   (打("GET", P + f"/execution-runs/{单['id']}", "U004")[1].get("调试") or {}).get("还算数") is True)

c, v1看 = 打("GET", P + f"/workflows/{wid}/versions/{v['id']}")
验1 = (v1看 or {}).get("验证记录") or {}
对上 = {x["运行"] for x in 验1.get("条目", [])}
ck("**v1 的验证记录列出对着 v1 逻辑跑的那几次**(整条试运行 + 两次单步测试)",
   {rid, 单["id"], 单2["id"]} <= 对上, [验1.get("对得上"), 验1.get("对不上不算")])

c, d4 = 打("GET", P + f"/workflows/{wid}")
定义4 = d4["草稿"]["定义"]
for n in 定义4["nodes"]:
    if n["type"] == "end":
        n["config"].setdefault("output_schema", {"type": "object", "properties": {}, "required": []})
        n["config"]["output_schema"].setdefault("properties", {})["回显"] = {"type": "string"}
        n["config"].setdefault("bindings", {})["回显"] = {"source": "input", "pointer": "/article"}
定义4.setdefault("output_schema", {"type": "object", "properties": {}, "required": []}).setdefault("properties", {})["回显"] = {"type": "string"}
c, b = 打("PATCH", P + f"/workflows/{wid}/draft", 体={"定义": 定义4}, 头={"If-Match": str(d4["草稿"]["revision"])})
旧单 = 打("GET", P + f"/execution-runs/{单['id']}", "U004")[1].get("调试") or {}
旧整 = 打("GET", P + f"/execution-runs/{rid}", "U004")[1].get("调试") or {}
ck("**改了流程(结束多交一项)→ 之前的单步测试和整条试运行都标「修改前的图跑的」**",
   c == 200 and 旧单.get("还算数") is False and 旧整.get("还算数") is False and "改过" in (旧单.get("说法") or ""),
   [c, 旧单.get("说法"), 旧整.get("还算数")])
c, v2 = 打("POST", P + f"/workflows/{wid}/versions", 体={"变更说明": "e2e DF-01 结束多交一项"})
c, v2看 = 打("GET", P + f"/workflows/{wid}/versions/{(v2 or {}).get('id')}")
验2 = (v2看 or {}).get("验证记录") or {}
ck("**v2 的验证记录一条都没有** —— 修改前跑的那几次不能拿来当 v2 的发布依据,而且照数报出「不算」的",
   c == 200 and 验2.get("对得上") == 0 and 验2.get("对不上不算", 0) >= 3, [验2.get("对得上"), 验2.get("对不上不算")])
c, b = 打("POST", 单测路, "U004", {"输入": 单入}, 头={"Idempotency-Key": uuid.uuid4().hex})
单3 = 等到终态(b["resource_id"]) if c == 202 else {}
c, v2看 = 打("GET", P + f"/workflows/{wid}/versions/{(v2 or {}).get('id')}")
ck("改完再测一次 → 这次算数,也进了 v2 的验证记录",
   (单3.get("调试") or {}).get("还算数") is True
   and 单3.get("id") in {x["运行"] for x in ((v2看 or {}).get("验证记录") or {}).get("条目", [])},
   [(单3.get("调试") or {}).get("说法")])

# 发生产的闸(用户 11-05 拍:生产强制,测试 / 预发不管):v2 现在只有一次单步测试,没有整条跑通过
v2id = (v2 or {}).get("id")
def _发(环境):
    return 打("POST", P + f"/workflows/{wid}/releases", "U001", 体={"版本id": v2id, "环境": 环境, **_确认环境(f"/workflows/{wid}/releases", 环境)}, 头={"Idempotency-Key": str(uuid.uuid4())})
c, b = _发("production")
_闸 = " ".join(((b or {}).get("field_errors") or {}).get("闸") or [])
ck("**v2 只单测过一步、没整条跑通过 → 发生产被拦,理由点名「还没有对着它跑通过」**",
   c == 422 and "还没有对着它跑通过" in _闸, [c, _闸[:160]])
c, b = _发("staging")
ck("同一版发预发 → 不拦(测试 / 预发不管这一条)", c == 202, [c, b])
c, t = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"workflow_id": wid, "workflow_version_id": v2id, "输入": {"article": "上生产前对着 v2 跑一次"}})
跑2 = 等到终态(t["resource_id"]) if c == 202 else {}
c, b = _发("production")
_闸 = " ".join(((b or {}).get("field_errors") or {}).get("闸") or [])
ck("**对着 v2 整条跑通了、但用的是演示模型 → 生产照样拦,理由点名「用真模型」**(用户 11-05 改口:演示模型跑通不算)",
   跑2.get("执行状态") == "succeeded" and 跑2.get("模式") == "mock" and c == 422 and "还没有对着它跑通过" in _闸 and "真模型" in _闸,
   [跑2.get("执行状态"), 跑2.get("模式"), c, _闸[:160]])
c, _v2看 = 打("GET", P + f"/workflows/{wid}/versions/{v2id}")
_验 = (_v2看 or {}).get("验证记录") or {}
ck("版本页的验证记录照实说:跑通模式只有演示模型、够不够发生产 = 不够(和闸同一个函数)",
   _验.get("跑通模式") == ["mock"] and _验.get("够发生产") is False, [_验.get("跑通模式"), _验.get("够发生产")])
# CI 和本地 e2e 没有真模型(也不该花钱):把这一次跑通**当成真模型跑的**,验闸认 live。
# 这是测试夹具改自己刚造的那一行,不是绕过闸 —— 闸判 live 的那一句真调的是 workflows_api.这一版跑通过吗
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "services", "api", "app"))
from sqlalchemy import text as _t      # noqa: E402
from db import 事务 as _事务, 连接 as _连  # noqa: E402
with _事务() as _c:
    _c.execute(_t("update execution_runs set execution_mode='live' where project_id=:p and id=:i"), {"p": 项目, "i": 跑2.get("id")})
c, b = _发("production")
if c == 422:
    打("POST", P + f"/releases/{((b or {}).get('field_errors') or {}).get('清单id')}/reviews", "U001", 体={"结论": "通过"})
    c, b = _发("production")
_闸 = " ".join(((b or {}).get("field_errors") or {}).get("闸") or [])
ck("**那一次换成真模型跑通的 → 生产放行**(审核照旧要)", 跑2.get("执行状态") == "succeeded" and c == 202,
   [跑2.get("执行状态"), c, _闸[:160]])

# ── DF-01 欠债(11-05):被引用的版本不许原地改(结构:触发器)—— **真去改一次**,改得动就是边界破了 ──
class _回滚(Exception):
    pass


def _改得动吗(sql, 参):
    """→ "拒"(库拒了,而且是那道触发器拒的)/ True(改得动)/ "没这一行"(攻击落空 —— 不许当成「改得动」或「拒了」)。"""
    try:
        with _事务() as _c:
            n = _c.execute(_t(sql), 参).rowcount
            raise _回滚(n)                      # 改得动也不留下:这条事务一律不提交
    except _回滚 as e:
        return True if e.args[0] else "没这一行"
    except Exception as e:
        return "拒" if "不可变版本" in str(e) else f"别的错:{str(e)[:80]}"
_拒 = {
    "提示词内容": _改得动吗("update prompt_versions set params = coalesce(params, '{}'::jsonb) || '{\"e2e\": 1}'::jsonb where project_id=:p and id=:i",
                         {"p": 项目, "i": "pv_seed_article_summary"}),
    "连接地址": _改得动吗("update connection_versions set endpoint = coalesce(endpoint, '') || '-e2e' where project_id=:p and id=:i",
                       {"p": 项目, "i": "cv_mock_" + 项目}),
    "工具内容": _改得动吗("update tool_versions set timeout_seconds = coalesce(timeout_seconds, 30) + 1 where project_id=:p and id = (select id from tool_versions where project_id=:p limit 1)",
                       {"p": 项目}),
    "探测写的 capabilities": _改得动吗("update connection_versions set capabilities = capabilities where project_id=:p and id=:i",
                                    {"p": 项目, "i": "cv_mock_" + 项目}),
}
ck("**版本行原地改 → 库直接拒**(提示词 / 连接地址 / 工具内容),**探测那一处(capabilities)照常能写**",
   _拒 == {"提示词内容": "拒", "连接地址": "拒", "工具内容": "拒", "探测写的 capabilities": True}, _拒)
_mc = None
with _连() as _c:
    _mc = _c.execute(_t("select connection_id from connection_versions where project_id=:p and id=:i"), {"p": 项目, "i": "cv_mock_" + 项目}).scalar()
_拒2 = {
    "连接适配器": _改得动吗("update model_connections set adapter = adapter || '-e2e' where project_id=:p and id=:i", {"p": 项目, "i": _mc}),
    "连接状态(停用是正常管理动作)": _改得动吗("update model_connections set status = status where project_id=:p and id=:i", {"p": 项目, "i": _mc}),
}
ck("**模型连接的适配器原地改 → 库直接拒;状态(停用 / 归档)照常能改**", _拒2 == {"连接适配器": "拒", "连接状态(停用是正常管理动作)": True}, _拒2)
# 停用了这一版用的连接 → 发生产被拦(父行 status 不在哈希和指纹里,闸单独查);启用回来 → 不再因为它拦
with _事务() as _c:
    _原状态 = _c.execute(_t("select status from model_connections where project_id=:p and id=:i"), {"p": 项目, "i": _mc}).scalar()
    _c.execute(_t("update model_connections set status='disabled' where project_id=:p and id=:i"), {"p": 项目, "i": _mc})
try:
    _验停 = ((打("GET", P + f"/workflows/{wid}/versions/{v2id}")[1] or {}).get("验证记录") or {})
    c, b = _发("production")
    _闸停 = " ".join(((b or {}).get("field_errors") or {}).get("闸") or [])
finally:
    with _事务() as _c:
        _c.execute(_t("update model_connections set status=:s where project_id=:p and id=:i"), {"s": _原状态, "p": 项目, "i": _mc})
_验回 = ((打("GET", P + f"/workflows/{wid}/versions/{v2id}")[1] or {}).get("验证记录") or {})
ck("**跑通过之后把它用的模型连接停用 → 版本页点名、发生产被拦;启用回来 → 不再点名**",
   _验停.get("停用的连接") and c == 422 and "停用" in _闸停 and _验回.get("停用的连接") == [],
   [_验停.get("停用的连接"), c, _闸停[:120], _验回.get("停用的连接")])
# 探测原地改了 capabilities(id 不变、哈希不变)→ 之前那次真模型跑通不算了;改回去 → 又算(比的是内容指纹,不是「改没改过」)
# 11-06 用户拍「指纹只算能力项」:只改了测量噪声(这里用一个不是能力项的键)→ **照样算**;改了真正的能力项 → 不算
def _够():
    return ((打("GET", P + f"/workflows/{wid}/versions/{v2id}")[1] or {}).get("验证记录") or {}).get("够发生产")


def _改了再看(补丁):
    with _事务() as _c:
        _原 = _c.execute(_t("select capabilities from connection_versions where project_id=:p and id=:i"), {"p": 项目, "i": "cv_mock_" + 项目}).scalar()
        _c.execute(_t("update connection_versions set capabilities = coalesce(capabilities, '{}'::jsonb) || cast(:b as jsonb) where project_id=:p and id=:i"),
                   {"b": json.dumps(补丁, ensure_ascii=False), "p": 项目, "i": "cv_mock_" + 项目})
    try:
        return _够()
    finally:
        with _事务() as _c:
            _c.execute(_t("update connection_versions set capabilities = cast(:c as jsonb) where project_id=:p and id=:i"),
                       {"c": json.dumps(_原, ensure_ascii=False) if _原 is not None else None, "p": 项目, "i": "cv_mock_" + 项目})


_前 = _够()
_噪声后 = _改了再看({"e2e探测": 1, "往返毫秒": 4321})
_能力后 = _改了再看({"原生工具调用": "e2e改过"})
_回后 = _够()
ck("**探测只改了测量噪声 → 那次真模型跑通照样算;改了真正的能力项 → 不算了;设置改回原样 → 又算**(指纹只算能力项,用户 11-06 拍)",
   (_前, _噪声后, _能力后, _回后) == (True, True, False, True), (_前, _噪声后, _能力后, _回后))

# 监测:草稿试运行 / 单步测试即使是真模型、跑法「正常」也算调试(§5.2-5 与 production 隔离)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "services", "api", "app"))
import monitoring_api as _MA           # noqa: E402
with _连() as _c:
    _范围 = {k: _c.execute(_t(f"""select 范围 from (select {_MA._维度} from (select cast(:dr as jsonb) definition_ref,
                 'live'::text execution_mode, 'development'::text environment) r) x"""), {"dr": json.dumps(dr, ensure_ascii=False)}).scalar()
            for k, dr in {"单步": {"kind": "step_test", "id": wid}, "草稿": {"kind": "graph_draft", "id": wid},
                          "版本": {"kind": "workflow_version", "id": wid, "version_no": 1}}.items()}
ck("**监测:真模型的草稿试运行 / 单步测试算「调试」,跑生产版本的才算「业务」**(用监测页同一段 SQL 判)",
   _范围 == {"单步": "调试", "草稿": "调试", "版本": "业务"}, _范围)

# ── 测试样例与历史输入(10-26,方案 §8.1)────────────────────────────────
样路 = P + f"/workflows/{wid}/test-samples"
秘 = "宋制褙子要配织金马面,预算三千"            # 一段只在样例里出现的原文 —— 用来查「没授权的人一个字都拿不到」
c, b = 打("POST", 样路, "U004", {"名称": "e2e 样例", "输入": {"article": 秘}})
ck("存一条手填的样例 → 201,来路是「手填」", c == 201 and (b or {}).get("来路") == "手填", [c, b])
样id = (b or {}).get("id")
c, 有 = 打("GET", 样路, "U004")
c2, 无 = 打("GET", 样路, "U002")
ck("**有授权(U004)看得到样例原文;没授权(U002)只有形状,原文一个字都不出现**",
   any(x["id"] == 样id and x["内容"] == {"article": 秘} for x in (有 or {}).get("items", []))
   and any(x["id"] == 样id for x in (无 or {}).get("items", [])) and 秘 not in json.dumps(无, ensure_ascii=False),
   [c, c2])
c, b = 打("POST", 样路, "U002", {"名称": "e2e 从运行存", "来自运行": rid})
ck("**没授权的人也能把一次运行的输入原样存成样例**(服务端拷,原文不经过他)",
   c == 201 and (b or {}).get("来路") == "来自运行", [c, b])
c, b = 打("POST", P + "/execution-runs", "U002", {"workflow_id": wid, "样例id": 样id},
          头={"Idempotency-Key": uuid.uuid4().hex})
ck("**没授权的人拿样例跑 → 202**(只发 id,由服务端填)", c == 202, [c, (b or {}).get("message")])
样跑 = 等到终态(b["resource_id"]) if c == 202 else {}
ck("那次运行的输入就是样例的内容,运行上记着输入来自哪条样例",
   样跑.get("输入快照") == {"article": 秘} and (样跑.get("定义来源") or {}).get("输入来自") == {"样例": 样id},
   [样跑.get("输入快照"), 样跑.get("定义来源")])
c, 近 = 打("GET", P + f"/workflows/{wid}/recent-inputs", "U004")
ck("「最近的输入」里列得出刚才那几次整条流程的运行(单步测试的不混进来)",
   c == 200 and any(x["运行"] == 样跑.get("id") for x in 近.get("items", []))
   and not any(x["运行"] == 单.get("id") for x in 近.get("items", [])), [c, len((近 or {}).get("items", []))])
单测近 = 打("GET", P + f"/workflows/{wid}/recent-inputs?node_id={模型步['id']}", "U004")[1]
ck("「最近的输入」按步骤也列得出(那一步记下的输入)",
   any(x["内容"] == 单入 or (isinstance(x["内容"], dict) and set(单入) <= set(x["内容"])) for x in (单测近 or {}).get("items", [])),
   [x["内容"] for x in (单测近 or {}).get("items", [])][:2])
c, b = 打("POST", 单测路, "U004", {"输入": {}, "沿用运行": 单.get("id")}, 头={"Idempotency-Key": uuid.uuid4().hex})
沿 = 等到终态(b["resource_id"]) if c == 202 else {}
ck("单步测试沿用某次运行里**这一步**收到的输入 → 跑出来输入一样",
   c == 202 and {s["节点"]: s for s in 沿.get("步骤", [])}.get(模型步["id"], {}).get("输入", {}).get(要填[0] if 要填 else "")
   == 单入.get(要填[0] if 要填 else ""), [c, (b or {}).get("message")])
c, 步样 = 打("POST", 样路, "U004", {"名称": "e2e 单步样例", "node_id": 模型步["id"], "输入": 单入})
c, b = 打("POST", P + "/execution-runs", "U004", {"workflow_id": wid, "样例id": (步样 or {}).get("id")},
          头={"Idempotency-Key": uuid.uuid4().hex})
ck("给某一步存的样例拿去跑整条流程 → 422(格式对不上,不硬塞)", c == 422, [c, (b or {}).get("message")])
c, _ = 打("DELETE", 样路 + f"/{样id}", "U004")
c2, 列 = 打("GET", 样路, "U004")
c3, b = 打("POST", P + "/execution-runs", "U004", {"workflow_id": wid, "样例id": 样id},
           头={"Idempotency-Key": uuid.uuid4().hex})
ck("删掉的样例不再列出,也不能再拿来跑(404)",
   c == 200 and not any(x["id"] == 样id for x in (列 or {}).get("items", [])) and c3 == 404, [c, c3])
c, b = 打("POST", 样路, "U003", {"名称": "查看者", "输入": {"article": "x"}})
ck("只读的人(U003)存样例 → 403", c == 403, c)

c, b = 打("GET", P + f"/execution-runs/{rid}", "U005")
ck("**拿 A 项目的 Run ID 用 B 项目的人去读 → 404**(不确认它存在)", c == 404, c)

c, 列 = 打("GET", P + "/execution-runs")
ck("运行列表把**执行状态和任务达标分成两列**",
   c == 200 and all("执行状态" in x and "任务达标" in x for x in 列["items"]),
   len(列.get("items") or []))

print("\n▸ 智能体:建 → 校验 → 换成不支持工具调用的连接 → 被挡 → 换回 → 冻结 → 跑")
c, a = 打("POST", P + "/agents", 体={"名称": f"e2e Agent {uuid.uuid4().hex[:6]}"})
ck("**建 Agent** 返回 201(模板预填,不调模型不绑生产)",
   c == 201 and a.get("id") and "没关系" in (a.get("note") or ""), c)
aid = a["id"]

c, b = 打("POST", P + f"/agents/{aid}/validate")
ck("模板预填的配置**校验通过**(它挑了一条声明支持原生工具调用的连接)",
   c == 200 and b["通过"], f"{c} {[p['code'] for p in b.get('问题', [])]}")

c, d = 打("GET", P + f"/agents/{aid}")
ck("**详情把每条运行限制的「强制执行位置」和「落地了吗」都给出来**"
   "(只存在于表单里的上限等于没有这条限制)",
   c == 200 and len(d["运行限制说明"]) == 10
   and all("强制执行位置" in l and "已落地" in l for l in d["运行限制说明"]),
   len(d.get("运行限制说明") or []))
ck("**可选连接那一栏给的是探测回来的能力**,不是模型名字(附录 D.2)",
   all("原生工具调用" in x for x in d["可选连接"])
   and any(not x["原生工具调用"] for x in d["可选连接"]),
   [(x["名称"], x["原生工具调用"]) for x in d["可选连接"]])
# ⚠️ 这一条第一版查错了地方:「不是能力强弱分」那句写在**列表**响应的
# `工具数说明` 上,不在详情里。断言查错了对象,报出来的是「功能没做」——
# 而功能是做了的。**一条查错对象的断言,和一条真的失败,在输出上一模一样。**
c, 列 = 打("GET", P + "/agents")
ck("**列表里工具数旁边写明它不是能力分**(§9.1)",
   c == 200 and 列["items"] and "能力强弱" in (列["items"][0].get("工具数说明") or ""),
   (列.get("items") or [{}])[0].get("工具数说明", "")[:50])

cfg = dict(d["草稿"]["配置"])
不支持 = [x for x in d["可选连接"] if not x["原生工具调用"]][0]
cfg["connection_version_id"] = 不支持["id"]
c, b = 打("PATCH", P + f"/agents/{aid}/draft", 体={"配置": cfg},
         头={"If-Match": str(d["草稿"]["revision"])})
ck("改 Agent 草稿成功", c == 200, c)
c, b = 打("POST", P + f"/agents/{aid}/validate")
码 = {p["code"] for p in b["问题"] if p["级别"] == "blocking"}
ck("**换成没声明原生工具调用的连接 → 校验当场挡住**"
   "(§9.3 能力检查;附录 D.2 不按模型家族名字推断兼容)",
   not b["通过"] and "MODEL_NO_TOOL_CALLING" in 码, 码)
ck("而且建议里点明「capabilities 要靠探测填,不是靠猜」",
   any("探测" in p["建议"] for p in b["问题"] if p["code"] == "MODEL_NO_TOOL_CALLING"))

c, b = 打("POST", P + f"/agents/{aid}/versions", 体={"变更说明": "带着阻断硬冻"})
ck("**有阻断时冻结被拒**,而且 field_errors 指到具体字段",
   c == 422 and (b or {}).get("field_errors"), f"{c} {list((b or {}).get('field_errors') or {})}")

c, d = 打("GET", P + f"/agents/{aid}")
cfg = dict(d["草稿"]["配置"])
# 11-18:原来取「第一条支持工具调用的」—— 名单顺序一变就拿到别的测试留下的本地假接口(端口早死了,跑 Agent http 000)。
# 这条测试要的是演示用 mock 工具调用连接(MODEL_ADAPTER=anthropic 下它照样走 mock),按模式点名,没有才退回第一条
_候 = [x for x in d["可选连接"] if x["原生工具调用"]]
cfg["connection_version_id"] = ([x for x in _候 if x.get("模式") == "mock"] or _候)[0]["id"]
打("PATCH", P + f"/agents/{aid}/draft", 体={"配置": cfg},
  头={"If-Match": str(d["草稿"]["revision"])})
c, b = 打("POST", P + f"/agents/{aid}/validate")
ck("换回支持的连接 → 通过(**对照:这道闸不是一律拒绝**)", b["通过"], b.get("阻断数"))

c, v = 打("POST", P + f"/agents/{aid}/versions", 体={"变更说明": "e2e 第一版"})
ck("**冻结 Agent v1**,工具和策略固定成确切版本",
   c == 201 and v["版本"] == "v1" and v["内容哈希"].startswith("sha256:"), c)

键 = str(uuid.uuid4())
c, r = 打("POST", P + "/agent-runs", 头={"Idempotency-Key": 键},
         体={"agent_id": aid, "输入": {"products": ["甲", "乙"]}})
ck("**跑 Agent 返回 202 排队中**", c == 202 and r["status"] == "排队中", (c, r))
arid = r["resource_id"]

c, b = 打("POST", P + "/agent-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"agent_id": aid, "输入": {"products": []}})
ck("**输入不合规 → 调用前 422 拦住**(§C.2「信息缺失」:询问或拦截,不猜输入)",
   c == 422 and (b or {}).get("code") == "VALIDATION", f"{c} {(b or {}).get('message','')[:40]}")

ar = 等到终态(arid)
ck("Agent 跑完 → **已完成**", ar["执行状态"] == "succeeded",
   ar.get("执行状态"))
ck("用量里**模型回合和工具尝试分开数**(回合含修复请求,§9.6)",
   ar["用量"].get("模型回合") == 2 and ar["用量"].get("工具尝试") == 1, ar.get("用量"))
类 = [e["类型"] for e in ar["事件"]]
ck("事件链完整:受理 → 适配器清单 → 回合 → 模型响应 → 工具 → finish",
   类[:2] == ["run.accepted", "agent.adapters"]
   and "tool.succeeded" in 类 and "agent.finish_claimed" in 类, 类)
适 = [e["载荷"] for e in ar["事件"] if e["类型"] == "agent.adapters"][0]
ck("**适配器清单说清「接了哪些、没接哪些、为什么」**"
   "(写工具默认不接 mock,§14.1 要显示替换清单)",
   适.get("接了") and 适.get("没接") and "ADAPTER_MISSING" in (适.get("为什么") or ""),
   f"接了 {适.get('接了')} / 没接 {适.get('没接')}")
ck("任务达标仍然是「未评」(程序核过的只是可观察条件,§10.2)",
   ar["任务达标"] == "未评", ar.get("任务达标"))

print("\n▸ 工具目录")
c, t = 打("GET", P + "/tools")
ck("工具列表给出读写类型,而且**有一个不可逆写入的**(确认闸要有活用例)",
   c == 200 and any(x["读写类型"] == "不可逆写入" for x in t["items"]),
   [(x["名称"], x["读写类型"]) for x in t.get("items", [])])
c, b = 打("POST", P + "/tools", 体={"名称": "x", "读写类型": "乱写的", "接入方式": "A"})
ck("**注册工具时读写类型认不出 → 422**(没标级别的工具会被网关一律挡住)",
   c == 422 and "认不出" in ((b or {}).get("message") or ""), c)

print(f"\n{'❌ ' + str(len(挂)) + ' 条挂了' if 挂 else '✅ ' + str(len(过)) + ' 条全过'}")
for x in 挂:
    print("   ·", x)
sys.exit(1 if 挂 else 0)
