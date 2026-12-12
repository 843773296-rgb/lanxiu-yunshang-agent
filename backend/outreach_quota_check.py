#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多来源总名额 + 三种新来源(交付回访 / 同户家人 / 去年同期)· 库副本上自己造局面验(用户 2026-12-11 一张卡四题)。

**不靠库里当天碰巧有什么**(产品文档 B-134):先把真数据里这三种来源的候选全部挪到很久以前,
再挑一位顾问,把他名下几位客户的订单日期改成要验的形状。真库不碰。

验什么:
1. 交付回访:窗口内的才派(太早 / 太晚的不派)、完成得早的先派、每位顾问每天不超过内层上限、不同意营销的照样回访
2. 总名额:这位顾问当天四种来源合着正好派满总名额,先后照 派单先后(回访 → 同户;去年同期当天排不上)
3. 同户家人:不同意营销的不推;推了的进 90 天冷却;回访不进冷却
4. 同一天再跑一轮:一条不多
5. 第二天:回访接着派剩下的,同一单不派第二次;去年同期排上了
6. 过期没人答 → 收口收得到三种新提醒;顾问答「满意,有新想做的」→ 商机转跟进中
7. 接线:每日上新真的按 回访 → 浏览意向 → 同户 → 去年同期 的顺序调了
"""
import datetime as dt, os, re, shutil, sqlite3, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "knowledge"), os.path.join(ROOT, "tools")]
import api                      # noqa: E402
import opportunity_store as S   # noqa: E402
import oppo_obj as K            # noqa: E402

G, R, D = "\033[32m", "\033[31m", "\033[0m"
久 = "2020-01-01 10:00"      # 夹具自造:把真数据挪开用的「很久以前」,不指向库里任何现成的东西


def _接线():
    """每日上新里四个调用的先后。返回不对的地方。"""
    src = open(os.path.join(ROOT, "tools", "daily_fresh.py"), encoding="utf-8").read()
    位 = [src.find(f"OS.{f}(c, 今)") for f in ("交付回访", "浏览意向回捞", "同户家人回捞", "去年同期回捞")]
    if min(位) < 0:
        return ["接线:每日上新没有把四种来源都调到(交付回访 / 浏览意向 / 同户家人 / 去年同期)"]
    if 位 != sorted(位):
        return ["接线:每日上新调四种来源的先后不是 回访 → 浏览意向 → 同户 → 去年同期"]
    return []


def 跑():
    bad, 说 = [], []
    tmp = tempfile.mkdtemp(prefix="lanxiu-outreach-")
    try:
        db = os.path.join(tmp, "lanxiu.db")
        shutil.copy(api.DB, db)          # 跟着软链拷出一份真的库
        c = sqlite3.connect(db)
        今 = dt.date.fromisoformat(c.execute("SELECT v FROM world_meta WHERE k='world_today'").fetchone()[0])
        c.executescript(S.DDL)
        日 = lambda n: (今 - dt.timedelta(days=n)).isoformat() + " 10:00"   # noqa: E731
        with c:
            # 清场:机器派过的全清;真数据里的定制单全部挪到很久以前 → 三种来源在真数据上没有候选
            问 = ",".join("?" * len(K.派单先后))
            c.execute(f"DELETE FROM opportunity WHERE source IN ({问})", K.派单先后)
            for t in ("infer_recall", "browse_intent_recall", "buy_pref_recall", "opportunity_recall"):
                if c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone():
                    c.execute(f"DELETE FROM {t}")
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='mp_event'").fetchone():
                c.execute("DELETE FROM mp_event")        # 浏览意向不参与这条检查
            c.execute("UPDATE ordr SET created=?, finished_at=CASE WHEN finished_at IS NULL THEN NULL ELSE ? END", (久, 久))
        # 挑顾问:名下同意营销、没注销、有完成的定制单的客户要够(回访 5 + 去年同期 2),另要 4 户「有人做过、有人没做过」
        能 = ("FROM customer cu JOIN account a ON a.id=cu.account_id WHERE a.marketing_consent=1 "
              "AND a.status NOT IN ('注销中','已注销')")
        同户 = {}
        for adv, cust, acc, oid in c.execute(
                f"SELECT cu.advisor_no, cu.id, a.id, MIN(o.id) {能} AND cu.advisor_no IS NOT NULL "
                "AND EXISTS(SELECT 1 FROM wearer w WHERE w.account_id=a.id AND w.customer_id=cu.id AND COALESCE(w.status,'')<>'注销' AND w.id NOT IN "
                "  (SELECT wearer_id FROM ordr WHERE kind='定制品订单' AND wearer_id<>'')) "
                # 一个账户下挂着两位客户档案的户(合并过的账户)不拿来当样本(2026-12-12,照线上的做法从零建库才复现出来):
                # 那种户里没做过定制的家人可能记在**另一位客户**名下、归另一位顾问,同一单只提醒一次 → 提醒派给了别的顾问,
                # 这位顾问的同户只剩 2 条、去年同期补进来 1 条。本机真库里挑中的四户碰巧都不是这种。前两次(已注销 / 在冷却)都猜错了。
                "AND NOT EXISTS(SELECT 1 FROM wearer w3 WHERE w3.account_id=a.id AND COALESCE(w3.customer_id,'')<>cu.id) "
                "AND o.kind='定制品订单' AND o.status='完成' GROUP BY cu.id".replace(
                    能, "FROM customer cu JOIN account a ON a.id=cu.account_id JOIN wearer w2 ON w2.account_id=a.id "
                        "JOIN ordr o ON o.wearer_id=w2.id WHERE a.marketing_consent=1 AND a.status NOT IN ('注销中','已注销')")):
            同户.setdefault(adv, []).append((str(cust), str(oid)))
        单 = {}
        for adv, cust, oid in c.execute(
                f"SELECT cu.advisor_no, cu.id, MIN(o.id) FROM customer cu JOIN account a ON a.id=cu.account_id "
                "JOIN ordr o ON o.customer_id=cu.id WHERE a.marketing_consent=1 AND a.status NOT IN ('注销中','已注销') "
                "AND cu.advisor_no IS NOT NULL AND o.kind='定制品订单' AND o.status='完成' GROUP BY cu.id"):
            单.setdefault(adv, []).append((str(cust), str(oid)))
        # 库里本来就在 90 天冷却里的客户不拿来当样本(2026-12-12:线上从零建的库里,挑中的四户有一户刚被浏览意向推过,
        # 同户只派出 2 条、去年同期补进来 1 条 —— 本机真库里碰巧没有这样的人,所以本机一直绿)。
        # 冷却这道闸本身由下面「推过的人进冷却」那条验,这里只保证样本不被库里现成的推送记录污染。
        def _没在冷却(cust):
            上 = S._上次推送(c, cust)
            return not K.冷却中(S._dt_日(上) if 上 else None, 今)
        同户 = {adv: [x for x in v if _没在冷却(x[0])] for adv, v in 同户.items()}
        单 = {adv: [x for x in v if _没在冷却(x[0])] for adv, v in 单.items()}
        顾问 = None
        for adv in sorted(同户, key=lambda a: -len(同户[a])):
            户客 = {x for x, _ in 同户[adv][:4]}
            剩 = [x for x in 单.get(adv, []) if x[0] not in 户客]
            if len(同户[adv]) >= 4 and len(剩) >= 7:
                顾问, 户们, 剩们 = adv, 同户[adv][:4], 剩[:7]
                break
        if not 顾问:
            return ["没东西可验:找不到哪位顾问名下同时有 4 户「有人做过定制、有人没做过」和另外 7 位有完成定制单的客户 —— 不是「都对」"], True
        访, 年 = 剩们[:5], 剩们[5:7]
        with c:
            # 回访:三单在窗口里(16 / 15 / 14 天前完成)、一单太晚、一单太早;第一位改成不同意营销(回访照样派)
            for (cust, oid), n in zip(访, (K.交付回访_第几天 + 2, K.交付回访_第几天 + 1, K.交付回访_第几天,
                                          K.交付回访_第几天 + K.交付回访_补派天 + 5, K.交付回访_第几天 - 4)):
                c.execute("UPDATE ordr SET finished_at=? WHERE id=?", (日(n), oid))
            c.execute("UPDATE account SET marketing_consent=0 WHERE id=(SELECT account_id FROM customer WHERE id=?)", (访[0][0],))
            # 同户:四户的那一单都在近 30 天内交付;**最先轮到的那一户**改成不同意营销(不许推)—— 放最后的话名额先用完,轮不到它,看不见破坏
            for i, (cust, oid) in enumerate(户们):
                c.execute("UPDATE ordr SET finished_at=? WHERE id=?", (日(3 + i), oid))
            c.execute("UPDATE account SET marketing_consent=0 WHERE id=(SELECT account_id FROM customer WHERE id=?)", (户们[0][0],))
            # 去年同期:两位去年这时候下过定制单,之后没再下
            for cust, oid in 年:
                c.execute("UPDATE ordr SET created=? WHERE id=?", (日(360), oid))
        def 一天(d):
            with c:
                a, _ = S.交付回访(c, d); S.浏览意向回捞(c, d)
                b, _ = S.同户家人回捞(c, d); e, _ = S.去年同期回捞(c, d)
            return a, b, e
        a, b, e = 一天(今)
        说.append(f"顾问 {顾问}:造了 回访 5 单(窗口内 3)/ 同户 4 户(1 户不同意营销)/ 去年同期 2 人;第一天派 回访 {len(a)} · 同户 {len(b)} · 去年同期 {len(e)}")
        if len(a) + len(b) + len(e) < 3:
            return [f"没东西可验:第一天三种来源合着只派出 {len(a) + len(b) + len(e)} 条(下限 3)—— 不是「都对」"], True
        访单 = [x["单号"] for x in a]
        if len(a) != K.交付回访_每顾问每天:
            bad.append(f"回访内层上限:窗口内 3 单、每位顾问每天 {K.交付回访_每顾问每天} 条,第一天派了 {len(a)} 条")
        if set(访单) - {访[0][1], 访[1][1]}:
            bad.append(f"回访先后 / 窗口:该先派完成最早的两单 {[访[0][1], 访[1][1]]},派的是 {访单}")
        if 访[0][1] not in 访单:
            bad.append("回访是服务:不同意营销的那位也该回访,却没派")
        if {x["客户"] for x in b} & {户们[0][0]}:
            bad.append("营销同意:同户家人推给了不同意营销的那一户")
        总 = S.今天已派(c, 今).get(顾问, 0)
        if 总 != K.每顾问每天总名额:
            bad.append(f"总名额:候选足够时这位顾问当天该正好派满 {K.每顾问每天总名额} 条,实际 {总} 条")
        if len(b) != K.每顾问每天总名额 - K.交付回访_每顾问每天 or e:
            bad.append(f"派单先后:回访之后该轮到同户家人把剩下的名额用完、去年同期当天排不上,实际 同户 {len(b)} · 去年同期 {len(e)}")
        if b and S._上次推送(c, b[0]["客户"]) is None:
            bad.append("冷却:同户家人推过的人没进 90 天冷却")
        if a and S._上次推送(c, a[0]["客户"]) is not None:
            bad.append("冷却:交付回访不该计入 90 天冷却")
        a2, b2, e2 = 一天(今)
        if a2 or b2 or e2:
            bad.append(f"名额按天:同一天再跑一轮又派了 {len(a2) + len(b2) + len(e2)} 条")
        明 = 今 + dt.timedelta(days=1)
        a3, b3, e3 = 一天(明)
        if set(x["单号"] for x in a3) & set(访单):
            bad.append("同一单只回访一次:第二天又派了昨天回访过的那一单")
        if 访[2][1] not in [x["单号"] for x in a3]:
            bad.append("顺延:第一天没排上的那一单,第二天该派到")
        if not e3:
            bad.append("顺延:去年同期第一天排不上,第二天名额空出来该派到")
        说.append(f"第二天派 回访 {len(a3)} · 同户 {len(b3)} · 去年同期 {len(e3)}")
        # 模拟顾问答复认不认三种新提醒:另拷一份,把「联系上有结论」拉到 1 —— 两天内每一条都该被答掉,结论必须是这种提醒自己的说法
        c.commit()
        db3 = os.path.join(tmp, "模拟答复.db"); shutil.copy(db, db3)
        import daily_fresh as F
        c3 = sqlite3.connect(db3)
        原比例, F.模拟_联系上有结论 = F.模拟_联系上有结论, 1.0
        try:
            with c3:
                for n in (1, 2, 3):
                    F.模拟顾问答复(c3, 今 + dt.timedelta(days=n))
        finally:
            F.模拟_联系上有结论 = 原比例
        剩, 错 = [], []
        for x in a + b:                                   # 第一天派的,到第三天期限内都轮到过
            kind, ans = c3.execute("SELECT kind, answer FROM opportunity_task WHERE opp_id=?", (x["商机"],)).fetchone()
            if ans is None: 剩.append(kind)
            elif ans not in K.提醒结论[kind]: 错.append((kind, ans))
        c3.close()
        if 剩:
            bad.append(f"模拟答复:三种新提醒没被模拟顾问答到 —— 还挂着 {sorted(set(剩))}(演示世界里它们只会 3 天后自动收口)")
        if 错:
            bad.append(f"模拟答复:答的结论不是这种提醒自己的说法 {错[:3]}")
        # 答复 + 收口
        sid = c.execute("SELECT schedule_id FROM opportunity_task WHERE opp_id=?", (a[0]["商机"],)).fetchone()[0]
        with c:
            ok, 话 = S.按结论处理(c, sid, "满意,有新想做的", 顾问, "她说想再做一条裙子", 今.isoformat())
        st = c.execute("SELECT status FROM opportunity WHERE id=?", (a[0]["商机"],)).fetchone()[0]
        if not ok or st != "跟进中":
            bad.append(f"答复:回访答「满意,有新想做的」后商机应转跟进中,得到 {st}({话})")
        with c:
            收 = S.推断提醒收口(c, 今 + dt.timedelta(days=K.提醒期限天 + 2))
        没收 = [x["商机"] for x in (a[1:] + b + e3) if c.execute(
            "SELECT 1 FROM opportunity WHERE id=? AND status=?", (x["商机"], K.起始状态)).fetchone()]
        if 没收:
            bad.append(f"收口:过期没人答的新来源提醒没被收掉 {没收[:3]}")
        说.append(f"收口收了 {len(收)} 条")
        c.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return bad + _接线(), False, 说


# ── 咬合记录(规格在 tools/bite_specs.json,12-11 锁内重放 6/6 过三关)──
咬合 = [
    ("三种新来源不看总名额 —— 每位顾问每天想派多少派多少(用户 12-11 拍合成一个总名额)",
     "总名额:"),
    ("交付回访不设内层上限 —— 回访把别的来源的名额占光(12-11 副本试跑第一天 40 条占 39)",
     "回访内层上限:"),
    ("同户家人不看营销同意 —— 没同意的也推",
     "营销同意:"),
    ("同一单不去重 —— 同一单第二天又回访一次",
     "同一单只回访一次"),
    ("收口不管三种新提醒 —— 没人答的一直挂着",
     "收口:"),
    ("每日上新不调同户家人 —— 写了没人跑",
     "接线:"),
    ("模拟顾问答复不认三种新提醒 —— 演示世界里没人答,3 天后全部自动收口",
     "模拟答复:三种新提醒没被模拟顾问答到"),
]


def main():
    r = 跑()
    print("多来源总名额 + 交付回访 / 同户家人 / 去年同期 · 库副本上自己造局面(真库不碰)")
    print("=" * 72)
    if len(r) == 2:
        print(f"  {R}❌ {r[0][0]}{D}"); sys.exit(1)
    bad, _, 说 = r
    for x in 说: print(f"  · {x}")
    for x in bad: print(f"  {R}❌ {x}{D}")
    if bad:
        print(f"{R}❌ {len(bad)} 处不对{D}"); sys.exit(1)
    print(f"{G}✅ 多来源总名额:回访窗口 / 先后 / 内层上限 / 总名额 / 营销同意 / 冷却 / 同一天不重派 / 顺延 / 答复 / 模拟答复 / 收口 / 接线(验了 16 条){D}")


if __name__ == "__main__":
    main()
