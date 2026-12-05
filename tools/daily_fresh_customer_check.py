#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每天补新客户(用户 2026-12-04 晚拍「约 3 人,夹在 2–5」)—— 在库副本上真跑 `daily_fresh.生成`,看它造出来的客户档案。

  1. 人数:`生成` 报的新客户数在 2–5 之间,而且 = 回滚台账里记的客户行数 = 库里真多出来的行数
  2. 每一条都照正式建客户入口的样子:潜在 / 普通 / 建档日 = 世界今天 / 手机号 11 位且全库唯一 / 尾号对 /
     门店码对得上门店 / 顾问是那家店在职的顾问
  3. 都过了查重:每一条写进库的(姓名, 手机号)都是 `rules.validate_customer` 放行的那一组;
     **查重不过的那一个没进库**(第一次查重强行判不过,看它有没有照造)
  4. 同一天重跑是同一批(回滚再造,客户号 / 姓名 / 手机号一个不差)
  5. 回滚后新客户(连同那条跟进)删净,客户总数回到原样
  6. 每个新客户当天带一条「首次接待」跟进,按档位重算的口径闲置 0 天(否则当晚被判成流失)
判据比的是「这一轮造的那几条」,不看库里碰巧有什么;样本量 = 造的条数。
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "backend"), os.path.join(ROOT, "knowledge"), os.path.join(ROOT, "fakedata")]
import daily_fresh as DF      # noqa: E402  切库前先 import —— 用副本只改已加载模块的库路径
import rules                  # noqa: E402
import order_mix as OM        # noqa: E402
import worldclock as W        # noqa: E402
import check_copy             # noqa: E402

咬合 = [
    ("查重不过也照造", "查重不过的那一个没进库"),
    ("新客户不记回滚台账", "回滚后新客户删净,客户总数回到原样"),
    ("人数不夹(照日均建档整数造)", "人数在 2–5 之间"),
    ("生成里不调补新客户", "人数在 2–5 之间"),
    ("新客户不带首次接待的跟进", "每个新客户当天都有一条首次接待的跟进(没有的话当晚会被判成流失)"),
    ("建档日不再算一次互动", "没有任何跟进 / 订单,只凭建档日,闲置天数也是 0(建档算一次互动)"),
]

过, 坏 = [], []


def ck(名, ok, 细=""):
    (过 if ok else 坏).append(名)
    print(f"  {'✅' if ok else '❌'} {名}{'  ' + str(细)[:300] if 细 and not ok else ''}")


def main():
    副本 = check_copy.用副本("daily-fresh-customer-")
    c = DF.conn()
    check_copy.确认连的是(c, 副本, "daily_fresh_customer_check")
    DF._建表(c)
    今 = W.今天()
    日 = 今.isoformat()
    护 = set(OM.受保护客户(c))
    with c:
        DF.回滚(c, 日, 说=lambda *a: None)       # 副本里带着真库今天那一批,先撤干净再量
    原数 = c.execute("SELECT count(*) FROM customer").fetchone()[0]
    原号 = {r[0] for r in c.execute("SELECT id FROM customer")}

    # 记下查重放行 / 拒绝了哪些 —— 包的是真函数,不重写规则;第一次强行判不过(看被拒的会不会照造)
    真查重 = rules.validate_customer
    放行, 拒绝, 第几次 = [], [], [0]

    def 记着查(d, existing, actor_role="顾问"):
        第几次[0] += 1
        r = 真查重(d, existing, actor_role=actor_role)
        if 第几次[0] == 1:
            r = (False, "CHECK_FORCED", "检查强行判不过", [])
        (放行 if r[0] else 拒绝).append((d.get("name"), d.get("phone")))
        return r

    def 跑一遍():
        放行.clear(); 拒绝.clear(); 第几次[0] = 0
        rules.validate_customer = 记着查
        try:
            with c:
                计 = DF.生成(c, 今, random.Random(int(今.strftime("%Y%m%d"))), 护, 说=lambda *a: None)
        finally:
            rules.validate_customer = 真查重
        新 = [dict(zip(("id", "name", "phone", "phone_tail", "shop", "shop_code", "advisor_no", "lifecycle", "level", "created"), r))
              for r in c.execute("SELECT id,name,phone,phone_tail,shop,shop_code,advisor_no,lifecycle,level,substr(created,1,10) "
                                 "FROM customer ORDER BY id") if r[0] not in 原号]
        return 计, 新

    print("▸ 人数")
    计, 新 = 跑一遍()
    if 计 is None:
        print("❌ 每天补新客户:生成没跑成(候选取空了)—— 没东西可验,不算过")
        return 1
    n = 计.get("新客户")
    台账 = c.execute("SELECT count(*) FROM daily_fresh_batch WHERE batch=? AND 表='customer' AND 动作='新增'",
                     (DF.批次(日),)).fetchone()[0]
    ck("人数在 2–5 之间", n is not None and 2 <= n <= 5 and len(新) == n, (n, len(新)))
    ck("报的人数 = 回滚台账记的 = 库里真多出来的", n == 台账 == len(新), (n, 台账, len(新)))

    print("▸ 每一条的样子")
    ck("都是 潜在 / 普通 / 建档日 = 世界今天", bool(新) and all((x["lifecycle"], x["level"], x["created"]) == ("潜在", "普通", 日) for x in 新), 新[:2])
    重 = [x["id"] for x in 新 if c.execute("SELECT count(*) FROM customer WHERE phone=?", (x["phone"],)).fetchone()[0] != 1]
    ck("手机号 11 位、全库唯一、尾号对", bool(新) and not 重 and all(len(x["phone"]) == 11 and x["phone"].isdigit() and x["phone_tail"] == x["phone"][-4:] for x in 新), 重 or 新[:2])
    错店 = [x["id"] for x in 新 if not c.execute(
        "SELECT 1 FROM staff WHERE no=? AND role='顾问' AND status='启用' AND shop=?", (x["advisor_no"], x["shop"])).fetchone()
        or not x["shop_code"] or not str(x["shop"]).startswith(str(x["shop_code"]))]
    ck("门店码对得上门店、顾问是那家店在职的顾问", bool(新) and not 错店, 错店)

    缺 = [x["id"] for x in 新 if not c.execute(
        "SELECT 1 FROM followup WHERE customer_id=? AND substr(ts,1,10)=? AND advisor_no=? AND length(ts)=16",
        (x["id"], 日, x["advisor_no"])).fetchone()]
    ck("每个新客户当天都有一条首次接待的跟进(没有的话当晚会被判成流失)", bool(新) and not 缺, 缺)
    import order_mix as _OM
    闲 = {x["id"]: _OM.某天的事实(c, dict(c.execute("SELECT * FROM customer WHERE id=?", (x["id"],)).fetchone()), 今)[1].get("idle_days")
          for x in 新}
    ck("按档位重算的口径,新客户的闲置天数是 0(不是「从没互动过」)", bool(闲) and all(v == 0 for v in 闲.values()), 闲)
    # 建档算一次互动(用户 12-04 拍):把首次接待那条跟进拿掉,只剩建档日,闲置仍是 0;回算建档前一天,这个人还不存在 → 9999
    import datetime as _d
    头 = 新[0]
    c.execute("SAVEPOINT jd")
    c.execute("DELETE FROM followup WHERE customer_id=?", (头["id"],))
    行 = dict(c.execute("SELECT * FROM customer WHERE id=?", (头["id"],)).fetchone())
    只建档 = _OM.某天的事实(c, 行, 今)[1].get("idle_days")
    建档前 = _OM.某天的事实(c, 行, 今 - _d.timedelta(days=1))[1].get("idle_days")
    c.execute("ROLLBACK TO jd")
    c.execute("RELEASE jd")
    ck("没有任何跟进 / 订单,只凭建档日,闲置天数也是 0(建档算一次互动)", 只建档 == 0, 只建档)
    ck("回算建档前一天,建档日不算数(仍是「从没互动过」)", 建档前 == 9999, 建档前)

    print("▸ 查重")
    进库的 = {(x["name"], x["phone"]) for x in 新}
    ck("写进库的每一条都是查重放行的那一组", bool(新) and 进库的 <= set(放行), 进库的 - set(放行))
    ck("查重不过的那一个没进库", bool(拒绝) and not (进库的 & set(拒绝))
       and not any(c.execute("SELECT 1 FROM customer WHERE phone=?", (p,)).fetchone() for _, p in 拒绝), 拒绝)

    print("▸ 重跑 / 回滚")
    第一批 = [(x["id"], x["name"], x["phone"]) for x in 新]
    with c:
        DF.回滚(c, 日, 说=lambda *a: None)
    _, 新2 = 跑一遍()
    ck("同一天重跑是同一批", 第一批 == [(x["id"], x["name"], x["phone"]) for x in 新2], (第一批[:2], 新2[:2]))
    with c:
        DF.回滚(c, 日, 说=lambda *a: None)
    剩 = [i for i, _, _ in 第一批 if c.execute("SELECT 1 FROM customer WHERE id=?", (i,)).fetchone()
          or c.execute("SELECT 1 FROM followup WHERE customer_id=?", (i,)).fetchone()]
    现数 = c.execute("SELECT count(*) FROM customer").fetchone()[0]
    ck("回滚后新客户删净,客户总数回到原样", bool(第一批) and not 剩 and 现数 == 原数, (剩, 现数, 原数))

    print(f"\n样本量:这一轮造了 {len(新)} 个新客户(查重问了 {len(放行) + len(拒绝)} 次,拒了 {len(拒绝)} 次)")
    if 坏:
        print(f"❌ 每天补新客户:{len(坏)} 条不过(验了 {len(过) + len(坏)} 条)")
        return 1
    print(f"✅ 每天补新客户:人数、样子、查重、重跑、回滚都对(验了 {len(过)} 条)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
