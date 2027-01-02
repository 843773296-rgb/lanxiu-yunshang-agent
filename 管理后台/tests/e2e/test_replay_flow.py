#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""场景回放 · 端到端(12-04,复审 V3 第 5.7 条;用户 12-03 / 12-04 拍,台账一百零九)。

真服务 + 真 Worker + 真库,模型是 mock(不花钱)。澜绣那一侧由测试扮演(只在造源运行时回执;**回放时一张桥请求都不该出现**)。

  ① 造一条「音频整理」流程并发到生产 —— 上生产前跑通的那一次就是源运行(取转写回执 → 人工核对批准并改定稿 → 写跟进回执)
  ② 发起回放 → 202;马上再发一次 → 409 REPLAY_RUNNING(别叠着花钱)
  ③ 回放跑完:一张桥请求都没有(读没发给澜绣、写没发)、一条人工待办都没有;取转写那一步的输出 = 源运行当时的返回;
     人工核对照当时的决定走(批准、定稿是当时人改的那一版);写跟进只演练,写的内容 = 当时的定稿
  ④ 比较:两边文字一字不差 → 一致;源运行的数字改一个 → 有出入(原因里点名数字);只改措辞 → 没法比(等判官);
     判官跑一遍(演示模型,不算数)→ 仍是没法比、不再等判官 —— **判官没把握不并进一致**
  ⑤ 源运行当时取数的参数和现在不一样 → 有出入(REPLAY_READ_ARGS_CHANGED);源运行没有这个工具的取数记录 → 没法比(SNAPSHOT_MISSING)
  ⑥ 回放运行不算「这一版跑通过」;没有「运行编排测试」的人发起 → 403

⚠️ 前提 `make dev`。源运行是 mock 模型跑的,这里把它**当成真模型跑的**(改 execution_mode、把输出里的演示字样换掉)——
   「演示模型跑的不算样本」这条筛选本身在 ① 里先验一次(没改之前能回放的是 0 条)。
"""
import json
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
sys.path.insert(0, os.path.join(根, "services", "api", "app"))
过, 挂 = [], []
终态 = ("succeeded", "failed", "incomplete", "cancelled")
定稿 = "e2e 回放:客户想做宋制褙子,预算三千,约周六到店"


def ck(名, 真, 补=""):
    print(f"  {'✅' if 真 else '❌'} {名}{('  ' + str(补)[:400]) if 补 and not 真 else ''}")
    (过 if 真 else 挂).append(名)


def _确认环境(地址, 环境):
    code, data = 打("GET", P + 地址, "U001")
    assert code == 200
    item = data["各环境"][环境]
    return {"环境revision": 0 if item["revision"] is None else item["revision"], "绑定id": item.get("绑定id")}


def 打(方法, 路, 谁="U002", 体=None, 头=None):
    req = urllib.request.Request(基址 + urllib.parse.quote(路, safe="/?&=:%"), method=方法,
                                 data=json.dumps(体, ensure_ascii=False).encode() if 体 is not None else None)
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
    except Exception as e:
        print(f"     连不上 {基址}:{e} —— 先 `make dev`")
        sys.exit(1)


def 跑worker():
    subprocess.run([PY, os.path.join(根, "workers", "worker.py"), "--一轮"], capture_output=True, text=True, timeout=180, cwd=根)


def 等到(rid, 想要, 最多=10):
    for _ in range(最多):
        c, r = 打("GET", P + f"/execution-runs/{rid}", "U004")
        st = (r or {}).get("执行状态")
        if st in 想要:
            return st
        跑worker()
    return (打("GET", P + f"/execution-runs/{rid}", "U004")[1] or {}).get("执行状态")


def 单(rid, 状态="待执行"):
    c, b = 打("GET", P + f"/bridge-calls?{urllib.parse.quote('状态')}={urllib.parse.quote(状态)}&execution_run_id={rid}", "U004")
    return (b or {}).get("items") or []


def 待办(rid):
    c, b = 打("GET", P + "/human-requests?status=pending&limit=200", "U006")
    return [x for x in (b or {}).get("items") or [] if x.get("execution_run_id") == rid]


from sqlalchemy import text            # noqa: E402
from db import 事务, 连接 as 库连        # noqa: E402


def 库(sql, **参):
    with 库连() as c:
        return [dict(x) for x in c.execute(text(sql), dict(参, p=项目)).mappings()]


def 改库(sql, **参):
    with 事务() as c:
        return c.execute(text(sql), dict(参, p=项目)).rowcount


def 回放那一场(wid):
    c, d = 打("GET", P + f"/replays?工作流id={wid}")
    return c, next((x for x in (d or {}).get("场景们") or [] if x.get("工作流id") == wid), None), d


def 发起回放(wid, 谁="U002"):
    return 打("POST", P + "/replays", 谁, 体={"场景": "商机", "条数": 1, "工作流id": wid})


def 跑完这一批(回):
    rid = 回["运行们"][0]["回放运行"]
    return rid, 等到(rid, 终态)


subprocess.run([PY, os.path.join(根, "tools", "seed_bridge_tools.py"), "--项目", 项目], capture_output=True, text=True, timeout=120, cwd=根, check=True)

print("▸ ⓪ 比较口径(纯函数,不碰库):长文本判官只看前一段的,不许算一致")
import replay_flow as _F  # noqa: E402
_头 = "同一段开头。" * 1400     # 8400 字,超过判官字数上限
_成 = {"status": "succeeded"}
_尾反 = [("总结", _头 + "结论:可以发货", _头 + "结论:禁止发货")]
_r = _F.判一条(_成, [], _尾反, {"总结": (True, "意思一样")})
ck("两段超长、只有结尾相反、判官说一致 → 结论是「没法比」,原因写明只比了前多少字",
   len(_头) > _F.判官字数上限 and _r["结论"] == _F.没法比 and str(_F.判官字数上限) in " ".join(_r["原因"]), _r)
ck("对照:不超长的两段、判官说一致 → 「一致」;超长但两段一字不差 → 「一致」(没问判官,也不用问)",
   _F.判一条(_成, [], [("总结", "可以发货,周六到店", "周六到店,可以发货")], {"总结": (True, "一样")})["结论"] == _F.一致
   and _F.判一条(_成, [], [("总结", _头, _头)], {})["结论"] == _F.一致)
ck("对照:超长且判官说意思变了 → 照旧「有出入」(不被「没法比」盖掉)",
   _F.判一条(_成, [], _尾反, {"总结": (False, "结论相反")})["结论"] == _F.有出入)

print("▸ ① 造流程、跑通一次(源运行)、发到生产")
c, w = 打("POST", P + "/workflows", 体={"名称": f"e2e 回放 {uuid.uuid4().hex[:6]}", "模板": "音频整理"})
assert c == 201, (c, w)
wid = w["id"]
c, d = 打("GET", P + f"/workflows/{wid}")
定义 = d["草稿"]["定义"]
for n in 定义["nodes"]:
    if n["type"] in ("llm", "classifier"):
        n["config"]["connection_version_id"] = "cv_mock_" + 项目
c, b = 打("PATCH", P + f"/workflows/{wid}/draft", 体={"定义": 定义}, 头={"If-Match": str(d["草稿"]["revision"])})
assert c == 200, (c, b)
c, v = 打("POST", P + f"/workflows/{wid}/versions", 体={"变更说明": "e2e 回放"})
assert c in (200, 201), (c, v)
vid = v["id"]
c, r = 打("POST", P + "/execution-runs", 头={"Idempotency-Key": str(uuid.uuid4())},
         体={"workflow_id": wid, "workflow_version_id": vid, "输入": {"call_id": "TS-001", "customer_id": "C10001"}})
源 = (r or {}).get("resource_id")
转写 = {"text": "顾客想做一套宋制褙子,预算三千。", "call_id": "TS-001", "customer_id": "C10001"}
for _ in range(8):
    st = 等到(源, ("waiting_external", "waiting_approval") + 终态)
    if st in 终态:
        break
    if st == "waiting_approval":
        for h in 待办(源):
            _, dd = 打("GET", P + f"/human-requests/{h['id']}", "U006")
            打("POST", P + f"/human-requests/{h['id']}/decisions", "U006", 头={"Idempotency-Key": str(uuid.uuid4())},
              体={"decision": "approved", "request_revision": dd["请求"]["revision"], "edits": {"定稿": 定稿}})
    for x in 单(源):
        输出 = 转写 if x["工具"] == "取转写" else {"跟进号": "FU-E2E-RPL", "customer_id": "C10001", "是新写的": True, "结果": "已写跟进 FU-E2E-RPL"}
        打("POST", P + f"/bridge-calls/{x['id']}/ack", "U004", 体={"结果": "已执行", "输出": 输出})
ck("源运行跑成功了", 等到(源, 终态) == "succeeded")
c, 场, _ = 回放那一场(wid)
ck("演示模型跑的源运行不算样本:能回放 0 条,而且说了为什么不能回放", c == 200 and 场 and 场["能回放"] == 0 and 场["不能回放的原因"], (c, 场))
c, b = 发起回放(wid)
ck("没发到生产就发起 → 409 REPLAY_NO_PRODUCTION", c == 409 and (b or {}).get("code") == "REPLAY_NO_PRODUCTION", (c, b))
# 当成真模型跑的(同 test_audio_flow.当成真模型跑的),再发生产
改库("update execution_runs set execution_mode='live' where project_id=:p and id=:i", i=源)
发 = lambda: 打("POST", P + f"/workflows/{wid}/releases", "U001", 体={"版本id": vid, "环境": "production", **_确认环境(f"/workflows/{wid}/releases", "production")}, 头={"Idempotency-Key": str(uuid.uuid4())})
c, b = 发()
if c == 422:
    打("POST", P + f"/releases/{(b.get('field_errors') or {}).get('清单id')}/reviews", "U001", 体={"结论": "通过"})
    c, b = 发()
assert c == 202, (c, b)
c, 场, _ = 回放那一场(wid)
ck("发了生产、但源运行的输出里还带演示字样 → 仍不算样本(能回放 0)", 场 and 场["能回放"] == 0, 场)
c, b = 发起回放(wid)
ck("没有样本就发起 → 409 REPLAY_NO_SAMPLE", c == 409 and (b or {}).get("code") == "REPLAY_NO_SAMPLE", (c, b))
改库("update run_steps set output_ref=replace(output_ref, '[mock', '[演示') where project_id=:p and execution_run_id=:i", i=源)
c, 场, 全 = 回放那一场(wid)
ck("源运行算样本了:能回放 1 条,还没回放过", 场 and 场["能回放"] == 1 and 场["批"] is None and not 场["不能回放的原因"], 场)
# 12-05:一个场景有几条发到生产的流程时,每条各一行(不点名也看得见这一条;以前只列第一条,另一条在页面上发起不了)
_c, _不点名 = 打("GET", P + "/replays")
_商机行 = [x.get("工作流id") for x in (_不点名 or {}).get("场景们") or [] if x.get("场景") == "商机"]
ck("不点名取:这条发到生产的流程自己有一行,同一场景的行不重复", _c == 200 and wid in _商机行 and len(_商机行) == len(set(_商机行)), (_c, _商机行))
ck("页面说明写了数字逐个对账、自由文字常显示有出入", "逐个对账" in ((_不点名 or {}).get("note") or ""), (_不点名 or {}).get("note"))
ck("页面说明写了三样都对上才算一致、模型真调、一致不说明当时做对了", all(k in (全.get("note") or "") for k in ("三样都对上", "花钱", "不说明当时做对了")), 全.get("note"))

print("\n▸ ② 发起回放")
c, b = 发起回放(wid, "U003")
ck("只读角色(没有「运行编排测试」)发起 → 403", c == 403, (c, b))
c, b = 打("POST", P + "/replays", 体={"场景": "不存在的场景"})
ck("场景不对 → 422", c == 422, (c, b))
c, 回 = 发起回放(wid)
ck("发起 → 202,1 条,回放的是生产那一版", c == 202 and 回.get("条数") == 1 and 回["运行们"][0]["源运行"] == 源, (c, 回))

print("\n▸ ③ 回放跑完:不取数、不写、不等人")
新, st = 跑完这一批(回)
ck("回放运行成功", st == "succeeded", st)
# 「上一批没跑完」:常驻 worker 几秒就跑完一条演示模型的回放,靠抢时间撞不上 —— 把这次回放改回「在跑」再发,验完改回去
改库("update execution_runs set status='running' where project_id=:p and id=:i", i=新)
c, b = 发起回放(wid)
改库("update execution_runs set status='succeeded' where project_id=:p and id=:i", i=新)
ck("上一批没跑完再发 → 409 REPLAY_RUNNING", c == 409 and (b or {}).get("code") == "REPLAY_RUNNING", (c, b))
ck("**一张桥请求都没有**(读没发给澜绣、写也没发)", not 库("select 1 from bridge_calls where project_id=:p and execution_run_id=:i", i=新))
ck("**一条人工待办都没有**(照当时的决定走,没停下等人)", not 库("select 1 from human_requests where project_id=:p and execution_run_id=:i", i=新))
# 回放这一次也是演示模型跑的:输出里的演示字样同样换掉 —— 下面要把它的文字抄给源运行造「一字不差」,带着演示字样抄过去源运行就不算样本了
改库("update run_steps set output_ref=replace(output_ref, '[mock', '[演示') where project_id=:p and execution_run_id=:i", i=新)
步 = {x["node_id"]: x for x in 库("select node_id, kind, status, branch_key, input_ref, output_ref from run_steps where project_id=:p and execution_run_id=:i and status='succeeded'", i=新)}
读 = lambda 种: [json.loads(x["output_ref"] or "{}") for x in 步.values() if x["kind"] == 种]
取 = next((json.loads(x["output_ref"]) for x in 步.values() if x["kind"] == "tool" and "未执行" not in (x["output_ref"] or "")), {})
ck("取转写那一步的输出 = 源运行当时的返回(快照)", 取.get("text") == 转写["text"], 取)
人 = (读("human") or [{}])[0]
ck("人工核对照当时的决定走:批准、定稿是当时人改的那一版", 人.get("决定") == "approve" and 人.get("定稿") == 定稿, 人)
写 = next((x for x in 步.values() if x["kind"] == "tool" and "未执行" in (x["output_ref"] or "")), None)
ck("写跟进只演练(未执行),要写的内容 = 当时的定稿", bool(写) and 定稿 in (写["input_ref"] or ""), 写)
事 = {x["event_type"] for x in 库("select event_type from run_events where project_id=:p and execution_run_id=:i", i=新)}
ck("事件里记了「用的是当时的返回」「照当时的决定走」", {"node.replay_snapshot", "node.replay_decision"} <= 事, sorted(事))

print("\n▸ ④ 比较:一致 / 有出入 / 没法比")
模 = [x for x in 步.values() if x["kind"] in ("llm", "classifier", "extractor")]
ck("这条流程有模型写字的步骤(否则下面比文字是空验)", bool(模), sorted(步))
# 把源运行模型步骤的输出改成和回放一字不差 → 一致
for x in 模:
    改库("update run_steps set output_ref=:o where project_id=:p and execution_run_id=:i and node_id=:n and status='succeeded'", o=x["output_ref"], i=源, n=x["node_id"])
c, 场, _ = 回放那一场(wid)
条 = ((场 or {}).get("批") or {}).get("条们") or [{}]
ck("两边动作一样、文字一字不差 → 一致(汇总 一致 1)", 条[0].get("结论") == "一致" and 场["批"]["汇总"]["一致"] == 1, 条[0])
llm步 = next(x for x in 模 if x["kind"] == "llm")
原出 = json.loads(llm步["output_ref"])
def 改源文(加):
    出 = dict(原出)
    键 = next(k for k in ("text", "正文", "结果") if isinstance(出.get(k), str))
    出[键] = 出[键] + 加
    改库("update run_steps set output_ref=:o where project_id=:p and execution_run_id=:i and node_id=:n and status='succeeded'",
        o=json.dumps(出, ensure_ascii=False), i=源, n=llm步["node_id"])
改源文(" 预算 3000 元")
条 = 回放那一场(wid)[1]["批"]["条们"][0]
ck("源运行多一个数字 → 有出入,原因点名那个数", 条["结论"] == "有出入" and any("3000" in y for y in 条["原因"]), 条)
改源文(" 客户明确说下周再定")
条 = 回放那一场(wid)[1]["批"]["条们"][0]
ck("只是措辞不同、数字对得上 → 没法比,**不算一致**", 条["结论"] == "没法比", 条)
# 判官:常驻 worker 每 60 秒也会跑(可能已经抢先判了),所以不看「是谁判的」,看这次回放上记的那条事件。
# 常驻 worker 抢先的那一遍是在源运行文字改之前判的(两边一字不差 → 没有要判的)—— 把那条事件删掉重判,验的才是「文字不同」这一支
import replay_judge as RJ              # noqa: E402
改库("delete from run_events where project_id=:p and execution_run_id=:i and event_type='replay.judged'", i=新)
条 = 回放那一场(wid)[1]["批"]["条们"][0]
ck("判官还没判 → 没法比、标着等判官", 条["结论"] == "没法比" and 条["等判官"] is True, 条)
RJ.判一遍(项目=项目, 每遍上限=50)
判事 = 库("select payload from run_events where project_id=:p and execution_run_id=:i and event_type='replay.judged'", i=新)
判们 = (判事[0]["payload"].get("判们") if 判事 else None) or []
ck("判官这次回放只记一条事件;演示模型判的每段都记「没判」(一致 = 空)、理由说了是演示模型",
   len(判事) == 1 and 判们 and all(x["一致"] is None and "演示模型" in x["理由"] for x in 判们), 判事)
条 = 回放那一场(wid)[1]["批"]["条们"][0]
ck("演示模型判的不算数 → 仍是没法比、不再等判官", 条["结论"] == "没法比" and 条["等判官"] is False, 条)
RJ.判一遍(项目=项目, 每遍上限=50)
ck("再跑一遍不重复判(还是一条事件)", len(库("select 1 from run_events where project_id=:p and execution_run_id=:i and event_type='replay.judged'", i=新)) == 1)

print("\n▸ ⑤ 快照对不上")
改库("update bridge_calls set arguments_snapshot=cast(:a as jsonb) where project_id=:p and execution_run_id=:i and tool_name='取转写'",
    a=json.dumps({"call_id": "TS-别的"}, ensure_ascii=False), i=源)
c, 回2 = 发起回放(wid)
新2, st2 = 跑完这一批(回2)
条 = 回放那一场(wid)[1]["批"]["条们"][0]
ck("当时取数的参数和现在不一样 → 回放停在那一步、结论 有出入", st2 == "failed" and 条["回放运行"] == 新2 and 条["结论"] == "有出入" and any("不一样" in y for y in 条["原因"]), (st2, 条))
ck("停下的那次也没向澜绣取数", not 库("select 1 from bridge_calls where project_id=:p and execution_run_id=:i", i=新2))
改库("update bridge_calls set tool_name='写跟进' where project_id=:p and execution_run_id=:i and tool_name='取转写'", i=源)
c, 回3 = 发起回放(wid)
ck("源运行没有这个工具的取数记录,但别的取数记录还在 → 还能发起", c == 202, (c, 回3))
新3, st3 = 跑完这一批(回3)
条 = 回放那一场(wid)[1]["批"]["条们"][0]
ck("没有快照 → 没法比(不拿今天的数据顶上)", st3 == "failed" and 条["结论"] == "没法比" and not 库("select 1 from bridge_calls where project_id=:p and execution_run_id=:i", i=新3), (st3, 条))

print("\n▸ ⑥ 回放不算跑通")
import workflows_api as WA             # noqa: E402
改库("update execution_runs set execution_mode='live' where project_id=:p and id=:i", i=新)
改库("update execution_runs set status='failed' where project_id=:p and id=:i", i=源)
with 库连() as _c:
    通 = WA.这一版跑通过吗(_c, 项目, vid)
ck("只剩回放那次是成功的 → 这一版不算跑通过", 通 is False, 通)
改库("update execution_runs set status='succeeded' where project_id=:p and id=:i", i=源)

print(f"\n样本量:源运行 1 条、回放 3 批各 1 条")
if 挂:
    print(f"❌ {len(挂)} 条挂了:{挂}")
    sys.exit(1)
print(f"✅ 场景回放 {len(过)} 条全过")
