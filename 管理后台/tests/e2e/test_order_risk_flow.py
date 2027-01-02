#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""订单风险 · 端到端(2026-10-25,六条第三条;用户拍「全用规则分档,模型只写建议」)。

真服务 + 真 Worker + 真库,模型是 mock。澜绣那一侧测试自己扮演(档由澜绣的规则判,这里回执给定的档)。

  ① 不用跟踪的档(暂无已识别风险)→ 不建议、不核对、不派
  ② 要跟踪 → 店长填了负责人和截止 → 派之前再取一次(没变)→ 派「订单跟踪」,参数是店长填的和这一单
  ③ 要跟踪 → 店长核对期间这一单变了(指纹不同)→ 不派,说明请重新发起
  ④ 店长没填负责人 → 不派
  ⑤ 店长退回(误报)→ 不再取、不派,输出是理由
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
        if n["type"] == "llm":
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



subprocess.run([PY, os.path.join(根, "tools", "seed_bridge_tools.py"), "--项目", 项目],
               capture_output=True, text=True, timeout=120, cwd=根, check=True)
订单 = "6488012800009990001"


def 建风险图():
    c, w = 打("POST", P + "/workflows", 体={"名称": f"e2e 订单风险 {uuid.uuid4().hex[:6]}", "模板": "订单风险"})
    assert c == 201, (c, w)
    c, d = 打("GET", P + f"/workflows/{w['id']}")
    定义 = d["草稿"]["定义"]
    for n in 定义["nodes"]:
        if n["type"] == "llm":
            n["config"]["connection_version_id"] = "cv_mock_" + 项目
    c, b = 打("PATCH", P + f"/workflows/{w['id']}/draft", 体={"定义": 定义}, 头={"If-Match": str(d["草稿"]["revision"])})
    assert c == 200, (c, b)
    return w["id"]


def 回执(rid, 工具, 输出):
    s = [x for x in 单(rid) if x["工具"] == 工具]
    if s:
        打("POST", P + f"/bridge-calls/{s[0]['id']}/ack", "U004", 体={"结果": "已执行", "输出": 输出})
    return s[0] if s else None


def 风险(档, 指纹="fp-1"):
    return {"数据": {"订单号": 订单, "风险": {"档": 档, "依据": ["e2e"], "缺": []},
                     "要跟踪吗": 档 in ("已延期", "需关注")}, "指纹": 指纹, "结果": f"{订单}:{档}"}


def 派了几张(rid):
    return len([x for s in ("待执行", "已执行") for x in 单(rid, s) if x["工具"] == "assign_task"])


def 走到核对(wid_, 档="已延期"):
    c, r = 发起(wid_, {"order_id": 订单}); rid_ = r["resource_id"]
    等到(rid_, ("waiting_external",)); 回执(rid_, "订单交付风险", 风险(档))
    return rid_


print("▸ ⓪ 模板")
c, t = 打("GET", P + "/workflow-templates")
卡 = [x for x in (t or {}).get("items") or [] if x["名"] == "订单风险"]
ck("模板卡片有「订单风险」,资源齐了 → 能直接跑", bool(卡) and 卡[0]["能直接跑吗"] is True, 卡)
wid = 建风险图()
c, v = 打("POST", P + f"/workflows/{wid}/validate")
ck("补上模型后校验通过", c == 200 and v.get("通过") is True, v)

print("\n▸ ① 不用跟踪的档 → 不派")
rid = 走到核对(wid, "暂无已识别风险")
st, rr = 等到(rid, ("succeeded", "failed", "incomplete", "waiting_approval"))
ck("**暂无已识别风险 → 直接结束,不核对、不派**", st == "succeeded" and not 待办(rid) and 派了几张(rid) == 0
   and "不派跟踪" in json.dumps((rr or {}).get("输出"), ensure_ascii=False), (st, (rr or {}).get("输出")))

print("\n▸ ② 要跟踪 + 填了负责人和截止 + 没变 → 派订单跟踪")
rid = 走到核对(wid, "已延期")
ck("要跟踪的档 → 写建议后停在店长决定", 等到(rid, ("waiting_approval", "failed"))[0] == "waiting_approval")
c, det = 打("GET", P + f"/human-requests/{待办(rid)[0]['id']}", "U006")
ck("店长看到的核对材料里有规则判的风险档", ((det.get("核对材料") or {}).get("风险") or {}).get("档") == "已延期",
   det.get("核对材料"))
决定(待办(rid)[0]["id"], "approved", edits={"定稿": "去问工厂哪天能发", "跟踪负责人": "60000003",
                                         "跟踪截止": "2026-12-31 18:00"})
等到(rid, ("waiting_external",))
ck("店长确认后**先再取一次**(不直接派)", [x["工具"] for x in 单(rid)] == ["订单交付风险"], [x["工具"] for x in 单(rid)])
回执(rid, "订单交付风险", 风险("已延期"))
等到(rid, ("waiting_external", "failed"))
派 = [x for x in 单(rid) if x["工具"] == "assign_task"]
ck("**派的是「订单跟踪」,挂这一单,负责人 / 截止 / 内容都是店长填的**",
   派 and 派[0]["参数"] == {"type": "订单跟踪", "ref_id": 订单, "assignee": "60000003",
                            "end": "2026-12-31 18:00", "note": "去问工厂哪天能发"}, 派 and 派[0]["参数"])
# 桥请求详情(11-20):运行页「等澜绣执行」那一行点进来看的就是这个接口
c, 详 = 打("GET", P + f"/bridge-calls/{派[0]['id']}", "U004") if 派 else (0, {})
ck("桥请求详情:回执前「还在等它」,参数和列表里那张一字不差",
   c == 200 and 详.get("还在等它吗") is True and 详.get("状态") == "待执行" and 详.get("运行") == rid
   and 详.get("参数") == 派[0]["参数"], (c, 详))
c, _ = 打("GET", P + f"/bridge-calls/{派[0]['id']}", "U003") if 派 else (0, None)
ck("桥请求详情:没有「运行评测」权限的查看者看不到(参数里有客户订单号)", c == 403, c)
c, _ = 打("GET", f"/api/v1/projects/project_demo_b/bridge-calls/{派[0]['id']}", "U005") if 派 else (0, None)
ck("桥请求详情:拿 A 项目的单号去 B 项目查 → 404,不说它在哪", c == 404, c)
回执(rid, "assign_task", {"数据": {"ok": True}, "结果": "已派"})
st, rr = 等到(rid, ("succeeded", "failed", "incomplete"))
ck("运行成功,输出说派了", st == "succeeded" and "已派订单跟踪" in json.dumps((rr or {}).get("输出"), ensure_ascii=False),
   (st, (rr or {}).get("输出")))
c, 详 = 打("GET", P + f"/bridge-calls/{派[0]['id']}", "U004") if 派 else (0, {})
ck("桥请求详情:回执后看得到澜绣回了什么,不再「等它」",
   c == 200 and 详.get("状态") == "已执行" and 详.get("结果") == {"数据": {"ok": True}, "结果": "已派"}
   and 详.get("还在等它吗") is False, (c, 详))

print("\n▸ ③ 核对期间这一单变了 → 不派")
rid = 走到核对(wid, "需关注")
等到(rid, ("waiting_approval",))
决定(待办(rid)[0]["id"], "approved", edits={"跟踪负责人": "60000003", "跟踪截止": "2026-12-31 18:00"})
等到(rid, ("waiting_external",)); 回执(rid, "订单交付风险", 风险("已延期", "fp-2"))
st, rr = 等到(rid, ("succeeded", "failed", "incomplete", "waiting_external"))
ck("**指纹不同 → 不派**,说明请重新发起", st == "succeeded" and 派了几张(rid) == 0
   and "重新发起" in json.dumps((rr or {}).get("输出"), ensure_ascii=False), (st, (rr or {}).get("输出")))

print("\n▸ ④ 没填负责人 → 不派")
rid = 走到核对(wid, "已延期")
等到(rid, ("waiting_approval",))
决定(待办(rid)[0]["id"], "approved", edits={"跟踪截止": "2026-12-31 18:00"})
等到(rid, ("waiting_external",)); 回执(rid, "订单交付风险", 风险("已延期"))
st, rr = 等到(rid, ("succeeded", "failed", "incomplete", "waiting_external"))
ck("没填跟踪负责人 → 不派,说明为什么", st == "succeeded" and 派了几张(rid) == 0
   and "没填跟踪负责人" in json.dumps((rr or {}).get("输出"), ensure_ascii=False), (st, (rr or {}).get("输出")))

print("\n▸ ⑤ 店长退回(误报)")
rid = 走到核对(wid, "需关注")
等到(rid, ("waiting_approval",))
决定(待办(rid)[0]["id"], "rejected", reason="工厂昨天已经回过日期,误报")
st, rr = 等到(rid, ("succeeded", "failed", "incomplete"))
ck("退回 → 不再取、不派,输出是理由", st == "succeeded" and 派了几张(rid) == 0
   and len([x for x in 单(rid, "已执行") if x["工具"] == "订单交付风险"]) == 1
   and "误报" in json.dumps((rr or {}).get("输出"), ensure_ascii=False), (st, (rr or {}).get("输出")))


print("\n▸ ⑥ 场景配置向导(复审 V3 · 5.1,用户 12-02 拍「填空 → 建草稿 → 发测试」):日报 / 派单两张填空表")
c, t = 打("GET", P + "/workflow-templates")
向 = {x["名"]: x.get("向导") for x in (t or {}).get("items") or []}
ck("模板卡片里只有「经营日报草稿」「订单风险」带向导", {k for k, v in 向.items() if v} == {"经营日报草稿", "订单风险"}, 向.keys())
模项 = next((x for x in 向.get("订单风险") or [] if x["键"] == "模型"), {})
cv = (模项.get("选项") or [{}])[0].get("id")
ck("向导「用哪个模型」列出项目里接好的生成模型(演示项目有 mock)", bool(cv), 模项)
c, b = 打("POST", P + "/workflows", 体={"名称": "e2e 向导-坏", "模板": "订单风险",
                                     "填空": {"模型": cv, "核对时限小时": 0, "谁能核对": "随便", "乱写": 1}})
fe = (b or {}).get("field_errors") or {}
ck("**填错 → 422,逐项点名**(时限出范围 / 单选不在选项 / 多出来的键也算错,不静默丢)",
   c == 422 and {"核对时限小时", "谁能核对", "乱写"} <= set(fe), (c, b))
c, b = 打("POST", P + "/workflows", 体={"名称": "e2e 向导-错模板", "模板": "音频整理", "填空": {}})
ck("没登记向导的模板带填空 → 422", c == 422 and "填空" in ((b or {}).get("field_errors") or {}), (c, b))
c, b = 打("POST", P + "/workflows", 体={"名称": "e2e 向导-模型", "模板": "订单风险", "填空": {"模型": "cv_不存在"}})
ck("模型不是项目里接好的 → 422", c == 422 and "模型" in ((b or {}).get("field_errors") or {}), (c, b))

c, w = 打("POST", P + "/workflows", 体={"名称": f"e2e 向导派单 {uuid.uuid4().hex[:6]}", "模板": "订单风险",
                                     "填空": {"模型": cv, "核对时限小时": "12", "谁能核对": "只有管理员", "任务类型": "订单催办"}})
ck("填对 → 201 建出草稿", c == 201, (c, w))
d = 打("GET", P + f"/workflows/{w['id']}")[1]["草稿"]["定义"]
点 = {n["id"]: n for n in d["nodes"]}
ck("**填空真写进了草稿**:核对时限 12 小时 / 只有管理员能核对 / 任务类型 订单催办 / 模型是选的那个",
   点["review"]["config"]["expires_at_policy"]["小时"] == 12 and 点["review"]["config"]["candidate_roles"] == ["admin"]
   and 点["task"]["config"]["bindings"]["type"]["value"] == "订单催办" and 点["advise"]["config"].get("connection_version_id") == cv,
   (点["review"]["config"], 点["task"]["config"]["bindings"]["type"], 点["advise"]["config"].get("connection_version_id")))
ck("别的地方原样(派之前再核一次那一步还在)", "fetch2" in 点 and "same" in 点, list(点))
c, v = 打("POST", P + f"/workflows/{w['id']}/versions", 体={"变更说明": "向导建的第一版"})
ck("**向导建的草稿不进画布就能冻结第一版**(同一个校验器,阻断项为 0)", c == 201 and v.get("id"), (c, v))
c, r = 打("POST", P + f"/workflows/{w['id']}/releases", "U001", 体={"版本id": v.get("id"), "环境": "test", **_确认环境(f"/workflows/{w['id']}/releases", "test")},
         头={"Idempotency-Key": str(uuid.uuid4())})
ck("**发到测试环境 → 202**(生产照旧要审核,向导不碰)", c == 202, (c, r))

c, w2 = 打("POST", P + "/workflows", 体={"名称": f"e2e 向导日报 {uuid.uuid4().hex[:6]}", "模板": "经营日报草稿",
                                      "填空": {"模型": cv, "时刻": "19:30", "标题": "晚间经营日报"}})
ck("日报向导 → 201", c == 201, (c, w2))
d2 = {n["id"]: n for n in 打("GET", P + f"/workflows/{w2['id']}")[1]["草稿"]["定义"]["nodes"]}
ck("**日报填空写进了草稿**:每天 19:30 / 标题 晚间经营日报",
   d2["start"]["config"]["schedule_rule"]["时刻"] == "19:30" and d2["export"]["config"]["title"] == "晚间经营日报",
   (d2["start"]["config"].get("schedule_rule"), d2["export"]["config"].get("title")))
c, b = 打("POST", P + "/workflows", 体={"名称": "e2e 向导日报-坏", "模板": "经营日报草稿", "填空": {"模型": cv, "时刻": "25:00"}})
ck("时刻写成 25:00 → 422", c == 422 and "时刻" in ((b or {}).get("field_errors") or {}), (c, b))
c, v2 = 打("POST", P + f"/workflows/{w2['id']}/versions", 体={"变更说明": "向导建的第一版"})
ck("日报向导的草稿也能直接冻结", c == 201, (c, v2))

print()
if 挂:
    print(f"❌ 订单风险:{len(挂)} 条不过(验了 {len(过) + len(挂)} 条)")
    sys.exit(1)
print(f"✅ 订单风险:不用跟踪不派 / 填齐了再核一次才派 / 变了不派 / 没填不派 / 退回不派(验了 {len(过)} 条)")
