#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人工计时登记(复审 V3 · 5.2 基线,用户 2026-12-03 拍「两种都给」)—— 在库副本上走真入口 do_POST / do_GET /api/time-log。

  1. 按钮计时:开始 → 库里多一条「进行中」;再开一条 → 拒(RUNNING,一人同时只有一条);结束 → 「已记」、来源「计时」、分钟数算出来
  2. 补填:标「估算」;分钟数越界 / 以后的日子 / 7 天前 / 不在计时清单里的活 → 拒,库里一行没多
  3. 忘了点结束:计了超过上限 → 不让结束(TOO_LONG),那条仍是进行中;作废要写理由,作废后可以开新的
  4. 只能动自己的:顾问去结束 / 作废别人的 → 拒(NOT_MINE),那条没变
  5. 范围:顾问只看自己的;店长看本店的、看不到别家店的;计数「计时 / 估算」分开数、作废的不数
  6. 没登录:读 401、写 401(请求体里自报身份不算数)
判据比的是「我造的那几条在不在、变没变」,不看库里碰巧有什么;样本量 = 造的条数。
"""
import datetime as _dt
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "knowledge")]
import auth, server, oplog, time_log  # noqa: E401,F401  切库前先把会读写库的模块 import 进来
import check_copy

咬合 = [
    ("唯一索引去掉(一人能同时开两条计时)", "再开一条 → 拒(RUNNING)"),
    ("结束不查上限", "计了超过上限 → 不让结束(TOO_LONG),那条仍是进行中"),
    ("只能动自己的那道判断去掉", "去结束别人的记录 → 拒(NOT_MINE),那条没变"),
    ("店长的范围不按门店筛", "店长看本店的、看不到别家店的"),
]

过, 坏 = [], []


def ck(名, ok, 细=""):
    (过 if ok else 坏).append(名)
    print(f"  {'✅' if ok else '❌'} {名}{'  ' + str(细)[:300] if 细 and not ok else ''}")


class 假请求:
    def __init__(self, path, body=None, tok=None):
        self.path = path
        raw = json.dumps(body or {}, ensure_ascii=False).encode()
        self.headers = {"content-length": str(len(raw))}
        if tok:
            self.headers["cookie"] = f"lx_token={tok}"
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.码, self.回 = None, None
    def send_response(self, code, *a): self.码 = code
    def send_header(self, *a): pass
    def end_headers(self): pass
    def log_message(self, *a): pass


def 打(方法, path, body=None, tok=None):
    h = 假请求(path, body, tok)
    def _send(obj, code=200):
        h.码, h.回 = code, obj
    h._send = _send
    getattr(server.H, 方法)(h)
    return h.码, h.回 or {}


def 会话(人):
    tok = f"time-log-check-{人['no']}"
    with auth._LOCK:
        auth._SESS[tok] = dict(人, at=_dt.datetime.now())
    return tok


def main():
    副本 = check_copy.用副本("time-log-")
    import sqlite3
    c = sqlite3.connect(副本)
    人 = lambda sql, *a: dict(zip(("no", "name", "role", "shop"), c.execute(sql, a).fetchone()))
    店长 = 人("SELECT no,name,role,shop FROM staff WHERE role='店长' AND shop IS NOT NULL ORDER BY no LIMIT 1")
    顾问 = 人("SELECT no,name,role,shop FROM staff WHERE role='顾问' AND shop=? ORDER BY no LIMIT 1", 店长["shop"])
    别店顾问 = 人("SELECT no,name,role,shop FROM staff WHERE role='顾问' AND shop<>? ORDER BY no LIMIT 1", 店长["shop"])
    # 副本里先把唯一索引删掉,再让 ensure 重建 —— 验的是「代码会建这条索引」,不是「库里碰巧已经有」。
    # 12-04:共享库建过表之后,副本自带索引,「ensure 不建索引」那条咬合就看不见了(改坏了没红)。
    c.execute("DROP INDEX IF EXISTS ux_manual_time_log_running")
    c.commit()
    time_log.ensure(c)
    c.commit()
    行数 = lambda: c.execute("SELECT COUNT(*) FROM manual_time_log").fetchone()[0]
    取 = lambda i: c.execute("SELECT status,source,minutes,staff_no FROM manual_time_log WHERE id=?", (i,)).fetchone()
    t顾, t店, t别 = 会话(顾问), 会话(店长), 会话(别店顾问)
    活 = time_log.活们[0]
    写 = lambda tok, **b: 打("do_POST", "/api/time-log", b, tok)

    print("▸ 按钮计时")
    码, r = 写(t顾, action="开始", task=活, ref="CHK-1")
    新 = r.get("id")
    ck("开始 → 200,库里多一条「进行中」", 码 == 200 and 新 and 取(新)[0] == "进行中", (码, r))
    码, r2 = 写(t顾, action="开始", task=活)
    ck("再开一条 → 拒(RUNNING)", r2.get("code") == "RUNNING", (码, r2))
    码, r = 写(t顾, action="结束", id=新)
    s = 取(新)
    ck("结束 → 「已记」、来源「计时」、分钟数算出来", 码 == 200 and s[0] == "已记" and s[1] == "计时" and s[2] is not None, (码, r, s))

    print("▸ 补填(估算)")
    码, r = 写(t顾, action="补填", task=活, minutes=35, note="CHK 补")
    补 = r.get("id")
    ck("补填 → 来源「估算」、35 分钟", 码 == 200 and 取(补)[1:3] == ("估算", 35.0), (码, r))
    今 = _dt.date.fromisoformat(server._wtoday())
    前 = 行数()
    坏例 = [dict(minutes=0), dict(minutes=241), dict(minutes="abc"),
            dict(minutes=20, date=(今 + _dt.timedelta(days=1)).isoformat()),
            dict(minutes=20, date=(今 - _dt.timedelta(days=time_log.补填最多几天前 + 1)).isoformat()),
            dict(minutes=20, task="随便什么活")]
    回们 = [写(t顾, action="补填", **{"task": 活, **b})[1] for b in 坏例]
    ck(f"越界分钟 / 以后的日子 / {time_log.补填最多几天前} 天前 / 清单外的活 → 全拒,库里一行没多({len(坏例)} 例)",
       all(x.get("ok") is False for x in 回们) and 行数() == 前, [x.get("code") for x in 回们])

    print("▸ 忘了点结束")
    久 = (server._wnow() - _dt.timedelta(minutes=time_log.单次上限分钟 + 60)).strftime("%Y-%m-%d %H:%M:%S")
    长 = c.execute("INSERT INTO manual_time_log(staff_no,staff_name,role,shop,task,source,started,done_on,status,created) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)", (顾问["no"], 顾问["name"], 顾问["role"], 顾问["shop"], 活, "计时", 久,
                                                 今.isoformat(), "进行中", 久)).lastrowid
    c.commit()
    码, r = 写(t顾, action="结束", id=长)
    ck("计了超过上限 → 不让结束(TOO_LONG),那条仍是进行中", r.get("code") == "TOO_LONG" and 取(长)[0] == "进行中", (码, r))

    print("▸ 只能动自己的")
    码, r = 写(t店, action="结束", id=长)
    ck("去结束别人的记录 → 拒(NOT_MINE),那条没变", r.get("code") == "NOT_MINE" and 取(长)[0] == "进行中", (码, r))
    码, r = 写(t店, action="作废", id=长, reason="不是我的")
    ck("作废别人的 → 拒(NOT_MINE)", r.get("code") == "NOT_MINE" and 取(长)[0] == "进行中", (码, r))
    码, r = 写(t顾, action="作废", id=长, reason="")
    ck("作废不写理由 → 拒(NO_REASON)", r.get("code") == "NO_REASON" and 取(长)[0] == "进行中", (码, r))
    码, r = 写(t顾, action="作废", id=长, reason="忘了点结束")
    ck("写了理由 → 作废;作废后能开新的", 取(长)[0] == "作废" and 写(t顾, action="开始", task=活)[1].get("ok") is True, (码, r))

    print("▸ 范围 / 计数")
    别 = 写(t别, action="补填", task=活, minutes=12, note="CHK 别店")[1].get("id")
    码, d顾 = 打("do_GET", "/api/time-log", None, t顾)
    码2, d店 = 打("do_GET", "/api/time-log", None, t店)
    ids = lambda d: {x["id"] for x in d.get("记录") or []}
    ck("顾问只看自己的(看不到别店的那条)", 新 in ids(d顾) and 别 not in ids(d顾) and all(x["staff_no"] == 顾问["no"] for x in d顾["记录"]),
       (码, d顾.get("范围")))
    ck("店长看本店的、看不到别家店的", 新 in ids(d店) and 别 not in ids(d店), (码2, d店.get("范围")))
    计 = next((x for x in d顾.get("计数") or [] if x["活"] == 活), {})
    ck("计数「计时 / 估算」分开数、作废的不数(计时 1 · 估算 1)", (计.get("计时"), 计.get("估算")) == (1, 1), 计)
    ck("我的进行中 = 刚开的那条", (d顾.get("我的进行中") or {}).get("status") == "进行中", d顾.get("我的进行中"))

    print("▸ 登录闸")
    码, r = 打("do_GET", "/api/time-log")
    ck("没登录读 → 401", 码 == 401, (码, str(r)[:80]))
    前 = 行数()
    码, r = 打("do_POST", "/api/time-log", dict(action="补填", task=活, minutes=10, staff_no=顾问["no"]))
    ck("没登录写 → 401,一行没写(请求体里自报工号不算数)", 码 == 401 and 行数() == 前, (码, r))

    造 = 6
    print(f"\n样本量:造了 {造} 条(计时 3 / 估算 2 / 超时 1),坏例 {len(坏例)} 个")
    if 坏:
        print(f"❌ 人工计时登记:{len(坏)} 条不过(验了 {len(过) + len(坏)} 条)")
        return 1
    print(f"✅ 人工计时登记:计时 / 估算分开、上限、只动自己的、范围、登录闸都对(验了 {len(过)} 条)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
