# -*- coding: utf-8 -*-
"""商机对象的存取 —— 建表、从一次通话建商机、改状态、转方案。口径在 `knowledge/oppo_obj.py`。

`backend/opportunity.py` 只回答「这通电话里**有没有**商机」;判断成立之后,
商机要成为一个**有生命周期的对象**(intent `opportunity-and-call-notes` 判据 ①):
来源、预估(客户原话里的预算,可空 —— **不给成单概率**)、下一步、关闭原因、搁置等什么。

两张表:

    opportunity        一条商机。沟通发现的必须指回触发它的那次通话(call_id)
    opportunity_need   一条结构化诉求(维度 + 值),**必须带原话**(quote)和出自哪次通话

方案表加一列 `opportunity_id`:转方案时**两头都记**,和「转过单的方案必须指得回订单」同一个形状。
"""
import json, os, sqlite3, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "knowledge")]
import oppo_obj as K

DDL = """
CREATE TABLE IF NOT EXISTS opportunity(
  id          TEXT PRIMARY KEY,
  customer_id TEXT NOT NULL,
  source      TEXT NOT NULL,          -- 沟通发现 / 历史诉求
  call_id     TEXT,                   -- 触发它的那次通话(call_audio.id);沟通发现的必填
  status      TEXT NOT NULL,          -- 见 oppo_obj.状态
  budget      TEXT,                   -- 客户原话里提到的预算,可空;**不给成单概率**
  next_step   TEXT,
  close_reason TEXT,                  -- 已关闭时:客户为什么不要
  wait_for    TEXT,                   -- 搁置等供给时:等什么,JSON {维度: 值}
  scheme_id   TEXT,                   -- 已转方案时:转成的方案
  advisor_no  TEXT,
  confirmed_by TEXT, confirmed_at TEXT,   -- 顾问点头(业务 D5:模型给判断,人点头才算)
  created     TEXT NOT NULL,
  updated     TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS opportunity_need(
  opp_id  TEXT NOT NULL,
  dim     TEXT NOT NULL,              -- 见 oppo_obj.诉求维度
  val     TEXT NOT NULL,
  quote   TEXT NOT NULL,              -- 原话:逐字稿里客户说的那一句
  call_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS opportunity_recall(
  opp_id      TEXT NOT NULL,
  customer_id TEXT NOT NULL,
  spu         TEXT NOT NULL,          -- 哪件上新对上了
  matched     TEXT NOT NULL,          -- 对上了哪几条,JSON {维度: 值}
  quote       TEXT NOT NULL,          -- 凭什么:当初那句原话
  created     TEXT NOT NULL);         -- 提醒发出的时间(冷却按它算)
-- 哪条待办任务是哪条商机的哪一种提醒(回捞 / 满足确认 / 偏好回捞)。
-- 不靠解析任务描述认 —— 描述是给人看的,改一个字就认不出来了
CREATE TABLE IF NOT EXISTS opportunity_task(
  schedule_id TEXT PRIMARY KEY,            -- schedule.id
  opp_id  TEXT NOT NULL,
  kind    TEXT NOT NULL,
  detail  TEXT,                        -- JSON:对上了什么 / 哪张单哪一件 / 哪几条偏好
  created TEXT NOT NULL,
  answer  TEXT, answered_by TEXT, answered_at TEXT);
-- 客户偏好(业务 一·7:买了蓝色算满足想要红色,**同时把红色加进客户偏好**)。
-- **只有顾问在「满足确认」里点了「满足了」才写**,每条带当初那句原话;上新时还能再推一遍。
-- 客户说不要了 → 作废(留着行、写清谁作废的为什么),不删
CREATE TABLE IF NOT EXISTS customer_pref(
  id INTEGER PRIMARY KEY,
  customer_id TEXT NOT NULL,
  dim TEXT NOT NULL, val TEXT NOT NULL,
  quote TEXT NOT NULL,                 -- 当初那句原话
  opp_id TEXT NOT NULL,                -- 从哪条商机来的
  call_id TEXT NOT NULL,
  confirmed_by TEXT NOT NULL,          -- 哪个顾问点的头
  created TEXT NOT NULL,
  retired_at TEXT, retired_by TEXT, retired_reason TEXT);
-- 购买偏好回捞(用户 2026-10-10:「只买红的 → 上新红色就是商机」,方案 B)。
-- **不和 opportunity_recall 混一张表**:那张表的每一行都指得回客户在电话里说的原话、商机都是「搁置等供给」,
-- 好几条检查按这个读;推断出来的偏好没有原话,混进去就得放宽那几条检查。冷却和上限两张表**合着算**
CREATE TABLE IF NOT EXISTS buy_pref_recall(
  opp_id      TEXT NOT NULL,          -- 推出来就开一条「待确认」商机(来源 购买偏好),顾问点头才算
  customer_id TEXT NOT NULL,
  spu         TEXT NOT NULL,
  matched     TEXT NOT NULL,          -- {"颜色": 色系}
  basis       TEXT NOT NULL,          -- 依据:近 24 个月买过几件、几件是这个色系、和店里一般客人比
  ratio       REAL NOT NULL,          -- 倍数(她的比例 ÷ 全店比例)
  created     TEXT NOT NULL);
-- 浏览意向回捞(用户 2026-11-28):一周内同一件加购或收藏、又回来看了几次、还没买 → 开「待确认」商机。
-- 同 buy_pref_recall 一样单独一张表(没有原话,不混进 opportunity_recall);冷却三张表合着算
CREATE TABLE IF NOT EXISTS infer_recall(
  opp_id      TEXT NOT NULL,
  customer_id TEXT NOT NULL,
  kind        TEXT NOT NULL,          -- 交付回访 / 同户家人 / 去年同期(用户 12-11)
  ref         TEXT NOT NULL,          -- 依据的那一单的单号;同一单同一种只派一次
  basis       TEXT NOT NULL,
  created     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS browse_intent_recall(
  opp_id      TEXT NOT NULL,
  customer_id TEXT NOT NULL,
  spu         TEXT NOT NULL,
  basis       TEXT NOT NULL,          -- {"看了几次":…, "一共停留秒":…, "加购了":…, "收藏了":…, "窗口":"起–止"[, "对照": true]}
  created     TEXT NOT NULL);         -- opp_id 以 CTRL-V 开头的是对照组:本该推、没派(用户 12-01),没有对应商机
"""


def 建表(c):
    c.executescript(DDL)
    # scheme.opportunity_id:老库由 backend/migrations/m0005 补(2026-11-17 起这里不再 ALTER;重建流水线在 seed 之后立刻跑迁移)


def 从通话建(c, call_id, 客户, 顾问, 诉求, 时间, 下一步=None, 预算=None):
    """诉求 = [(维度, 值, 原话)]。原话为空的诉求**不收** —— 指不回原话就不进库。返回商机号。"""
    oid = f"OP-{call_id}"
    c.execute("INSERT INTO opportunity(id, customer_id, source, call_id, status, budget, next_step,"
              " advisor_no, created, updated) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (oid, 客户, "沟通发现", call_id, K.起始状态, 预算, 下一步, 顾问, 时间, 时间))
    for 维, 值, 原 in 诉求:
        if 原:
            c.execute("INSERT INTO opportunity_need(opp_id, dim, val, quote, call_id) VALUES(?,?,?,?,?)",
                      (oid, 维, 值, 原, call_id))
    return oid


def 从转写建(c, audio_id):
    """一通录音转写完 → 规则层判一遍(免费、不调模型),是商机就建一条「待确认」挂到这通上。

    **只建「待确认」** —— 业务 D5:模型 / 规则给判断,顾问点头才算。规则层约三成是随口一提,
    那正是顾问点头这一步要拦的。说话人没分出来的不建(分不清哪句是客户说的)。
    返回商机号或 None。同一通重复调用不重复建。
    """
    import opportunity as J, oppo as KO
    r = c.execute("SELECT a.customer_id, t.text, t.speaker_src, a.created FROM call_audio a "
                  "JOIN call_transcript t ON t.audio_id=a.id WHERE a.id=?", (audio_id,)).fetchone()
    if not r or (r[2] or "").startswith("未分"):
        return None
    if c.execute("SELECT 1 FROM opportunity WHERE call_id=?", (audio_id,)).fetchone():
        return None
    是, 码, _ = J.判断(r[1], r[0])
    if not 是:
        return None
    行们 = KO.客户说的(r[1]).splitlines()
    诉求 = [(维, 词, K.原话(行们, 词)) for 词, 维, _ in J.命中维度(KO.客户说的(r[1]))]
    顾问 = (c.execute("SELECT advisor_no FROM customer WHERE id=?", (r[0],)).fetchone() or [None])[0]
    return 从通话建(c, audio_id, r[0], 顾问, 诉求, r[3], 下一步=f"按「{码}」去查店里有没有对得上的款")


def 改状态(c, oid, 到, 时间, 经手人=None, 关闭原因=None, 等什么=None, 方案=None):
    """按口径转状态。返回 (成没成, 一句人话)。**不合口径的不写**。"""
    r = c.execute("SELECT status FROM opportunity WHERE id=?", (oid,)).fetchone()
    if not r:
        return False, f"没有商机 {oid}"
    能, 话 = K.能转吗(r[0], 到)
    if not 能:
        return False, 话
    if 到 == "搁置等供给":
        能, 话 = K.搁置理由合格吗(等什么)
        if not 能:
            return False, 话
    if 到 == "已关闭" and not 关闭原因:
        return False, "关掉商机要写为什么(看了不喜欢 / 嫌贵 / 不需要)—— 不然和「当时没货」分不开"
    if 到 == "已转方案" and not 方案:
        return False, "转方案要指明是哪个方案"
    c.execute("UPDATE opportunity SET status=?, updated=?,"
              # 「等什么」只属于「搁置等供给」:离开这个状态就清掉(10-10 数据工厂抓到:搁置 → 已关闭
              # 时 wait_for 还挂着,于是一条已关闭的商机看起来还在等货 —— 以前红不了,因为没有从搁置关掉的数据)
              " close_reason=COALESCE(?, close_reason),"
              " wait_for=CASE WHEN ?='搁置等供给' THEN COALESCE(?, wait_for) ELSE NULL END,"
              " scheme_id=COALESCE(?, scheme_id),"
              " confirmed_by=CASE WHEN ?='跟进中' AND confirmed_by IS NULL THEN ? ELSE confirmed_by END,"
              " confirmed_at=CASE WHEN ?='跟进中' AND confirmed_at IS NULL THEN ? ELSE confirmed_at END"
              " WHERE id=?",
              (到, 时间, 关闭原因, 到, json.dumps(等什么, ensure_ascii=False) if 等什么 else None, 方案,
               到, 经手人, 到, 时间, oid))
    if 方案:
        c.execute("UPDATE scheme SET opportunity_id=? WHERE id=?", (oid, 方案))
    return True, f"{oid} → {到}"


# ── 商机提醒任务(用户 2026-10-03 定:进顾问的待办,和店长派的活在同一个清单)──────────
def _派提醒(c, oid, kind, note, 今天, detail=None):
    """给这条商机的归属顾问派一条「商机提醒」。**同一条商机同一种提醒,没做完不重复派**。
    归属顾问不在职 → 不指派(进待分配池,店长看得到),不猜一个人。返回任务号或 None。"""
    import datetime as _dt
    if c.execute("SELECT 1 FROM opportunity_task ot JOIN schedule s ON s.id=ot.schedule_id "
                 "WHERE ot.opp_id=? AND ot.kind=? AND s.status='有效'", (oid, kind)).fetchone():
        return None
    r = c.execute("SELECT o.customer_id, cu.shop, cu.advisor_no FROM opportunity o JOIN customer cu ON cu.id=o.customer_id "
                  "WHERE o.id=?", (oid,)).fetchone()
    if not r:
        return None
    cid, shop, adv = r
    在职 = adv and c.execute("SELECT 1 FROM staff WHERE no=? AND status='启用'", (adv,)).fetchone()
    n = c.execute("SELECT COUNT(*) FROM schedule").fetchone()[0]
    sid = f"SC{7000 + n + 1}"
    while c.execute("SELECT 1 FROM schedule WHERE id=?", (sid,)).fetchone():
        n += 1; sid = f"SC{7000 + n + 1}"
    止 = 今天 + _dt.timedelta(days=K.提醒期限天)
    import shop_key as _SK              # 门店码的唯一入口
    c.execute("INSERT INTO schedule(id, type, advisor_no, customer_id, start_ts, end_ts, status, shop, shop_code, "
              "assignee_no, assigned_by, assigned_at, note, ref_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (sid, "商机提醒", adv if 在职 else None, cid, f"{今天} 09:00", f"{止} 18:00", "有效", shop,
               _SK.码(c, shop),
               adv if 在职 else None, "SYS" if 在职 else None, f"{今天} 09:00" if 在职 else None, note, cid))
    c.execute("INSERT INTO opportunity_task(schedule_id, opp_id, kind, detail, created) VALUES(?,?,?,?,?)",
              (sid, oid, kind, json.dumps(detail or {}, ensure_ascii=False), str(今天)))
    return sid


def 可选结论(c, schedule_id):
    """这条任务完成时能选哪几个结论。不是商机提醒 → None。"""
    r = c.execute("SELECT kind FROM opportunity_task WHERE schedule_id=?", (schedule_id,)).fetchone()
    return list(K.提醒结论[r[0]]) if r else None


def 满足扫描(c, 今天, 客户=None):
    """跟进中 / 搁置的商机,客户之后下的单里有一件「认得出是这件事」的 → 派「满足确认」给顾问。
    **只提示,不改状态**(规则判 + 顾问点头)。同一张单只问一次。返回派出去的任务号。

    什么时候跑(用户 2026-10-12 定:当场 + 每天兜底):
      · `order_write.confirm_order` 确认下单后**当场**扫这一位(`客户=`)—— 顾客还在店里,顾问立刻知道
      · `tools/daily_fresh.py` 每天凌晨扫全部 —— 兜住不走「确认下单」的单(小程序 / 标品 / 别的渠道)
    原来只在从零重建时跑一次(`backfill_opportunity`),**平时真下了单,一条都不会被问**。
    同一张单只问一次(看 `opportunity_task.detail.订单`),所以两处都扫不会重复派。"""
    出 = []
    for oid, cid, created in c.execute("SELECT id, customer_id, created FROM opportunity "
                                       "WHERE status IN ('跟进中','搁置等供给')"
                                       + (" AND customer_id=?" if 客户 else "") + " ORDER BY id",
                                       ((客户,) if 客户 else ())).fetchall():
        诉求 = c.execute("SELECT dim, val, quote FROM opportunity_need WHERE opp_id=?", (oid,)).fetchall()
        if not 诉求:
            continue
        问过 = {json.loads(d or "{}").get("订单") for (d,) in c.execute(
            "SELECT detail FROM opportunity_task WHERE opp_id=? AND kind='满足确认'", (oid,))}
        认件 = [(d, v) for d, v, _ in 诉求 if d in K.认件维度]
        for oid_r, spu, sku in c.execute(
                "SELECT r.id, i.spu, i.sku FROM ordr r JOIN ordr_item i ON i.order_id=r.id "
                "WHERE r.customer_id=? AND r.created>=? AND r.status NOT IN ('取消','待付款') "
                "ORDER BY r.created, i.id", (cid, created)).fetchall():
            if oid_r in 问过:
                continue
            if 认件:
                中 = any(满足吗(c, spu, d, v)[0] for d, v in 认件)
            else:
                cat = (c.execute("SELECT category FROM product WHERE spu=?", (spu,)).fetchone() or [""])[0] or ""
                中 = cat[:3] in K.成衣品类
            if not 中:
                continue
            对上, 没对上 = [], []
            for d, v, q in 诉求:
                if d == "颜色":      # 颜色看**买的那一件**的颜色,不看这款有没有别的颜色
                    ok = bool(sku and c.execute("SELECT 1 FROM sku s JOIN color_family f ON f.color=s.color "
                                                "WHERE s.code=? AND f.family=?", (sku, v)).fetchone())
                else:
                    ok = 满足吗(c, spu, d, v)[0]
                (对上 if ok else 没对上).append({"维度": d, "值": v})
            名 = (c.execute("SELECT name FROM product WHERE spu=?", (spu,)).fetchone() or [spu])[0]
            note = (f"客户 {cid} 下单买了「{名}」—— 当初的商机{'对上了 ' + '、'.join(x['值'] for x in 对上) if 对上 else ''}"
                    f"{(';没对上 ' + '、'.join(x['值'] for x in 没对上)) if 没对上 else ''}。"
                    f"这条商机算满足了吗?选「满足了」会把没对上的记进客户偏好,上新时再推")
            t = _派提醒(c, oid, "满足确认", note, 今天,
                        dict(订单=oid_r, 商品=spu, sku=sku, 对上=对上, 没对上=没对上))
            if t:
                出.append(t)
            break          # 一条商机一次只问一张单
    return 出


def 按结论处理(c, schedule_id, 结论, 经手人, 总结, 时间):
    """顾问完成「商机提醒」时选的结论 → 商机怎么走。返回 (成没成, 一句人话)。**结论不在那一种提醒的清单里就不动**。"""
    r = c.execute("SELECT opp_id, kind, detail FROM opportunity_task WHERE schedule_id=?", (schedule_id,)).fetchone()
    if not r:
        return False, f"{schedule_id} 不是商机提醒"
    oid, kind, detail = r
    表 = K.提醒结论[kind]
    if 结论 not in 表:
        return False, f"「{kind}」要选一个结论:{' / '.join(表)}"
    去 = 表[结论]
    d = json.loads(detail or "{}")
    话 = f"{oid}:{结论}"
    if 去 in ("跟进中", "已关闭", "已成交"):
        cur = c.execute("SELECT status FROM opportunity WHERE id=?", (oid,)).fetchone()[0]
        if not (去 == "跟进中" and cur == "跟进中"):
            ok, 话 = 改状态(c, oid, 去, 时间, 经手人=经手人,
                           关闭原因=(f"顾问回访:{总结}" if 去 == "已关闭" else None))
            if not ok:
                return False, 话
        if 去 == "已成交":
            n = 0
            for x in d.get("没对上") or []:
                q = c.execute("SELECT quote, call_id FROM opportunity_need WHERE opp_id=? AND dim=? AND val=? LIMIT 1",
                              (oid, x["维度"], x["值"])).fetchone()
                if q:          # 指不回原话的不进偏好
                    c.execute("INSERT INTO customer_pref(customer_id, dim, val, quote, opp_id, call_id, confirmed_by, created)"
                              " SELECT customer_id, ?, ?, ?, ?, ?, ?, ? FROM opportunity WHERE id=?",
                              (x["维度"], x["值"], q[0], oid, q[1], 经手人, str(时间)[:10], oid))
                    n += 1
            话 += f";{n} 条没对上的诉求记进了客户偏好" if n else ""
    elif 去 == "新开":
        prefs = c.execute("SELECT id, customer_id, dim, val, quote, call_id FROM customer_pref WHERE id IN (%s)"
                          % ",".join("?" * len(d.get("偏好") or [0])), tuple(d.get("偏好") or [0])).fetchall()
        if not prefs:
            return False, "这条提醒指的偏好已经不在了"
        新 = f"OP-P{prefs[0][0]}-{str(时间)[:10].replace('-', '')}"
        c.execute("INSERT INTO opportunity(id, customer_id, source, call_id, status, next_step, advisor_no, "
                  "confirmed_by, confirmed_at, created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (新, prefs[0][1], "历史诉求", prefs[0][5], "跟进中", f"上新 {d.get('新品')} 对上了客户偏好",
                   经手人, 经手人, 时间, 时间, 时间))
        for _, _, dim, val, quote, call in prefs:
            c.execute("INSERT INTO opportunity_need(opp_id, dim, val, quote, call_id) VALUES(?,?,?,?,?)",
                      (新, dim, val, quote, call))
        话 = f"按客户偏好新开商机 {新}(跟进中)"
    elif 去 == "偏好作废":
        c.execute("UPDATE customer_pref SET retired_at=?, retired_by=?, retired_reason=? WHERE id IN (%s)"
                  % ",".join("?" * len(d.get("偏好") or [0])),
                  (str(时间)[:10], 经手人, 总结, *(d.get("偏好") or [0])))
        话 = "客户说不要了 —— 这几条偏好作废,以后上新不再推"
    c.execute("UPDATE opportunity_task SET answer=?, answered_by=?, answered_at=? WHERE schedule_id=?",
              (结论, 经手人, str(时间), schedule_id))
    return True, 话


# ── 回捞:搁置等供给 × 上新(四个闸在 oppo_obj,业务 2026-09-20 D6)──────────────
def 满足吗(c, spu, 维度, 值):
    """这件商品满不满足「维度 = 值」这条诉求。返回 (满不满足, 依据)。查法和判断器的「现在有货」同一套。"""
    if 维度 == "颜色":            # 同色系:色系按 color_family
        r = c.execute("SELECT s.color FROM sku s JOIN color_family f ON f.color=s.color "
                      "WHERE s.spu=? AND f.family=? LIMIT 1", (spu, 值)).fetchone()
        return bool(r), (f"有「{r[0]}」(属{值}色系)" if r else "")
    if 维度 == "形制":
        # pattern.xz 存的是形制编码(XZ09),名字在 craft 表 —— 直接 like 编码永远对不上(10-03 查出)
        r = c.execute("SELECT k.name FROM product p JOIN pattern t ON p.pattern=t.code JOIN craft k ON k.code=t.xz "
                      "WHERE p.spu=? AND (k.name LIKE ? OR k.alias LIKE ?)",
                      (spu, f"%{值}%", f"%{值}%")).fetchone() or c.execute(
                      "SELECT xz FROM product_custom WHERE spu=? AND xz LIKE ?", (spu, f"%{值}%")).fetchone()
        return bool(r), (f"形制「{r[0]}」" if r else "")
    if 维度 == "场合":
        # 场合词表是「婚礼婚服」「日常通勤」这种四字词,人说的是「婚礼」「日常」—— 包含就算
        r = c.execute("SELECT k.name FROM product_scene ps JOIN sys_code k ON k.code=ps.scene "
                      "WHERE ps.spu=? AND k.category='场合' AND (k.name=? OR instr(k.name, ?) > 0) LIMIT 1",
                      (spu, 值, 值)).fetchone()
        return bool(r), (f"挂着「{r[0]}」场合" if r else "")
    if 维度 == "配饰":            # 业务 D4:按分类命中 —— 配饰(C04)下哪个分类名出现在「值」里
        r = c.execute("SELECT k.name FROM product p JOIN category k ON k.code=p.category "
                      "WHERE p.spu=? AND p.category LIKE 'C04%' AND instr(?, k.name) > 0", (spu, 值)).fetchone()
        return bool(r), (f"属「{r[0]}」" if r else "")
    if 维度 == "版型":
        r = c.execute("SELECT t.code, t.name FROM product p JOIN pattern t ON p.pattern=t.code "
                      "WHERE p.spu=? AND (t.code=? OR t.name LIKE ?)", (spu, 值, f"%{值}%")).fetchone()
        return bool(r), (f"版型 {r[0]}「{r[1]}」" if r else "")
    # 面料 / 工艺 / 纹样 / 其余:按商品名粗算(和商机判断的「纹样有没有货」同一个粗法)
    r = c.execute("SELECT name FROM product WHERE spu=? AND name LIKE ?", (spu, f"%{值}%")).fetchone()
    return bool(r), (f"商品名里有「{值}」" if r else "")


def 对得上的在架(c, 维度, 值, n=5):
    """在架商品里哪几款满足「维度 = 值」—— 给研判时找下一步推什么。按商品号排,稳定。返回 [(spu, 名称, 依据)]。"""
    出 = []
    for spu, 名 in c.execute("SELECT spu, name FROM product WHERE status='上架' ORDER BY spu").fetchall():
        ok, 依 = 满足吗(c, spu, 维度, 值)
        if ok:
            出.append((spu, 名, 依))
            if len(出) >= n:
                break
    return 出


def _上次推送(c, cust):
    """冷却按「这位客户上一次被推是哪天」算 —— **两种回捞合着算**:电话里说过的和购买推断的,
    同一个人 90 天内只被推一次,不因为来源不同就推两遍。"""
    a = c.execute("SELECT MAX(created) FROM opportunity_recall WHERE customer_id=?", (cust,)).fetchone()[0]
    # 两种机器推断的按**编号里的扫描日**算(用户 12-01 拍,见 扫描日):created 每晚被平移挪成今天,冷却永远到不了期
    def _推断(表):
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (表,)).fetchone():
            return None
        日 = [扫描日(o, _dt_日(cr)) for o, cr in
              c.execute(f"SELECT opp_id, created FROM {表} WHERE customer_id=?", (cust,))]
        return max(日).isoformat() if 日 else None
    b = _推断("buy_pref_recall")
    # 浏览意向(11-28):第三种回捞,同一个人 90 天内照样只被推一次
    v = _推断("browse_intent_recall")
    # 同户家人 / 去年同期(12-11):也是推销,合着算;交付回访是服务,不算
    n = None
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='infer_recall'").fetchone():
        日 = [扫描日(o, _dt_日(cr)) for o, cr in c.execute(
            "SELECT opp_id, created FROM infer_recall WHERE customer_id=? AND kind IN ('同户家人','去年同期')", (cust,))]
        n = max(日).isoformat() if 日 else None
    return max([x for x in (a, b, v, n) if x] or [None])


def 回捞(c, 新品们, 今天):
    """上新了这些商品 → 哪些搁置的商机该唤醒。返回 [提醒],并记进 opportunity_recall。

    四个闸:只捞「搁置等供给」(**已关闭一条都不碰**)· 诉求在 12 个月内 · 同一客户 90 天内只推一次 ·
    一次最多 50 条(按诉求从新到旧)。「等什么」里的每一条都要对上(全满足才算)。
    """
    import datetime as _dt
    d = lambda x: _dt.date.fromisoformat(str(x)[:10])
    候选 = c.execute("SELECT id, customer_id, wait_for, created FROM opportunity "
                     "WHERE status='搁置等供给' ORDER BY created DESC").fetchall()
    出, 本次客户 = [], set()
    for oid, cust, wf, created in 候选:
        if len(出) >= K.回捞_单次上限:
            break
        if not K.在时效内(d(created), 今天) or cust in 本次客户:
            continue
        上次 = _上次推送(c, cust)
        if K.冷却中(d(上次) if 上次 else None, 今天):
            continue
        等 = json.loads(wf or "{}")
        for spu in 新品们:
            结果 = [满足吗(c, spu, k, v) for k, v in 等.items()]
            if 等 and all(ok for ok, _ in 结果):
                原 = c.execute("SELECT quote FROM opportunity_need WHERE opp_id=? AND dim=? AND val=? LIMIT 1",
                               (oid, *next(iter(等.items())))).fetchone()
                if not 原:
                    break            # 指不回原话的诉求不许进回捞池
                c.execute("INSERT INTO opportunity_recall(opp_id, customer_id, spu, matched, quote, created) "
                          "VALUES(?,?,?,?,?,?)", (oid, cust, spu, json.dumps(等, ensure_ascii=False), 原[0],
                                                   今天.isoformat()))
                出.append(dict(商机=oid, 客户=cust, 新品=spu, 对上了=等, 原话=原[0],
                              依据="；".join(y for _, y in 结果)))
                本次客户.add(cust)
                名 = (c.execute("SELECT name FROM product WHERE spu=?", (spu,)).fetchone() or [spu])[0]
                _派提醒(c, oid, "回捞",
                       f"上新「{名}」({spu})对上了客户等的「{'、'.join(f'{k}={v}' for k, v in 等.items())}」—— "
                       f"当初原话:「{原[0]}」。联系她看看,做完选结论", 今天,
                       dict(新品=spu, 对上=等, 原话=原[0]))
                break
    # ── 偏好回捞:成交过、没对上的那几条(业务 一·7「可以把买过的客户再推一遍」)── 同样四个闸
    for cust, oid, ids, dims, created in c.execute(
            "SELECT customer_id, opp_id, group_concat(id), group_concat(dim || '=' || val, '|'), MIN(created) "
            "FROM customer_pref WHERE retired_at IS NULL GROUP BY customer_id, opp_id ORDER BY MIN(created) DESC").fetchall():
        if len(出) >= K.回捞_单次上限:
            break
        if not K.在时效内(d(created), 今天) or cust in 本次客户:
            continue
        上次 = _上次推送(c, cust)
        if K.冷却中(d(上次) if 上次 else None, 今天):
            continue
        等 = dict(x.split("=", 1) for x in dims.split("|"))
        for spu in 新品们:
            if all(满足吗(c, spu, k, v)[0] for k, v in 等.items()):
                原 = c.execute("SELECT quote FROM customer_pref WHERE id=?", (int(ids.split(",")[0]),)).fetchone()[0]
                c.execute("INSERT INTO opportunity_recall(opp_id, customer_id, spu, matched, quote, created) "
                          "VALUES(?,?,?,?,?,?)", (oid, cust, spu, json.dumps(等, ensure_ascii=False), 原, 今天.isoformat()))
                出.append(dict(商机=oid, 客户=cust, 新品=spu, 对上了=等, 原话=原, 依据="客户偏好(成交过、当时没对上)"))
                本次客户.add(cust)
                名 = (c.execute("SELECT name FROM product WHERE spu=?", (spu,)).fetchone() or [spu])[0]
                _派提醒(c, oid, "偏好回捞",
                       f"上新「{名}」({spu})对上了客户的偏好「{'、'.join(f'{k}={v}' for k, v in 等.items())}」"
                       f"(她买过,但当时没买到这个)—— 原话:「{原}」", 今天,
                       dict(新品=spu, 对上=等, 原话=原, 偏好=[int(x) for x in ids.split(",")]))
                break
    # ── 购买偏好回捞(用户 10-10,方案 B):**排在最后** —— 名额先给电话里亲口说过的 ──
    if len(出) < K.回捞_单次上限:
        出 += 购买偏好回捞(c, 新品们, 今天, 本次客户, min(K.购买推断_单次上限, K.回捞_单次上限 - len(出)))
    return 出


def 购买偏好回捞(c, 新品们, 今天, 已推=None, 名额=None):
    """上新了这几款 → 从购买记录归纳出喜好、对得上新款的客户(用户 10-10)。

    喜好 = 把她近 24 个月买过的衣服交给**商品归纳**(knowledge/traits.py)得出的「规律」——
    颜色、纹样、面料、工艺、形制都算,判法是方案 B(比全店买过的东西明显多)。新款对上她任意一条规律就推。
    每推一位:开一条「待确认」商机(来源 购买偏好)、记 buy_pref_recall、给归属顾问派「购买偏好回捞」提醒。
    **推断不直接算商机** —— 顾问联系后点「客户想看」才转跟进中(和「模型给判断,人点头才算」同一条规矩)。
    闸:和回捞共用 90 天冷却、单次 50 条;**不同意营销触达 / 注销中 / 已注销的不推**(没有账户的也不推:查不到同意)。
    """
    import purchase_pref as P, traits as T, product_summary as PS
    c.executescript(DDL)
    名额 = K.购买推断_单次上限 if 名额 is None else min(名额, K.购买推断_单次上限)
    已推 = set(已推 or ())
    if 名额 <= 0 or not 新品们:
        return []
    起, 止 = P.窗口起点(今天).isoformat(), 今天.isoformat()
    表 = PS.属性表(c)
    新属 = {spu: {d: [v for v, _ in 表[spu]["属性"][d]] for d in T.维度们} for spu in 新品们 if spu in 表}
    if not 新属:
        return []
    对照 = PS.全店买过的占比(c, 起, 止, 表)
    色系 = dict(c.execute("SELECT color, family FROM color_family"))
    每人 = {}
    for cust, spu, col, iid in c.execute(
            "SELECT o.customer_id, i.spu, s.color, i.id FROM ordr o JOIN ordr_item i ON i.order_id=o.id "
            "LEFT JOIN sku s ON s.code=i.sku WHERE o.customer_id IS NOT NULL AND substr(o.created,1,10) BETWEEN ? AND ? "
            "AND o.status NOT IN ('取消','已取消','待付款')", (起, 止)):
        if spu in 表:
            # 她买的那一件:颜色按 SKU,定制品按下单时真选的料 / 工艺 / 颜色(和商品归纳同一个函数,不另写一套)
            每人.setdefault(cust, []).append(PS.买的那件(c, 表, 色系, iid, spu, col))
    候选 = []
    for cust, 件们 in 每人.items():
        if cust in 已推 or len(件们) < T.最少件数:
            continue
        规 = T.归纳(件们, 对照)["规律"]
        if not 规:
            continue
        for spu, 属 in 新属.items():
            中 = P.对上的规律(规, 属)
            if 中:
                候选.append((中[0]["件数"], 中[0]["倍数"], cust, spu, 中))
                break                       # 一个人一次上新只推一款
    # 名额不够时谁先:**证据多的先**(对上那条规律的件数),同样多再看倍数 ——
    # 只按倍数排的话,只买过 3 件、碰巧 2 件棉麻的人(20 倍)会排在买了 9 件、6 件红的老客前面
    候选.sort(key=lambda t: (-t[0], -t[1], t[2]))
    出 = []
    for _, _, cust, spu, 中 in 候选:
        if len(出) >= 名额:
            break
        能 = c.execute("SELECT a.status, a.marketing_consent FROM customer cu JOIN account a ON a.id=cu.account_id "
                       "WHERE cu.id=?", (cust,)).fetchone()
        if not 能 or 能[0] in ("注销中", "已注销") or not 能[1]:
            continue
        上次 = _上次推送(c, cust)
        if K.冷却中(_dt_日(上次) if 上次 else None, 今天):
            continue
        oid = f"OP-B{cust}-{今天.strftime('%Y%m%d')}"
        if c.execute("SELECT 1 FROM opportunity WHERE id=?", (oid,)).fetchone():
            continue
        依据 = ";".join(T.一句话(x) for x in 中) + f"(近 {P.回看月数} 个月她买过的东西,和全店买过的比)"
        对上 = {}
        for x in 中:
            对上.setdefault(x["维度"], x["值"])
        时间 = 今天.isoformat()
        adv = c.execute("SELECT advisor_no FROM customer WHERE id=?", (cust,)).fetchone()
        c.execute("INSERT INTO opportunity(id, customer_id, source, status, next_step, advisor_no, created, updated) "
                  "VALUES(?,?,?,?,?,?,?,?)", (oid, cust, "购买偏好", K.起始状态,
                                              "上新对上了她的购买规律(" + "、".join(f"{k}{v}" for k, v in 对上.items())
                                              + ")—— 联系确认", adv[0] if adv else None, 时间, 时间))
        c.execute("INSERT INTO buy_pref_recall(opp_id, customer_id, spu, matched, basis, ratio, created) VALUES(?,?,?,?,?,?,?)",
                  (oid, cust, spu, json.dumps(对上, ensure_ascii=False), 依据, 中[0]["倍数"], 时间))
        名 = (c.execute("SELECT name FROM product WHERE spu=?", (spu,)).fetchone() or [spu])[0]
        _派提醒(c, oid, "购买偏好回捞",
               f"上新「{名}」({spu})对上了她的购买规律 —— {依据}。这是按购买记录归纳的,不是她说过的;"
               f"联系问问她要不要看,做完选结论", 今天, dict(新品=spu, 对上=对上, 依据=依据, 倍数=中[0]["倍数"]))
        出.append(dict(商机=oid, 客户=cust, 新品=spu, 对上了=对上, 原话=依据, 依据="购买记录归纳(方案 B)"))
    return 出


def _dt_日(x):
    import datetime as _dt
    return _dt.date.fromisoformat(str(x)[:10])


def 扫描日(opp_id, 退回=None):
    """机器推断开的商机,编号尾巴是**扫出来那天**(OP-B…-20260831 / OP-V…-20261129)→ date;没有就返回「退回」。

    为什么不用 created(用户 2026-12-01 拍「按编号里的扫描日算」):每晚 05:10 平移把整列日期往前挪一天,
    推断提醒的 created / 期限跟着挪,于是**永远像今天刚开的** —— 3 天收口、90 天冷却、每天名额全都到不了期
    (12-01 查实:8-31 开的 30 条购买偏好提醒还挂着「12-01 开、12-04 到期」)。编号是文字,平移不动它。
    真实数据不平移,编号日 = created,两种算法结果一样。"""
    import datetime as _dt, re as _re
    m = _re.search(r"-(\d{8})$", opp_id or "")
    if m:
        try:
            return _dt.datetime.strptime(m.group(1), "%Y%m%d").date()
        except ValueError:
            pass
    return 退回


def 浏览意向效果(c, 起, 止, 顾问们=None):
    """浏览意向提醒的「想看率」(用户 11-29 拍「先看想看率」,当周有数,用来调门槛)。按**扫描日**落在 [起, 止] 的算。

    想看率 = 说想看 ÷ (说想看 + 说不要了) —— 分母只算顾问联系上、客户给了态度的;
    没联系上、没人答(自动收口)、还没答的单列,不进分母:它们说明的是「顾问跟不跟得过来」,不是「客户要不要」。
    对照组(CTRL-V…)只报人数 —— 它要 30 天后比「谁买得多」,这里不算。
    ⚠️ 演示世界里的答复是 daily_fresh 按拟定比例模拟的,这个率在演示数据上**不代表任何结论**。"""
    import datetime as _dt
    起, 止 = _dt_日(起), _dt_日(止)
    空 = lambda: {"派了": 0, "想看": 0, "不要了": 0, "没联系上": 0, "自动收口": 0, "还没答": 0}
    名 = {"客户想看,继续跟": "想看", "客户不要了": "不要了", "没联系上": "没联系上", "自动收口": "自动收口"}
    按 = {}
    for oid, adv, ans in c.execute(
            "SELECT t.opp_id, o.advisor_no, t.answer FROM opportunity_task t JOIN opportunity o ON o.id=t.opp_id "
            "WHERE t.kind='浏览意向回捞'").fetchall():
        日 = 扫描日(oid)
        if not 日 or not (起 <= 日 <= 止):
            continue
        if 顾问们 is not None and str(adv) not in 顾问们:
            continue
        x = 按.setdefault(adv or "(没人)", 空())
        x["派了"] += 1
        x[名.get(ans, "还没答")] += 1
    合 = 空()
    for x in 按.values():
        for k in 合:
            合[k] += x[k]
    def 率(x):
        d = x["想看"] + x["不要了"]
        x["想看率"] = f"{x['想看'] / d:.0%}" if d else "—(没人给态度)"
        return x
    对照 = sum(1 for oid, cust in c.execute("SELECT opp_id, customer_id FROM browse_intent_recall WHERE opp_id LIKE 'CTRL-V%'")
             if 起 <= (扫描日(oid) or 起 - _dt.timedelta(days=1)) <= 止
             and (顾问们 is None or str((c.execute("SELECT advisor_no FROM customer WHERE id=?", (cust,)).fetchone() or [None])[0]) in 顾问们))
    return dict(按顾问={a: 率(x) for a, x in sorted(按.items())}, 合计=率(合), 对照组=对照,
                口径="想看率 = 想看 ÷ (想看 + 不要了);按扫描日;对照组只报人数")


def 可见顾问(c, me):
    """工作台按角色定范围(同 arrival_card._可见):总部 → None(全部);店长 → 本店顾问的工号;其余 → 只有自己。"""
    if (me or {}).get("role") == "总部运营":
        return None
    if (me or {}).get("role") == "店长":
        return {str(r[0]) for r in c.execute("SELECT no FROM staff WHERE shop=?", (me.get("shop"),))}
    return {str((me or {}).get("no") or "")}


def 浏览意向对照比较(c, 今天, 顾问们=None):
    """推了的 vs 对照组,扫出来 30 天内谁买得多(用户 12-01 拍口径,台账第一百零四条)。

    只算**扫出来已满 30 天**的;推了的 = 所有派出提醒的人(不管顾问联系上没有 —— 只挑联系上的去比会偏);
    对照组 = CTRL-V 那批。主指标「30 天内下过任何订单」,附「买的正好是提醒的那件」;取消的单不算。
    每组给人数、比例;差值 = 推了的 − 对照,带 95% 区间(两组比例之差的正态近似);
    任一组不到 对照比较_每组够数 → 结论写「还不能下结论」。顾问们给了就只算这些顾问名下的(对照组按客户的顾问归)。"""
    import datetime as _dt, math as _m
    今天 = _dt_日(今天)
    组 = {"推了": [], "对照": []}
    观察中 = {"推了": 0, "对照": 0}
    for oid, cust, spu in c.execute("SELECT opp_id, customer_id, spu FROM browse_intent_recall").fetchall():
        日 = 扫描日(oid)
        if not 日:
            continue
        对照 = oid.startswith("CTRL-V")
        if 顾问们 is not None:
            if 对照:
                adv = (c.execute("SELECT advisor_no FROM customer WHERE id=?", (cust,)).fetchone() or [None])[0]
            else:
                adv = (c.execute("SELECT advisor_no FROM opportunity WHERE id=?", (oid,)).fetchone() or [None])[0]
            if str(adv) not in 顾问们:
                continue
        k = "对照" if 对照 else "推了"
        if 日 + _dt.timedelta(days=K.对照比较_天) > 今天:
            观察中[k] += 1
            continue
        起, 止 = (日 + _dt.timedelta(days=1)).isoformat(), (日 + _dt.timedelta(days=K.对照比较_天)).isoformat()
        人们 = [cust] + [r[0] for r in c.execute("SELECT id FROM customer WHERE merged_into=?", (cust,))]
        占 = ",".join("?" * len(人们))
        单 = c.execute(f"SELECT o.id FROM ordr o WHERE o.customer_id IN ({占}) AND substr(o.created,1,10) BETWEEN ? AND ? "
                      "AND o.status NOT IN ('取消','已取消')", (*人们, 起, 止)).fetchall()
        那件 = bool(单) and bool(c.execute(
            f"SELECT 1 FROM ordr_item WHERE spu=? AND order_id IN ({','.join('?' * len(单))}) LIMIT 1",
            (spu, *[x[0] for x in 单])).fetchone())
        组[k].append((bool(单), 那件))
    def 率(xs, i):
        n = len(xs); m = sum(1 for x in xs if x[i])
        return n, m, (m / n if n else None)
    出 = {"口径": f"扫出来满 {K.对照比较_天} 天的才算;推了的 = 所有派出提醒的人;取消的单不算;"
                  f"每组不到 {K.对照比较_每组够数} 人不下结论",
          "观察中": 观察中, "指标": {}}
    for 名, i in (("买了任何东西", 0), ("买了提醒的那件", 1)):
        n1, m1, p1 = 率(组["推了"], i)
        n0, m0, p0 = 率(组["对照"], i)
        x = {"推了": {"人数": n1, "买了": m1, "比例": p1}, "对照": {"人数": n0, "买了": m0, "比例": p0}}
        if n1 and n0:
            差 = p1 - p0
            半 = 1.96 * _m.sqrt(p1 * (1 - p1) / n1 + p0 * (1 - p0) / n0)
            x["差值"], x["区间"] = 差, (差 - 半, 差 + 半)
        else:
            x["差值"], x["区间"] = None, None
        x["结论"] = ("还不能下结论(两组都满 30 天的还没有)" if not (n1 and n0) else
                    f"还不能下结论(每组要 {K.对照比较_每组够数} 人,现在 {n1} / {n0})"
                    if min(n1, n0) < K.对照比较_每组够数 else
                    ("推了的多买(区间整个在 0 以上)" if x["区间"][0] > 0 else
                     "推了的反而少买(区间整个在 0 以下)" if x["区间"][1] < 0 else "看不出差别(区间跨过 0)"))
        出["指标"][名] = x
    return 出


def 浏览意向漏斗(c, 今天, 顾问们=None):
    """推了的那一组,一步步走到哪了(用户 12-02 拍「商机实验补漏斗」,外部复审 V3.0 5.3)。

    单位 = 一次提醒(一个人一次扫描;90 天冷却内同一个人不会被扫第二次,所以不会重复计)。
    派出提醒 → 顾问有结论(想看 / 不要了 / 没联系上,自动收口的不算)→ 联系上(想看 + 不要了)→ 想看
    → 扫出后 30 天内有预约 → 扫出后 30 天内下过单。
    · 只算扫描日**之后**的预约和订单(扫描当天及之前的不算 —— 那不是推了之后的事);取消的单、取消 / 过期的预约不算;
      爽约的预约算(人约过了)。订单口径同 浏览意向对照比较(只排除取消)。
    · ⚠️ 预约表没有「哪天约的」这一列,只有预约哪天到店 —— 「30 天内有预约」按**预约日期**落在扫描日后 30 天内算,
      扫描之前就约好、恰好落在窗口里的也会算进去。
    · 还没满 30 天的照样算到今天为止,另报「其中还没满 30 天」—— 这些人后两步的数还会涨。
    · 只看漏斗,**不下「推了有没有用」的结论** —— 那要和对照组比(浏览意向对照比较)。"""
    import datetime as _dt
    今天 = _dt_日(今天)
    步 = ["派出提醒", "顾问有结论", "联系上", "想看", "30 天内有预约", "30 天内下过单"]
    数 = dict.fromkeys(步, 0)
    没满 = 0
    想看的下单 = [0, 0]      # [想看的人里下过单, 想看的人数]
    for oid, cust, adv, ans in c.execute(
            "SELECT t.opp_id, o.customer_id, o.advisor_no, t.answer FROM opportunity_task t JOIN opportunity o ON o.id=t.opp_id "
            "WHERE t.kind='浏览意向回捞'").fetchall():
        日 = 扫描日(oid)
        if not 日 or 日 > 今天:
            continue
        if 顾问们 is not None and str(adv) not in 顾问们:
            continue
        数["派出提醒"] += 1
        if ans in ("客户想看,继续跟", "客户不要了", "没联系上"):
            数["顾问有结论"] += 1
        if ans in ("客户想看,继续跟", "客户不要了"):
            数["联系上"] += 1
        想看 = ans == "客户想看,继续跟"
        if 想看:
            数["想看"] += 1
        止日 = 日 + _dt.timedelta(days=K.对照比较_天)
        if 止日 > 今天:
            没满 += 1
        起, 止 = (日 + _dt.timedelta(days=1)).isoformat(), min(止日, 今天).isoformat()
        人们 = [cust] + [r[0] for r in c.execute("SELECT id FROM customer WHERE merged_into=?", (cust,))]
        占 = ",".join("?" * len(人们))
        if c.execute(f"SELECT 1 FROM appointment WHERE customer_id IN ({占}) AND substr(start_ts,1,10) BETWEEN ? AND ? "
                     "AND status NOT IN ('已取消','已过期') LIMIT 1", (*人们, 起, 止)).fetchone():
            数["30 天内有预约"] += 1
        下单 = c.execute(f"SELECT 1 FROM ordr WHERE customer_id IN ({占}) AND substr(created,1,10) BETWEEN ? AND ? "
                        "AND status NOT IN ('取消','已取消') LIMIT 1", (*人们, 起, 止)).fetchone() is not None
        if 下单:
            数["30 天内下过单"] += 1
        if 想看:
            想看的下单[1] += 1
            想看的下单[0] += 下单
    return {"步骤": [{"步": k, "人数": 数[k]} for k in 步], "其中还没满30天": 没满,
            "想看的人里下过单": {"下过单": 想看的下单[0], "想看": 想看的下单[1]},
            "口径": (f"单位是一次提醒;预约和订单只算扫描日之后 {K.对照比较_天} 天内的,取消的不算;"
                   "预约按预约日期算(系统没记是哪天约的);只看走到哪一步,有没有用要和对照组比")}

def 推断提醒收口(c, 今天):
    """**购买推断**派出去的提醒,过了期限没人答 → 自动收口(用户 2026-10-10 定):
    提醒取消(写明原因,不算逾期)、那条「待确认」商机关掉(写明「推断的提醒没人答」)。
    **只管机器推断的**:客户亲口说过的那两种提醒不动 —— 那是她要的东西,没人答就该一直挂着逾期让店长看见。
    谁来调:每天跑一次(每日上新那一步,数据工厂接)。返回收掉的任务号。"""
    import datetime as _dt
    出 = []
    # 到期按**编号里的扫描日 + 提醒期限天**算(用户 12-01 拍):end_ts 每晚被平移挪一天,永远不过期;
    # 编号没有日期尾巴的才退回看 end_ts。浏览意向(用户 11-28 拍「跟购买喜好推荐同一套」)同一个期限、同一种收法
    for kind, 怎么推的 in (("购买偏好回捞", "按购买记录推断"), ("浏览意向回捞", "按小程序浏览推断"),
                         ("交付回访", "按交付日期派"), ("同户家人回捞", "按同户家人推断"), ("去年同期回捞", "按去年同期推断")):
        for sid, oid, end in c.execute(
                "SELECT s.id, t.opp_id, s.end_ts FROM opportunity_task t JOIN schedule s ON s.id=t.schedule_id "
                "WHERE t.kind=? AND t.answer IS NULL AND s.status='有效'", (kind,)).fetchall():
            日 = 扫描日(oid)
            期满 = (日 + _dt.timedelta(days=K.提醒期限天)) if 日 else _dt_日(end)
            if 期满 < 今天:
                _收一条(c, sid, oid, 今天, 怎么推的)
                出.append(sid)
    return 出


def _收一条(c, sid, oid, 今天, 怎么推的):
    c.execute("UPDATE schedule SET status='取消', cancel_reason=? WHERE id=?",
              (f"{怎么推的}的提醒,过了期限没人答 —— 自动收口(用户 10-10 定),不算逾期", sid))
    c.execute("UPDATE opportunity_task SET answer=?, answered_by=?, answered_at=? WHERE schedule_id=?",
              ("自动收口", "SYS", 今天.isoformat(), sid))
    st = c.execute("SELECT status FROM opportunity WHERE id=?", (oid,)).fetchone()
    if st and st[0] == K.起始状态:
        改状态(c, oid, "已关闭", 今天.isoformat(), 经手人="SYS",
               关闭原因=f"{怎么推的}的商机,提醒过期没人答 —— 自动收口(不是客户说不要)")


def 浏览意向回捞(c, 今天):
    """每天扫一遍小程序浏览 → 一周内同一件、加购或收藏了、又回来看了 ≥ 2 次、还没买的人,开「待确认」商机 + 派提醒
    (用户 2026-11-28 拍;门槛 / 名额在 knowledge/oppo_obj.py 的「浏览意向」那一段)。

    一个人一次只推一件(意向最强那件);每位顾问每天最多 `浏览意向_每顾问每天` 条,意向强的先(看的次数,其次停得久);
    闸同购买推断:不同意营销 / 注销中 / 已注销 / 没账户不推,90 天冷却三种回捞合着算,那件不在售的不推。
    **推断不直接算商机** —— 顾问联系后点「客户想看」才转跟进中。没有浏览数据(mp_event 不在)→ 返回 [],不报错。
    谁来调:`tools/daily_fresh.收口与放出`,排在收口之后。"""
    import datetime as _dt
    c.executescript(DDL)
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mp_event'").fetchone():
        return []
    起 = (今天 - _dt.timedelta(days=K.浏览意向_窗口天 - 1)).isoformat()
    止 = (今天 + _dt.timedelta(days=1)).isoformat()
    聚 = {}
    for cust, spu, ev, dw in c.execute(
            "SELECT customer_id, spu, event, dwell_s FROM mp_event WHERE ts>=? AND ts<? AND spu IS NOT NULL", (起, 止)):
        d = 聚.setdefault((str(cust), spu), {"看了几次": 0, "一共停留秒": 0, "加购了": False, "收藏了": False})
        if ev == "进入详情": d["看了几次"] += 1
        elif ev == "离开详情": d["一共停留秒"] += dw or 0
        elif ev == "加购": d["加购了"] = True
        elif ev == "收藏": d["收藏了"] = True
    在售 = {r[0] for r in c.execute("SELECT spu FROM product WHERE status='上架'")}
    买了 = {(str(a), b) for a, b in c.execute(
        "SELECT o.customer_id, i.spu FROM ordr o JOIN ordr_item i ON i.order_id=o.id WHERE substr(o.created,1,10)>=? "
        "AND o.status NOT IN ('取消','已取消')", (起,))}
    每人 = {}
    for (cust, spu), d in 聚.items():
        if not ((d["加购了"] or d["收藏了"]) and d["看了几次"] >= K.浏览意向_最少看几次):
            continue
        if spu not in 在售 or (cust, spu) in 买了:
            continue
        强 = (d["看了几次"], d["一共停留秒"])
        if cust not in 每人 or 强 > 每人[cust][0]:
            每人[cust] = (强, spu, d)
    候选 = sorted(每人.items(), key=lambda kv: (-kv[1][0][0], -kv[1][0][1], kv[0]))
    # 名额按「这一天」算,不按「这一次调用」算 —— 同一天扫两次(重跑 / 手动补跑)不许再派一轮(11-28 第一版这样多派了 13 条)
    # 「这一天」认**编号里的扫描日**,不认 created:05:10 平移把昨天那批的 created 挪成今天,
    # 按 created 数会以为每位顾问今天已经满额 —— 11-30 第二次扫因此一条没开(副本上改回昨天就开 13 条)。
    # 编号是文字,平移不动它;同一天重跑编号一样,照样挡得住。
    派了 = {}
    for adv, n in c.execute("SELECT advisor_no, COUNT(*) FROM opportunity WHERE source='浏览意向' AND id LIKE ? "
                            "GROUP BY advisor_no", (f"OP-V%-{今天.strftime('%Y%m%d')}",)):
        派了[adv] = n
    总派 = 今天已派(c, 今天)
    出 = []
    for cust, (_, spu, d) in 候选:
        adv = (c.execute("SELECT advisor_no FROM customer WHERE id=?", (cust,)).fetchone() or [None])[0]
        if 派了.get(adv, 0) >= K.浏览意向_每顾问每天:
            continue
        if 总派.get(adv, 0) >= K.每顾问每天总名额:      # 总名额(用户 12-11):几种来源合着数
            continue
        能 = c.execute("SELECT a.status, a.marketing_consent FROM customer cu JOIN account a ON a.id=cu.account_id "
                       "WHERE cu.id=?", (cust,)).fetchone()
        if not 能 or 能[0] in ("注销中", "已注销") or not 能[1]:    # 营销同意(浏览意向)
            continue
        上次 = _上次推送(c, cust)
        if K.冷却中(_dt_日(上次) if 上次 else None, 今天):
            continue
        if K.浏览意向对照组(cust):
            # 对照组(用户 12-01 拍):记下「本该推」—— 进冷却(90 天内不再挑她,和推了的人同一个节奏),
            # 不开商机、不派提醒、**不占名额**(补位);30 天后拿两组比谁买得多
            cid = f"CTRL-V{cust}-{今天.strftime('%Y%m%d')}"
            if not c.execute("SELECT 1 FROM browse_intent_recall WHERE opp_id=?", (cid,)).fetchone():
                c.execute("INSERT INTO browse_intent_recall(opp_id, customer_id, spu, basis, created) VALUES(?,?,?,?,?)",
                          (cid, cust, spu, json.dumps({**d, "窗口": f"{起}–{今天}", "对照": True}, ensure_ascii=False),
                           今天.isoformat()))
            continue
        oid = f"OP-V{cust}-{今天.strftime('%Y%m%d')}"
        if c.execute("SELECT 1 FROM opportunity WHERE id=?", (oid,)).fetchone():
            continue
        名 = (c.execute("SELECT name FROM product WHERE spu=?", (spu,)).fetchone() or [spu])[0]
        动 = "、".join(x for x, y in (("加购", d["加购了"]), ("收藏", d["收藏了"])) if y)
        依据 = (f"近 {K.浏览意向_窗口天} 天在小程序看了「{名}」{d['看了几次']} 次、一共停了 {d['一共停留秒'] // 60} 分 "
              f"{d['一共停留秒'] % 60} 秒,{动}了还没买")
        时间 = 今天.isoformat()
        c.execute("INSERT INTO opportunity(id, customer_id, source, status, next_step, advisor_no, created, updated) "
                  "VALUES(?,?,?,?,?,?,?,?)", (oid, cust, "浏览意向", K.起始状态,
                                              f"{依据} —— 联系确认", adv, 时间, 时间))
        c.execute("INSERT INTO browse_intent_recall(opp_id, customer_id, spu, basis, created) VALUES(?,?,?,?,?)",
                  (oid, cust, spu, json.dumps({**d, "窗口": f"{起}–{今天}"}, ensure_ascii=False), 时间))
        _派提醒(c, oid, "浏览意向回捞",
               f"{依据}。这是按小程序浏览推断的,不是她说过的;联系问问她要不要看,做完选结论",
               今天, dict(商品=spu, **d))
        派了[adv] = 派了.get(adv, 0) + 1
        总派[adv] = 总派.get(adv, 0) + 1
        出.append(dict(商机=oid, 客户=cust, 商品=spu, 依据=依据, 顾问=adv))
    return 出


# ── 多来源合成一个总名额 + 三种新来源(用户 2026-12-11 一张卡四题,口径在 knowledge/oppo_obj.py)──────────────
def 今天已派(c, 今天):
    """每位顾问今天已经被机器派了几条(四种来源合着数)。认**编号里的扫描日**,不认 created —— 理由同浏览意向那段。"""
    问 = ",".join("?" * len(K.派单先后))
    return {adv: n for adv, n in c.execute(
        f"SELECT advisor_no, COUNT(*) FROM opportunity WHERE source IN ({问}) AND id LIKE ? GROUP BY advisor_no",
        (*K.派单先后, f"OP-%-{今天.strftime('%Y%m%d')}"))}


def _能推销(c, cust):
    能 = c.execute("SELECT a.status, a.marketing_consent FROM customer cu JOIN account a ON a.id=cu.account_id "
                   "WHERE cu.id=?", (cust,)).fetchone()
    return bool(能 and 能[0] not in ("注销中", "已注销") and 能[1])


def _没注销(c, cust):
    能 = c.execute("SELECT a.status FROM customer cu JOIN account a ON a.id=cu.account_id WHERE cu.id=?", (cust,)).fetchone()
    return bool(能 and 能[0] not in ("注销中", "已注销"))


def _按总名额派(c, 今天, 来源, 字头, 提醒种类, 候选, 推销, 内层上限=None):
    """候选 = [(客户, 依据的单号, 依据的话, 明细)],已按先后排好。返回 (派出的, 候选里过了闸的人数)。
    排不上名额的不记任何东西 —— 第二天还是候选(顺延)。"""
    总派 = 今天已派(c, 今天)
    本源 = {adv: n for adv, n in c.execute(
        "SELECT advisor_no, COUNT(*) FROM opportunity WHERE source=? AND id LIKE ? GROUP BY advisor_no",
        (来源, f"OP-{字头}%-{今天.strftime('%Y%m%d')}"))}
    出, 过闸 = [], 0
    时间 = 今天.isoformat()
    for cust, ref, 依据, 明细 in 候选:
        if c.execute("SELECT 1 FROM infer_recall WHERE kind=? AND ref=?", (来源, ref)).fetchone():
            continue                                   # 这一单这一种派过了
        if 推销:
            if not _能推销(c, cust):
                continue
            上次 = _上次推送(c, cust)
            if K.冷却中(_dt_日(上次) if 上次 else None, 今天):
                continue
        elif not _没注销(c, cust):
            continue
        oid = f"OP-{字头}{cust}-{今天.strftime('%Y%m%d')}"
        if c.execute("SELECT 1 FROM opportunity WHERE id=?", (oid,)).fetchone():
            continue
        过闸 += 1
        adv = (c.execute("SELECT advisor_no FROM customer WHERE id=?", (cust,)).fetchone() or [None])[0]
        if 总派.get(adv, 0) >= K.每顾问每天总名额:
            continue
        if 内层上限 is not None and 本源.get(adv, 0) >= 内层上限:
            continue
        本源[adv] = 本源.get(adv, 0) + 1
        c.execute("INSERT INTO opportunity(id, customer_id, source, status, next_step, advisor_no, created, updated) "
                  "VALUES(?,?,?,?,?,?,?,?)", (oid, cust, 来源, K.起始状态, f"{依据} —— 联系确认", adv, 时间, 时间))
        c.execute("INSERT INTO infer_recall(opp_id, customer_id, kind, ref, basis, created) VALUES(?,?,?,?,?,?)",
                  (oid, cust, 来源, ref, json.dumps(明细, ensure_ascii=False), 时间))
        _派提醒(c, oid, 提醒种类, f"{依据}。做完选结论", 今天, 明细)
        总派[adv] = 总派.get(adv, 0) + 1
        出.append(dict(商机=oid, 客户=cust, 依据=依据, 顾问=adv, 单号=ref))
    return 出, 过闸


def 交付回访(c, 今天):
    """定制单完成后第 14 天派顾问回访(问合不合身、请晒图);当天没排上的往后 7 天内还算候选,完成得早的先派。
    服务不是推销:不看营销同意、不走也不计入冷却,只挡注销。返回 (派出的, 过闸人数)。"""
    import datetime as _dt
    c.executescript(DDL)
    晚 = (今天 - _dt.timedelta(days=K.交付回访_第几天)).isoformat()
    早 = (今天 - _dt.timedelta(days=K.交付回访_第几天 + K.交付回访_补派天)).isoformat()
    见过, 候选 = set(), []
    for oid, cust, fin in c.execute(
            "SELECT id, customer_id, substr(finished_at,1,10) FROM ordr WHERE kind='定制品订单' AND status='完成' "
            "AND substr(finished_at,1,10)>=? AND substr(finished_at,1,10)<=? ORDER BY finished_at, id", (早, 晚)):
        cust = str(cust)
        if cust in 见过:
            continue
        见过.add(cust)
        候选.append((cust, str(oid), f"定制单 {oid} 在 {fin} 完成,到现在 {(今天 - _dt_日(fin)).days} 天,回访问问合不合身、请她晒图",
                    dict(单号=str(oid), 完成日=fin)))
    return _按总名额派(c, 今天, "交付回访", "H", "交付回访", 候选, 推销=False, 内层上限=K.交付回访_每顾问每天)


def 同户家人回捞(c, 今天):
    """家里有人近 30 天刚拿到定制的衣服 → 推同一个账户下一单定制都没做过的家人,刚交付的户先派。
    走营销同意和 90 天冷却。返回 (派出的, 过闸人数)。"""
    import datetime as _dt
    c.executescript(DDL)
    起 = (今天 - _dt.timedelta(days=K.同户家人_交付窗口天)).isoformat()
    做过 = {str(r[0]) for r in c.execute(
        "SELECT DISTINCT wearer_id FROM ordr WHERE kind='定制品订单' AND status NOT IN ('取消','已取消') AND wearer_id<>''")}
    户 = {}
    for acc, oid, fin, 谁 in c.execute(
            "SELECT w.account_id, o.id, substr(o.finished_at,1,10), w.name FROM ordr o JOIN wearer w ON w.id=o.wearer_id "
            "WHERE o.kind='定制品订单' AND o.status='完成' AND substr(o.finished_at,1,10)>=? AND substr(o.finished_at,1,10)<=? "
            "AND w.account_id<>'' ORDER BY o.finished_at DESC, o.id", (起, 今天.isoformat())):
        户.setdefault(acc, (str(oid), fin, 谁))
    按客户 = {}
    for acc, (oid, fin, 谁) in 户.items():
        for wid, cust, 名, 关系 in c.execute(
                "SELECT id, customer_id, name, relation FROM wearer WHERE account_id=? AND COALESCE(status,'')<>'注销' ORDER BY id", (acc,)):
            if str(wid) in 做过 or not cust:
                continue
            d = 按客户.setdefault(str(cust), dict(单号=oid, 完成日=fin, 做过的=谁, 没做过的=[]))
            d["没做过的"].append(f"{名}({关系})")
    候选 = [(cust, d["单号"], f"{d['做过的']}的定制单 {d['单号']} 在 {d['完成日']} 交付,同一户的 {'、'.join(d['没做过的'])} 还没做过定制。"
             "这是按家庭成员推断的,不是她说过的", d)
            for cust, d in sorted(按客户.items(), key=lambda kv: (kv[1]["完成日"], kv[0]), reverse=True)]
    return _按总名额派(c, 今天, "同户家人", "F", "同户家人回捞", 候选, 推销=True)


def 去年同期回捞(c, 今天):
    """去年这个时候往后六周内下过定制单、近 180 天没再下任何单的客户;离周年最近的先派。
    走营销同意和 90 天冷却。返回 (派出的, 过闸人数)。"""
    import datetime as _dt
    c.executescript(DDL)
    起 = (今天 - _dt.timedelta(days=365)).isoformat()
    止 = (今天 - _dt.timedelta(days=365 - K.去年同期_窗口天)).isoformat()
    沉默起 = (今天 - _dt.timedelta(days=K.去年同期_沉默天)).isoformat()
    近期下过 = {str(r[0]) for r in c.execute(
        "SELECT DISTINCT customer_id FROM ordr WHERE status NOT IN ('取消','已取消') AND substr(created,1,10)>=?", (沉默起,))}
    见过, 候选 = set(), []
    for oid, cust, 日 in c.execute(
            "SELECT id, customer_id, substr(created,1,10) FROM ordr WHERE kind='定制品订单' AND status NOT IN ('取消','已取消') "
            "AND substr(created,1,10)>=? AND substr(created,1,10)<? ORDER BY created, id", (起, 止)):
        cust = str(cust)
        if cust in 见过 or cust in 近期下过:
            continue
        见过.add(cust)
        候选.append((cust, str(oid), f"去年 {日} 来做过定制(单号 {oid}),近 {K.去年同期_沉默天} 天没再下单。"
                    "这是按去年同期推断的,不知道是什么场合,先问问今年有没有要穿的日子", dict(单号=str(oid), 去年下单日=日)))
    return _按总名额派(c, 今天, "去年同期", "Y", "去年同期回捞", 候选, 推销=True)
