#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人工计时登记(外部复审 V3.0 · 5.2「AI 省了多少人工」的**基线**;用户 2026-12-03 拍「两种都给」)。

为什么要它:用量账和任务记录都有,唯独没有「这件事人工原本要花多久」。这个数代码推不出来,只能让店员真做一次、真计一次。

用户拍的(台账一百零八):
  · 默认「开始 / 结束」两个按钮 —— 系统记开始、结束时刻,分钟数自己算(标「计时」);
  · 忘了点的,可以**事后补填分钟数**,系统标「估算」—— 两种来源分开记、分开数,**不混成一个数**。

这一页**只登记、不出结论**:不算平均 / 中位、不算「省了多少」—— 那要先选基线怎么算(算法选型),等记录攒够再摆卡。
页面上只给次数(计时几次、估算几次)。

我定的实现细节(汇报时说;都是拍脑袋的,写成常量):
  · 计哪几样活:先是试点的三个场景(和「运行就绪」页同一组),`活们` —— 用户卡上确认后再改;
  · 一个人同一时刻只能有一条「进行中」(唯一索引兜底,不靠先查再写);
  · 计时超过 `单次上限分钟`(240)就不让结束 —— 多半是忘了点结束,让他作废后补填估算,别把 6 小时记成一次日报;
  · 补填只收 1–240 分钟、只收**最近 7 天**做的(隔太久的估算不可信);
  · 记错了不删,**作废**(写理由)—— 记录留着,统计不算它。
范围:人人看自己的;店长看本店的;总部运营看全部(和「我的待办」一样沿用门店范围)。
时间一律用**世界时钟**(worldclock),不用机器的日期。
"""
import datetime as _dt
import os
import sqlite3
import sys
from contextlib import closing

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from dbpath import 路径 as _库路径

DB = _库路径()

# 计哪几样活 —— 先是试点三个场景(管理后台 readiness_flow.场景们 同一组);用户确认前是我拍的
活们 = ("经营日报", "订单交付风险排查与派单", "通话整理与商机研判")
单次上限分钟 = 240      # 拍脑袋:一次超过 4 小时多半是忘了点结束
补填最多几天前 = 7      # 拍脑袋:和运行就绪的「7 天内」一致
来源们 = ("计时", "估算")
状态们 = ("进行中", "已记", "作废")
管理岗 = ("店长", "总部运营")

DDL = """CREATE TABLE IF NOT EXISTS manual_time_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  staff_no TEXT NOT NULL, staff_name TEXT, role TEXT, shop TEXT,
  shop_code TEXT,               -- 门店码(shop_key.码;写 shop 的地方都同时写码,shop_key_check 守)
  task TEXT NOT NULL,           -- 活们 之一
  ref TEXT,                     -- 选填:对应的订单号 / 通话号 / 日期
  source TEXT NOT NULL,         -- 计时(按钮)/ 估算(事后补填)
  started TEXT, ended TEXT,     -- 计时才有;世界时钟
  minutes REAL,                 -- 计时 = 结束 - 开始;估算 = 自己填的
  done_on TEXT,                 -- 哪天做的(世界日期)
  note TEXT,
  status TEXT NOT NULL,         -- 进行中 / 已记 / 作废
  void_reason TEXT, voided_at TEXT,
  created TEXT)"""
UNIQ = ("CREATE UNIQUE INDEX IF NOT EXISTS ux_manual_time_log_running ON manual_time_log(staff_no) "
        "WHERE status='进行中'")


def _当下():
    import worldclock
    return worldclock.当下()


def _今天():
    import worldclock
    return worldclock.今天()


def ensure(c):
    c.execute(DDL)
    # 12-03 首版建表没有 shop_code(主检出曾跑过那一版):缺列就补 + 按 shop 回填。幂等
    if "shop_code" not in [r[1] for r in c.execute("PRAGMA table_info(manual_time_log)")]:
        c.execute("ALTER TABLE manual_time_log ADD COLUMN shop_code TEXT")
        import shop_key as _SK
        门店 = _SK.门店表(c)
        for (店,) in c.execute("SELECT DISTINCT shop FROM manual_time_log").fetchall():
            c.execute("UPDATE manual_time_log SET shop_code=? WHERE shop IS ?", (_SK.该填的码(店, 门店), 店))
    c.execute(UNIQ)


def _连():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    ensure(c)
    return c


def _店码(c, 店):
    import shop_key as _SK
    return _SK.码(c, 店)


def _错(code, 话):
    return {"ok": False, "code": code, "error": 话}


def _身份(me):
    me = me or {}
    if not (me.get("no") and me.get("role")):
        raise PermissionError("没有身份 —— 要登录")
    return me


def _记台账(me, 动作, 目标, ok, code, 话):
    from oplog import log_op
    谁 = f"{me.get('name') or '?'}({me.get('no') or '?'})"
    log_op(谁, "time_log", 目标, "—", 动作 if ok else "—", ok, code, 话[:200], {"role": me.get("role"), "no": me.get("no")})


def 开始(me, 活, ref=None):
    me = _身份(me)
    if 活 not in 活们:
        return _错("BAD_TASK", f"「{活}」不在计时的活里(现在只计:{'、'.join(活们)})")
    现在 = _当下()
    try:
        with closing(_连()) as c, c:
            cur = c.execute("INSERT INTO manual_time_log(staff_no,staff_name,role,shop,shop_code,task,ref,source,started,done_on,status,created) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (me["no"], me.get("name"), me["role"], me.get("shop"), _店码(c, me.get("shop")), 活, (ref or "").strip()[:60] or None,
                             "计时", 现在.strftime("%Y-%m-%d %H:%M:%S"), 现在.date().isoformat(), "进行中",
                             现在.strftime("%Y-%m-%d %H:%M:%S")))
            新 = cur.lastrowid
    except sqlite3.IntegrityError:
        return _错("RUNNING", "你已经有一条在计时 —— 先结束(或作废)那条,再开新的")
    _记台账(me, "开始计时", f"time_log#{新}", True, "OK", f"{活} 开始")
    return {"ok": True, "id": 新, "开始": 现在.strftime("%H:%M")}


def _取自己的(c, me, id_):
    r = c.execute("SELECT * FROM manual_time_log WHERE id=?", (id_,)).fetchone()
    if not r:
        return None, _错("NOT_FOUND", "没有这条记录")
    if r["staff_no"] != me["no"]:
        return None, _错("NOT_MINE", "只能改自己的记录")
    return r, None


def 结束(me, id_):
    me = _身份(me)
    现在 = _当下()
    with closing(_连()) as c, c:
        r, 错 = _取自己的(c, me, id_)
        if 错:
            return 错
        if r["status"] != "进行中":
            return _错("NOT_RUNNING", f"这条已经是「{r['status']}」了")
        起 = _dt.datetime.fromisoformat(r["started"])
        分 = round((现在 - 起).total_seconds() / 60, 1)
        if 分 < 0:
            return _错("CLOCK", "结束早于开始(世界日期被平移过)—— 请作废这条后补填估算")
        if 分 > 单次上限分钟:
            return _错("TOO_LONG", f"这条计了 {分:.0f} 分钟,超过 {单次上限分钟} 分钟,多半是忘了点结束 —— 请作废这条,再补填估算")
        n = c.execute("UPDATE manual_time_log SET ended=?, minutes=?, status='已记' WHERE id=? AND status='进行中'",
                      (现在.strftime("%Y-%m-%d %H:%M:%S"), 分, id_)).rowcount
        if n != 1:
            return _错("NOT_RUNNING", "这条刚被结束或作废了")
    _记台账(me, "结束计时", f"time_log#{id_}", True, "OK", f"{r['task']} {分} 分钟")
    return {"ok": True, "id": id_, "分钟": 分}


def 补填(me, 活, 分钟, 哪天=None, ref=None, note=None):
    me = _身份(me)
    if 活 not in 活们:
        return _错("BAD_TASK", f"「{活}」不在计时的活里(现在只计:{'、'.join(活们)})")
    try:
        分 = round(float(分钟), 1)
    except (TypeError, ValueError):
        return _错("BAD_MINUTES", "分钟数要填数字")
    if not (1 <= 分 <= 单次上限分钟):
        return _错("BAD_MINUTES", f"分钟数要在 1 到 {单次上限分钟} 之间")
    今 = _今天()
    try:
        日 = _dt.date.fromisoformat(哪天) if 哪天 else 今
    except ValueError:
        return _错("BAD_DATE", "日期格式是 2026-12-03 这样")
    if 日 > 今:
        return _错("BAD_DATE", "不能补填以后的日子")
    if (今 - 日).days > 补填最多几天前:
        return _错("BAD_DATE", f"只收最近 {补填最多几天前} 天做的 —— 隔太久的估算不可信")
    with closing(_连()) as c, c:
        新 = c.execute("INSERT INTO manual_time_log(staff_no,staff_name,role,shop,shop_code,task,ref,source,minutes,done_on,note,status,created) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (me["no"], me.get("name"), me["role"], me.get("shop"), _店码(c, me.get("shop")), 活, (ref or "").strip()[:60] or None,
                        "估算", 分, 日.isoformat(), (note or "").strip()[:200] or None, "已记",
                        _当下().strftime("%Y-%m-%d %H:%M:%S"))).lastrowid
    _记台账(me, "补填估算", f"time_log#{新}", True, "OK", f"{活} {分} 分钟(估算,{日})")
    return {"ok": True, "id": 新, "分钟": 分, "来源": "估算"}


def 作废(me, id_, 理由):
    me = _身份(me)
    理由 = (理由 or "").strip()
    if not 理由:
        return _错("NO_REASON", "作废要写理由")
    with closing(_连()) as c, c:
        r, 错 = _取自己的(c, me, id_)
        if 错:
            return 错
        if r["status"] == "作废":
            return _错("ALREADY_VOID", "这条已经作废了")
        n = c.execute("UPDATE manual_time_log SET status='作废', void_reason=?, voided_at=? WHERE id=? AND status<>'作废'",
                      (理由[:200], _当下().strftime("%Y-%m-%d %H:%M:%S"), id_)).rowcount
        if n != 1:
            return _错("ALREADY_VOID", "这条刚被作废了")
    _记台账(me, "作废计时", f"time_log#{id_}", True, "OK", 理由)
    return {"ok": True, "id": id_}


def 列表(me, 本店, 条数=100):
    """人人看自己的;店长看本店的;总部运营看全部。`本店` = server._店范围(None = 全部)。
    → {我的进行中, 记录, 计数, 活们, 规矩}。计数只数次数(计时 / 估算分开),不算平均 —— 基线怎么算还没定。"""
    me = _身份(me)
    with closing(_连()) as c:
        if me["role"] == "总部运营":
            where, args, 范围 = "1=1", (), "全部门店"
        elif me["role"] == "店长" and 本店:
            where, args, 范围 = "shop=?", (本店,), "本店"
        else:
            where, args, 范围 = "staff_no=?", (me["no"],), "只有你自己的"
        行 = [dict(r) for r in c.execute(f"SELECT * FROM manual_time_log WHERE {where} ORDER BY id DESC LIMIT ?", (*args, 条数))]
        计 = {}
        for r in c.execute(f"SELECT task, source, COUNT(*) n FROM manual_time_log WHERE {where} AND status='已记' "
                           "GROUP BY task, source", args):
            计.setdefault(r["task"], {"计时": 0, "估算": 0})[r["source"]] = r["n"]
        进行中 = c.execute("SELECT * FROM manual_time_log WHERE staff_no=? AND status='进行中'", (me["no"],)).fetchone()
    return {"范围": 范围, "我的进行中": dict(进行中) if 进行中 else None, "记录": 行,
            "计数": [{"活": a, **计.get(a, {"计时": 0, "估算": 0})} for a in 活们],
            "活们": list(活们),
            "规矩": f"按钮计时标「计时」,事后补填标「估算」,两种分开数;单次超过 {单次上限分钟} 分钟不让结束(请作废后补填);"
                    f"补填只收最近 {补填最多几天前} 天;记错了作废不删。这一页只登记,不算「省了多少」。"}
