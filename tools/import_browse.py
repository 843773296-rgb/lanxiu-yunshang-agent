#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把小程序埋点导出的事件导进 mp_event —— 接真数据时代替 tools/backfill_browse.py 的造数(用户 2026-12-01 拍「都做」)

    python3 tools/import_browse.py --文件 埋点导出-20261201.jsonl          # 导入
    python3 tools/import_browse.py --文件 埋点导出-20261201.jsonl --干跑   # 只出报告,不写库

## 为什么是这个形状
表 `mp_event` 11-28 就是照小程序埋点「一个动作一行」建的,所以**表不用改,只把造数换成导入**(方案《接真实埋点》第四节)。
口径一律沿用 `knowledge/browse.py`:事件名、入口名、停留 3 秒以下算误点、15 分钟以上截断 —— 导入不另立一套。

## 输入:一行一个 JSON 事件(埋点导出)
    {"event": "view_item" | "进入详情" | …,     ← 按 browse.事件名对照 翻成口径里的名字
     "ts": "2026-12-01 19:28:15" | "2026-12-01T11:28:15Z" | 1764588495000,   ← 统一成北京时间、到秒
     "session_id": "…",                          ← 小程序一次启动到退出
     "customer_id": "C10001"  或  "phone": "138…", ← 认人:客户号直接用;手机号 → 账户 → 账户底下没并走的那条档案
     "entry": "首页推荐" | "home_reco" | …,        ← 按 browse.入口对照;认不出的留空
     "spu": "lxys_…",  "dwell_s": 50 | "dwell_ms": 50000,  "order_id": "…"}

## 什么样的行不进库(**每一类都单独计数,写进导入报告和 mp_import_log**)
- 认不出是谁(没登录 / 没绑手机号)—— 用户 12-01 拍「只在导入报告里计数」:召回和商机本来用不上匿名访客,
  代价是浏览漏斗最上面那层少算
- 事件名翻不出来 / 商品号不在商品表 / 时间读不懂
- 误点:离开详情时停不到 3 秒 → 这一对「进入 / 离开」都去掉(口径「不记一次浏览」)
- 只有「进入详情」没有「离开详情」(切后台被杀)→ 去掉,否则结构检查的「进出成对」会红
- 重复:同一 (session_id, ts, event, spu) 库里已有或文件里出现过 —— 重跑同一个文件不会多进
停留 15 分钟以上的照收,截到 900 秒,也计数。

## 导入之后
`mp_import_log` 有行 = 这个库接的是真数据:`backend/browse_check.py` 把「每笔小程序订单都有下单行」
「人人都进过小程序」降成只报缺口比例(真埋点会丢包、不是人人用小程序),结构类照旧判红。
"""
import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
from contextlib import closing

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "knowledge"), os.path.join(ROOT, "backend")]
import browse as K   # noqa: E402

北京 = dt.timezone(dt.timedelta(hours=8))

DDL = """CREATE TABLE IF NOT EXISTS mp_import_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  imported_at TEXT NOT NULL,      -- 哪天导的(机器时间)
  source_file TEXT NOT NULL,
  report      TEXT NOT NULL       -- 导入报告 JSON:读了几行、进了几行、每一类没进的各几行
)"""

报告项 = ("读了", "进库", "认不出是谁", "事件名不认识", "商品不在库", "时间读不懂", "误点去掉", "没有离开的详情", "重复", "停留截断")


def _时间(v):
    """→ 'YYYY-MM-DD HH:MM:SS'(北京时间)或 None。数字当毫秒时间戳;带时区的换算到北京;不带时区的当已经是北京时间。"""
    try:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            t = dt.datetime.fromtimestamp(v / 1000, tz=北京)
        else:
            s = str(v).strip().replace("Z", "+00:00")
            t = dt.datetime.fromisoformat(s)
            if t.tzinfo:
                t = t.astimezone(北京)
        return t.strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def 认人表(c):
    """→ (客户号集合, {手机号: 客户号})。一个账户底下几条档案时取没并走的、号最小的那条(合并后的主档)。"""
    客户 = {str(r[0]) for r in c.execute("SELECT id FROM customer WHERE merged_into IS NULL")}
    手机 = {}
    for phone, cid in c.execute("SELECT a.phone, cu.id FROM account a JOIN customer cu ON cu.account_id=a.id "
                                "WHERE cu.merged_into IS NULL ORDER BY cu.id"):
        手机.setdefault(str(phone), str(cid))
    return 客户, 手机


def 整理(原始们, 客户们, 手机们, 在库商品, 已有键=frozenset()):
    """纯函数:原始事件 → (要进库的行, 报告)。不碰库,方便自测。"""
    报 = {k: 0 for k in 报告项}
    留 = []
    for r in 原始们:
        报["读了"] += 1
        名 = K.事件名对照.get(str(r.get("event") or "").strip())
        if not 名:
            报["事件名不认识"] += 1; continue
        cid = str(r.get("customer_id") or "").strip()
        if cid not in 客户们:
            cid = 手机们.get(str(r.get("phone") or "").strip(), "")
        if not cid:
            报["认不出是谁"] += 1; continue
        ts = _时间(r.get("ts"))
        if not ts:
            报["时间读不懂"] += 1; continue
        spu = (str(r.get("spu")).strip() or None) if r.get("spu") else None
        if spu and spu not in 在库商品:
            报["商品不在库"] += 1; continue
        停 = None
        if 名 == K.离开详情:
            if r.get("dwell_s") is not None:
                停 = float(r["dwell_s"])
            elif r.get("dwell_ms") is not None:
                停 = float(r["dwell_ms"]) / 1000
        入口 = K.入口对照.get(str(r.get("entry") or "").strip())
        留.append(dict(session_id=str(r.get("session_id") or f"{cid}-{ts[:10]}"), customer_id=cid, ts=ts, event=名,
                      entry=入口, spu=spu, dwell_s=停, order_id=(str(r["order_id"]) if 名 == K.下单 and r.get("order_id") else None)))
    # 进入 / 离开配对(同一次、同一件,按时间先后):误点整对去掉、没离开的进入去掉、超长截断
    留.sort(key=lambda x: (x["session_id"], x["ts"], 0 if x["event"] == K.进入详情 else 1))
    去 = set()
    开着 = {}
    for i, x in enumerate(留):
        键 = (x["session_id"], x["spu"])
        if x["event"] == K.进入详情:
            if 键 in 开着:                     # 上一次进入没等到离开
                去.add(开着[键]); 报["没有离开的详情"] += 1
            开着[键] = i
        elif x["event"] == K.离开详情:
            j = 开着.pop(键, None)
            if j is None or x["dwell_s"] is None:
                去.add(i)
                if j is not None:
                    去.add(j); 报["没有离开的详情"] += 1
                continue
            if x["dwell_s"] < K.停留下限秒:
                去.update((i, j)); 报["误点去掉"] += 1; continue
            if x["dwell_s"] > K.停留上限秒:
                x["dwell_s"] = K.停留上限秒; 报["停留截断"] += 1
            x["dwell_s"] = int(round(x["dwell_s"]))
    for j in 开着.values():
        去.add(j); 报["没有离开的详情"] += 1
    出, 见过 = [], set(已有键)
    for i, x in enumerate(留):
        if i in 去:
            continue
        键 = (x["session_id"], x["ts"], x["event"], x["spu"])
        if 键 in 见过:
            报["重复"] += 1; continue
        见过.add(键); 出.append(x)
    报["进库"] = len(出)
    return 出, 报


def 导入(c, 文件, 干跑=False):
    原始 = []
    with open(文件, encoding="utf-8") as f:
        for 行 in f:
            if 行.strip():
                try:
                    原始.append(json.loads(行))
                except json.JSONDecodeError:
                    原始.append({})            # 读不懂的行 → 记成事件名不认识
    客户, 手机 = 认人表(c)
    商品 = {r[0] for r in c.execute("SELECT spu FROM product")}
    已有 = frozenset(c.execute("SELECT session_id, ts, event, spu FROM mp_event"))
    行们, 报 = 整理(原始, 客户, 手机, 商品, 已有)
    if not 干跑:
        c.execute(DDL)
        c.executemany("INSERT INTO mp_event(session_id, customer_id, ts, event, entry, spu, dwell_s, order_id) "
                      "VALUES(:session_id, :customer_id, :ts, :event, :entry, :spu, :dwell_s, :order_id)", 行们)
        c.execute("INSERT INTO mp_import_log(imported_at, source_file, report) VALUES(?,?,?)",
                  (dt.datetime.now(北京).strftime("%Y-%m-%d %H:%M:%S"), os.path.basename(文件),
                   json.dumps(报, ensure_ascii=False)))
    return 报


def 报告文字(报):
    读 = 报["读了"] or 1
    没进 = [f"{k} {报[k]}" for k in 报告项[2:] if 报[k] and k != "停留截断"]
    return (f"读了 {报['读了']} 行,进库 {报['进库']} 行({报['进库'] / 读:.0%})"
            + (f";没进:{' · '.join(没进)}" if 没进 else "")
            + (f";认不出是谁占 {报['认不出是谁'] / 读:.0%}" if 报["认不出是谁"] else "")
            + (f";停留超 15 分钟截断 {报['停留截断']} 次" if 报["停留截断"] else ""))


def main():
    ap = argparse.ArgumentParser(description="把小程序埋点导出的事件导进 mp_event")
    ap.add_argument("--文件", required=True, dest="文件")
    ap.add_argument("--库", default=None, dest="库")
    ap.add_argument("--干跑", action="store_true", dest="干跑")
    a = ap.parse_args()
    if a.库:
        db = a.库
    else:
        import dbpath
        db = dbpath.真库()
    with closing(sqlite3.connect(db)) as c, c:     # closing 负责关,后一个 c 保留事务语义
        报 = 导入(c, a.文件, a.干跑)
    print(("【干跑,没写库】" if a.干跑 else "") + 报告文字(报))
    return 0


if __name__ == "__main__":
    sys.exit(main())
