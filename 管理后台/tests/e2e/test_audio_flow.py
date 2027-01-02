#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""音频整理全流程 · 端到端(2026-10-24,用户拍「页面结构加上音频整理全流程全部做完」+「核对即定稿,直接写跟进」)。

真服务 + 真 Worker + 真库,模型是 mock(不花钱;mock 也按结果字段出形状,值里带 [mock])。
澜绣那一侧用**测试自己扮演**:拉待执行的桥请求、回执 —— 真的 supervise_sync 那半有自己的检查。

  ① 建「音频整理」模板 → 补模型和处理要求 → 校验通过
  ② 试运行 → 停在「取转写」等澜绣回执(waiting_external),桥上有一张待执行的单
  ③ 回执转写 → 运行接着走,停在「人工核对」(waiting_approval),待办里看得到摘要和原文
  ④ 批准(改了定稿)→ 停在「写跟进」等回执,单上的内容是**人改过的定稿**
  ⑤ 回执写好了 → 运行成功,输出说写了跟进;前面的步骤没重跑(取转写那张单仍只有一张)
  ⑥ 另一条:退回 → 写跟进一张单都没有,输出是退回理由
  ⑦ 一张把写跟进直接接在模型后面的图(没经过核对)→ 运行失败 WRITE_NEEDS_REVIEW,桥上不出写跟进的单
  ⑧ 重复回执同一张单 → 409,不排第二次恢复
"""
import json
import datetime as dt
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

基址 = os.environ.get("AIMC_BASE", "http://127.0.0.1:8801")
项目 = os.environ.get("AIMC_PROJECT", "project_demo_a")
P = f"/api/v1/projects/{项目}"
根 = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY = os.path.join(根, ".venv", "bin", "python")
过, 挂 = [], []


def ck(名, 真, 补=""):
    print(f"  {'✅' if 真 else '❌'} {名}{('  ' + str(补)[:200]) if 补 and not 真 else ''}")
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
    subprocess.run([PY, os.path.join(根, "workers", "worker.py"), "--一轮"],
                   capture_output=True, text=True, timeout=180, cwd=根)


def 等到(rid, 想要, 最多=8):
    """跑 worker 直到运行进入 想要 里的某个状态(**不用 sleep 猜**)。"""
    for _ in range(最多):
        c, r = 打("GET", P + f"/execution-runs/{rid}", "U004")
        st = (r or {}).get("执行状态")
        if st in 想要:
            return st, r
        跑worker()
    c, r = 打("GET", P + f"/execution-runs/{rid}", "U004")
    return (r or {}).get("执行状态"), r


def 单(rid, 状态="待执行"):
    from urllib.parse import quote
    c, b = 打("GET", P + f"/bridge-calls?{quote('状态')}={quote(状态)}&execution_run_id={rid}", "U004")
    return (b or {}).get("items") or []


def 建图(名, 改=None):
    c, w = 打("POST", P + "/workflows", 体={"名称": f"{名} {uuid.uuid4().hex[:6]}", "模板": "音频整理"})
    assert c == 201, (c, w)
    c, d = 打("GET", P + f"/workflows/{w['id']}")
    定义 = d["草稿"]["定义"]
    for n in 定义["nodes"]:
        if n["type"] in ("llm", "classifier"):   # 10-27 有意向吗改成了问题分类器,它也要模型
            # 只补模型 —— 处理要求模板已经默认选上了「客户需求提取」(用户 10-24 拍)
            n["config"]["connection_version_id"] = "cv_mock_" + 项目
    if 改:
        改(定义)
    c, b = 打("PATCH", P + f"/workflows/{w['id']}/draft", 体={"定义": 定义},
             头={"If-Match": str(d["草稿"]["revision"])})
    assert c == 200, (c, b)
    return w["id"], 定义


def 发起(wid, 输入):
    c, r = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
             体={"workflow_id": wid, "输入": 输入})
    return c, r


def 待办(rid):
    c, b = 打("GET", P + "/human-requests?status=pending&limit=200", "U006")
    return [x for x in (b or {}).get("items") or [] if x.get("execution_run_id") == rid]


def 决定(hid, decision, **kw):
    c, d = 打("GET", P + f"/human-requests/{hid}", "U006")
    rev = d["请求"]["revision"]
    return 打("POST", P + f"/human-requests/{hid}/decisions", "U006",
             体={"decision": decision, "request_revision": rev, **kw},
             头={"Idempotency-Key": str(uuid.uuid4())})


# 资源先登记(重复跑不增加对象):CI 是一个全新的库,没登记过澜绣桥工具和「客户需求提取」——
# 10-24 第一次推上去 CI 就红在这儿(模板拿到 [None, None]),而本地库早就登记过,所以本地一直绿
subprocess.run([PY, os.path.join(根, "tools", "seed_bridge_tools.py"), "--项目", 项目],
               capture_output=True, text=True, timeout=120, cwd=根, check=True)

print("▸ ⓪ 模板卡片 / 下拉资源")
c, t = 打("GET", P + "/workflow-templates")
ck("模板卡片:音频整理排第一(弹窗默认选它),写明要哪些资源", c == 200 and t["items"][0]["名"] == "音频整理"
   and len(t["items"][0]["需要的资源"]) == 5, t)   # 10-24 加回电:多了「派任务」
ck("这个项目里资源齐了 → 标「能直接跑」", t["items"][0]["能直接跑吗"] is True, t["items"][0])
c, rs = 打("GET", P + "/workflow-resources")
ck("搭建下拉:模型 / 处理要求 / 业务动作 / 角色都有,业务动作里有澜绣的两个",
   c == 200 and rs["模型"] and rs["处理要求"] and {"取转写", "写跟进"} <= {x["名"] for x in rs["工具"]}
   and any(x["能审批"] for x in rs["角色"]), {k: len(v) for k, v in (rs or {}).items()})

print("\n▸ ① 建模板 → 补模型 → 校验")
wid, 定义 = 建图("e2e 音频整理")
提取 = [n for n in 定义["nodes"] if n["type"] == "llm"][0]
ck("处理要求默认选上了「客户需求提取」(用户 10-24 拍「带一份、默认选上」)",
   提取["config"].get("prompt_version_id") in {x["版本id"] for x in rs["处理要求"] if x["key"] == "customer_needs_extract"},
   提取["config"].get("prompt_version_id"))
c, d0 = 打("GET", P + f"/workflows/{wid}")
c, b = 打("PATCH", P + f"/workflows/{wid}", 体={"名称": "e2e 改过名", "用途": "录音 → 跟进"},
         头={"If-Match": str(d0["revision"])})
ck("设置页改名称 / 用途(带 If-Match)", c == 200 and b["名称"] == "e2e 改过名" and b["用途"] == "录音 → 跟进", (c, b))
c, b = 打("PATCH", P + f"/workflows/{wid}", 体={"名称": "后到的", "用途": "x"}, 头={"If-Match": str(d0["revision"])})
ck("拿旧 revision 再改 → 409(两个人同时改,后到的不许悄悄盖掉)",
   c == 409 and (b or {}).get("code") == "REVISION_CONFLICT", (c, b))
ck("模板预填了取转写 / 写跟进两个澜绣桥工具(项目里登记过的那两个)",
   all(n["config"].get("tool_version_id") for n in 定义["nodes"] if n["type"] == "tool"),
   [n["config"].get("tool_version_id") for n in 定义["nodes"] if n["type"] == "tool"])
c, b = 打("POST", P + f"/workflows/{wid}/validate")
ck("补上模型和处理要求后校验通过", c == 200 and b.get("通过"), b)

print("\n▸ ② 试运行 → 停在取转写等回执")
c, r = 发起(wid, {"call_id": "TS-001", "customer_id": "C10001"})
ck("受理 202", c == 202, (c, r))
rid = r["resource_id"]
st, _ = 等到(rid, ("waiting_external", "failed", "succeeded"))
ck("停在 waiting_external(等澜绣回执)", st == "waiting_external", st)
c, r = 打("GET", P + f"/execution-runs/{rid}", "U004")
等 = (r or {}).get("在等什么") or {}
ck("运行详情说清在等什么:等澜绣执行「取转写」,停在 fetch",
   等.get("种类") == "external" and 等.get("工具") == "取转写" and 等.get("步骤") == "fetch", 等)
ck("挂起中「继续」这个控制动作不可用,而且说了为什么",
   any(a["动作"] == "resume" and not a["现在能吗"] and "自动接着跑" in (a["为什么不能"] or "")
       for a in r["可执行的控制动作"]), r["可执行的控制动作"])
c, b = 打("POST", P + f"/execution-runs/{rid}/resume", "U002", 体={},
         头={"Idempotency-Key": str(uuid.uuid4()), "If-Match": str(r["revision"])})
ck("**硬点「继续」→ 409 WAITING_FOR_EVENT**(结构闸,不只是按钮藏起来)",
   c == 409 and (b or {}).get("code") == "WAITING_FOR_EVENT", (c, b))
s1 = 单(rid)
ck("桥上有一张「取转写」待执行单,参数是通话号", len(s1) == 1 and s1[0]["工具"] == "取转写"
   and s1[0]["参数"] == {"call_id": "TS-001"}, s1)

print("\n▸ ③ 回执转写 → 停在人工核对")
原文 = ("顾问:您好。顾客:我想做一套宋制褙子,秋天穿,预算三千左右,十一月中要。"
        "我电话 13800138000,面料想看看真丝和棉麻,颜色偏素一点,领口要交领,袖子别太宽,"
        "腰身收一点显瘦,下摆到脚踝,配一条百迭裙,里衬要透气,夏末也能穿。")   # 超过 160 字,带手机号
c, b = 打("POST", P + f"/bridge-calls/{s1[0]['id']}/ack", "U004",
         体={"结果": "已执行", "输出": {"text": 原文, "call_id": "TS-001", "customer_id": "C10001"}})
ck("回执成功,而且排上了恢复任务", c == 200 and b.get("恢复任务"), (c, b))
st, _ = 等到(rid, ("waiting_approval", "failed", "succeeded"))
ck("停在 waiting_approval(等人工核对)", st == "waiting_approval", st)
hs = 待办(rid)
c, r = 打("GET", P + f"/execution-runs/{rid}", "U004")
ck("运行详情说清在等人工核对,带待办号和截止时间",
   (r.get("在等什么") or {}).get("种类") == "human" and (r.get("在等什么") or {}).get("待办") == (hs[0]["id"] if hs else None)
   and (r.get("在等什么") or {}).get("截止"), r.get("在等什么"))
ck("待办里有一条这次运行的核对", len(hs) == 1, hs)
c, d = 打("GET", P + f"/human-requests/{hs[0]['id']}", "U006") if hs else (0, {})
参 = (d or {}).get("核对材料") or {}
ck("待办详情看得到摘要、待确认项和原文(原文是回执带回来的那份)",
   {"摘要", "待确认项", "原文"} <= set(参) and "宋制褙子" in str(参.get("原文")), 参)
ck("**原文是全文**(核对就是对着原文看;不是「N 字 · 开头……」的形状),手机号打了码",
   参.get("原文") == 原文.replace("13800138000", "138****8000"), 参.get("原文"))
ck("允许编辑的字段只有「定稿」和回电那两样(负责人 / 截止,10-24 加回电)",
   (d or {}).get("允许编辑的字段") == ["定稿", "回电负责人", "回电截止"], (d or {}).get("允许编辑的字段"))

print("\n▸ ④ 批准(改了定稿)→ 停在写跟进")
定稿 = "顾客要宋制褙子,秋款,预算约 3000,11 月中交;面料待确认。"
c, b = 决定(hs[0]["id"], "approved", edits={"定稿": 定稿})
ck("批准记下,并排上了恢复", c == 201 and (b.get("运行") or {}).get("恢复任务"), (c, b))
st, _ = 等到(rid, ("waiting_external", "failed", "succeeded"))
ck("停在 waiting_external(等写跟进回执)", st == "waiting_external", st)
s2 = 单(rid)
ck("桥上出了一张「写跟进」单,内容是**人改过的定稿**,客户号对",
   len(s2) == 1 and s2[0]["工具"] == "写跟进" and s2[0]["参数"].get("内容") == 定稿
   and s2[0]["参数"].get("customer_id") == "C10001", s2)

print("\n▸ ⑤ 回执写好了 → 成功")
c, b = 打("POST", P + f"/bridge-calls/{s2[0]['id']}/ack", "U004",
         体={"结果": "已执行", "输出": {"跟进号": "FU-E2E-1", "customer_id": "C10001",
                                       "是新写的": True, "结果": "已写跟进 FU-E2E-1"}})
st, r5 = 等到(rid, ("succeeded", "failed", "incomplete"))
ck("运行成功", st == "succeeded", (st, r5))
c, r = 打("GET", P + f"/execution-runs/{rid}", "U004")
ck("输出带着写跟进回来的跟进号(这一次核对人没填回电负责人 → 只写跟进,10-24 加回电)",
   "FU-E2E-1" in json.dumps((r or {}).get("输出"), ensure_ascii=False), (r or {}).get("输出"))
ck("**取转写只有一张单**(恢复时前面的步骤没重跑)",
   [x["工具"] for x in 单(rid, "已执行")].count("取转写") == 1, 单(rid, "已执行"))
c, b = 打("POST", P + f"/bridge-calls/{s2[0]['id']}/ack", "U004",
         体={"结果": "已执行", "输出": {"跟进号": "FU-E2E-2", "结果": "x"}})
ck("⑧ 同一张单再回执一次 → 409(不排第二次恢复)", c == 409, (c, b))

print("\n▸ ⑥ 退回那一路")
c, r = 发起(wid, {"call_id": "TS-002", "customer_id": "C10002"})
rid2 = r["resource_id"]
等到(rid2, ("waiting_external",))
打("POST", P + f"/bridge-calls/{单(rid2)[0]['id']}/ack", "U004",
  体={"结果": "已执行", "输出": {"text": "顾客问价,没说要什么。", "call_id": "TS-002"}})
等到(rid2, ("waiting_approval",))
c, b = 决定(待办(rid2)[0]["id"], "rejected", reason="录音里没有需求,不写跟进")
st, _ = 等到(rid2, ("succeeded", "failed", "incomplete"))
ck("退回之后跑完了(退回是一种结果,不是故障)", st == "succeeded", st)
ck("**写跟进一张单都没有**", not [x for s in ("待执行", "已执行", "执行失败") for x in 单(rid2, s)
                              if x["工具"] == "写跟进"])
c, r = 打("GET", P + f"/execution-runs/{rid2}", "U004")
ck("输出是退回理由", "录音里没有需求" in json.dumps(r, ensure_ascii=False))

print("\n▸ ⑨ 运行被取消了,澜绣就拉不到它的单")
c, r = 发起(wid, {"call_id": "TS-009", "customer_id": "C10009"})
rid9 = r["resource_id"]
等到(rid9, ("waiting_external",))
ck("(取消前)单子在待执行列表里", len(单(rid9)) == 1, 单(rid9))
c, d9 = 打("GET", P + f"/execution-runs/{rid9}", "U004")
c, b = 打("POST", P + f"/execution-runs/{rid9}/cancel", "U002", 体={},
         头={"Idempotency-Key": str(uuid.uuid4()), "If-Match": str(d9["revision"])})
ck("取消成功", c in (200, 202), (c, b))
ck("**取消之后待执行列表里没有它了**(澜绣不会再去执行一张没人等的单)", 单(rid9) == [], 单(rid9))

print("\n▸ ⑨b 等核对时取消 → 那条核对待办一起关掉(10-24 真模型验证时撞到它还挂着)")
c, r = 发起(wid, {"call_id": "TS-011", "customer_id": "C10011"})
rid11 = r["resource_id"]
等到(rid11, ("waiting_external",))
打("POST", P + f"/bridge-calls/{单(rid11)[0]['id']}/ack", "U004",
  体={"结果": "已执行", "输出": {"text": "随便一段", "call_id": "TS-011"}})
等到(rid11, ("waiting_approval",))
ck("(取消前)待办在待处理里", len(待办(rid11)) == 1, 待办(rid11))
c, d11 = 打("GET", P + f"/execution-runs/{rid11}", "U004")
打("POST", P + f"/execution-runs/{rid11}/cancel", "U002", 体={},
  头={"Idempotency-Key": str(uuid.uuid4()), "If-Match": str(d11["revision"])})
ck("**取消之后待处理里没有它了**(不留一条批了也不会发生任何事的待办)", 待办(rid11) == [], 待办(rid11))

print("\n▸ ⑩ 人工核对到期没人处理 → 这次运行结束,记「已过期」")
def 秒过期(d):
    for n in d["nodes"]:
        if n["id"] == "review":
            n["config"]["expires_at_policy"] = {"小时": 0.0005, "到期": "fail"}     # 1.8 秒
wid10, _ = 建图("e2e 过期", 秒过期)
c, r = 发起(wid10, {"call_id": "TS-010", "customer_id": "C10010"})
rid10 = r["resource_id"]
等到(rid10, ("waiting_external",))
打("POST", P + f"/bridge-calls/{单(rid10)[0]['id']}/ack", "U004",
  体={"结果": "已执行", "输出": {"text": "随便一段", "call_id": "TS-010"}})
等到(rid10, ("waiting_approval",))
# 先记下这条待办自己的编号:过期后按编号查,不去「已过期」列表里捞 ——
# 那个列表按最早过期排、最多 200 条、不翻页,测试残留攒过 200 条后新那条永远排在后面(11-13 凌晨实测 201 条,这里红了)
c, _pb = 打("GET", P + "/human-requests?status=pending&limit=200", "U006")
_待办10 = [x["id"] for x in (_pb or {}).get("items") or [] if x.get("execution_run_id") == rid10]
import time as _t
_t.sleep(2.5)
st, _ = 等到(rid10, ("expired", "succeeded", "failed"))
c, r = 打("GET", P + f"/execution-runs/{rid10}", "U004")
ck("到点 → 运行终态「已过期」,原因 HUMAN_REVIEW_EXPIRED", st == "expired" and r.get("停止原因") == "HUMAN_REVIEW_EXPIRED",
   (st, r.get("停止原因")))
ck("这条运行挂着一条待办(按编号找得到,样本量 0 不叫通过)", len(_待办10) == 1, _待办10)
_后 = [打("GET", P + f"/human-requests/{i}", "U006")[1] for i in _待办10]
_态 = [((x or {}).get("请求") or {}).get("status") for x in _后]   # 详情把这一行放在「请求」底下
ck("待办也标成过期了", bool(_态) and all(t == "expired" for t in _态), _态)
ck("**什么都没写**:写跟进一张单都没有",
   not [x for s in ("待执行", "已执行", "执行失败") for x in 单(rid10, s) if x["工具"] == "写跟进"])

print("\n▸ ⑪ 聊天接管开关(用户 10-24 拍「默认关;打开时聊天站改走工作流」)")
# 先把演示项目里别的测试留下的接管关掉 —— 同一个技能只许一条接管,上一轮中途挂了会占着
c, ls = 打("GET", P + "/workflows?limit=100")
for x in (ls or {}).get("items") or []:
    if x.get("聊天接管"):
        c, dx = 打("GET", P + f"/workflows/{x['id']}")
        打("PATCH", P + f"/workflows/{x['id']}", 体={"名称": dx["名称"], "聊天接管": False}, 头={"If-Match": str(dx["revision"])})
c, d = 打("GET", P + f"/workflows/{wid}")
ck("音频整理模板登记了对应技能 call-notes,**默认不接管**(交给 harness)",
   d.get("对应技能") == "call-notes" and d.get("聊天接管") is False, (d.get("对应技能"), d.get("聊天接管")))
c, tk = 打("GET", P + "/chat-takeovers")
ck("默认接管清单里没有它", not [x for x in tk["items"] if x["workflow_id"] == wid], tk)
c, b = 打("PATCH", P + f"/workflows/{wid}", 体={"名称": d["名称"], "聊天接管": True}, 头={"If-Match": str(d["revision"])})
ck("没发布到生产就打开 → 422 TAKEOVER_NO_VERSION(聊天接管只跑生产那一版,不跑草稿、也不跑候选)",
   c == 422 and (b or {}).get("code") == "TAKEOVER_NO_VERSION", (c, b))
c, v = 打("POST", P + f"/workflows/{wid}/versions", 体={"变更说明": "e2e:接管前先生成一版"})
c, d = 打("GET", P + f"/workflows/{wid}")
c, b = 打("PATCH", P + f"/workflows/{wid}", 体={"名称": d["名称"], "聊天接管": True}, 头={"If-Match": str(d["revision"])})
ck("**只生成了候选版本、没发布到生产 → 还是 422**(10-26:生成一版不等于上线)",
   c == 422 and (b or {}).get("code") == "TAKEOVER_NO_VERSION", (c, b))


# ── 发布到环境(10-26,方案 §8.4):每条工作流对应一个应用,清单 / 审核 / 环境指针全用应用那套 ──
def 发到(wid_, vid_, 环境, 谁="U001"):
    return 打("POST", P + f"/workflows/{wid_}/releases", 谁, 体={"版本id": vid_, "环境": 环境, **_确认环境(f"/workflows/{wid_}/releases", 环境)},
             头={"Idempotency-Key": str(uuid.uuid4())})


def 跑通这一版(wid_, vid_):
    """照这一版从头跑到成功一次(用户 11-05 拍:生产只发对着这一版跑通过的)。
    走真路径:取转写回执 → 人工核对批准 → 写跟进回执 —— 和上面 ②—⑤ 同一套,只是不逐步断言。"""
    c, r = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
             体={"workflow_id": wid_, "workflow_version_id": vid_, "输入": {"call_id": "TS-001", "customer_id": "C10001"}})
    rid_ = (r or {}).get("resource_id")
    for _ in range(8):
        st, _r = 等到(rid_, ("waiting_external", "waiting_approval", "succeeded", "failed", "incomplete", "cancelled"))
        if st != "waiting_external" and st != "waiting_approval":
            return st, rid_
        if st == "waiting_approval":
            for h in 待办(rid_):
                决定(h["id"], "approved", edits={"定稿": "e2e 上生产前跑通这一版"})
        for x in 单(rid_):
            输出 = ({"text": "顾客想做一套宋制褙子,预算三千。", "call_id": "TS-001", "customer_id": "C10001"} if x["工具"] == "取转写"
                    else {"跟进号": "FU-E2E-PRE", "customer_id": "C10001", "是新写的": True, "结果": "已写跟进 FU-E2E-PRE"})
            打("POST", P + f"/bridge-calls/{x['id']}/ack", "U004", 体={"结果": "已执行", "输出": 输出})
    return 等到(rid_, ("succeeded",))[0], rid_


def 当成真模型跑的(rid_):
    """e2e 没有真模型(也不该花钱):把这一次跑通**当成真模型跑的**。用户 11-05 拍「发生产必须真模型跑通」,
    闸本身(演示模型跑通拦、真模型跑通放)在 test_orchestration_flow 的 DF-01 段直接验 —— 这里只是给后面要用生产版的地方铺路。"""
    sys.path.insert(0, os.path.join(根, "services", "api", "app"))
    from sqlalchemy import text as _t
    from db import 事务 as _事务
    with _事务() as _c:
        _c.execute(_t("update execution_runs set execution_mode='live' where project_id=:p and id=:i"), {"p": 项目, "i": rid_})


def 发到生产(wid_, vid_):
    """跑通一次 + 审核 + 发生产,一步到位(给后面要用生产版的地方)。"""
    st, rid_ = 跑通这一版(wid_, vid_)
    assert st == "succeeded", f"上生产前跑通这一版没成:{st}"
    当成真模型跑的(rid_)
    c, b = 发到(wid_, vid_, "production")
    if c == 422:
        打("POST", P + f"/releases/{(b.get('field_errors') or {}).get('清单id')}/reviews", "U001", 体={"结论": "通过"})
        c, b = 发到(wid_, vid_, "production")
    return c, b


v1 = v["id"]
c, b = 发到(wid, v1, "staging", "U002")
ck("编辑者(U002)不能发布 → 403(发布和改草稿不是同一档权限)", c == 403, (c, b))
c, b = 发到(wid, v1, "staging")
ck("发到预发 → 202,不要审核(预发就是用来试的)", c == 202 and b.get("清单id"), (c, b))
c, rs = 打("GET", P + f"/workflows/{wid}/releases")
ck("「各环境」里预发在跑 v1、生产还没发布",
   (rs["各环境"]["staging"] or {}).get("版本id") == v1 and not (rs["各环境"]["production"] or {}).get("版本id"), rs["各环境"])
c, b = 发到(wid, v1, "production")
清单1 = ((b or {}).get("field_errors") or {}).get("清单id")
ck("**没审核就发生产 → 422 CANNOT_DEPLOY,并带回清单号去审**(生产只认审过的)",
   c == 422 and (b or {}).get("code") == "CANNOT_DEPLOY" and 清单1, (c, b))
c, _ = 打("POST", P + f"/releases/{清单1}/reviews", "U001", 体={"结论": "通过"})
c, b = 发到(wid, v1, "production")
_闸 = " ".join(((b or {}).get("field_errors") or {}).get("闸") or [])
ck("审核过了、但 v1 只用演示模型跑通过 → 生产照样拦(用户 11-05:必须真模型跑通)", c == 422 and "真模型" in _闸, (c, _闸[:200]))
st, 跑v1 = 跑通这一版(wid, v1)
当成真模型跑的(跑v1)
c, b = 发到(wid, v1, "production")
ck("审核通过、对着 v1 真模型跑通一次之后发生产 → 202", st == "succeeded" and c == 202, (st, c, b))
c, d = 打("GET", P + f"/workflows/{wid}")
c, b = 打("PATCH", P + f"/workflows/{wid}", 体={"名称": d["名称"], "聊天接管": True}, 头={"If-Match": str(d["revision"])})
ck("发布到生产之后打开接管 → 200", c == 200 and b.get("聊天接管") is True, (c, b))
c, tk = 打("GET", P + "/chat-takeovers")
项 = [x for x in tk["items"] if x["workflow_id"] == wid]
ck("接管清单里有它:技能 call-notes、版本是**生产那一版**", 项 and 项[0]["技能"] == "call-notes" and 项[0]["版本id"] == v1, tk)
# 11-18 夜跑:清单不带必填项,聊天站只能猜(40 条接管里 32 条缺 customer_id 失败)
ck("接管清单带上开始节点的必填项(call_id / customer_id,各带中文叫法)",
   项 and {x.get("名") for x in 项[0].get("必填") or []} >= {"call_id", "customer_id"}
   and all(x.get("叫") for x in 项[0].get("必填") or []), 项 and 项[0].get("必填"))
# 生成新一版要**逻辑上**有变化(改名字不算)—— 把人工核对的到期时间从 48 改成 72 小时
c, d = 打("GET", P + f"/workflows/{wid}")
定 = d["草稿"]["定义"]
for n in 定["nodes"]:
    if n.get("type") == "human":
        n.setdefault("config", {})["expires_at_policy"] = {"小时": 72, "到期": "fail"}
打("PATCH", P + f"/workflows/{wid}/draft", 体={"定义": 定}, 头={"If-Match": str(d["草稿"]["revision"])})
c, v2 = 打("POST", P + f"/workflows/{wid}/versions", 体={"变更说明": "e2e:生成新一版但不发布"})
c, tk = 打("GET", P + "/chat-takeovers")
项 = [x for x in tk["items"] if x["workflow_id"] == wid]
ck("**又生成了新一版但没发布 → 接管清单照旧是生产那一版**(生成 ≠ 上线,这正是这次要堵的)",
   c == 200 and (v2 or {}).get("id") and 项 and 项[0]["版本id"] == v1, (项, (v2 or {}).get("id")))

print("\n▸ ⑫⅛ 版本历史:起名字 / 删除(10-27 照 Dify;名字和删除记在旁表上,冻结版本本身不动)")
v2id = (v2 or {}).get("id")
c, b = 打("PATCH", P + f"/workflows/{wid}/versions/{v2id}", "U002", 体={"名称": "旧名字"})
ck("不带 If-Match 改名字 → 409 IF_MATCH_REQUIRED(两个人同时改名,后存的不许悄悄盖掉)",
   c == 409 and (b or {}).get("code") == "IF_MATCH_REQUIRED", (c, b))
c, b = 打("PATCH", P + f"/workflows/{wid}/versions/{v2id}", "U002", 体={"名称": "旧名字"}, 头={"If-Match": "0"})
c2, b2 = 打("PATCH", P + f"/workflows/{wid}/versions/{v2id}", "U002", 体={"名称": "别人的名字"}, 头={"If-Match": "0"})
ck("第一次(拿 0)改成功;另一个人也拿着 0 来改 → 409 REVISION_CONFLICT",
   c == 200 and c2 == 409 and (b2 or {}).get("code") == "REVISION_CONFLICT", (c, b, c2, b2))
c, b = 打("PATCH", P + f"/workflows/{wid}/versions/{v2id}", "U002", 体={"名称": "到期改成 72 小时"}, 头={"If-Match": str(b["标记revision"])})
c2, d = 打("GET", P + f"/workflows/{wid}")
行2 = [x for x in d["版本们"] if x["id"] == v2id]
ck("编辑者能给版本起名字,详情列表里带着这个名字", c == 200 and 行2 and 行2[0]["名称"] == "到期改成 72 小时", (c, b, 行2))
c, b = 打("PATCH", P + f"/workflows/{wid}/versions/{v2id}", "U002", 体={"名称": "长" * 41}, 头={"If-Match": "9"})
ck("名字超过 40 个字 → 422", c == 422, (c, b))
c, 前 = 打("GET", P + f"/workflows/{wid}/versions/{v2id}")
ck("起名字不改版本内容:逻辑哈希还是生成时那个", c == 200 and 前["逻辑哈希"] == v2["逻辑哈希"], (前.get("逻辑哈希"), v2.get("逻辑哈希")))
c, b = 打("DELETE", P + f"/workflows/{wid}/versions/{v1}", "U001")
ck("**生产 / 预发正在跑的 v1 → 409 VERSION_IN_USE**,不能删", c == 409 and (b or {}).get("code") == "VERSION_IN_USE"
   and "生产" in (b or {}).get("message", ""), (c, b))
c, b = 打("DELETE", P + f"/workflows/{wid}/versions/{v2id}", "U002")
ck("编辑者不能删版本 → 403(删版本和发布同一档权限)", c == 403, (c, b))
# 造一条停在人工核对里、用着 v2 的运行(照抄一条已有运行,只改 id / 状态 / 指向的版本)—— 验「没跑完的不能删」
sys.path[:0] = [os.path.join(根, "services", "api", "app")]
from db import 事务 as _事务0                    # noqa: E402
from sqlalchemy import text as _text0      # noqa: E402
假运行 = "xr_e2e_vdel_" + uuid.uuid4().hex[:8]
with _事务0() as _c:
    列 = [r[0] for r in _c.execute(_text0("""select column_name from information_schema.columns
                                            where table_name='execution_runs' order by ordinal_position"""))]
    换 = {"id": ":新id", "status": "'waiting_approval'", "idempotency_key": ":新id",
          "definition_ref": "jsonb_set(coalesce(definition_ref, '{}'::jsonb), '{version_id}', to_jsonb(cast(:v as text)))"}
    _c.execute(_text0(f"""insert into execution_runs ({', '.join(列)})
                          select {', '.join(换.get(k, k) for k in 列)} from execution_runs
                           where project_id=:p and kind='workflow' order by created_at desc limit 1"""),
               {"新id": 假运行, "v": v2id, "p": 项目})
c, b = 打("DELETE", P + f"/workflows/{wid}/versions/{v2id}", "U001")
ck("**还有停在人工核对里的运行用着 v2 → 409 VERSION_HAS_LIVE_RUNS**(删了它恢复时找不到图)",
   c == 409 and (b or {}).get("code") == "VERSION_HAS_LIVE_RUNS", (c, b))
with _事务0() as _c:
    _c.execute(_text0("update execution_runs set status='cancelled' where project_id=:p and id=:i"), {"p": 项目, "i": 假运行})
c, b = 打("DELETE", P + f"/workflows/{wid}/versions/{v2id}", "U001")
c2, d = 打("GET", P + f"/workflows/{wid}")
ck("那次运行结束后再删 → 200,列表里不再有 v2", c == 200 and not any(x["id"] == v2id for x in d["版本们"]), (c, b))
c, 后 = 打("GET", P + f"/workflows/{wid}/versions/{v2id}")
ck("删掉之后按 id 照样能打开 v2 的图(跑过它的运行要能看当时的图)", c == 200 and 后["逻辑哈希"] == 前["逻辑哈希"], c)
c, au = 打("GET", P + "/audit-events?limit=50", "U001")
ck("起名字和删除都记进审计", {"workflow.version.name", "workflow.version.remove"} <= {e["做了什么"] for e in au.get("记录", [])},
   sorted({e["做了什么"] for e in au.get("记录", [])})[:12])
# 再生成一版不发布的:留下「一版在跑、一版没在跑」—— 浏览器那份要在这样的流程上验版本页的删除按钮(没有它就是样本量 0)
c, d = 打("GET", P + f"/workflows/{wid}")
定 = d["草稿"]["定义"]
for n in 定["nodes"]:
    if n.get("type") == "human":
        n.setdefault("config", {})["expires_at_policy"] = {"小时": 96, "到期": "fail"}
打("PATCH", P + f"/workflows/{wid}/draft", 体={"定义": 定}, 头={"If-Match": str(d["草稿"]["revision"])})
c, v3 = 打("POST", P + f"/workflows/{wid}/versions", 体={"变更说明": "e2e:留一版没发布的(给浏览器版本页验)"})
ck("删完再生成一版 → 201(版本号接着往上,不复用删掉的那一号)", c == 201 and (v3 or {}).get("版本") not in (None, v2.get("版本")), (c, v3))

wid2, _ = 建图("e2e 抢接管")
c, 版2 = 打("POST", P + f"/workflows/{wid2}/versions", 体={"变更说明": "e2e"})
发到生产(wid2, 版2["id"])
c, d2 = 打("GET", P + f"/workflows/{wid2}")
c, b = 打("PATCH", P + f"/workflows/{wid2}", 体={"名称": d2["名称"], "聊天接管": True}, 头={"If-Match": str(d2["revision"])})
ck("**同一个技能第二条也想接管 → 409 TAKEOVER_TAKEN**(聊天站不能不知道该发起哪条)",
   c == 409 and (b or {}).get("code") == "TAKEOVER_TAKEN", (c, b))

print("\n▸ ⑫¼ 定时(10-26,方案 §8.5;11-16 二选一):频率在开始节点上、只跑生产那一版、以打开的人的身份、同一期只一次、上一期没跑完跳过、关机只补最近一期")
# 「到点」用一个假的「现在」在进程内扫(只扫这一条)—— 等真到早上 8 点不现实;发起走的仍是接口层同一个受理口,运行落在真库里
sys.path[:0] = [os.path.join(根, "services", "api", "app"), os.path.join(根, "services", "api", "app", "runtime")]
import workflows_api as WA                     # noqa: E402
from db import 事务 as _事务                    # noqa: E402
from datetime import datetime as _dt, timedelta as _td, date as _d

# 用户输入开头的流程(wid2)**不许**开定时 —— 一条流程要么人点、要么定时(台账第六十九条)
c, b = 打("PUT", P + f"/workflows/{wid2}/schedule", 体={"周期": "年"})
ck("周期写错 → 422,说人话", c == 422 and "日 / 周 / 月" in (b or {}).get("message", ""), (c, b))
c, b = 打("PUT", P + f"/workflows/{wid2}/schedule", 体={"开着": True})
ck("**用户输入开头的流程开定时 → 422 SCHEDULE_START_NOT_TRIGGER**(二选一,建议说清去改开始节点)",
   c == 422 and (b or {}).get("code") == "SCHEDULE_START_NOT_TRIGGER" and "开始方式" in (b or {}).get("advice", "") + (b or {}).get("message", ""), (c, b))
ck("查看定时说清生产版是「用户输入」开头", 打("GET", P + f"/workflows/{wid2}/schedule")[1].get("生产开始方式") == "用户输入")

# 定时开头的流程:开始(定时触发器,每天 08:00)→ 模板转换(把统计起拼成一句)→ 结束
def 定时化(定义):
    定义["nodes"] = [
        {"id": "s", "type": "start", "name": "开始", "config": {"start_mode": "定时", "schedule_rule": {"周期": "日", "时刻": "08:00"},
            "input_schema": {"type": "object", "properties": {"统计起": {"type": "string", "title": "统计起"}, "统计止": {"type": "string", "title": "统计止"}},
                             "required": ["统计起", "统计止"]}}},
        {"id": "t", "type": "template", "name": "拼一句", "config": {"template": "这一期从 {{起}} 到 {{止}}",
            "bindings": {"起": {"source": "input", "pointer": "/统计起"}, "止": {"source": "input", "pointer": "/统计止"}}}},
        {"id": "e", "type": "end", "name": "结束", "config": {"output_schema": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"], "additionalProperties": False},
            "bindings": {"summary": {"source": "node", "node_id": "t", "pointer": "/文本"}}}}]
    定义["edges"] = [{"source": "s", "target": "t", "port": "success"}, {"source": "t", "target": "e", "port": "success"}]
    # 故意**不改定义顶层的 input_schema / output_schema**(留着模板抄的那份 call_id…):编辑器只改节点里的,顶层原来没人同步;
    # 11-16 修成:校验器 / 编译器 / 冻结三处都读开始 / 结束节点那份,**存草稿时再把顶层改写成节点那份的派生副本**(dsl.同步顶层结构)
wid3, _ = 建图("e2e 定时开头", 改=定时化)
_顶 = (((打("GET", P + f"/workflows/{wid3}")[1] or {}).get("草稿") or {}).get("定义") or {}).get("input_schema") or {}
ck("存草稿后顶层入参结构已被改写成开始节点那份(派生副本:只要统计起 / 止,模板抄的 call_id 没了)",
   sorted(_顶.get("required") or []) == ["统计止", "统计起"] and "call_id" not in (_顶.get("properties") or {}), _顶)
c, 版3 = 打("POST", P + f"/workflows/{wid3}/versions", 体={"变更说明": "e2e 定时开头"})
ck("定时开头的流程能冻结版本(开始只交统计起 / 止,模板拿它们拼一句)", c == 201, (c, 版3))
_v3 = ((打("GET", P + f"/workflows/{wid3}/versions/{(版3 or {}).get('id')}")[1] or {}).get("入参结构") or {}) if (版3 or {}).get("id") else {}
ck("版本详情接口回「入参结构」,记的是开始节点里那份(只要统计起 / 止;call_id 不再混进来)",
   sorted(((_v3 or {}).get("required") or [])) == ["统计止", "统计起"] and "call_id" not in ((_v3 or {}).get("properties") or {}), _v3)
# 进程内再核那个同步函数(存草稿接口经 HTTP 打常驻服务,副本里改坏看不见;这条咬得到)
sys.path[:0] = [os.path.join(根, "services", "api", "app", "contract")]
import dsl as _DS      # noqa: E402
_d = {"input_schema": {"type": "object", "properties": {"call_id": {"type": "string"}}, "required": ["call_id"]},
      "nodes": [{"id": "s", "type": "start", "config": {"input_schema": {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}}},
                {"id": "e", "type": "end", "config": {"output_schema": {"type": "object", "properties": {"b": {"type": "string"}}, "required": ["b"]}}}]}
_DS.同步顶层结构(_d)
ck("进程内:同步顶层结构 把顶层入参 / 出参改写成开始 / 结束节点那份(咬合打这里)",
   _d["input_schema"].get("required") == ["a"] and _d.get("output_schema", {}).get("required") == ["b"], (_d.get("input_schema"), _d.get("output_schema")))
c, b = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())}, 体={"workflow_id": wid3, "输入": {}})
rid0 = (b or {}).get("resource_id")
st0, _ = 等到(rid0, ("succeeded", "failed", "cancelled"))
with _事务() as cx:
    from sqlalchemy import text as _text      # noqa: E402
    r0 = cx.execute(_text("select definition_ref, input_snapshot from execution_runs where id=:r"), {"r": rid0}).mappings().first()
ck("**试运行不等到点:统计起 / 止由系统按当前时间模拟一期填上**,来源记着「模拟期」,跑成",
   st0 == "succeeded" and (r0["input_snapshot"] or {}).get("统计起") and (r0["definition_ref"] or {}).get("模拟期", {}).get("说法") == "每天 08:00", (st0, dict(r0 or {})))
c, b = 发到生产(wid3, 版3["id"])
assert c in (200, 201, 202), (c, b)       # 发布接口 10-26 起就是 202(异步受理)


def 扫(现在):
    with _事务() as cx:
        return WA.定时扫一遍(cx, 现在, 只看=[wid3])


def 定时():
    return 打("GET", P + f"/workflows/{wid3}/schedule")[1]


def 收掉(rid_, 名):
    """取消要带 If-Match(那一刻的 revision)—— 不带会被拒,而不看返回码的话运行就一直挂着,下一期会被当成「还没跑完」。"""
    等到(rid_, ("waiting_external", "waiting_approval", "running", "failed", "cancelled", "succeeded"))
    # 12-06:读 revision 和发取消之间,Worker 可能刚好把运行推到下一个状态(revision +1)→ 取消被 409 REVISION_CONFLICT 拒,
    # 运行停在 waiting_external 收不掉(整套跑时红过一次)。版本号对不上就重读再发,最多 5 次;别的 409(已经结束)不重试。
    for _ in range(5):
        c_, d_ = 打("GET", P + f"/execution-runs/{rid_}", "U004")
        c_, b_ = 打("POST", P + f"/execution-runs/{rid_}/cancel", "U002", 体={"reason": f"e2e {名}收尾"},
                   头={"Idempotency-Key": str(uuid.uuid4()), "If-Match": str(d_["revision"])})
        if not (c_ == 409 and (b_ or {}).get("code") == "REVISION_CONFLICT"):
            break
        _t.sleep(0.3)
    st_, _ = 等到(rid_, ("cancelled", "failed", "succeeded"))
    ck(f"({名}收尾)那次运行已经收掉(定时开头的流程一两秒就跑完,收尾时多半已经成功)", c_ in (200, 202, 409) and st_ in ("cancelled", "succeeded"), (c_, b_, st_))

ck("查看定时说清生产版是「定时触发器」开头,规则「每天 08:00」来自开始节点",
   定时().get("生产开始方式") == "定时" and 定时().get("开始节点规则") == "每天 08:00", 定时())
c, b = 打("PUT", P + f"/workflows/{wid3}/schedule", 体={"周期": "周", "周几": [2], "开着": True})
ck("**这里带了和开始节点不一样的频率 → 422 SCHEDULE_RULE_ON_START**(频率在开始节点上改)", c == 422 and (b or {}).get("code") == "SCHEDULE_RULE_ON_START", (c, b))
c, b = 打("PUT", P + f"/workflows/{wid3}/schedule", 体={"开着": True})
s0 = (b or {}).get("定时") or {}
ck("只传「开着」就能打开 → 200,频率照开始节点(每天 08:00),以打开的人(U002)的身份,给出下次时刻和统计哪一天",
   c == 200 and s0.get("开着") and s0.get("周期") == "日" and s0.get("说法") == "每天 08:00" and s0.get("以谁的身份") == "U002" and (s0.get("下次") or {}).get("统计起"), (c, b))
到点 = _dt.fromisoformat(s0["下次"]["时刻"]) + _td(minutes=1)
话 = 扫(到点 - _td(minutes=2))
ck("没到点 → 不发起", 话 == [], 话)
话 = 扫(到点)
s1 = 定时()["定时"]
末 = (s1.get("记录") or [{}])[-1]
ck("**到点 → 发起一期**,统计的是前一天", 末.get("结果") == "已发起" and 末.get("运行")
   and 末.get("起") == (到点.date() - _td(days=1)).isoformat(), (话, 末))
r1 = 末.get("运行")
from sqlalchemy import text as _text      # noqa: E402
with _事务() as cx:
    r = cx.execute(_text("select principal, definition_ref, input_snapshot from execution_runs where id=:r"), {"r": r1}).mappings().first()
ck("这次运行跑的是**生产那一版**、发起人是 U002、来源记着「定时」、输入带上了统计起止",
   r and r["principal"] == "U002" and r["definition_ref"].get("version_id") == 版3["id"]
   and r["definition_ref"].get("发起") == "定时" and r["input_snapshot"].get("统计起") == 末.get("起"), dict(r or {}))
ck("**同一期再扫一遍 → 不再发起**(重启、两个 worker 同时扫都只跑一次)", 扫(到点 + _td(minutes=5)) == [], s1.get("最近一期"))
等到(r1, ("succeeded", "failed", "cancelled"))
话 = 扫(到点 + _td(days=5))
记 = 定时()["定时"]["记录"]
末 = 记[-1]
错 = [x for x in 记 if x.get("结果") == "错过"]
ck("**关机错过了四期 → 只发起最近一期,另外四期记成「错过」不补**",
   末.get("结果") == "已发起" and len(错) == 4 and 末.get("起") == (到点.date() + _td(days=4)).isoformat(), (话, 记[-6:]))
等到(末.get("运行"), ("succeeded", "failed", "cancelled"))
# 11-16 三种新频率(台账第六十八条):预览接口给人话说法和接下来 5 次;范围写错 422
c, b = 打("GET", P + "/schedule-preview?" + urllib.parse.urlencode({"周期": "周", "周几": "2,4", "时刻": "08:00"}))
ck("预览:每周三、周五 08:00,接下来 5 次都是周三 / 周五、各统计到前一天",
   c == 200 and (b or {}).get("说法") == "每周三、周五 08:00" and len(b.get("接下来") or []) == 5
   and all(dt.date.fromisoformat(x["时刻"][:10]).weekday() in (2, 4) for x in b["接下来"]), (c, b))
c, b = 打("GET", P + "/schedule-preview?" + urllib.parse.urlencode({"周期": "月", "几号": "31,末"}))
ck("预览:每月 31 号、最后一天", c == 200 and (b or {}).get("说法") == "每月 31 号、最后一天 08:00", (c, b))
c, b = 打("GET", P + "/schedule-preview?" + urllib.parse.urlencode({"周期": "周", "周几": "7"}))
ck("周几写 7 → 422,说清 0 到 6", c == 422 and "0 到 6" in (b or {}).get("message", ""), (c, b))
c, b = 打("PUT", P + f"/workflows/{wid3}/schedule", 体={"开着": False})
ck("关掉之后再到点 → 不发起", c == 200 and 扫(到点 + _td(days=9)) == [], (c, b))
c, b = 打("GET", P + "/schedules")
ck("「定时」页的列表里有它,标着关着、说法「每天 08:00」", any(x["工作流"] == wid3 and x["开着"] is False and x.get("说法") == "每天 08:00" for x in (b or {}).get("items", [])), b)
# 11-21 复审 P1-04(用户拍):定时版发布后把生产改成「用户输入」开头,旧定时不许再按旧频率发起 —— 发布那一步当场停用,扫描再拦一道
c, b = 打("PUT", P + f"/workflows/{wid3}/schedule", 体={"开着": True})
ck("(P1-04 夹具)定时重新打开", c == 200 and ((b or {}).get("定时") or {}).get("开着"), (c, b))
c, d3 = 打("GET", P + f"/workflows/{wid3}")
手动 = json.loads(json.dumps(d3["草稿"]["定义"]))
for n in 手动["nodes"]:
    if n["type"] == "start":   # 手动版不要任何输入:发到生产前那一步「跑通这一版」是空输入跑的,要了必填就跑不通
        n["config"] = {"start_mode": "用户输入", "input_schema": {"type": "object", "properties": {}, "required": []}}
    if n["type"] == "template":   # 拼一句的两项改成常量,不再从输入取
        n["config"]["bindings"] = {"起": {"source": "constant", "value": "手动"}, "止": {"source": "constant", "value": "手动"}}
c, b = 打("PATCH", P + f"/workflows/{wid3}/draft", 体={"定义": 手动}, 头={"If-Match": str(d3["草稿"]["revision"])})
c, 版3b = 打("POST", P + f"/workflows/{wid3}/versions", 体={"变更说明": "e2e 改成手动开头"})
ck("(P1-04 夹具)冻出一版「用户输入」开头", c == 201 and (版3b or {}).get("id"), (c, 版3b))
c, 发 = 发到生产(wid3, 版3b["id"])
ck("发布手动版到生产 → 受理,响应里说清「原来开着的定时已停用」", c in (200, 201, 202) and "定时已停用" in json.dumps(发 or {}, ensure_ascii=False), (c, 发))
s4 = 定时()
ck("定时现在是关着的,「最近几期」里有一条「停用」写了为什么", (s4.get("定时") or {}).get("开着") is False
   and any(x.get("结果") == "停用" and "不是定时开头" in (x.get("为什么") or "") for x in (s4.get("定时") or {}).get("记录") or []), s4.get("定时"))
with _事务() as cx:
    n0 = cx.execute(_text("select count(*) from execution_runs where project_id=:p and definition_ref->>'id'=:w and definition_ref->>'发起'='定时'"), {"p": 项目, "w": wid3}).scalar()
    # 就算有人把 schedule_enabled 直接改回 true(绕过接口),扫描那层也拦:生产版不是定时开头 → 停用,不发起
    cx.execute(_text("update workflow_schedules set schedule_enabled=true where project_id=:p and workflow_id=:w"), {"p": 项目, "w": wid3})
话 = 扫(到点 + _td(days=20))
with _事务() as cx:
    n1 = cx.execute(_text("select count(*) from execution_runs where project_id=:p and definition_ref->>'id'=:w and definition_ref->>'发起'='定时'"), {"p": 项目, "w": wid3}).scalar()
    开 = cx.execute(_text("select schedule_enabled from workflow_schedules where project_id=:p and workflow_id=:w"), {"p": 项目, "w": wid3}).scalar()
ck("**定时被硬开回来、到点扫一遍 → 不发起新运行,扫描把它停回去**(第二道)", n1 == n0 and 开 is False and any("不是定时开头" in x for x in 话), (话, n0, n1, 开))

print("\n▸ ⑫ 账号绑定 + 聊天站发起被接管的工作流(用户 10-24 拍「一对一绑定」「打开时聊天站改走工作流」)")
工号 = "E2E" + uuid.uuid4().hex[:6]
打("DELETE", P + "/staff-bindings/U002", "U001")          # 上一轮挂在半路留下的绑定
c, b = 打("PUT", P + "/staff-bindings/U002", "U002", 体={"澜绣工号": 工号})
ck("编辑者不能绑账号 → 403(绑定 = 决定以谁的身份办事,和管凭证同一档)", c == 403, (c, b))
c, b = 打("POST", P + "/chat-takeovers/call-notes/runs", "U001", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"澜绣工号": 工号, "输入": {"call_id": "TS-001", "customer_id": "C10000"}})
ck("工号没绑定 → 409 NOT_BOUND(不拿服务账号顶替)", c == 409 and (b or {}).get("code") == "NOT_BOUND", (c, b))
c, b = 打("PUT", P + "/staff-bindings/U002", "U001", 体={"澜绣工号": 工号, "备注": "e2e"})
ck("管理员绑定 U002 ↔ 这个工号 → 200", c == 200, (c, b))
c, b = 打("PUT", P + "/staff-bindings/U006", "U001", 体={"澜绣工号": 工号})
ck("**同一个工号再绑给第二个账号 → 409 STAFF_TAKEN**(一对一)",
   c == 409 and (b or {}).get("code") == "STAFF_TAKEN", (c, b))
c, rs0 = 打("GET", P + f"/execution-runs?workflow_id={wid}&limit=1", "U004")
c, b = 打("POST", P + "/chat-takeovers/call-notes/runs", "U001", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"澜绣工号": 工号, "输入": {"call_id": "TS-001"}})
c2, rs1 = 打("GET", P + f"/execution-runs?workflow_id={wid}&limit=1", "U004")
ck("**缺必填项(只给 call_id)→ 422 TAKEOVER_INPUT_MISSING,点名缺 customer_id,而且不建运行**(11-18 夜跑留下 32 条失败运行)",
   c == 422 and (b or {}).get("code") == "TAKEOVER_INPUT_MISSING" and "customer_id" in (b or {}).get("message", "")
   and rs0 == rs1, (c, b))
键 = str(uuid.uuid4())
c, b = 打("POST", P + "/chat-takeovers/call-notes/runs", "U001", 头={"Idempotency-Key": 键},
         体={"澜绣工号": 工号, "输入": {"call_id": "TS-001", "customer_id": "C10000"}})
ck("接管开着 + 已绑定 → 202,带运行号和核对入口", c == 202 and (b or {}).get("resource_id")
   and "/#/wfrun/" in (b or {}).get("核对入口", ""), (c, b))
接管运行 = (b or {}).get("resource_id")
c, r = 打("GET", P + f"/execution-runs/{接管运行}", "U004")
ck("**运行的发起人是绑定的那个人(U002),不是调用方 U001**", (r or {}).get("请求人") == "U002"
   or (r or {}).get("principal") == "U002", {k: (r or {}).get(k) for k in ("请求人", "principal")})
c, b2 = 打("POST", P + "/chat-takeovers/call-notes/runs", "U001", 头={"Idempotency-Key": 键},
          体={"澜绣工号": 工号, "输入": {"call_id": "TS-001", "customer_id": "C10000"}})
ck("同一个幂等键再发一次 → 还是原来那条,不新建", (b2 or {}).get("resource_id") == 接管运行, (c, b2))
c, b = 打("POST", P + "/chat-takeovers/quote/runs", "U001", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"澜绣工号": 工号, "输入": {}})
ck("没被接管的技能 → 409 TAKEOVER_OFF(交给 harness)", c == 409 and (b or {}).get("code") == "TAKEOVER_OFF", (c, b))
收掉(接管运行, "聊天接管")
c, b = 打("DELETE", P + "/staff-bindings/U002", "U001")
ck("解绑 → 200", c == 200, (c, b))
c, d = 打("GET", P + f"/workflows/{wid}")
c, b = 打("PATCH", P + f"/workflows/{wid}", 体={"名称": d["名称"], "聊天接管": False}, 头={"If-Match": str(d["revision"])})
c, tk = 打("GET", P + "/chat-takeovers")
ck("关掉 → 清单里没有它了(交还给 harness)", c == 200 and not [x for x in tk["items"] if x["workflow_id"] == wid], tk)
c, b = 打("POST", P + "/chat-takeovers/call-notes/runs", "U001", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"澜绣工号": 工号, "输入": {"call_id": "TS-001", "customer_id": "C10000"}})
ck("**关掉之后聊天站拿着旧清单来发起 → 409 TAKEOVER_OFF**(开没开由服务端判)",
   c == 409 and (b or {}).get("code") == "TAKEOVER_OFF", (c, b))

print("\n▸ ⑫⅜ 直接回复(用户 10-27 拍「要做,接聊天技能;要呈现出来,不然测试时不好看结果」)")
回复文 = "收到 C10000 的录音 TS-001,整理好请店长核对"


def 插回复(定):
    """开始之后先回一句 —— 放在取转写之前,于是第一次停下(等回执)时这句已经说出去了。"""
    起 = next(n for n in 定["nodes"] if n["type"] == "start")
    e = next(x for x in 定["edges"] if x["source"] == 起["id"] and x["port"] == "success")
    定["nodes"].append({"id": "say", "type": "answer", "name": "先回一句", "layout": {"x": 200, "y": 300},
                       "config": {"template": "收到 {{客户}} 的录音 {{录音}},整理好请店长核对",
                                  "bindings": {"客户": {"source": "input", "pointer": "/customer_id"},
                                               "录音": {"source": "input", "pointer": "/call_id"}}}})
    定["edges"].append({"source": "say", "target": e["target"], "port": "success"})
    e["target"] = "say"


wid3, _ = 建图("e2e 直接回复", 插回复)
c, r = 发起(wid3, {"call_id": "TS-001", "customer_id": "C10000"})
试跑 = (r or {}).get("resource_id")
st, d = 等到(试跑, {"waiting_external"})
ck("停在取转写等回执时,「先回一句」已经说了,运行详情的「回复们」就是手写期望那一句(有原文授权)",
   st == "waiting_external" and [x["文本"] for x in d.get("回复们") or []] == [回复文], (st, (d or {}).get("回复们")))
c, d2 = 打("GET", P + f"/execution-runs/{试跑}", "U002")
ck("没有原文授权(U002):只看得到「有一句、多长」,看不到文字",
   [(x["文本"], x["长度"]) for x in (d2 or {}).get("回复们") or []] == [(None, len(回复文))], (d2 or {}).get("回复们"))
c, v3 = 打("POST", P + f"/workflows/{wid3}/versions", 体={"变更说明": "e2e:直接回复"})
发到生产(wid3, v3["id"])
# DF-01 欠债(11-05):工具父行 tool_definitions 的 adapter 能在工具目录里改,而 worker 运行时按它定走哪个执行通道 ——
# 改了之后,之前那次跑通不算(依赖指纹);改回原样 → 又算。比的是内容,不是「改没改过」
def _够3():
    return ((打("GET", P + f"/workflows/{wid3}/versions/{v3['id']}", "U001")[1] or {}).get("验证记录") or {}).get("够发生产")
sys.path.insert(0, os.path.join(根, "services", "api", "app"))
from sqlalchemy import text as _t3
from db import 事务 as _事务3
_前3 = _够3()
with _事务3() as _c:
    _td, _原ad = _c.execute(_t3("""select td.id, td.adapter from tool_versions tv join tool_definitions td
                                    on td.project_id=tv.project_id and td.id=tv.tool_definition_id
                                 where tv.project_id=:p and td.name='取转写' order by tv.version_no desc limit 1"""), {"p": 项目}).first()
    _c.execute(_t3("update tool_definitions set adapter = coalesce(adapter, '') || '-e2e' where project_id=:p and id=:i"), {"p": 项目, "i": _td})
try:
    _改后3 = _够3()
finally:
    with _事务3() as _c:
        _c.execute(_t3("update tool_definitions set adapter=:a where project_id=:p and id=:i"), {"a": _原ad, "p": 项目, "i": _td})
_回后3 = _够3()
ck("**跑通之后把它用的业务动作(取转写)的执行通道改了 → 那次跑通不算(够发生产 → 否);改回原样 → 又算**",
   (_前3, _改后3, _回后3) == (True, False, True), (_前3, _改后3, _回后3))
c, d3 = 打("GET", P + f"/workflows/{wid3}")
c, b = 打("PATCH", P + f"/workflows/{wid3}", 体={"名称": d3["名称"], "聊天接管": True}, 头={"If-Match": str(d3["revision"])})
工号3 = "E2E" + uuid.uuid4().hex[:6]
打("DELETE", P + "/staff-bindings/U002", "U001")
打("PUT", P + "/staff-bindings/U002", "U001", 体={"澜绣工号": 工号3, "备注": "e2e 直接回复"})
c, b = 打("POST", P + "/chat-takeovers/call-notes/runs", "U001", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"澜绣工号": 工号3, "输入": {"call_id": "TS-001", "customer_id": "C10000"}})
聊跑 = (b or {}).get("resource_id")
等到(聊跑, {"waiting_external"})
from urllib.parse import quote as _q
c, rp = 打("GET", P + f"/chat-takeovers/runs/{聊跑}/replies?{_q('澜绣工号')}={工号3}", "U001")
ck("聊天站按运行号取回复:就是那一句,并说清现在停着(还没跑完、不是在等人工核对)",
   c == 200 and rp["回复们"] == [回复文] and rp["是终态吗"] is False and rp["在等人工核对"] is False, (c, rp))
c, rp = 打("GET", P + f"/chat-takeovers/runs/{聊跑}/replies?{_q('澜绣工号')}={_q('E2E-别人')}", "U001")
ck("**别的工号拿这个运行号来取 → 404**(服务账号能调,不等于谁报个号都能读)", c == 404, (c, rp))
c, rp = 打("GET", P + f"/chat-takeovers/runs/{试跑}/replies?{_q('澜绣工号')}={工号3}", "U001")
ck("不是从聊天发起的运行(管理后台试运行)→ 404", c == 404, (c, rp))
收掉(试跑, "直接回复试跑")
收掉(聊跑, "直接回复聊天发起")
打("DELETE", P + "/staff-bindings/U002", "U001")
c, d3 = 打("GET", P + f"/workflows/{wid3}")
打("PATCH", P + f"/workflows/{wid3}", 体={"名称": d3["名称"], "聊天接管": False}, 头={"If-Match": str(d3["revision"])})

print("\n▸ ⑫½ 连接测试跑法(10-26,方案 §8.1):模型真调、取转写真读,**写跟进不发给澜绣**,只记会写什么")
wct, _ = 建图("e2e 连接测试")
c, r = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"workflow_id": wct, "输入": {"call_id": "TS-001", "customer_id": "C10001"}, "跑法": "连接测试"})
rct = (r or {}).get("resource_id")
ck("连接测试 → 202 排队", c == 202 and rct, (c, r))
c, b = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"workflow_id": wct, "输入": {}, "跑法": "随便写的"})
ck("跑法写错 → 422(不认的跑法不能悄悄当成「正常」真写)", c == 422 and (b or {}).get("code") == "VALIDATION", (c, b))
等到(rct, ("waiting_external",))
取 = [x for x in 单(rct) if x["工具"] == "取转写"]
ck("只读的取转写照常交给澜绣(连接测试也真读)", len(取) == 1, 单(rct))
打("POST", P + f"/bridge-calls/{取[0]['id']}/ack", "U004",
  体={"结果": "已执行", "输出": {"text": "我想做一件宋制褙子,下个月婚礼穿", "call_id": "TS-001", "customer_id": "C10001"}})
等到(rct, ("waiting_approval",))
决定(待办(rct)[0]["id"], "approved")
st, 详 = 等到(rct, ("succeeded", "failed", "incomplete", "waiting_external"))
写 = [x for s_ in ("待执行", "已执行", "执行失败") for x in 单(rct, s_) if x["工具"] == "写跟进"]
ck("**核对通过后流程跑完,而写跟进一张桥请求都没有**(没发给澜绣)", st == "succeeded" and not 写, (st, 写))
c, 详 = 打("GET", P + f"/execution-runs/{rct}", "U004")
写步 = [s_ for s_ in 详.get("步骤", []) if (s_.get("输出") or {}).get("未执行")]
ck("写跟进那一步的输出记着「本来会写什么」:动作名 + 参数,并标着未执行",
   写步 and (写步[0]["输出"].get("本来会写") or {}).get("业务动作") == "写跟进"
   and (写步[0]["输出"].get("本来会写") or {}).get("参数"), [s_.get("输出") for s_ in 写步])
ck("业务结果标着「连接测试」,并写明几处写入没发给澜绣(不让「已完成」被读成「已经写进去了」)",
   (详.get("业务结果") or {}).get("跑法") == "连接测试" and "1 处写入没有发给澜绣" in (详.get("业务结果") or {}).get("说明", "")
   and 详.get("跑法") == "连接测试", 详.get("业务结果"))

print("\n▸ ⑫¾ 样例预览 / 集成验证(10-26,方案 §8.1;用户拍「照你的建议走」+ 集成验证只许写 IT- 测试客户)")
# 样例预览:用上面「连接测试」那条刚跑通的流程 —— 它每一步都有成功的输出可当样例
c, r = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"workflow_id": wct, "输入": {"call_id": "TS-002", "customer_id": "C10002"}, "跑法": "样例预览"})
rsp = (r or {}).get("resource_id")
st, 详 = 等到(rsp, ("succeeded", "failed", "waiting_external", "waiting_approval"))
ck("**样例预览一路跑完**:模型 / 取转写 / 人工核对 / 写跟进都用上次的输出,不停下来等人",
   st == "succeeded", (st, (详 or {}).get("停止原因")))
桥 = [x for s_ in ("待执行", "已执行", "执行失败") for x in 单(rsp, s_)]
ck("**样例预览一张桥请求都没有**(没读也没写澜绣)", not 桥, 桥)
ck("样例预览不产生核对待办", 待办(rsp) == [], 待办(rsp))
c, 详 = 打("GET", P + f"/execution-runs/{rsp}", "U004")
ck("运行详情写明这是样例预览、什么都没写", "样例预览" in json.dumps((详 or {}).get("业务结果") or {}, ensure_ascii=False)
   and (详 or {}).get("跑法") == "样例预览", ((详 or {}).get("跑法"), (详 or {}).get("业务结果")))
wns, _ = 建图("e2e 没样例")
c, r = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"workflow_id": wns, "输入": {"call_id": "TS-002", "customer_id": "C10002"}, "跑法": "样例预览"})
st, 详 = 等到((r or {}).get("resource_id"), ("succeeded", "failed"))
ck("**从没跑过的流程用样例预览 → 停在第一个没样例的步骤,说清原因**(不编结果)",
   st == "failed" and "NO_SAMPLE_OUTPUT" in json.dumps(详, ensure_ascii=False), (st, (详 or {}).get("停止原因")))


def 集成验证到写跟进(客户):
    c, r = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
             体={"workflow_id": wct, "输入": {"call_id": "TS-001", "customer_id": 客户}, "跑法": "集成验证"})
    rid_ = (r or {}).get("resource_id")
    等到(rid_, ("waiting_external",))
    读 = [x for x in 单(rid_) if x["工具"] == "取转写"]
    ck(f"集成验证({客户}):只读的取转写照常交给澜绣、单上标着「集成验证」",
       len(读) == 1 and 读[0].get("跑法") == "集成验证", 读)
    打("POST", P + f"/bridge-calls/{读[0]['id']}/ack", "U004",
      体={"结果": "已执行", "输出": {"text": "我想做一件宋制褙子,下个月婚礼穿", "call_id": "TS-001", "customer_id": 客户}})
    等到(rid_, ("waiting_approval",))
    决定(待办(rid_)[0]["id"], "approved")
    return rid_, 等到(rid_, ("succeeded", "failed", "waiting_external"))


rx, (st, 详) = 集成验证到写跟进("C10001")
写 = [x for s_ in ("待执行", "已执行", "执行失败") for x in 单(rx, s_) if x["工具"] == "写跟进"]
ck("**集成验证写真实客户 C10001 → 这一步失败、一张写跟进都没发给澜绣**",
   st == "failed" and not 写 and "INTEGRATION_TARGET_NOT_TEST" in json.dumps(详, ensure_ascii=False),
   (st, 写, (详 or {}).get("停止原因")))
rt, (st, 详) = 集成验证到写跟进("IT-SH001-01")
写 = [x for x in 单(rt) if x["工具"] == "写跟进"]
ck("**集成验证写测试客户 IT-SH001-01 → 写跟进真的交给澜绣,单上标着「集成验证」**(澜绣执行前还会再核一次)",
   st == "waiting_external" and len(写) == 1 and 写[0].get("跑法") == "集成验证", (st, 写))
收掉(rt, "集成验证")

print("\n▸ ⑬ 录音加回电(用户 10-24 拍「两个都要:先写跟进,有意向再派回电」;负责人和时间由核对人填)")
def 走到核对(wid_, 客户="C10001"):
    c, r = 发起(wid_, {"call_id": "TS-001", "customer_id": 客户}); rid_ = r["resource_id"]
    等到(rid_, ("waiting_external",))
    打("POST", P + f"/bridge-calls/{单(rid_)[0]['id']}/ack", "U004",
      体={"结果": "已执行", "输出": {"text": "我想做一件宋制褙子,下个月婚礼穿", "call_id": "TS-001", "customer_id": 客户}})
    等到(rid_, ("waiting_approval",))
    return rid_
def 写完跟进(rid_):
    等到(rid_, ("waiting_external",))
    s_ = [x for x in 单(rid_) if x["工具"] == "写跟进"]
    打("POST", P + f"/bridge-calls/{s_[0]['id']}/ack", "U004",
      体={"结果": "已执行", "输出": {"跟进号": "FU-E2E-CB", "是新写的": True, "结果": "已写跟进 FU-E2E-CB"}})
wcb, _ = 建图("e2e 录音回电")
c, v = 打("POST", P + f"/workflows/{wcb}/validate")
ck("加了回电分支的模板,补上模型后校验通过", v.get("通过") is True, v)
rcb = 走到核对(wcb)
c, det = 打("GET", P + f"/human-requests/{待办(rcb)[0]['id']}", "U006")
ck("核对材料里有 AI 判断的类别,可改字段里有回电负责人 / 回电截止",
   (det.get("核对材料") or {}).get("类别") in ("明确需求", "考虑中", "无明确需求", "信息不足")
   and {"回电负责人", "回电截止"} <= set(det.get("允许编辑的字段") or []), (det.get("核对材料"), det.get("允许编辑的字段")))
决定(待办(rcb)[0]["id"], "approved", edits={"定稿": "顾客要宋制褙子,下月婚礼", "回电负责人": "60000003",
                                          "回电截止": "2026-12-31 10:00"})
写完跟进(rcb)
st, _ = 等到(rcb, ("waiting_external", "failed", "succeeded"))
派 = [x for x in 单(rcb) if x["工具"] == "assign_task"]
ck("**有意向 + 填了负责人和截止 → 写完跟进再派「电话回电」**,负责人 / 截止 / 客户号都是核对人填的和发起时的",
   st == "waiting_external" and 派 and 派[0]["参数"].get("type") == "电话回电"
   and 派[0]["参数"].get("assignee") == "60000003" and 派[0]["参数"].get("end") == "2026-12-31 10:00"
   and 派[0]["参数"].get("ref_id") == "C10001" and 派[0]["参数"].get("note") == "顾客要宋制褙子,下月婚礼",
   (st, 派 and 派[0]["参数"]))
打("POST", P + f"/bridge-calls/{派[0]['id']}/ack", "U004", 体={"结果": "已执行", "输出": {"数据": {"ok": True}, "结果": "已派"}}) if 派 else None
st, rr = 等到(rcb, ("succeeded", "failed", "incomplete"))
ck("派完 → 成功,输出说「派了电话回电」", st == "succeeded" and "派了电话回电" in json.dumps((rr or {}).get("输出"), ensure_ascii=False),
   (st, (rr or {}).get("输出")))
rcb2 = 走到核对(wcb)
决定(待办(rcb2)[0]["id"], "approved", edits={"回电负责人": "60000003"})
写完跟进(rcb2)
st, rr = 等到(rcb2, ("succeeded", "failed", "incomplete", "waiting_external"))
ck("**只填了负责人、没填截止 → 不派**,输出说明为什么",
   st == "succeeded" and not [x for s_ in ("待执行", "已执行") for x in 单(rcb2, s_) if x["工具"] == "assign_task"]
   and "没填回电截止" in json.dumps((rr or {}).get("输出"), ensure_ascii=False), (st, (rr or {}).get("输出")))
def 先列(类):
    # mock 模型总是挑第一个可选的类别 —— 把要验的那一类挪到最前面(10-27 有意向吗改成问题分类器)
    def 改(d):
        for n in d["nodes"]:
            if n["id"] == "intent":
                cs = n["config"]["classes"]
                n["config"]["classes"] = [c for c in cs if c["key"] == 类] + [c for c in cs if c["key"] != 类]
    return 改
wcb3, _ = 建图("e2e 录音回电·没意向", 先列("没意向"))
rcb3 = 走到核对(wcb3)
决定(待办(rcb3)[0]["id"], "approved", edits={"回电负责人": "60000003", "回电截止": "2026-12-31 10:00"})
写完跟进(rcb3)
st, rr = 等到(rcb3, ("succeeded", "failed", "incomplete", "waiting_external"))
ck("**分类器判「没意向」→ 填了负责人和截止也不派**(不是有人填了就派)",
   st == "succeeded" and not [x for s_ in ("待执行", "已执行") for x in 单(rcb3, s_) if x["工具"] == "assign_task"]
   and "不派回电" in json.dumps((rr or {}).get("输出"), ensure_ascii=False), (st, (rr or {}).get("输出")))

print("\n▸ ⑬½ 说不清 → 交人(用户 10-27 拍):人来定要不要派、派给谁")
wcb4, _ = 建图("e2e 录音回电·说不清", 先列("说不清"))
rcb4 = 走到核对(wcb4)
决定(待办(rcb4)[0]["id"], "approved", edits={"定稿": "顾客问了一句就挂了"})     # 核对时没填负责人 —— 说不清那条路不看它
写完跟进(rcb4)
st, _ = 等到(rcb4, ("waiting_approval", "failed", "succeeded"))
问 = 待办(rcb4)
c, det = 打("GET", P + f"/human-requests/{问[0]['id']}", "U006") if 问 else (0, {})
ck("**分类器判「说不清」→ 停在第二个待办「人来定要不要回电」**,能填回电负责人 / 截止",
   st == "waiting_approval" and 问 and {"回电负责人", "回电截止"} <= set(det.get("允许编辑的字段") or []),
   (st, det.get("允许编辑的字段")))
if 问:
    决定(问[0]["id"], "approved", edits={"回电负责人": "60000007", "回电截止": "2026-12-30 15:00"})
st, _ = 等到(rcb4, ("waiting_external", "failed", "succeeded"))
派 = [x for x in 单(rcb4) if x["工具"] == "assign_task"]
ck("**人定了要派 → 派电话回电,负责人 / 截止是交人那一步填的**(不是核对那一步的)",
   st == "waiting_external" and 派 and 派[0]["参数"].get("assignee") == "60000007"
   and 派[0]["参数"].get("end") == "2026-12-30 15:00" and 派[0]["参数"].get("note") == "顾客问了一句就挂了",
   (st, 派 and 派[0]["参数"]))
if 派:
    打("POST", P + f"/bridge-calls/{派[0]['id']}/ack", "U004", 体={"结果": "已执行", "输出": {"数据": {"ok": True}, "结果": "已派"}})
st, rr = 等到(rcb4, ("succeeded", "failed", "incomplete"))
ck("派完 → 成功", st == "succeeded" and "派了电话回电" in json.dumps((rr or {}).get("输出"), ensure_ascii=False), (st, (rr or {}).get("输出")))
rcb5 = 走到核对(wcb4)
决定(待办(rcb5)[0]["id"], "approved", edits={"定稿": "说不清"})
写完跟进(rcb5)
等到(rcb5, ("waiting_approval",))
决定(待办(rcb5)[0]["id"], "rejected", reason="听了录音,没意向")
st, rr = 等到(rcb5, ("succeeded", "failed", "incomplete", "waiting_external"))
ck("**人定了不派(退回)→ 只写跟进、不派**",
   st == "succeeded" and not [x for s_ in ("待执行", "已执行") for x in 单(rcb5, s_) if x["工具"] == "assign_task"],
   (st, (rr or {}).get("输出")))

print("\n▸ ⑦ 没经过核对就写跟进 → 拒")
def 绕过核对(d):
    d["nodes"] = [n for n in d["nodes"] if n["id"] not in ("review", "decide", "rejected", "merge",
                                                         # 10-24 加的回电那一串也引用核对结果,一起删
                                                         "intent", "who", "when", "callback", "cb_done",
                                                         "ask", "asked", "who2", "callback2",   # 10-27 说不清交人那一串
                                                         "no_intent", "no_who", "no_when")]
    for n in d["nodes"]:
        if n["id"] == "save":
            n["config"]["bindings"]["内容"] = {"source": "node", "node_id": "extract", "pointer": "/跟进草稿"}
        if n["id"] == "finish":
            n["config"]["bindings"] = {"结果": {"source": "node", "node_id": "save", "pointer": "/结果"}}
    d["edges"] = [{"source": a, "target": b, "port": "success"} for a, b in
                  (("start", "fetch"), ("fetch", "extract"), ("extract", "save"), ("save", "finish"))]
wid3, _ = 建图("e2e 绕过核对", 绕过核对)
c, b = 打("POST", P + f"/workflows/{wid3}/validate")
ck("(这张图校验是能过的 —— 所以拦截必须落在执行那一侧)", c == 200 and b.get("通过"), b)
c, r = 发起(wid3, {"call_id": "TS-003", "customer_id": "C10003"})
rid3 = r["resource_id"]
等到(rid3, ("waiting_external",))
打("POST", P + f"/bridge-calls/{单(rid3)[0]['id']}/ack", "U004",
  体={"结果": "已执行", "输出": {"text": "随便一段", "call_id": "TS-003"}})
st, r = 等到(rid3, ("failed", "succeeded", "waiting_external"))
c, r = 打("GET", P + f"/execution-runs/{rid3}", "U004")
ck("运行失败,原因 WRITE_NEEDS_REVIEW", st == "failed" and "WRITE_NEEDS_REVIEW" in json.dumps(r, ensure_ascii=False),
   (st, str(r)[:300]))
ck("**桥上没有写跟进的单**", not [x for s in ("待执行", "已执行") for x in 单(rid3, s) if x["工具"] == "写跟进"])

print()
if 挂:
    print(f"❌ {len(挂)} 条不过(验了 {len(过) + len(挂)} 条):{挂}")
    sys.exit(1)
print(f"✅ 音频整理全流程:取转写 → 提取 → 人工核对 → 写跟进,挂起 / 恢复 / 退回 / 绕过核对都对(验了 {len(过)} 条)")
