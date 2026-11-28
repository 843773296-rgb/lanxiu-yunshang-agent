#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下单写口的检查 —— 在库的**临时副本**上跑,真库一行都不碰(同 fitting_write_check)。

按业务 09-22 定的真顺序走一遍:**开单 → 没量就确认(拒)→ 后台改状态绕(拒)→
量下单量体绑到这一件 → 确认(过,进待审核、落付款)**;再钉几种该拒的:
开单前量的体顶上、没说给谁做、别店、标品;没定的单能直接取消。
"""
import os, sys, shutil, sqlite3, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys_db
if HERE not in _sys_db.path: _sys_db.path.append(HERE)
from dbpath import 路径 as _库路径   # 11-28 库路径单源第 28 批:拷副本的源走 backend/dbpath(不设 LANXIU_DB 时仍是真库)
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "knowledge"), ROOT]

咬合 = [
    ("把订单状态机上的下单量体闸去掉(待确认→待审核不再看过闸结果)", "后台改状态同样被拦(不能绕)"),
    ("让开单不要求每一件指明给谁做", "没说给谁做 → 拒"),
    ("让开单不查衣服和穿的人对不对得上", "衣服和穿的人对不上(如女款开给男士)→ 拒"),
    ("重建时不造待确认的演示单(去掉 seed_pending_orders 那一步)", "演示库里有能确认的待确认单,也有被拦的"),
    ("删掉查订单里定制单「已发货」的状态说明", "查已发货的定制单会说明「工厂发往门店、还没到顾客手里」"),
    ("把开单时的 `status != '上架'` 那道闸去掉(待上架的款就能卖)",
     "不是「上架」的款不能下单"),
    ("寄到家也不收运费(运费写死 0)", "寄到家 → 按客户省份收该区运费,合计 = 货品 + 运费"),
    ("运费算不出来时按 0 开单", "寄到家而门槛没配 → 不开单(不按 0 开,不静默免邮)"),
]

FAIL, N = [], [0]


def ck(name, ok, extra=""):
    N[0] += 1
    print(f"  {'✅' if ok else '❌'} {name}{('  ' + str(extra)[:140]) if extra else ''}")
    if not ok: FAIL.append(name)


def main():
    print("下单写口 · 检查(在库的临时副本上跑,真库不动)")
    print("=" * 84)
    tmp = tempfile.mkdtemp(prefix="ordw-")
    T = os.path.join(tmp, "lanxiu.db")
    shutil.copy(_库路径(), T)
    try:
        run(T)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAIL:
        print(f"\033[31m❌ 下单写口 {len(FAIL)} 处不符合预期(验了 {N[0]} 条)\033[0m")
        for f in FAIL: print(f"   · {f}")
        sys.exit(1)
    print(f"\033[32m✅ 下单写口 {N[0]} 条全过\033[0m —— 没量不许确认、后台绕不过、确认即付款进待审核")


def run(T):
    import api, oplog, order_write as ow, measure_write as mw, server, body_gen as B
    for m in (api, oplog, ow, mw, server): m.DB = T
    c = sqlite3.connect(T); c.row_factory = sqlite3.Row
    # 按性质挑:一个本店有顾问、有身体数据同意的成年着装人;一件挂了版型、有尺码表的启用定制款
    w = c.execute("""SELECT w.id wid, w.customer_id cid, w.gender, w.birthday, w.height, cu.shop
                     FROM wearer w JOIN customer cu ON cu.id=w.customer_id
                     WHERE w.birthday <= '2000-01-01'
                       AND EXISTS(SELECT 1 FROM consent k WHERE k.wearer_id=w.id AND k.scope='身体数据'
                                  AND k.revoked_at IS NULL)
                       AND EXISTS(SELECT 1 FROM staff s WHERE s.role='顾问' AND s.status='启用' AND s.shop=cu.shop)
                     ORDER BY w.id LIMIT 1""").fetchone()
    # 款要**和这个人对得上**(业务 09-22:女款不开给男士)—— 按口径挑,不钉死编号;再挑一件对不上的做反例
    import order_place, fix_order_measure as FX
    候选 = c.execute("""SELECT DISTINCT p.spu, p.pattern, p.gender, p.category FROM product p JOIN sku s ON s.spu=p.spu
                       WHERE p.kind='定制品' AND p.pattern IS NOT NULL
                         AND EXISTS(SELECT 1 FROM size_spec z WHERE z.pattern=p.pattern)
                       ORDER BY p.spu""").fetchall()
    配 = lambda x: order_place.穿的人对不对(x["gender"], FX.顶级品类(c, x["category"]), w["gender"],
                                        ow._周岁(w["birthday"], ow._now()))[0] if w else None
    p = next((x for x in 候选 if 配(x) == "可以"), None)
    错配 = next((x for x in 候选 if 配(x) == "不可以"), None)
    标 = c.execute("SELECT spu FROM product WHERE kind!='定制品' ORDER BY spu LIMIT 1").fetchone()
    ck("有合适的着装人和定制款", bool(w and p))
    if not (w and p): return
    顾问 = dict(c.execute("SELECT no,name,role,shop FROM staff WHERE role='顾问' AND status='启用' AND shop=? "
                         "ORDER BY no LIMIT 1", (w["shop"],)).fetchone())
    别店 = c.execute("SELECT no,name,role,shop FROM staff WHERE role='顾问' AND status='启用' AND shop!=? "
                    "ORDER BY no LIMIT 1", (w["shop"],)).fetchone()
    别店 = dict(别店) if 别店 else None

    # 演示库里要有停在「待确认」的活用例,**两面都有**(重建第 20 步 seed_pending_orders 造的)——
    # 只剩能确认的,页面上就看不到闸拦人;只剩被拦的,就看不到确认成功那一支
    待 = [ow.过闸(x[0])[0] for x in c.execute("SELECT id FROM ordr WHERE status='待确认'")]
    ck("演示库里有能确认的待确认单,也有被拦的", "可以" in 待 and any(g != "可以" for g in 待),
       f"{len(待)} 张:能确认 {待.count('可以')}、被拦 {sum(g != '可以' for g in 待)}")
    with api.as_user(顾问): r = api.open_order(w["cid"], [{"spu": p["spu"]}])
    ck("没说给谁做 → 拒", r.get("code") == "NEED_WEARER", r.get("reason"))
    if 别店:
        with api.as_user(别店): r = api.open_order(w["cid"], [{"spu": p["spu"], "wearer_id": w["wid"]}])
        ck("别店顾问不能给本店客户开单", r.get("code") == "OTHER_SHOP", r.get("reason"))
    if 标:
        with api.as_user(顾问): r = api.open_order(w["cid"], [{"spu": 标["spu"], "wearer_id": w["wid"]}])
        ck("标品不走这个入口", r.get("code") == "NOT_CUSTOM", r.get("reason"))
    if 错配:
        with api.as_user(顾问): r = api.open_order(w["cid"], [{"spu": 错配["spu"], "wearer_id": w["wid"]}])
        ck("衣服和穿的人对不上(如女款开给男士)→ 拒", r.get("code") == "WEARER_MISMATCH", r.get("reason"))
    # ── 只许卖上架的款(用户 2026-10-10:50 件新款先全部「待上架」,顾客看不到)──
    # ⚠️ 这一条守的是**唯一承重的那道闸**:按 product.status 过滤的地方,
    # 有 4 处是黑名单 `<>'下架'`、另有 149 处根本不过滤 ——
    # **列表有 149 处,下单口只有 1 处**。闸装在写口:列表漏看见顶多尴尬,
    # 下不成单就不会产生假订单。闸被拿掉的话,待上架的款当场能卖,**而页面一切正常**。
    # **两种状态都要试到**:「下架」是老情况,「待上架」是 10-10 新加的 ——
    # 只试一种的话,另一种能不能卖**看不出来**(而 149 处列表里漏看见是常态)。
    # ⚠️ 断言名是**固定字面量**,状态放进 detail —— 咬合记录要能在脚本里
    # **找到**它右边那句话。第一版写成 f-string(`f"「{态}」的款不能下单"`),
    # 于是「咬合记录」那条元检查当场红:**预期红的那一条在脚本里找不到**。
    # (咬合记录指不到真断言 = 我声称验过,而没人能复现。)
    过闸 = []
    试了 = 0
    for 态 in ("待上架", "下架"):
        未上 = c.execute("SELECT spu, name FROM product WHERE kind='定制品' AND status=? "
                         "ORDER BY spu LIMIT 1", (态,)).fetchone()
        if not 未上:
            过闸.append(f"库里一个「{态}」的定制品都没有 —— 没样本可试")
            continue
        试了 += 1
        with api.as_user(顾问):
            r = api.open_order(w["cid"], [{"spu": 未上[0], "wearer_id": w["wid"]}])
        if r.get("code") != "NOT_ON_SHELF":
            过闸.append(f"「{态}」竟然放过了:{r.get('code')} {r.get('reason')}")
    ck("不是「上架」的款不能下单", 试了 == 2 and not 过闸,
       f"两种状态都试到了(待上架 / 下架)" if (试了 == 2 and not 过闸) else "；".join(过闸))

    # 开单前先录一次量体 —— 拿来顶「下单量体」应当被拒
    需要 = ow.需要的项(p["pattern"])
    ck("这件的版型推得出要量哪几项", bool(需要), 需要)
    体, _ = B.造尺寸(w["gender"], B.周岁(w["birthday"], "2026-08-31"), w["height"], w["wid"])
    值 = {k: 体[k] for k in (需要 or []) if k in 体}
    with api.as_user(顾问): r = api.open_order(w["cid"], [{"spu": p["spu"], "wearer_id": w["wid"]}])
    ck("开单 → 停在待确认", r.get("ok") and r.get("状态") == "待确认", r.get("reason"))
    oid = r.get("订单"); 行 = (r.get("件") or [{}])[0].get("id")
    快 = c.execute("SELECT i.pattern_version, o.source FROM ordr_item i JOIN ordr o ON o.id=i.order_id "
                  "WHERE i.id=?", (行,)).fetchone()
    ck("开单记下版型版本快照(版型改过之后才对得上当初那一版)", 快 and 快[0] is not None, 快 and 快[0])
    ck("渠道写法和字典一致(「门店 Pad」)", 快 and 快[1] == "门店 Pad", 快 and 快[1])
    ck("待确认的单不进 PRD 已付口径(映射到待付款)",
       c.execute("SELECT prd_status FROM ordr WHERE id=?", (oid,)).fetchone()[0] == "待付款")

    ck("查待确认的单会说明「还不算下单」", "不算下单" in (api.get_order(oid).get("状态说明") or ""))
    发 = c.execute("SELECT id FROM ordr WHERE kind='定制品订单' AND status='已发货' LIMIT 1").fetchone()
    if 发:
        ck("查已发货的定制单会说明「工厂发往门店、还没到顾客手里」",
           "工厂发往门店" in (api.get_order(发[0]).get("状态说明") or ""))
    with api.as_user(顾问): r = api.confirm_order(oid, no7day_ack=True)
    ck("没量下单量体就确认 → 拒", r.get("code") == "ORDER_GATE", r.get("reason"))
    r = server.transit("bk-order", oid, "待审核", {}, actor="检查")
    ck("后台改状态同样被拦(不能绕)", r.get("code") == "ORDER_GATE", r.get("reason"))
    ck("被拦后订单还在待确认", c.execute("SELECT status FROM ordr WHERE id=?", (oid,)).fetchone()[0] == "待确认")

    # 把开单时间往后挪,让刚才那种「开单前量的」成立,再绑一次早于开单的量体
    with api.as_user(顾问): r = api.record_measure(w["wid"], 值, "到店", "薄", "赤足", "平静呼气",
                                                  order_id=oid, item=str(行))
    ck("录下单量体并绑到这一件", bool(r.get("ok")), r.get("reason"))
    c.execute("UPDATE ordr SET created='2999-01-01 00:00' WHERE id=?", (oid,)); c.commit()
    with api.as_user(顾问): r = api.confirm_order(oid, no7day_ack=True)
    ck("下单量体早于开单(拿旧量体顶上)→ 拒", r.get("code") == "ORDER_GATE" and "早于开单" in r.get("reason", ""),
       r.get("reason"))
    c.execute("UPDATE ordr SET created='2000-01-01 00:00' WHERE id=?", (oid,)); c.commit()

    with api.as_user(顾问): r = api.confirm_order(oid)
    ck("顾客没单独勾「不适用七天无理由」→ 拒(不默认勾)", r.get("code") == "NO7_ACK", r.get("reason"))
    with api.as_user(顾问): r = api.confirm_order(oid, no7day_ack="true")
    ck("勾选只认布尔 true,字符串 \"true\" 不算", r.get("code") == "NO7_ACK", r.get("reason"))
    # 商机满足扫描接上真实下单(用户 10-12:确认下单当场扫 + 每天兜底)—— 造一条这位客户「跟进中」的商机,
    # 诉求只有颜色(不是认件维度)→ 按「买的是成衣」认,这一单该派一条「满足确认」
    import opportunity_store as OS, worldclock as WC
    OS.建表(c)
    _cat = c.execute("SELECT category FROM product WHERE spu=?", (p["spu"],)).fetchone()[0] or ""
    _opp = OS.从通话建(c, "CHK-SAT-01", w["cid"], 顾问["no"], [("颜色", "红", "想要红一点的")], "1999-12-31 10:00")
    # ⚠️ 商机要早于这张单:扫描只认「有了商机之后下的单」,而上面把这张单的 created 挪到了 2000-01-01 00:00
    c.execute("UPDATE opportunity SET status='跟进中' WHERE id=?", (_opp,)); c.commit()
    with api.as_user(顾问): r = api.confirm_order(oid, no7day_ack=True)
    ck("每件都有为它量的下单量体 → 确认成功", bool(r.get("ok")), r.get("reason"))
    if _cat[:3] in OS.K.成衣品类:
        _派 = r.get("商机满足提醒") or []
        _记 = c.execute("SELECT detail FROM opportunity_task WHERE opp_id=? AND kind='满足确认'", (_opp,)).fetchall()
        ck("确认下单当场扫:她挂着的商机派了「满足确认」,写明是这一单", len(_派) == 1 and len(_记) == 1
           and oid in (_记[0][0] or ""), (_派, _记))
        _日 = open(os.path.join(ROOT, "tools", "daily_fresh.py"), encoding="utf-8").read()
        ck("每天兜底那一步真接在每日任务里(tools/daily_fresh.py 调了满足扫描)", "OS.满足扫描(c, 今)" in _日)
        ck("每天兜底再扫一遍:同一张单不重复派", OS.满足扫描(c, WC.今天()) == [] and
           c.execute("SELECT COUNT(*) FROM opportunity_task WHERE opp_id=? AND kind='满足确认'", (_opp,)).fetchone()[0] == 1)
    else:
        ck("满足扫描的样本:这一单的商品是成衣(否则当场扫那条验不到)", False, f"品类 {_cat}")
    o = dict(c.execute("SELECT status, prd_status, paid_at, received, amount FROM ordr WHERE id=?", (oid,)).fetchone())
    ck("确认后直接进待审核(不走待付款)、落付款", o["status"] == "待审核" and o["prd_status"] == "方案确认中"
       and o["paid_at"] and o["received"] == o["amount"], o)
    with api.as_user(顾问): r = api.confirm_order(oid, no7day_ack=True)
    ck("已确认的单再确认 → 拒", r.get("code") == "BAD_STATE", r.get("reason"))

    with api.as_user(顾问): r = api.open_order(w["cid"], [{"spu": p["spu"], "wearer_id": w["wid"]}])
    r2 = server.transit("bk-order", r.get("订单"), "取消", {"reason": "客户没定"}, actor="检查")
    ck("没定的待确认单能直接取消", bool(r2.get("ok")), r2.get("reason"))

    # ── 运费(业务 2026-10-13:到店取不收,寄到家按运费表收;算不出来不开单)──────────
    # 期望值**不拿 freight.算运费 现算**(那是被测的口径,同源就抓不到实现错)——
    # 直接在副本上把表摆成已知形状:客户放进偏远区,该区运费从表里按省名直读。
    开前 = lambda: c.execute("SELECT COUNT(*) FROM ordr").fetchone()[0]
    件 = [{"spu": p["spu"], "wearer_id": w["wid"]}]
    with api.as_user(顾问): r = api.open_order(w["cid"], 件)
    o = c.execute("SELECT delivery, freight, goods_amount, amount, payable FROM ordr WHERE id=?",
                  (r.get("订单"),)).fetchone()
    ck("不说送法 → 到店取,运费 0、合计 = 货品金额", r.get("ok") and o and o["delivery"] == "配送到店"
       and o["freight"] == 0 and o["amount"] == o["goods_amount"] == o["payable"], dict(o) if o else r)
    偏 = c.execute("SELECT zone, fee FROM freight_zone WHERE status='启用' AND is_fallback=0 AND fee>0 "
                  "AND provinces LIKE '%新疆%'").fetchone()
    ck("运费表里有一个收钱的偏远区(含新疆)可拿来验", bool(偏), tuple(偏) if 偏 else None)
    if 偏:
        c.execute("UPDATE customer SET province='新疆维吾尔自治区' WHERE id=?", (w["cid"],))
        c.execute("UPDATE freight_rule SET free_over=? WHERE id=1", (9e9,)); c.commit()
        with api.as_user(顾问): r = api.open_order(w["cid"], 件, delivery="配送到客户")
        o = c.execute("SELECT delivery, freight, goods_amount, amount, payable FROM ordr WHERE id=?",
                      (r.get("订单"),)).fetchone()
        ck("寄到家 → 按客户省份收该区运费,合计 = 货品 + 运费", r.get("ok") and o and o["delivery"] == "配送到客户"
           and o["freight"] == 偏["fee"] and o["amount"] == o["payable"] == round(o["goods_amount"] + 偏["fee"], 2)
           and r.get("运费") == 偏["fee"], dict(o) if o else r)
        with api.as_user(顾问): r = api.open_order(w["cid"], 件)
        ck("同一位偏远客户到店取 → 照样不收运费", r.get("ok") and r.get("运费") == 0, r)
        c.execute("UPDATE freight_rule SET free_over=0 WHERE id=1"); c.commit()
        with api.as_user(顾问): r = api.open_order(w["cid"], 件, delivery="配送到客户")
        ck("寄到家但够满额门槛 → 免运费", r.get("ok") and r.get("运费") == 0, r)
        c.execute("DELETE FROM freight_rule"); c.commit()
        n0 = 开前()
        with api.as_user(顾问): r = api.open_order(w["cid"], 件, delivery="配送到客户")
        ck("寄到家而门槛没配 → 不开单(不按 0 开,不静默免邮)", r.get("code") == "FREIGHT_UNKNOWN"
           and 开前() == n0, r)
    with api.as_user(顾问): r = api.open_order(w["cid"], 件, delivery="快递到家")
    ck("送法只认登记的两种", r.get("code") == "BAD_DELIVERY", r)


if __name__ == "__main__":
    main()
