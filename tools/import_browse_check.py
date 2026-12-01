#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""小程序埋点导入(tools/import_browse.py,用户 2026-12-01 拍「都做」)守得住没有

    python3 tools/import_browse_check.py

## 查什么
一、纯函数 `整理`(手造事件,期望数手算,不现算):
   每一类不进库的各数对 —— 认不出是谁 / 事件名不认识 / 商品不在库 / 时间读不懂 / 误点(整对去掉)/
   没有离开的详情 / 重复;停留超 15 分钟截到 900;手机号认到账户下没并走的那条档案;毫秒时间戳和带时区的时间换成北京时间
二、走真入口 `导入()`(库的临时副本,真库不碰):
   进库行数 = 报告里的「进库」、mp_import_log 记了一行;同一个文件再导一次 → 进库 0、全记成重复;
   `--干跑` 一行不写
三、接线到 browse_check(真数据只报缺口):副本上删掉一笔小程序订单的「下单」行 ——
   没有导入记录时 browse_check 判红(对照),导入过之后只报缺口、不判红;而「下单」时刻对不上照旧判红
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "backend"), os.path.join(ROOT, "knowledge")]
import import_browse as I   # noqa: E402

G, R, D = "\033[32m", "\033[31m", "\033[0m"
bad, 说 = [], []
样本下限 = 1


def 一_纯函数():
    客户 = {"C1", "C2"}
    手机 = {"13800000002": "C2"}
    商品 = {"P1", "P2"}
    e = lambda **k: dict(session_id="S1", customer_id="C1", **k)
    原始 = [
        e(event="view_item_list", ts="2026-12-01 10:00:00", entry="home_reco"),
        e(event="view_item", ts="2026-12-01 10:00:05", spu="P1"),
        e(event="leave_item", ts="2026-12-01 10:00:55", spu="P1", dwell_ms=50000),          # 正常一对
        e(event="进入详情", ts="2026-12-01 10:01:00", spu="P2"),
        e(event="离开详情", ts="2026-12-01 10:01:02", spu="P2", dwell_s=2),                  # 误点:整对去掉
        e(event="进入详情", ts="2026-12-01 10:02:00", spu="P1"),
        e(event="离开详情", ts="2026-12-01 10:40:00", spu="P1", dwell_s=2280),               # 截到 900
        e(event="进入详情", ts="2026-12-01 10:41:00", spu="P2"),                             # 没有离开
        e(event="view_item", ts="2026-12-01 10:00:05", spu="P1"),                           # 和第 2 行重复(进入也成对?见下)
        dict(session_id="S2", phone="13800000002", event="加购", ts=1796090400000, spu="P1"),  # 手机号认人 + 毫秒时间戳
        dict(session_id="S3", customer_id="C9", event="加购", ts="2026-12-01 11:00:00", spu="P1"),   # 认不出
        e(event="点了个广告", ts="2026-12-01 11:00:00"),                                     # 事件名不认识
        e(event="加购", ts="2026-12-01 11:00:00", spu="P9"),                                # 商品不在库
        e(event="加购", ts="不是时间", spu="P1"),                                            # 时间读不懂
        e(event="收藏", ts="2026-12-01T03:30:00Z", spu="P1"),                               # 带时区 → 11:30:00
    ]
    行们, 报 = I.整理(原始, 客户, 手机, 商品)
    # 第 9 行和第 2 行完全一样:配对时它当成「上一次进入没等到离开」先被丢一次 → 记「没有离开的详情」,
    # 留下的那个和第 3 行配上。所以重复在配对阶段就被吃掉了,这里期望「没有离开的详情」= 2(第 8 行 + 第 2/9 行那次)
    期望 = {"读了": 15, "认不出是谁": 1, "事件名不认识": 1, "商品不在库": 1, "时间读不懂": 1,
            "误点去掉": 1, "没有离开的详情": 2, "重复": 0, "停留截断": 1}
    for k, v in 期望.items():
        if 报[k] != v:
            bad.append(f"整理:「{k}」应 {v},得到 {报[k]}(报告 {报})")
    期望进库 = 15 - 4 - 2 - 1 - 1    # 读了 − 认人/事件/商品/时间 − 误点那一对 − 第 8 行 − 第 2/9 行里丢掉的那个
    if 报["进库"] != 期望进库 or len(行们) != 期望进库:
        bad.append(f"整理:进库应 {期望进库},报告 {报['进库']}、实际 {len(行们)} 行")
    长 = [x for x in 行们 if x["event"] == "离开详情" and x["spu"] == "P1" and x["ts"] == "2026-12-01 10:40:00"]
    if not 长 or 长[0]["dwell_s"] != 900:
        bad.append(f"截断:停 2280 秒应截到 900,得到 {长}")
    if any(x["spu"] == "P2" for x in 行们):
        bad.append("误点 / 没离开:P2 的两次详情都该去掉,还留着")
    手 = [x for x in 行们 if x["session_id"] == "S2"]
    if not 手 or 手[0]["customer_id"] != "C2" or 手[0]["ts"] != "2026-12-01 10:00:00":
        bad.append(f"认人 / 时间:手机号应认到 C2、毫秒时间戳应是北京时间 2026-12-01 10:00:00,得到 {手}")
    藏 = [x for x in 行们 if x["event"] == "收藏"]
    if not 藏 or 藏[0]["ts"] != "2026-12-01 11:30:00":
        bad.append(f"时区:2026-12-01T03:30:00Z 应换成北京时间 11:30:00,得到 {藏}")
    if [x for x in 行们 if x["event"] == "进入列表"][0]["entry"] != "首页推荐":
        bad.append("入口:home_reco 应翻成「首页推荐」")
    # 库里已有的键算重复
    _, 报2 = I.整理(原始[:3], 客户, 手机, 商品, 已有键=frozenset({("S1", "2026-12-01 10:00:00", "进入列表", None)}))
    if 报2["重复"] != 1:
        bad.append(f"去重:库里已有的那行应记重复 1,得到 {报2['重复']}")
    说.append(f"纯函数:15 行手造事件,进库 {报['进库']}")
    return 1


def 二三_真入口():
    import dbpath
    import browse_check as B
    tmp = tempfile.mkdtemp()
    db = os.path.join(tmp, "lanxiu.db")
    try:
        src = sqlite3.connect(f"file:{dbpath.真库()}?mode=ro", uri=True)
        dst = sqlite3.connect(db)
        src.backup(dst); src.close()
        c = dst
        cid = c.execute("SELECT id FROM customer WHERE merged_into IS NULL ORDER BY id LIMIT 1").fetchone()[0]
        spu = c.execute("SELECT spu FROM product ORDER BY spu LIMIT 1").fetchone()[0]
        行 = [dict(session_id="IMP-1", customer_id=cid, event="view_item", ts="2031-01-02 10:00:00", spu=spu),
             dict(session_id="IMP-1", customer_id=cid, event="leave_item", ts="2031-01-02 10:01:00", spu=spu, dwell_s=60),
             dict(session_id="IMP-1", customer_id="不存在的人", event="add_to_cart", ts="2031-01-02 10:02:00", spu=spu)]
        文件 = os.path.join(tmp, "埋点.jsonl")
        open(文件, "w", encoding="utf-8").write("\n".join(json.dumps(x, ensure_ascii=False) for x in 行))
        前 = c.execute("SELECT COUNT(*) FROM mp_event").fetchone()[0]
        with c:
            干 = I.导入(c, 文件, 干跑=True)
        if c.execute("SELECT COUNT(*) FROM mp_event").fetchone()[0] != 前 or \
                c.execute("SELECT 1 FROM sqlite_master WHERE name='mp_import_log'").fetchone():
            bad.append("干跑:写了库")
        # 三(对照):还没导入过 → 删一笔小程序订单的「下单」行,browse_check 该判红
        o = c.execute("SELECT order_id FROM mp_event WHERE event='下单' AND order_id IN "
                      "(SELECT id FROM ordr WHERE source='微信小程序') LIMIT 1").fetchone()[0]
        with c:
            c.execute("DELETE FROM mp_event WHERE event='下单' AND order_id=?", (o,))
        b0, _, _ = B.查真库(db)
        if not any("没有「下单」行" in x for x in b0):
            bad.append(f"对照:没导入过时删掉一笔订单的「下单」行,browse_check 应判红,得到 {b0[:2]}")
        with c:
            报 = I.导入(c, 文件)
        后 = c.execute("SELECT COUNT(*) FROM mp_event").fetchone()[0]
        日志 = c.execute("SELECT COUNT(*) FROM mp_import_log").fetchone()[0]
        if 后 - 前 + 1 != 报["进库"] or 报["进库"] != 2 or 报["认不出是谁"] != 1 or 日志 != 1:
            bad.append(f"导入:应进 2 行、认不出 1、记一行日志;实际进 {后 - 前 + 1}(删了 1 行下单)、报告 {报}、日志 {日志}")
        with c:
            再 = I.导入(c, 文件)
        if 再["进库"] != 0 or 再["重复"] != 2:
            bad.append(f"重跑:同一个文件再导应进库 0、重复 2,得到 {再}")
        b1, 说明, _ = B.查真库(db)
        if any("没有「下单」行" in x for x in b1):
            bad.append(f"真数据只报缺口:导入过之后缺「下单」行仍判红 —— {[x for x in b1 if '下单' in x][:1]}")
        if "真数据" not in 说明:
            bad.append(f"真数据只报缺口:说明里没报缺口比例:{说明[:120]}")
        # 时刻对不上照旧判红(那是导入错了,不是丢包)
        o2 = c.execute("SELECT order_id FROM mp_event WHERE event='下单' AND order_id IN "
                       "(SELECT id FROM ordr WHERE source='微信小程序') LIMIT 1").fetchone()[0]
        with c:
            c.execute("UPDATE mp_event SET ts='2020-01-01 00:00:00' WHERE event='下单' AND order_id=?", (o2,))
        b2, _, _ = B.查真库(db)
        if not any("时刻" in x for x in b2):
            bad.append("真数据:「下单」时刻对不上应照旧判红,没红")
        c.close()
        说.append(f"真入口:库副本上导入 {报['进库']} 行、重跑 0 行;删一笔下单行 → 没导入判红 / 导入后只报")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


咬合 = [
    ("误点不去掉", "误点 / 没离开:P2 的两次详情都该去掉"),
    ("停留不截断", "截断:停 2280 秒应截到 900"),
    ("手机号不认人", "认人 / 时间:"),
    ("库里已有的不算重复", "重跑:"),
    ("browse_check 不认真数据", "真数据只报缺口:导入过之后"),
]


def main():
    print("小程序埋点导入 · 纯函数 + 库副本真入口(真库不碰)\n" + "=" * 72)
    n = 一_纯函数() + 二三_真入口()
    for x in 说: print(f"  · {x}")
    for x in bad: print(f"  {R}❌ {x}{D}")
    if n < 样本下限:
        print(f"{R}❌ 一个都没验到 —— 不是「都对」,是没东西可验{D}"); return 1
    if bad:
        print(f"{R}❌ {len(bad)} 处不对{D}"); return 1
    print(f"{G}✅ 小程序埋点导入:认人 / 误点 / 截断 / 去重 / 干跑不写 / 真数据只报缺口{D}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
