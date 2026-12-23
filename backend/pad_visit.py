"""门店接待展示。仅收已明确同意的顾问端商品前台时长，不推测眼动或顾客意向。"""
from datetime import datetime, timedelta
import re
import sqlite3

import shop_key

LONG_S = 120
NOTICE = "pad-show-v1"


def ensure(c):
    c.execute("""CREATE TABLE IF NOT EXISTS pad_grant(
        appt TEXT PRIMARY KEY, customer_id TEXT NOT NULL, shop_code TEXT NOT NULL,
        advisor_no TEXT NOT NULL, granted_at TEXT NOT NULL, notice TEXT NOT NULL,
        revoked_at TEXT, revoked_by TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS pad_display(
        event_id TEXT PRIMARY KEY, appt TEXT NOT NULL REFERENCES pad_grant(appt),
        spu TEXT NOT NULL, started TEXT NOT NULL, finished TEXT,
        active_s INTEGER CHECK(active_s BETWEEN 0 AND 900),
        reason TEXT, CHECK((finished IS NULL)=(active_s IS NULL)))""")
    c.execute("CREATE INDEX IF NOT EXISTS pad_display_visit ON pad_display(appt,started)")


def _scope(c, me, aid):
    if not me or not me.get("no") or me.get("role") not in ("顾问", "店长"):
        raise PermissionError("仅接待顾问和本店店长可查看")
    clause,args = shop_key.已绑定门店条件(c, me.get("shop"),"a")
    row=c.execute(f"""SELECT a.id,a.advisor_no,a.shop_code,a.customer_id,a.status,a.checkin_ts
          FROM appointment a JOIN shop h ON h.code=a.shop_code AND h.status='有效'
          JOIN staff s ON s.no=? AND s.status='启用' AND s.role=? AND s.shop_code=h.code
          JOIN customer u ON u.id=a.customer_id AND u.shop_code=a.shop_code
          WHERE a.id=? AND ({clause}) AND u.merged_into IS NULL AND coalesce(u.archived,0)=0""",
          (me["no"],me["role"],aid,*args)).fetchone()
    if not row or (me["role"]=="顾问" and row["advisor_no"]!=me["no"]):
        raise PermissionError("无权查看该接待的商品记录")
    return row


def _window(a, now):
    if a["status"]!="已到店" or not a["checkin_ts"]:
        return False
    check=datetime.fromisoformat(a["checkin_ts"])
    return check.date()==now.date() and check<=now<check+timedelta(hours=4)


def summary(c,aid):
    rows=c.execute("""SELECT d.spu, p.name, count(*) views, max(d.active_s) peak,
                        sum(d.active_s) total, max(d.finished) last_at
                   FROM pad_display d LEFT JOIN product p ON p.spu=d.spu
                   WHERE d.appt=? AND d.active_s>=3
                   GROUP BY d.spu ORDER BY total DESC,peak DESC,d.spu""",(aid,))
    return [dict(r, revisits=r["views"]-1, long_view=r["peak"]>=LONG_S,
                 long_total=r["total"]>=LONG_S) for r in rows]


def _catalog(c,query):
    if not isinstance(query,str) or len(query)>80:
        raise ValueError("商品搜索词过长")
    term=query.strip()
    rows=c.execute("""SELECT p.spu,p.name,p.kind,p.img_main,p.base_price FROM product p
          WHERE p.status='上架' AND (instr(p.name,?) OR instr(p.spu,?) OR EXISTS
                (SELECT 1 FROM sku s WHERE s.spu=p.spu AND s.code=? AND s.status='启用'))
          ORDER BY (p.spu=?) DESC,p.spu LIMIT 31""",(term,term,term,term)).fetchall()
    return dict(ok=True,more=len(rows)>30,items=[dict(r) for r in rows[:30]])


def execute(c,me,b,now):
    """每个请求使用独立连接。开始、结束、撤回都在范围校验后串行处理。"""
    if not isinstance(b,dict) or not isinstance(b.get("appt"),str) or not 1<=len(b["appt"])<=100:
        raise ValueError("缺少预约编号")
    aid=b["appt"]
    op=b.get("action")
    fields={"read":set(),"discard":{"event"},"allow":{"confirmed","notice"},"catalog":{"q"},"start":{"event","spu"},
            "finish":{"event","seconds","reason"},"revoke":{"confirmed"}}
    if not isinstance(op,str) or op not in fields or set(b)-{"action","appt"}!=fields[op]:
        raise ValueError("操作或参数不匹配")
    c.row_factory=sqlite3.Row
    with c:
        c.execute("BEGIN" if op in ("read","catalog") else "BEGIN IMMEDIATE")
        a=_scope(c,me,aid)
        now=now.replace(microsecond=0)
        ts=now.isoformat(" ")
        g=c.execute("SELECT * FROM pad_grant WHERE appt=?",(aid,)).fetchone()
        if g and any(g[k]!=a[k] for k in ("shop_code","customer_id","advisor_no")):
            raise PermissionError("接待归属已变更，原记录已隔离")
        active=bool(g and not g["revoked_at"] and g["notice"]==NOTICE)
        writable=me["role"]=="顾问" and _window(a,now)
        if op=="read":
            pending=None
            if active and writable:
                pending=c.execute("""SELECT event_id FROM pad_display WHERE appt=? AND finished IS NULL
                                  AND started>? ORDER BY started DESC LIMIT 1""",
                                  (aid,(now-timedelta(seconds=900)).isoformat(" "))).fetchone()
            return dict(ok=True,pending=pending[0] if pending else None,allowed=active,can_show=writable and (not g or active),
                        revoked=bool(g and g["revoked_at"]),threshold=LONG_S,
                        items=summary(c,aid) if active else [])
        if op=="revoke":
            if b["confirmed"] is not True or not g:
                raise ValueError("请先确认撤回")
            c.execute("UPDATE pad_grant SET revoked_at=?,revoked_by=? WHERE appt=? AND revoked_at IS NULL",
                      (ts,me['no'],aid))
            c.execute("DELETE FROM pad_display WHERE appt=?",(aid,))
            return {"ok":True}
        if not writable:
            raise PermissionError("仅当日签到后四小时内的接待顾问可以操作")
        if op=="allow":
            if b["confirmed"] is not True or b["notice"]!=NOTICE or (g and not active):
                raise PermissionError("未确认授权或授权已撤回")
            if not g:
                c.execute("""INSERT INTO pad_grant(appt,customer_id,shop_code,advisor_no,granted_at,notice)
                             VALUES(?,?,?,?,?,?)""",(aid,a["customer_id"],a["shop_code"],me["no"],ts,NOTICE))
            return {"ok":True}
        if not active:
            raise PermissionError("无有效授权")
        if op=="catalog":
            return _catalog(c,b["q"])
        key=b["event"]
        if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{32}",key):
            raise ValueError("展示编号无效")
        old=c.execute("SELECT * FROM pad_display WHERE event_id=?",(key,)).fetchone()
        if old and old["appt"]!=aid:
            raise ValueError("展示编号冲突")
        if op=="discard":
            if not old or old["finished"]:
                raise ValueError("已关闭，请刷新查看")
            c.execute("UPDATE pad_display SET finished=?,active_s=0,reason='中断' WHERE event_id=?",(ts,key))
            return dict(ok=True)
        if op=="start":
            spu=b["spu"]
            if not isinstance(spu,str) or not c.execute("SELECT 1 FROM product WHERE spu=? AND status='上架'",(spu,)).fetchone():
                raise ValueError("请选上架商品")
            if old:
                if old["spu"]!=spu or old["finished"]:
                    raise ValueError("展示编号已使用")
                return dict(ok=True)
            # 离线或崩溃不能补猜时间。过期未结束的记录不进入统计。
            if c.execute("""SELECT 1 FROM pad_display d JOIN pad_grant g ON d.appt=g.appt
                     WHERE g.advisor_no=? AND d.finished IS NULL AND d.started>?""",
                     (me["no"],(now-timedelta(seconds=900)).isoformat(" "))).fetchone():
                raise ValueError("请先结束当前展示，或在原预约中停止未完成记录")
            c.execute("INSERT INTO pad_display(event_id,appt,spu,started) VALUES(?,?,?,?)",(key,aid,spu,ts))
            return dict(ok=True)
        sec,reason=b["seconds"],b["reason"]
        if not old or type(sec) is not int or not 0<=sec<=900 or reason not in ("返回","后台","闲置","上限","中断"):
            raise ValueError("展示记录或时长无效")
        if old["finished"]:
            if (sec,reason)!=(old["active_s"],old["reason"]):
                raise ValueError("已完成记录不可更改")
            return dict(ok=True,recorded=sec>=3)
        age=(now-datetime.fromisoformat(old["started"])).total_seconds()
        if not sec<=age<=960 or c.execute("""SELECT 1 FROM pad_display d JOIN pad_grant g ON d.appt=g.appt
                 WHERE g.advisor_no=? AND d.started>? AND d.started<?""",(me["no"],old["started"],ts)).fetchone():
            raise ValueError("时长超出服务端计时范围")
        c.execute("UPDATE pad_display SET finished=?,active_s=?,reason=? WHERE event_id=?",
                  (ts,sec,reason,key))
        return dict(ok=True,recorded=sec>=3)
