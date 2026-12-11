#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""浏览意向回捞(系统每天盯商机)—— 库的临时副本上整条走一遍,真库一行不碰

    python3 backend/browse_intent_check.py

## 为什么要有这个
用户 2026-11-28 拍「做」:系统每天扫小程序浏览,**一周内同一件、加购或收藏了、又回来看了 ≥ 2 次、还没买** →
开一条「待确认」商机、给她的顾问派提醒;每位顾问每天最多 3 条(意向强的先);不同意营销 / 注销不推;
90 天冷却和另两种回捞合着算;提醒过期没人答和购买推断同一套收口;顾问点「客户想看」才转跟进中。

## 查什么(都真调 opportunity_store 里的函数,判据独立用 SQL 重算,不抄一份实现)
1. 扫出来的每一条:那一周真的「加购或收藏 + 看 ≥ 2 次 + 没买 + 在售」(独立 SQL 复核)、同意营销、
   之前不在冷却里、一人一条;每位顾问 ≤ 3;商机是「待确认」+ 来源「浏览意向」;提醒派了、结论清单是那一套
2. 同一天再扫 → 0 条(名额按天,不按次)
3. 第二天:昨天推过的人一个都不再推(冷却)
4. 过期:收口之后这批提醒取消、商机关掉,关闭原因写明「按小程序浏览推断」
5. 顾问答「客户想看,继续跟」→ 商机转跟进中
6. 接线:tools/daily_fresh.收口与放出 先调 模拟顾问答复、再调 推断提醒收口、再调 浏览意向回捞
7. 对照组(用户 12-01 拍「按客户固定分组、补位」):对照的人不派不开商机、只记 CTRL 行;
   每位顾问派了 = min(名额, 她名下不在对照组的候选数)—— 候选在扫之前拷的另一份库上、不设名额不分对照现数
8. 年龄按编号里的扫描日(用户 12-01 拍):日程挪过几晚照样到期收口;冷却看扫描日不看被挪过的 created
9. 想看率:浏览意向效果() 的派了 / 想看 / 自动收口 / 对照组 和库里现数对得上,率 = 想看 ÷ (想看 + 不要了)
10. 模拟顾问答复:扫出当天不答、答了的日程完结且写明演示模拟、同一天重跑不多答、过期不补答
11. 对照比较(用户 12-01 拍口径):手造 推了 A(窗口内买了提醒那件)/ 推了 B(没买)/ 对照 C(窗口内买了别的)/
    推了 D(才扫 5 天,观察中)—— 两个指标的人数 / 买了 / 差值 / 95% 区间手算对上;样本不够写「还不能下结论」,
    够了给结论;只算某位顾问时别人的不进;可见顾问:总部全部 / 店长本店 / 顾问自己;读接口真调了它们(AST)
12. 漏斗(用户 12-02 拍「商机实验补漏斗」):手造 4 次提醒 —— 扫描当天的单、取消的单和预约、窗口外的预约都不算,
    爽约的预约算;六步人数手算对上;只算某位顾问时别人的不进;读接口真调了它、工作台卡真画了它
"""
import ast
import datetime as dt
import json
import os
import shutil
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "knowledge"), os.path.join(ROOT, "tools")]
import api                    # noqa: E402
import opportunity_store as S  # noqa: E402
import oppo_obj as K          # noqa: E402

G, R, D = "\033[32m", "\033[31m", "\033[0m"
bad, 说 = [], []


def 复核(c, cust, spu, 今):
    起 = (今 - dt.timedelta(days=K.浏览意向_窗口天 - 1)).isoformat()
    止 = (今 + dt.timedelta(days=1)).isoformat()
    看, 动 = c.execute("SELECT SUM(event='进入详情'), SUM(event IN ('加购','收藏')) FROM mp_event "
                     "WHERE customer_id=? AND spu=? AND ts>=? AND ts<?", (cust, spu, 起, 止)).fetchone()
    买 = c.execute("SELECT 1 FROM ordr o JOIN ordr_item i ON i.order_id=o.id WHERE o.customer_id=? AND i.spu=? "
                  "AND substr(o.created,1,10)>=? AND o.status NOT IN ('取消','已取消')", (cust, spu, 起)).fetchone()
    架 = c.execute("SELECT status FROM product WHERE spu=?", (spu,)).fetchone()
    return (看 or 0) >= K.浏览意向_最少看几次 and (动 or 0) > 0 and not 买 and 架 and 架[0] == "上架"


def 同意(c, cust):
    r = c.execute("SELECT a.status, a.marketing_consent FROM customer cu JOIN account a ON a.id=cu.account_id "
                  "WHERE cu.id=?", (cust,)).fetchone()
    return bool(r and r[1] and r[0] not in ("注销中", "已注销"))


def 跑():
    tmp = tempfile.mkdtemp()
    db = os.path.join(tmp, "lanxiu.db")
    shutil.copy(api.DB, db)          # 跟着软链拷出一份真的库(不是拷软链)
    c = sqlite3.connect(db)
    try:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='mp_event'").fetchone():
            return ["没东西可验:库里没有 mp_event —— 先跑 python3 tools/backfill_browse.py"], True
        今 = dt.date.fromisoformat(c.execute("SELECT v FROM world_meta WHERE k='world_today'").fetchone()[0])
        S.建表(c); c.executescript(S.DDL)
        # 把库里已有的浏览意向清掉(重建 / 每日上新可能已经扫过),从干净的一天开始
        c.execute("DELETE FROM schedule WHERE id IN (SELECT schedule_id FROM opportunity_task WHERE kind='浏览意向回捞')"); c.execute("DELETE FROM opportunity_task WHERE kind='浏览意向回捞'"); c.execute("DELETE FROM opportunity WHERE source='浏览意向'"); c.execute("DELETE FROM browse_intent_recall"); c.commit()
        # 12-11:四种来源合成一个总名额之后,**别的来源今天派过的也要清** —— 每日上新先派了交付回访 / 同户家人,
        # 顾问的总名额已满,这里就一条浏览意向都扫不出(CI 从零建库、造数跑过每日上新,当天就红在「只扫出 0 条」;本机要到第二天 05:10 之后才显形)
        for 源, 种 in (("交付回访", "交付回访"), ("同户家人", "同户家人回捞"), ("去年同期", "去年同期回捞")):
            c.execute("DELETE FROM schedule WHERE id IN (SELECT schedule_id FROM opportunity_task WHERE kind=?)", (种,))
            c.execute("DELETE FROM opportunity_task WHERE kind=?", (种,)); c.execute("DELETE FROM opportunity WHERE source=?", (源,))
        c.execute("DELETE FROM infer_recall"); c.commit()
        db0 = os.path.join(tmp, "扫之前.db")
        c.execute(f"VACUUM INTO '{db0}'")   # 扫之前的样子,给「补位」现数候选用
        db2 = os.path.join(tmp, "压名额.db")
        shutil.copy(db0, db2)               # 同一个样子再留一份(db0 下面会被「不分对照」那次扫写进去),给「压名额」用
        之前 = {}
        for (u,) in c.execute("SELECT DISTINCT customer_id FROM mp_event"):
            之前[str(u)] = S._上次推送(c, str(u))
        with c:
            出 = S.浏览意向回捞(c, 今)
        说.append(f"世界今天 {今} 扫出 {len(出)} 条")
        if len(出) < 3:
            return [f"没东西可验:只扫出 {len(出)} 条(下限 3)—— 不是「都对」"], True
        人 = [x["客户"] for x in 出]
        if len(set(人)) != len(人):
            bad.append("一人一条:同一个人一次扫出了两条")
        per = {}
        for x in 出:
            per[x["顾问"]] = per.get(x["顾问"], 0) + 1
            if not 复核(c, x["客户"], x["商品"], 今):
                bad.append(f"信号:{x['客户']} × {x['商品']} 那一周并不是「加购或收藏 + 看 ≥ {K.浏览意向_最少看几次} 次 + 没买 + 在售」")
            if not 同意(c, x["客户"]):
                bad.append(f"营销同意:{x['客户']} 没同意营销 / 已注销,却被推了")
            上次 = 之前.get(x["客户"])
            if 上次 and K.冷却中(dt.date.fromisoformat(str(上次)[:10]), 今):
                bad.append(f"冷却:{x['客户']} 在 {str(上次)[:10]} 刚被推过,又推了")
            st = c.execute("SELECT status, source FROM opportunity WHERE id=?", (x["商机"],)).fetchone()
            if not st or st[0] != K.起始状态 or st[1] != "浏览意向":
                bad.append(f"商机:{x['商机']} 应是「{K.起始状态}」+ 来源「浏览意向」,得到 {st}")
            t = c.execute("SELECT schedule_id FROM opportunity_task WHERE opp_id=? AND kind='浏览意向回捞'", (x["商机"],)).fetchone()
            if not t:
                bad.append(f"提醒:{x['商机']} 没派「浏览意向回捞」提醒")
            elif S.可选结论(c, t[0]) != list(K.提醒结论["浏览意向回捞"]):
                bad.append(f"提醒:{x['商机']} 的结论清单不是浏览意向那一套")
        多 = {a: n for a, n in per.items() if n > K.浏览意向_每顾问每天}
        if 多:
            bad.append(f"名额:有顾问一天收到超过 {K.浏览意向_每顾问每天} 条:{多}")
        说.append(f"每位顾问 {sorted(per.values(), reverse=True)}")
        # 7. 对照组 + 补位
        对照 = [r[0] for r in c.execute("SELECT customer_id FROM browse_intent_recall WHERE opp_id LIKE ?",
                                       (f"CTRL-V%-{今:%Y%m%d}",))]
        if not 对照:
            bad.append("对照组:一个人都没记成对照(候选里本该有约两成)")
        if [u for u in 人 if K.浏览意向对照组(u)]:
            bad.append(f"对照组:{[u for u in 人 if K.浏览意向对照组(u)][:3]} 在对照组却派了提醒")
        if [u for u in 对照 if not K.浏览意向对照组(u)]:
            bad.append("对照组:记成对照的人并不在对照组")
        if [u for u in 对照 if c.execute("SELECT 1 FROM opportunity WHERE customer_id=? AND source='浏览意向'", (u,)).fetchone()]:
            bad.append("对照组:对照的人开了商机")
        原名额, 原分组 = K.浏览意向_每顾问每天, K.浏览意向对照组
        c0 = sqlite3.connect(db0)
        K.浏览意向_每顾问每天, K.浏览意向对照组 = 10 ** 6, (lambda u: False)
        try:
            with c0:
                池 = S.浏览意向回捞(c0, 今)
        finally:
            K.浏览意向_每顾问每天, K.浏览意向对照组 = 原名额, 原分组
            c0.close()
        池顾问 = {}
        for x in 池:
            if not K.浏览意向对照组(x["客户"]):
                池顾问[x["顾问"]] = 池顾问.get(x["顾问"], 0) + 1
        差 = {a: (per.get(a, 0), min(K.浏览意向_每顾问每天, n)) for a, n in 池顾问.items()
             if per.get(a, 0) != min(K.浏览意向_每顾问每天, n)}
        if 差:
            bad.append(f"补位:对照组空出的名额没让下一位顶上 —— 顾问 (派了, 应派) {差}")
        说.append(f"对照组 {len(对照)} 人;不分对照的候选 {len(池)} 人")
        # 2. 同一天再扫
        with c:
            再 = S.浏览意向回捞(c, 今)
        if 再:
            bad.append(f"名额按天:同一天再扫又开了 {len(再)} 条")
        # 3. 第二天:先照 05:10 平移把今天这批的日期挪一天,再扫 —— 冷却要挡住昨天那批人,名额不许被挪过来的旧行占掉
        #    (11-30 真库第二次扫 0 条:名额按 created 数,平移后昨天 24 条全算成「今天派的」)
        with c:
            for 表, 列 in (("opportunity", "created"), ("opportunity", "updated"), ("browse_intent_recall", "created")):
                c.execute(f"UPDATE {表} SET {列}=? WHERE {列}=?" + (" AND source='浏览意向'" if 表 == "opportunity" else ""),
                          ((今 + dt.timedelta(days=1)).isoformat(), 今.isoformat()))
        with c:
            明 = S.浏览意向回捞(c, 今 + dt.timedelta(days=1))
        # 「第二天还开不开得出来」不能靠这个库第一天碰巧剩不剩人(12-11 候选 16 人第一天全派完,第二天 0 条是对的,
        # 而原判据照红)。改成自己造「一定有剩」的局面:名额压成 1,凡是手上有 2 个以上候选的顾问第一天必剩人。
        有剩的顾问 = [a for a, n in 池顾问.items() if n >= 2]
        if not 有剩的顾问:
            return ["没东西可验:没有哪位顾问手上有 2 个以上候选,造不出「第一天派不完」—— 不是「都对」"], True
        c2 = sqlite3.connect(db2)
        K.浏览意向_每顾问每天 = 1
        try:
            with c2:
                头 = S.浏览意向回捞(c2, 今)
            with c2:
                头再 = S.浏览意向回捞(c2, 今)
            with c2:
                for 表, 列 in (("opportunity", "created"), ("opportunity", "updated"), ("browse_intent_recall", "created")):
                    c2.execute(f"UPDATE {表} SET {列}=? WHERE {列}=?" + (" AND source='浏览意向'" if 表 == "opportunity" else ""),
                               ((今 + dt.timedelta(days=1)).isoformat(), 今.isoformat()))
            with c2:
                次 = S.浏览意向回捞(c2, 今 + dt.timedelta(days=1))
        finally:
            K.浏览意向_每顾问每天 = 原名额
            c2.close()
        if not 头:
            bad.append("压名额:名额压成 1 之后第一天一条没开")
        # 名额的另两条性质也在「压成 1」这个局面里再验一遍:库里没有哪位顾问的候选超过正常名额时,上面那两处看不见破坏
        if 头再:
            bad.append(f"名额按天:同一天再扫又开了 {len(头再)} 条(名额压成 1)")
        头per = {}
        for x in 头:
            头per[x["顾问"]] = 头per.get(x["顾问"], 0) + 1
        头差 = {a: (头per.get(a, 0), 1) for a in 池顾问 if 头per.get(a, 0) != 1}
        if 头差:
            bad.append(f"补位:对照组空出的名额没让下一位顶上(名额压成 1)—— 顾问 (派了, 应派) {头差}")
        elif not 次:
            bad.append("平移后第二天:一条没开 —— 名额被平移挪过来的昨天那批占了(真跑·11-30 第二次扫 0 条)")
        说.append(f"名额压成 1:第一天 {len(头)} 条、平移后第二天 {len(次)} 条({len(有剩的顾问)} 位顾问第一天派不完)")
        重 = set(人) & {x["客户"] for x in 明}
        if 重:
            bad.append(f"冷却:昨天推过的 {sorted(重)[:3]} 第二天又推了")
        说.append(f"第二天扫出 {len(明)} 条,和昨天重叠 {len(重)}")
        # 5. 顾问答「想看」(先挑一条,答完再测收口 —— 答过的不该被收)
        样 = 出[0]
        sid = c.execute("SELECT schedule_id FROM opportunity_task WHERE opp_id=?", (样["商机"],)).fetchone()[0]
        with c:
            ok, 话 = S.按结论处理(c, sid, "客户想看,继续跟", 样["顾问"] or "SYS", "她说想看看", 今.isoformat())
        st = c.execute("SELECT status FROM opportunity WHERE id=?", (样["商机"],)).fetchone()[0]
        if not ok or st != "跟进中":
            bad.append(f"答复:顾问答「客户想看」后商机应转跟进中,得到 {st}({话})")
        # 4. 过期收口 —— 先照每晚平移把这批日程挪过几晚(用户 12-01 拍:年龄按编号扫描日;按 end_ts 就永远不到期)
        挪 = K.提醒期限天 + 1
        with c:
            for x in 出:
                c.execute("UPDATE schedule SET start_ts=datetime(start_ts, ?), end_ts=datetime(end_ts, ?) WHERE id IN "
                          "(SELECT schedule_id FROM opportunity_task WHERE opp_id=?)", (f"+{挪} days", f"+{挪} days", x["商机"]))
        with c:
            收 = S.推断提醒收口(c, 今 + dt.timedelta(days=挪))
        没收 = []
        for x in 出[1:]:
            r = c.execute("SELECT status, close_reason FROM opportunity WHERE id=?", (x["商机"],)).fetchone()
            if not r or r[0] != "已关闭" or "小程序浏览" not in (r[1] or ""):
                没收.append((x["商机"], r))
        if 没收:
            bad.append(f"收口:过期没人答的 {len(没收)} 条没关掉 / 关闭原因没写明浏览推断:{没收[:2]}")
        if c.execute("SELECT status FROM opportunity WHERE id=?", (样["商机"],)).fetchone()[0] != "跟进中":
            bad.append("收口:顾问已经答过「想看」的那条被收掉了")
        说.append(f"收口收了 {len(收)} 条(含别的推断提醒)")
        # 8b. 冷却按扫描日:created 被挪成明天,编号说 91 天前扫的 → 不在冷却;编号说 10 天前 → 还在
        u = 出[-1]["客户"]
        for 天前, 该冷却 in ((91, False), (10, True)):
            旧 = (今 - dt.timedelta(days=天前)).strftime("%Y%m%d")
            with c:
                c.execute("UPDATE browse_intent_recall SET opp_id=?, created=? WHERE customer_id=?",
                          (f"OP-V{u}-{旧}", (今 + dt.timedelta(days=1)).isoformat(), u))
            上次 = S._上次推送(c, u)
            if K.冷却中(dt.date.fromisoformat(str(上次)[:10]) if 上次 else None, 今 + dt.timedelta(days=1)) != 该冷却:
                bad.append(f"冷却按扫描日:编号说 {天前} 天前推过、created 被挪成明天,应{'在' if 该冷却 else '不在'}冷却里,"
                           f"得到上次推送 {上次}")
        # 9. 想看率 —— 和库里现数对
        效 = S.浏览意向效果(c, 今, 今 + dt.timedelta(days=1))["合计"]
        这批 = [x["商机"] for x in 出 + 明]
        答们 = [c.execute("SELECT answer FROM opportunity_task WHERE opp_id=? AND kind='浏览意向回捞'", (o,)).fetchone()[0] for o in 这批]
        派, 想, 自 = len(这批), 答们.count("客户想看,继续跟"), 答们.count("自动收口")
        if (效["派了"], 效["想看"], 效["自动收口"]) != (派, 想, 自) or 效["想看率"] != ("100%" if 想 and not 效["不要了"] else 效["想看率"]):
            bad.append(f"想看率:浏览意向效果 给 派了/想看/自动收口 {效['派了']}/{效['想看']}/{效['自动收口']}、率 {效['想看率']},"
                       f"库里现数 {派}/{想}/{自}")
        说.append(f"想看率 {效['想看率']}(派 {效['派了']} · 想看 {效['想看']} · 自动收口 {效['自动收口']})")
        # 6. 不设名额再扫一遍(干净的一天、清掉冷却来源),每一条都要过信号复核 ——
        #    有名额时意向强的先进,门槛降到「看 1 次」也挤不进来,那时「信号」那条看不见门槛还在不在(11-28 推前重放挡下)
        c.execute("DELETE FROM schedule WHERE id IN (SELECT schedule_id FROM opportunity_task WHERE kind='浏览意向回捞')"); c.execute("DELETE FROM opportunity_task WHERE kind='浏览意向回捞'"); c.execute("DELETE FROM opportunity WHERE source='浏览意向'"); c.execute("DELETE FROM browse_intent_recall")
        c.execute("DELETE FROM buy_pref_recall"); c.execute("DELETE FROM opportunity_recall"); c.commit()
        原名额 = K.浏览意向_每顾问每天
        K.浏览意向_每顾问每天 = 10 ** 6
        try:
            with c:
                全 = S.浏览意向回捞(c, 今)
        finally:
            K.浏览意向_每顾问每天 = 原名额
        不对 = [x for x in 全 if not 复核(c, x["客户"], x["商品"], 今)]
        说.append(f"不设名额扫出 {len(全)} 条(有名额时 {len(出)})")
        if 不对:
            bad.append(f"信号:不设名额时 {len(不对)} 条不满足「加购或收藏 + 看 ≥ {K.浏览意向_最少看几次} 次 + 没买 + 在售」,"
                       f"如 {不对[0]['客户']} × {不对[0]['商品']}")
        # 10. 模拟顾问答复(拿不设名额那一大批当样本)
        import daily_fresh as F
        # 先拿过期那天调 —— 放在最后调的话,该答的早答完了,「过期不补答」去掉也看不出来
        with c:
            过期 = F.模拟顾问答复(c, 今 + dt.timedelta(days=K.提醒期限天 + 1))
        if 过期:
            bad.append(f"模拟答复:过了期限还补答 {过期}")
        with c:
            当天 = F.模拟顾问答复(c, 今)
        if [1 for x in 全 if c.execute("SELECT answer FROM opportunity_task WHERE opp_id=?", (x["商机"],)).fetchone()[0]]:
            bad.append(f"模拟答复:扫出来当天就答了 {当天}")
        with c:
            F.模拟顾问答复(c, 今 + dt.timedelta(days=1)); F.模拟顾问答复(c, 今 + dt.timedelta(days=2))
        with c:
            再答 = F.模拟顾问答复(c, 今 + dt.timedelta(days=2))
        if 再答:
            bad.append(f"模拟答复:同一天重跑又答了 {再答}")
        答了, 错 = 0, []
        for x in 全:
            sid, ans = c.execute("SELECT schedule_id, answer FROM opportunity_task WHERE opp_id=?", (x["商机"],)).fetchone()
            if ans is None:
                continue
            答了 += 1
            st, sm = c.execute("SELECT status, summary FROM schedule WHERE id=?", (sid,)).fetchone()
            if ans not in K.提醒结论["浏览意向回捞"] or st != "完结" or "演示模拟" not in (sm or ""):
                错.append((sid, ans, st))
        if 错:
            bad.append(f"模拟答复:答了的日程应完结、结论在清单里、总结写明演示模拟,{len(错)} 条不是:{错[:2]}")
        if len(全) >= 20 and not (0.4 <= 答了 / len(全) <= 0.9):
            bad.append(f"模拟答复:{len(全)} 条里答了 {答了} 条,离拟定的约七成(六成有结论 + 一成没联系上)太远")
        说.append(f"模拟答复:{len(全)} 条里答了 {答了} 条")
        return bad, False
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)


def 查对照比较():
    import math
    tmp = tempfile.mkdtemp()
    db = os.path.join(tmp, "lanxiu.db")
    shutil.copy(api.DB, db)
    c = sqlite3.connect(db)
    out = []
    try:
        今 = dt.date.fromisoformat(c.execute("SELECT v FROM world_meta WHERE k='world_today'").fetchone()[0])
        S.建表(c); c.executescript(S.DDL)
        c.execute("DELETE FROM browse_intent_recall")
        人 = [r for r in c.execute("SELECT cu.id, cu.advisor_no FROM customer cu WHERE merged_into IS NULL AND advisor_no IS NOT NULL "
                                  "AND NOT EXISTS (SELECT 1 FROM ordr o WHERE o.customer_id=cu.id) "
                                  "AND NOT EXISTS (SELECT 1 FROM customer m WHERE m.merged_into=cu.id) ORDER BY id LIMIT 4")]
        if len(人) < 4:
            return ["对照比较:没东西可验 —— 找不到 4 个没下过单的客户当夹具"]
        (A, aA), (B, aB), (C_, aC), (D_, aD) = 人
        spu, 别 = [r[0] for r in c.execute("SELECT spu FROM product ORDER BY spu LIMIT 2")]
        日 = 今 - dt.timedelta(days=40); 码 = 日.strftime("%Y%m%d")
        for oid, cust, adv in ((f"OP-V{A}-{码}", A, aA), (f"OP-V{B}-{码}", B, aB),
                               (f"OP-V{D_}-{(今 - dt.timedelta(days=5)):%Y%m%d}", D_, aD)):
            c.execute("INSERT INTO opportunity(id, customer_id, source, status, advisor_no, created, updated) VALUES(?,?,?,?,?,?,?)",
                      (oid, cust, "浏览意向", K.起始状态, adv, 今.isoformat(), 今.isoformat()))
            c.execute("INSERT INTO browse_intent_recall(opp_id, customer_id, spu, basis, created) VALUES(?,?,?,?,?)", (oid, cust, spu, "{}", 今.isoformat()))
        c.execute("INSERT INTO browse_intent_recall(opp_id, customer_id, spu, basis, created) VALUES(?,?,?,?,?)", (f"CTRL-V{C_}-{码}", C_, spu, '{"对照": true}', 今.isoformat()))
        for oid, cust, 天, 款, 状 in (("ABT-1", A, 3, spu, "完成"), ("ABT-2", C_, 10, 别, "完成"),
                                     ("ABT-3", B, 45, spu, "完成"),       # 窗口外(第 45 天)
                                     ("ABT-4", B, 5, spu, "取消")):      # 取消的不算
            c.execute("INSERT INTO ordr(id, customer_id, status, created) VALUES(?,?,?,?)",
                      (oid, cust, 状, (日 + dt.timedelta(days=天)).isoformat() + " 10:00"))
            c.execute("INSERT INTO ordr_item(order_id, spu, qty) VALUES(?,?,1)", (oid, 款))
        c.commit()
        比 = S.浏览意向对照比较(c, 今)
        任 = 比["指标"]["买了任何东西"]; 那 = 比["指标"]["买了提醒的那件"]
        def 应(m1, n1, m0, n0):
            p1, p0 = m1 / n1, m0 / n0
            半 = 1.96 * math.sqrt(p1 * (1 - p1) / n1 + p0 * (1 - p0) / n0)
            return p1 - p0, (p1 - p0 - 半, p1 - p0 + 半)
        for 名, x, (m1, n1, m0, n0) in (("买了任何东西", 任, (1, 2, 1, 1)), ("买了提醒的那件", 那, (1, 2, 0, 1))):
            差, 区 = 应(m1, n1, m0, n0)
            得 = (x["推了"]["买了"], x["推了"]["人数"], x["对照"]["买了"], x["对照"]["人数"])
            if 得 != (m1, n1, m0, n0) or abs(x["差值"] - 差) > 1e-9 or any(abs(a - b) > 1e-9 for a, b in zip(x["区间"], 区)):
                out.append(f"对照比较:「{名}」应 推了 {m1}/{n1}、对照 {m0}/{n0}、差 {差:.3f} 区间 {区},得到 {得}、{x['差值']}、{x['区间']}")
            if not x["结论"].startswith("还不能下结论"):
                out.append(f"对照比较:每组不到 {K.对照比较_每组够数} 人应写「还不能下结论」,写的是 {x['结论']}")
        if 比["观察中"] != {"推了": 1, "对照": 0}:
            out.append(f"对照比较:才扫 5 天的应算观察中 推了 1,得到 {比['观察中']}")
        原 = K.对照比较_每组够数
        K.对照比较_每组够数 = 1
        try:
            够 = S.浏览意向对照比较(c, 今)["指标"]["买了任何东西"]["结论"]
        finally:
            K.对照比较_每组够数 = 原
        if 够.startswith("还不能"):
            out.append(f"对照比较:样本够了应给结论,还写 {够}")
        只A = S.浏览意向对照比较(c, 今, {str(aA)})["指标"]["买了任何东西"]["推了"]["人数"]
        应A = sum(1 for _, a in ((A, aA), (B, aB)) if str(a) == str(aA))
        if 只A != 应A:
            out.append(f"范围:只算顾问 {aA} 时推了的应 {应A} 人,得到 {只A}")
        店长 = c.execute("SELECT no, shop FROM staff WHERE role='店长' LIMIT 1").fetchone()
        本店 = {str(r[0]) for r in c.execute("SELECT no FROM staff WHERE shop=?", (店长[1],))}
        if (S.可见顾问(c, {"role": "总部运营"}) is not None or S.可见顾问(c, {"role": "店长", "shop": 店长[1], "no": 店长[0]}) != 本店
                or S.可见顾问(c, {"role": "顾问", "no": aA}) != {str(aA)}):
            out.append("可见顾问:应 总部 None(全部)/ 店长本店顾问 / 顾问只有自己")
        说.append(f"对照比较:手造 4 人(推了 2 满 30 天 + 1 观察中、对照 1)逐项对上")
    finally:
        c.close(); shutil.rmtree(tmp, ignore_errors=True)
    # 接线:读接口真调了 可见顾问,并把范围传给两个函数
    src = open(os.path.join(HERE, "server.py"), encoding="utf-8").read()
    i = src.find('if p == "/api/browse-intent-effect":')
    段 = src[i:src.find("if p ==", i + 10)] if i >= 0 else ""
    # 逐个函数看「这一次调用的最后一个实参是 顾问们」—— 原来数 段.count("顾问们)") >= 2,
    # 12-02 加了漏斗第三处调用后,改坏任一处数出来还是 ≥ 2,判据就看不见了(咬合当场抓到)
    import re as _re
    没传 = [f for f in ("浏览意向效果", "浏览意向对照比较", "浏览意向漏斗")
            if not _re.search(_re.escape(f) + r"\([^()]*(?:\([^()]*\)[^()]*)*,\s*顾问们\)", 段)]
    if not (段 and "可见顾问(" in 段) or 没传:
        out.append(f"接线:/api/browse-intent-effect 没按可见顾问把范围传给 {没传 or '(没调 可见顾问)'}")
    return out


def 查接线():
    src = open(os.path.join(ROOT, "tools", "daily_fresh.py"), encoding="utf-8").read()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.FunctionDef) and n.name == "收口与放出":
            调 = [(x.lineno, x.func.attr if isinstance(x.func, ast.Attribute) else x.func.id) for x in ast.walk(n)
                 if isinstance(x, ast.Call) and getattr(x.func, "attr", getattr(x.func, "id", None))
                 in ("模拟顾问答复", "推断提醒收口", "浏览意向回捞")]
            调 = [k for _, k in sorted(调)]
            调 = sorted(set(调), key=调.index)
            if 调 != ["模拟顾问答复", "推断提醒收口", "浏览意向回捞"]:
                return [f"接线:daily_fresh.收口与放出 应依次调 模拟顾问答复 → 推断提醒收口 → 浏览意向回捞,实际 {调} —— 每天没人去扫"]
            return []
    return ["接线:tools/daily_fresh.py 里没有 收口与放出()"]


咬合 = [
    ("扫描不查营销同意", "营销同意:"),
    ("去掉「看 ≥ 2 次」", "信号:"),
    ("名额只按这一次调用数(不算今天已派的)", "名额按天:同一天再扫"),
    ("收口不管浏览意向那一种提醒", "收口:过期没人答的"),
    ("每日上新不再调浏览意向回捞", "接线:daily_fresh.收口与放出"),
    ("漏斗把扫描当天的单也算成推了之后的", "漏斗:派出 / 有结论"),
]


def 查漏斗():
    """12. 漏斗(用户 12-02 拍「商机实验补漏斗」):手造 4 次提醒,期望数手算 ——
    A 40 天前扫、想看、第 5 天到店预约、第 3 天下单 → 走到底;
    B 40 天前扫、不要了、**扫描当天**下的单(不算)、第 2 天的预约取消了(不算)、第 45 天的预约(窗口外,不算);
    C 40 天前扫、没联系上、什么都没有;D 5 天前扫、还没答、第 2 天爽约的预约(算)、第 1 天的单取消了(不算)。"""
    tmp = tempfile.mkdtemp()
    db = os.path.join(tmp, "lanxiu.db")
    shutil.copy(api.DB, db)
    c = sqlite3.connect(db)
    out = []
    try:
        今 = dt.date.fromisoformat(c.execute("SELECT v FROM world_meta WHERE k='world_today'").fetchone()[0])
        S.建表(c); c.executescript(S.DDL)
        c.execute("DELETE FROM opportunity_task WHERE kind='浏览意向回捞'")
        人 = [r for r in c.execute("SELECT cu.id, cu.advisor_no FROM customer cu WHERE merged_into IS NULL AND advisor_no IS NOT NULL "
                                  "AND NOT EXISTS (SELECT 1 FROM ordr o WHERE o.customer_id=cu.id) "
                                  "AND NOT EXISTS (SELECT 1 FROM appointment a WHERE a.customer_id=cu.id) "
                                  "AND NOT EXISTS (SELECT 1 FROM customer m WHERE m.merged_into=cu.id) ORDER BY id LIMIT 4")]
        if len(人) < 4:
            return ["漏斗:没东西可验 —— 找不到 4 个没下过单、没预约过的客户当夹具"]
        (A, aA), (B, aB), (C_, aC), (D_, aD) = 人
        老 = 今 - dt.timedelta(days=40); 新 = 今 - dt.timedelta(days=5)
        for cust, adv, 日, 答 in ((A, aA, 老, "客户想看,继续跟"), (B, aB, 老, "客户不要了"), (C_, aC, 老, "没联系上"), (D_, aD, 新, None)):
            oid = f"OP-V{cust}-{日:%Y%m%d}"
            c.execute("INSERT INTO opportunity(id, customer_id, source, status, advisor_no, created, updated) VALUES(?,?,?,?,?,?,?)",
                      (oid, cust, "浏览意向", K.起始状态, adv, 今.isoformat(), 今.isoformat()))
            c.execute("INSERT INTO opportunity_task(schedule_id, opp_id, kind, created, answer) VALUES(?,?,?,?,?)",
                      (f"FUN-{cust}", oid, "浏览意向回捞", 今.isoformat(), 答))
        for aid, cust, 日, 天, 状 in (("FUN-A1", A, 老, 5, "已完成"), ("FUN-B1", B, 老, 2, "已取消"), ("FUN-B2", B, 老, 45, "已完成"),
                                     ("FUN-D1", D_, 新, 2, "爽约")):
            c.execute("INSERT INTO appointment(id, customer_id, start_ts, status) VALUES(?,?,?,?)",
                      (aid, cust, (日 + dt.timedelta(days=天)).isoformat() + " 14:00", 状))
        for oid, cust, 日, 天, 状 in (("FUN-O1", A, 老, 3, "完成"), ("FUN-O2", B, 老, 0, "完成"), ("FUN-O3", D_, 新, 1, "取消")):
            c.execute("INSERT INTO ordr(id, customer_id, status, created) VALUES(?,?,?,?)",
                      (oid, cust, 状, (日 + dt.timedelta(days=天)).isoformat() + " 10:00"))
        c.commit()
        漏 = S.浏览意向漏斗(c, 今)
        得 = [x["人数"] for x in 漏["步骤"]]
        应 = [4, 3, 2, 1, 2, 1]
        if 得 != 应:
            out.append(f"漏斗:派出 / 有结论 / 联系上 / 想看 / 30 天内预约 / 30 天内下单 应 {应},得到 {得}")
        if 漏["其中还没满30天"] != 1 or 漏["想看的人里下过单"] != {"下过单": 1, "想看": 1}:
            out.append(f"漏斗:还没满 30 天应 1、想看的人里下过单应 1/1,得到 {漏['其中还没满30天']}、{漏['想看的人里下过单']}")
        只A = [x["人数"] for x in S.浏览意向漏斗(c, 今, {str(aA)})["步骤"]][0]
        应A = sum(1 for a in (aA, aB, aC, aD) if str(a) == str(aA))
        if 只A != 应A:
            out.append(f"漏斗范围:只算顾问 {aA} 时派出应 {应A},得到 {只A}")
        说.append(f"漏斗:手造 4 次提醒,六步 {得} 逐项对上(扫描当天的单 / 取消的单和预约 / 窗口外的预约都没算)")
    finally:
        c.close(); shutil.rmtree(tmp, ignore_errors=True)
    src = open(os.path.join(HERE, "server.py"), encoding="utf-8").read()
    i = src.find('if p == "/api/browse-intent-effect":')
    段 = src[i:src.find("if p ==", i + 10)] if i >= 0 else ""
    if "浏览意向漏斗(" not in 段 or "漏斗=" not in 段:
        out.append("接线:/api/browse-intent-effect 没调 浏览意向漏斗、或没把它放进返回")
    页 = open(os.path.join(HERE, "web", "index.html"), encoding="utf-8").read()
    if "wbFunnel(d.漏斗)" not in 页:
        out.append("接线:工作台卡没画漏斗(wbFunnel(d.漏斗))")
    return out


def main():
    print("浏览意向回捞 · 库副本上走一遍(真库不碰)\n" + "=" * 72)
    b, 空 = 跑()
    b += [] if 空 else 查接线() + 查对照比较() + 查漏斗()
    for x in 说: print(f"  · {x}")
    for x in b: print(f"  {R}❌ {x}{D}")
    if 空:
        print(f"{R}❌ 没东西可验 —— 不是「都对」{D}"); return 1
    if b:
        print(f"{R}❌ {len(b)} 处不对{D}"); return 1
    print(f"{G}✅ 浏览意向回捞:信号 / 同意 / 冷却 / 名额按天 / 答复 / 过期收口 / 每天有人扫 / 对照组补位 / 年龄按扫描日 / 想看率 / 模拟答复 / 对照比较 / 漏斗{D}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
