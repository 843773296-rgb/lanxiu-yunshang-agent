#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工厂回传接收写口的检查 —— 在库的**临时副本**上跑,真库一行都不碰(同 order_write_check)。

钉的几件事:
    活写口   拿一张工厂还没回过任何消息的生产中订单,亲手按乱序、缺单号、重发的顺序喂回传,
             看它暂存、放行、拒收、只记一次;生产 / 发货时间记的是工厂报的时间
    闸       后台直接把定制单「生产中→已生产」→ 被状态机拦下(FACTORY_GATE),只认回传
    该催     工厂没回接单的单在该催清单里;回了就出来
    数据     过了生产的定制单,每一步都有收下的回传撑着;模拟工厂那一批每条都和它记的预期对得上
    不外露   模拟工厂那一侧的表(相当于答案)不出现在任何工具 / 接口代码里
"""
import os, sys, shutil, sqlite3, tempfile, glob

HERE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys_db
if HERE not in _sys_db.path: _sys_db.path.append(HERE)
from dbpath import 路径 as _库路径   # 11-28 库路径单源第 28 批:拷副本的源走 backend/dbpath(不设 LANXIU_DB 时仍是真库)
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "knowledge"), ROOT]

咬合 = [
    ("把订单状态机上的工厂回传闸去掉(生产中→已生产不再看有没有回传)", "后台直接改「生产中→已生产」被拦(只认工厂回传)"),
    ("让接收写口不再回头放行暂存的回传", "完工到了 → 暂存的质检通过被放行,订单到待发货"),
    ("生产时间记成收到消息的时间,不记工厂报的时间", "生产时间记的是工厂报的时间"),
    ("接收写口不再把接单方传给口径", "接单的是检查厂,别家报完工 → 挂异常,订单不动"),
    ("人工回退不连带作废已收的回传", "回退后工厂重新报发出 → 收下(不会被当成重复)"),
    ("撤回时顺手把订单状态也退回去", "工厂撤回一条发出 → 收下,那条作废,**订单状态不自动退**"),
    ("延期后仍按原承诺日判超期", "延期到以后 → 不再算该催"),
    ("查订单只给回传记录,不给算好的进度", "查订单带出按今天算好的「离承诺完工日已经过了几天」"),
]

FAIL, N = [], [0]
import sys as _s, os as _o
_s.path.insert(0, _o.path.dirname(_o.path.abspath(__file__)))
from seed import TODAY as 今天      # 世界的今天,不写死(2026-09-24 起世界每天平移)
# ⚠️ **人造用例有自己的「今天」,而且必须写死。**
# 下面那些用例里的消息时间是硬编码的(「2026-08-20 接单、承诺 09-20」),
# 它们和一个固定的今天是一整套 —— 跟着世界走的话,同一批用例每天的含义都不同,
# 「发出时间晚于今天 → 拒收」今天成立、明天就不成立了。
# **判真实数据用世界的今天,判人造用例用用例自己的今天** —— 两者是两回事。
用例今天 = "2026-08-31"


def ck(name, ok, extra=""):
    N[0] += 1
    print(f"  {'✅' if ok else '❌'} {name}{('  ' + str(extra)[:140]) if extra else ''}")
    if not ok: FAIL.append(name)


def main():
    print("工厂回传接收写口 · 检查(在库的临时副本上跑,真库不动)")
    print("=" * 84)
    数据(_库路径())
    tmp = tempfile.mkdtemp(prefix="fact-")
    T = os.path.join(tmp, "lanxiu.db")
    shutil.copy(_库路径(), T)
    try:
        活写口(T)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    不外露()
    print()
    if FAIL:
        print(f"\033[31m❌ 工厂回传 {len(FAIL)} 处不符合预期(验了 {N[0]} 条)\033[0m")
        for f in FAIL: print(f"   · {f}")
        sys.exit(1)
    print(f"\033[32m✅ 工厂回传 {N[0]} 条全过\033[0m —— 只认回传、乱序能放行、重发只记一次、该催的都在")


def 数据(D):
    c = sqlite3.connect(D)
    # 过了生产的定制单,每一步都有收下的回传撑着(状态在哪一档 → 要有哪几步)
    要 = {"已生产": ("完工",), "待发货": ("完工", "质检通过"), "已发货": ("完工", "质检通过", "发出"),
         "待完成": ("完工", "质检通过", "发出"), "完成": ("完工", "质检通过", "发出")}
    n = 缺 = 0; 例 = []
    for oid, st in c.execute("SELECT id, status FROM ordr WHERE kind='定制品订单' AND status IN "
                             "('已生产','待发货','已发货','待完成','完成')"):
        n += 1
        有 = {r[0] for r in c.execute("SELECT event FROM factory_msg WHERE order_id=? AND result='收下'", (oid,))}
        少 = [e for e in 要[st] if e not in 有]
        if 少:
            缺 += 1
            if len(例) < 3: 例.append((oid[-6:], st, 少))
    ck("过了生产的定制单,每一步都有收下的工厂回传撑着", n > 0 and not 缺, f"验了 {n} 张;缺的 {缺} 张 {例}")
    同号 = c.execute("""SELECT COUNT(*) FROM (SELECT order_id, tracking_no FROM pkg
                         WHERE void_at IS NULL AND tracking_no IS NOT NULL
                         GROUP BY order_id, tracking_no HAVING COUNT(*)>1)""").fetchone()[0]
    ck("同一张单的两个包裹不共用一个快递单号", 同号 == 0, f"{同号} 组")
    无号 = c.execute("SELECT COUNT(*) FROM factory_msg WHERE event='发出' AND result='收下' "
                    "AND COALESCE(tracking_no,'')=''").fetchone()[0]
    ck("收下的发出回传都带物流单号", 无号 == 0, 无号)
    tot, bad = c.execute("SELECT COUNT(*), SUM(CASE WHEN expect NOT LIKE '%→%' AND expect!='该催' "
                         "AND got!=expect THEN 1 ELSE 0 END) FROM factory_outbox").fetchone()
    ck("模拟工厂那一批每条都和它记的预期对得上", tot and not bad, f"{tot} 条,对不上 {bad or 0}")
    毛病 = {r[0] for r in c.execute("SELECT DISTINCT flaw FROM factory_outbox WHERE flaw!=''")}
    少 = {"重复发", "换号重发", "乱序:质检先到", "发出没单号", "未来时间", "时间倒挂", "查无此单", "已取消的单",
         "别家报完工", "车间在制却报完工", "件不属于这张单", "整批延期", "撤回一条完工", "更正快递单号"} - 毛病
    ck("十四种毛病每种都有样本(没样本那一支等于没测)", not 少, 少 or "")
    # ── 包裹(业务 09-23 分批发货)。**签收那一侧的闸靠这几条**:老单恰好一个包裹、包裹件加起来 = 订单行
    n老 = 坏 = 0; 例 = []
    for oid, in c.execute("""SELECT DISTINCT order_id FROM pkg WHERE pkg_id LIKE 'P0-%' AND void_at IS NULL"""):
        n老 += 1
        包 = [r[0] for r in c.execute("SELECT pkg_id FROM pkg WHERE order_id=? AND void_at IS NULL", (oid,))]
        件 = c.execute("SELECT COUNT(*) FROM pkg_item WHERE pkg_id IN (%s)" % ",".join("?" * len(包)), 包).fetchone()[0]
        行 = c.execute("SELECT COUNT(*) FROM ordr_item WHERE order_id=?", (oid,)).fetchone()[0]
        if not 包 or 件 != 行:
            坏 += 1
            if len(例) < 3: 例.append((oid[-6:], f"{len(包)} 个包裹 / 包里 {件} 件 / 订单 {行} 件"))
    ck("老单的包裹里的件加起来 = 订单行(多件的拆成两个包裹)", n老 > 0 and not 坏,
       f"验了 {n老} 张;对不上 {坏} 张 {例}")
    多 = c.execute("SELECT COUNT(*) FROM (SELECT order_id FROM pkg WHERE void_at IS NULL "
                  "GROUP BY order_id HAVING COUNT(*)>1)").fetchone()[0]
    # **不止一张** —— 只有一张的话,任何一次动到它,页面夹具、写口检查、签收评测题一起失去样本,
    # 而红出来的理由指不到真凶(2026-09-24 实测:一次误写真库就让两边同时红)
    ck("分批发货的活用例不止一张(单点样本会让两边一起红)", 多 >= 3, f"{多} 张")
    漏 = c.execute("""SELECT COUNT(*) FROM pkg p WHERE p.void_at IS NULL
                      AND NOT EXISTS(SELECT 1 FROM pkg_item i WHERE i.pkg_id=p.pkg_id)""").fetchone()[0]
    ck("没有空包裹(里面一件都没有)", 漏 == 0, 漏)
    延 = c.execute("SELECT COUNT(*) FROM factory_delay").fetchone()[0]
    ck("有延期通知的活用例", 延 > 0, f"{延} 条")
    撤 = c.execute("SELECT COUNT(*) FROM factory_msg WHERE void_at IS NOT NULL").fetchone()[0]
    ck("有被撤回作废的回传", 撤 > 0, f"{撤} 条")
    # 查订单带出按演示世界今天算好的进度 —— 09-22 评测:原来只给记录,模型拿机器日期算成「过期一个月」(实际 3 天)
    import api
    过 = c.execute("SELECT order_id, promise_date FROM factory_msg WHERE event='接单' AND result='收下' "
                  "AND promise_date < ? AND order_id IN (SELECT id FROM ordr WHERE status='生产中') LIMIT 1",
                  (今天,)).fetchone()
    if 过:
        import datetime as _d
        差 = (_d.date.fromisoformat(今天) - _d.date.fromisoformat(过[1][:10])).days
        进 = (api.get_order(过[0]).get("工厂回传") or {}).get("进度") or {}
        ck("查订单带出按今天算好的「离承诺完工日已经过了几天」", 进.get("离承诺完工日") == f"已经过了 {差} 天", 进)
    else:
        # 11-15 夜补:原来这里没有 else —— 库里碰巧没有逾期的生产中单时,**这条判据一声不响地不跑**。
        # 现在明说;代码对不对改由「活写口」那段在副本上自造一张逾期单来验(那一组永远有样本)。
        print("  ⏸ 库里现在没有过了承诺完工日的生产中单 —— 这一条在真库上**不适用,不是通过**(副本上自造的那条照验)")

    # ── 说明里复述的日期,必须等于同一行的字段 ───────────────────────
    # 2026-09-24 平移演示世界时露出来:两张不同的单,reason 里写着**同一个**完工日,
    # 而那天正是造数据那天的机器日期。根因是 run_journey 先按机器时钟把回传收下来、
    # 再按剧本回填 promise_date,**却没回填复述它的那句话**。
    # reason 是页面和助手给人看的那一句 —— 所以错的正是被人读到的那一半,
    # 而结构化字段是对的,任何按字段做的检查都查不出来。
    坏 = c.execute("""SELECT COUNT(*) FROM factory_msg WHERE event='接单'
                      AND promise_date IS NOT NULL AND reason LIKE '工厂接单,承诺%'
                      AND reason <> '工厂接单,承诺 '||promise_date||' 完工'""").fetchone()[0]
    ck("回传说明里的完工日 = 同一行的 promise_date", 坏 == 0,
       f"{坏} 条对不上 —— **改了字段没改复述它的那句话**,两者会静默分家")
    c.close()


def 活写口(T):
    import factory_inbox as fi, server, oplog
    for m in (fi, server, oplog): m.DB = T
    c = sqlite3.connect(T)
    # 按性质挑:一张工厂还没回过任何消息的生产中定制单,**然后在副本里把它的开工日挪到用例时间线上**。
    # ⚠️ 原来是挑「按**用例今天**算、开工超过 5 天」的真实单 —— 真实单跟着世界每天往后平移,
    # 用例今天写死在 08-31,2026-10-01 起一张都挑不出来了(CI 当天红)。
    # **真实数据和人造时间线混在一个判据里,就会被日期拆开。** 这里是副本,改它不碰真库。
    # ⚠️ 还要**车间没有在制工单** —— 有在制工单的单报完工会挂异常(绣片 / 手绘没交),后面那串用例全跟着走偏。
    # 原来没写这条,是挑到的那张碰巧没有;2026-10-02 加 SKU 让数据挪位,挑到了一张有在制工单的,12 条连锁红
    r = c.execute("""SELECT o.id FROM ordr o
                     WHERE o.kind='定制品订单' AND o.status='生产中'
                       AND NOT EXISTS(SELECT 1 FROM factory_msg f WHERE f.order_id=o.id)
                       AND NOT EXISTS(SELECT 1 FROM workorder w WHERE w.ref=o.id AND w.status='在制')
                     ORDER BY o.id LIMIT 1""").fetchone()
    ck("有一张工厂还没回过消息的生产中定制单", bool(r))
    if not r: return
    import datetime as _dt
    开 = (_dt.date.fromisoformat(用例今天) - _dt.timedelta(days=10)).isoformat() + " 10:00"
    c.execute("UPDATE ordr SET cut_at=?, audit_at=COALESCE(audit_at, ?) WHERE id=?", (开, 开, r[0]))
    c.commit()
    oid = r[0]
    别 = c.execute("""SELECT o.id FROM ordr o WHERE o.kind='定制品订单' AND o.status='生产中' AND o.id!=?
                      AND NOT EXISTS(SELECT 1 FROM factory_msg f WHERE f.order_id=o.id AND f.result='收下'
                                     AND f.event='完工') ORDER BY o.id LIMIT 1""", (oid,)).fetchone()
    ck("没回接单、开工超过 3 天 → 在该催清单里", oid in {x["订单"] for x in fi.该催清单(用例今天)})
    if 别:
        x = server.transit("bk-order", 别[0], "已生产", {"by": "检查"}, actor="检查")
        ck("后台直接改「生产中→已生产」被拦(只认工厂回传)", x.get("code") == "FACTORY_GATE", x.get("reason"))

    M = lambda 号, 事, t, **k: dict(消息号=号, 订单号=oid, 事件=事, 时间=t, 工厂="检查厂", **k)
    server.DB = T
    ck("接单 → 收下,订单不动", fi.收(M("C1", "接单", "2026-08-20 09:00", 承诺完工日="2026-09-20"), 用例今天)["结论"] == "收下"
       and c.execute("SELECT status FROM ordr WHERE id=?", (oid,)).fetchone()[0] == "生产中")
    ck("回了接单、没过承诺日 → 不在该催清单里", oid not in {x["订单"] for x in fi.该催清单(用例今天)})
    # 谁接的单谁报(自有工坊和外发工厂都有,业务 09-22)
    ck("接单的是检查厂,别家报完工 → 挂异常,订单不动",
       fi.收(dict(M("Cx", "完工", "2026-08-27 10:00"), 工厂="别家厂"), 用例今天)["结论"] == "挂异常"
       and c.execute("SELECT status FROM ordr WHERE id=?", (oid,)).fetchone()[0] == "生产中")
    ck("质检通过比完工先到 → 暂存", fi.收(M("C2", "质检通过", "2026-08-29 10:00"), 用例今天)["结论"] == "暂存")
    ck("完工早于开工 → 拒收(时间倒挂)",
       fi.收(M("C0", "完工", "2020-01-01 10:00"), 用例今天)["结论"] == "拒收")
    r = fi.收(M("C3", "完工", "2026-08-28 15:00"), 用例今天)
    st = c.execute("SELECT status, produced_at FROM ordr WHERE id=?", (oid,)).fetchone()
    ck("完工到了 → 暂存的质检通过被放行,订单到待发货", r["结论"] == "收下" and st[0] == "待发货", st)
    ck("生产时间记的是工厂报的时间", str(st[1]).startswith("2026-08-28 15:00"), st[1])
    ck("同一个消息号再发 → 重复", fi.收(M("C3", "完工", "2026-08-28 15:00"), 用例今天)["结论"] == "重复")
    ck("同一步换个号再发 → 重复", fi.收(M("C3b", "完工", "2026-08-28 15:00"), 用例今天)["结论"] == "重复")
    ck("发出没带物流单号 → 拒收", fi.收(M("C4", "发出", "2026-08-30 10:00"), 用例今天)["结论"] == "拒收")
    ck("发出时间晚于今天 → 拒收", fi.收(M("C5", "发出", "2026-09-05 10:00", 物流单号="SF1"), 用例今天)["结论"] == "拒收")
    r = fi.收(M("C6", "发出", "2026-08-30 10:00", 物流单号="SF123"), 用例今天)
    st = c.execute("SELECT status, shipped_at FROM ordr WHERE id=?", (oid,)).fetchone()
    ck("发出带物流单号 → 订单到已发货,发货时间是工厂报的", r["结论"] == "收下" and st[0] == "已发货"
       and str(st[1]).startswith("2026-08-30 10:00"), st)
    ck("发出建出了一个包裹,件都在里面",
       c.execute("SELECT COUNT(*) FROM pkg_item WHERE pkg_id IN (SELECT pkg_id FROM pkg WHERE order_id=?)",
                 (oid,)).fetchone()[0] == len(fi._全部件(c, oid)))
    ck("收件箱每条都留底(拒收的也在)",
       c.execute("SELECT COUNT(*) FROM factory_msg WHERE order_id=?", (oid,)).fetchone()[0] == 9)

    # ── 人工回退(业务 09-23:发错件 / 到店返工,只有店长能点)──────────
    店长 = dict(zip(("no", "name", "role", "shop"), c.execute(
        "SELECT s.no,s.name,s.role,s.shop FROM staff s JOIN ordr o ON o.shop=s.shop "
        "WHERE o.id=? AND s.role='店长' AND s.status='启用' LIMIT 1", (oid,)).fetchone()))
    顾问 = dict(zip(("no", "name", "role", "shop"), c.execute(
        "SELECT no,name,role,shop FROM staff WHERE role='顾问' AND status='启用' AND shop=? LIMIT 1",
        (店长["shop"],)).fetchone()))
    r = fi.人工回退(oid, "发错件", "发来的是别人的褙子", 顾问, db=T)
    ck("顾问点回退 → 拒", r.get("code") == "ROLLBACK_DENY", r.get("reason"))
    r = fi.人工回退(oid, "发错件", "", 店长, db=T)
    ck("店长不写理由 → 拒", r.get("code") == "ROLLBACK_DENY", r.get("reason"))
    x = server.transit("bk-order", oid, "待发货", {"by": "检查"}, actor="检查")
    ck("后台直接把订单往回改 → 被拦(ROLLBACK_GATE)", x.get("code") == "ROLLBACK_GATE", x.get("reason"))
    r = fi.人工回退(oid, "发错件", "发来的是别人的褙子", 店长, db=T)
    st = c.execute("SELECT status FROM ordr WHERE id=?", (oid,)).fetchone()[0]
    ck("店长按发错件回退 → 退回待发货,连带作废发出那条", r.get("ok") and st == "待发货" and r.get("作废回传"), r.get("reason"))
    ck("回退后包裹作废了",
       c.execute("SELECT COUNT(*) FROM pkg WHERE order_id=? AND void_at IS NULL", (oid,)).fetchone()[0] == 0)
    ck("回退这件事留了痕(订单日志里看得到)",
       any("人工回退" in x["什么"] for x in fi.订单日志(oid, db=T)))
    # 回退之后工厂重发:**不作废的话这里会被判成「这几件收过了」**
    r = fi.收(M("C7", "发出", "2026-08-30 12:00", 物流单号="SF777"), 用例今天)
    ck("回退后工厂重新报发出 → 收下(不会被当成重复)", r["结论"] == "收下", r["理由"])

    # ── 撤回 / 更正 ────────────────────────────────────────────────
    r = fi.收(dict(消息号="C8", 订单号=oid, 事件="撤回", 时间="2026-08-30 13:00", 工厂="检查厂", 原消息号="C7"), 用例今天)
    st = c.execute("SELECT status FROM ordr WHERE id=?", (oid,)).fetchone()[0]
    ck("工厂撤回一条发出 → 收下,那条作废,**订单状态不自动退**", r["结论"] == "收下" and st == "已发货", st)
    ck("撤回把包裹也作废了",
       c.execute("SELECT COUNT(*) FROM pkg WHERE order_id=? AND void_at IS NULL", (oid,)).fetchone()[0] == 0)
    r = fi.收(dict(消息号="C9", 订单号=oid, 事件="更正", 时间="2026-08-30 14:00", 工厂="检查厂",
                  原消息号="C3", 新时间="2026-08-28 16:00"), 用例今天)
    ck("工厂更正完工时间 → 收下并改掉那条", r["结论"] == "收下"
       and c.execute("SELECT at FROM factory_msg WHERE msg_id='C3'").fetchone()[0] == "2026-08-28 16:00", r["理由"])

    # ── 延期通知 + 待通知清单 ──────────────────────────────────────
    另 = c.execute("""SELECT o.id FROM ordr o WHERE o.kind='定制品订单' AND o.status='生产中' AND o.shop=?
                      AND EXISTS(SELECT 1 FROM factory_msg f WHERE f.order_id=o.id AND f.event='接单'
                                 AND f.result='收下') LIMIT 1""", (店长["shop"],)).fetchone()
    if 另:
        o2 = 另[0]
        # ⚠️ 11-15 夜补:**先把这单的原承诺日挪到用例今天之前**(副本上)。
        # 不挪的话原承诺日本来就在以后,「延期后不再算该催」不管延期生效没有都成立 ——
        # 咬合「延期后仍按原承诺日判」改坏了却没红,就是这么查出来的。
        # > 一个真的按新承诺日判的实现,和一个照旧按原承诺日判的,
        # > **在「原承诺日本来就没过」的那张单上长得一模一样。**
        c.execute("UPDATE factory_msg SET promise_date='2026-08-25' WHERE order_id=? AND event='接单' "
                  "AND result='收下'", (o2,)); c.commit()
        ck("延期之前这单是该催的(原承诺日已过 —— 不然下面「不再算该催」验不出延期生效没有)",
           o2 in {x["订单"] for x in fi.该催清单(用例今天, 店长["shop"], db=T)})
        r = fi.收(dict(消息号="C10", 订单号=o2, 事件="延期", 时间="2026-08-30 09:00",
                      工厂=c.execute("SELECT factory FROM factory_msg WHERE order_id=? AND event='接单' "
                                    "AND result='收下' LIMIT 1", (o2,)).fetchone()[0],
                      承诺完工日="2026-09-25", 原因="染厂停产检修"), 用例今天)
        ck("工厂报延期 → 收下,记下原承诺日", r["结论"] == "收下"
           and c.execute("SELECT old_promise FROM factory_delay WHERE order_id=?", (o2,)).fetchone() is not None,
           r["理由"])
        待 = fi.待通知清单(店长["shop"], db=T)
        ck("延期的单进「待通知顾客」清单", any(x["order_id"] == o2 for x in 待), len(待))
        ck("延期到以后 → 不再算该催", o2 not in {x["订单"] for x in fi.该催清单(用例今天, 店长["shop"], db=T)})
        did = [x["id"] for x in 待 if x["order_id"] == o2][0]
        # ⚠️ **判据按「这一条延期」,不是「这张单」。**
        # `标记已通知` 标的是一条延期记录 —— 而一张单可以有多条:
        # 工厂延期两次,顾问就该通知顾客两次,**这是对的行为**。
        #
        # 第一版写的是「这张单从清单里出去」,它一直绿只是因为种子恰好
        # 没给检查挑中的那张单留延期记录。从零重建之后种子给了(at=09-24),
        # 检查又加了一条 C10 —— 标掉一条,另一条还在,**判据当场红,而产品没错**。
        # **判据依赖了夹具的偶然性**:那种判据在夹具变的那天才暴露,
        # 而它暴露时看起来像是功能坏了。
        标前 = {x["id"] for x in fi.待通知清单(店长["shop"], db=T)}
        r标 = fi.标记已通知(did, 顾问, db=T)
        标后 = {x["id"] for x in fi.待通知清单(店长["shop"], db=T)}
        ck("顾问标记已通知 → **这一条**从清单里出去", r标.get("ok")
           and did not in 标后, r标.get("reason"))
        # 顺带钉住:**只出去这一条**,别的不受影响 ——
        # 一个「标一条清一片」的实现在上面那条判据下也是绿的
        ck("只出去这一条(别的待通知记录不受影响)",
           标前 - 标后 == {did}, f"少了 {sorted(标前 - 标后)}")
        ck("已经标过的再标 → 拒", fi.标记已通知(did, 顾问, db=T).get("code") == "DONE")

    # ── 查订单带出算好的进度(副本上自造样本)──────────────────────────
    # 11-15 夜补。「数据」那段的同名判据只在真库**碰巧**有逾期单时才跑 ——
    # > 一条判据,如果它跑不跑取决于库里碰巧有什么,那它不是在验代码。
    # 这里挑一张有接单回传的生产中定制单,把承诺完工日改到世界今天之前 3 天,再按订单号查。
    import api as _api, datetime as _d
    from seed import TODAY as _世界今天
    _api.DB = T
    样 = c.execute("""SELECT f.order_id FROM factory_msg f JOIN ordr o ON o.id=f.order_id
                      WHERE f.event='接单' AND f.result='收下' AND f.void_at IS NULL
                        AND o.kind='定制品订单' AND o.status='生产中' LIMIT 1""").fetchone()
    ck("自造逾期单的样本挑得出来(挑不出来就是没验,不是通过)", bool(样))
    if 样:
        _诺 = str(_d.date.fromisoformat(_世界今天) - _d.timedelta(days=3))
        c.execute("UPDATE factory_msg SET promise_date=? WHERE order_id=? AND event='接单' AND result='收下'",
                  (_诺, 样[0])); c.commit()
        进 = (_api.get_order(样[0]).get("工厂回传") or {}).get("进度") or {}
        ck("查订单带出按今天算好的「离承诺完工日已经过了几天」", 进.get("离承诺完工日") == "已经过了 3 天", 进)
    c.close()


def 不外露():
    # 模拟工厂那一侧的表相当于答案 —— 和 truth 表同一条规矩
    碰 = [p for p in glob.glob(os.path.join(ROOT, "backend", "*.py")) + glob.glob(os.path.join(ROOT, "mcp", "*.py"))
          + glob.glob(os.path.join(ROOT, "agentsite", "*.py"))
          if not p.endswith("_check.py") and "factory_outbox" in open(p, encoding="utf-8").read()]
    ck("模拟工厂的预期表不出现在任何工具 / 接口代码里", not 碰, [os.path.basename(p) for p in 碰])


if __name__ == "__main__":
    main()
