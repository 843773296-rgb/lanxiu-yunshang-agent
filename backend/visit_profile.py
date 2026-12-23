"""只接受可信接待服务的逐人快照。浏览器只读或撤回，不能提交核验结果。"""
from datetime import datetime,timedelta
from collections import Counter
import json,re
import pad_visit

TYPES={'pad':'Pad 展示','dwell':'区域驻足','gaze':'估计注视','pickup':'拿取','try':'试穿','order':'下单记录'}
SOURCES={'pad':{'pad'},'exclusive':{'dwell','gaze','pickup'},'advisor':{'try','order','pickup','pad'}}
def ensure(c):
    c.execute("""CREATE TABLE IF NOT EXISTS visit_record(
        appt TEXT NOT NULL, party TEXT NOT NULL, shop_code TEXT NOT NULL, advisor_no TEXT NOT NULL,
        customer TEXT, method TEXT NOT NULL, gate TEXT, granted TEXT,
        entered TEXT NOT NULL, exited TEXT, events TEXT NOT NULL,
        revoked TEXT, updated TEXT NOT NULL, PRIMARY KEY(appt,party))""")
    # The old column also contained staff numbers. Only explicit schema setup may migrate it.
    if advisor_column(c)=='advisor':
        c.execute("ALTER TABLE visit_record RENAME COLUMN advisor TO advisor_no")
    c.execute("CREATE INDEX IF NOT EXISTS vr_customer ON visit_record(shop_code,customer,entered)")

    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS vr_gate ON visit_record(gate)")

def advisor_column(c):
    columns={r[1] for r in c.execute("PRAGMA table_info(visit_record)")}
    if 'advisor_no' in columns:return 'advisor_no'
    if 'advisor' in columns:return 'advisor'
    raise ValueError('接待记录缺少顾问工号')


def stamp(v):
    if not isinstance(v,str) or not re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d(:\d\d)?',v):
        raise ValueError("时间格式不正确")
    return datetime.fromisoformat(v)

def ingest(c,*,appt,party,shop,advisor,customer,method,gate,granted,entered,exited,events,now):
    """事务由可信适配器持有。gate 为签验成功的一次性回执编号，不是可由前端填写的开关。"""
    primary=party=='primary'
    if not primary and not re.fullmatch(r'CP[A-Za-z0-9_-]{1,50}',party):raise ValueError('同行人须用临时编号')
    if not primary and (customer is not None or method!='guest'):raise ValueError('同行人不能复用会员或主客核验')
    a=c.execute("SELECT * FROM appointment WHERE id=? AND shop_code=? AND advisor_no=?",(appt,shop,advisor)).fetchone()
    if not a or not a['checkin_ts'] or a['status'] in ('已取消','取消','未到店','已爽约'):raise PermissionError('预约未签到')
    if primary and (customer!=a['customer_id'] or method not in ('qr','device','sim_face')):raise PermissionError('预约身份不匹配')
    if method=='sim_face' and c.execute('PRAGMA application_id').fetchone()[0]!=0x4c585653:raise PermissionError('模拟回执仅限虚拟库')
    if not isinstance(gate,str) or not re.fullmatch('[a-zA-Z0-9_-]{8,100}',gate):raise ValueError('缺少核验回执')
    if c.execute("SELECT 1 FROM visit_record WHERE gate=? AND (appt<>? OR party<>?)",(gate,appt,party)).fetchone():raise ValueError('回执已被使用')
    start,end=stamp(a['start_ts']),stamp(a['end_ts'])
    arrived=stamp(entered)
    if not max(start,stamp(a['checkin_ts']))<=arrived<end or arrived>now:raise ValueError('不在接待窗口')
    stop=min(end,now)
    if exited:
        if not arrived<=stamp(exited)<=stop:raise ValueError('离店时间不符')
        stop=stamp(exited)
    if not primary:
        lead=c.execute("SELECT entered,exited FROM visit_record WHERE appt=? AND party='primary'",(appt,)).fetchone()
        if not lead:raise ValueError('缺少到店预约')
        if lead['exited']:stop=min(stop,stamp(lead['exited']))
        if arrived<stamp(lead['entered']) or arrived>stop:raise ValueError('同行人超出主接待窗口')
    old=c.execute("SELECT * FROM visit_record WHERE appt=? AND party=?",(appt,party)).fetchone()
    if old and old['revoked']:return
    if old and (old['gate']!=gate or old['entered']!=entered or old['customer']!=customer or old['advisor_no']!=advisor or old['shop_code']!=shop or old['method']!=method):
        raise ValueError('接待绑定已改变')
    if old and old['exited'] and exited!=old['exited']:raise ValueError('已离店不能重开')
    if old and old['granted'] and old['granted']!=granted:
        if granted is not None:raise ValueError('授权时刻已锁定')
        c.execute("UPDATE visit_record SET revoked=?,events='[]',granted=NULL WHERE appt=? AND party=?",(now.isoformat(' '),appt,party))
        return
    if granted and not arrived<=stamp(granted)<=stop:raise ValueError('授权时间不符')
    if not isinstance(events,list) or len(events)>500:raise ValueError('接待事件超限')
    rows=[];seen=set()
    for e in events if granted else ():
        if not isinstance(e,dict) or set(e)!={'at','kind','zone','spu','seconds','binding'}:raise ValueError('仅接收结构化商品事件')
        k,z,s,n,src=e['kind'],e['zone'],e['spu'],e['seconds'],e['binding']
        if src=='ambiguous':continue
        if k not in SOURCES.get(src,set()) or type(n)!=int or not 0<=n<=14400:raise ValueError('事件来源或时长不符')
        if not isinstance(z,str) or not re.fullmatch('[A-Z][A-Z0-9_-]{0,15}',z):raise ValueError('区域不符')
        if not isinstance(s,str) or not c.execute('SELECT 1 FROM product WHERE spu=?',(s,)).fetchone():raise ValueError('未知商品')
        at=stamp(e['at'])
        if at<stamp(granted) or at>=end or at+timedelta(seconds=n)>stop or (exited and at>=stop):continue
        key=(at,k,z,s)
        if key in seen:raise ValueError('事件重复')
        seen.add(key);rows.append(e)
    rows.sort(key=lambda e:(e['at'],e['kind'],e['spu']))
    if old:
        prev=json.loads(old['events'])
        if old['exited'] and rows!=prev:raise ValueError('离店后禁止补录')
        if rows[:len(prev)]!=prev:raise ValueError('事件不能回退或覆盖')
    c.execute("""INSERT INTO visit_record(appt,party,shop_code,advisor_no,customer,method,gate,granted,entered,exited,events,updated)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(appt,party) DO UPDATE SET
      exited=excluded.exited,granted=excluded.granted,events=excluded.events,updated=excluded.updated""",
      (appt,party,shop,advisor,customer,method,gate,granted,entered,exited,json.dumps(rows,ensure_ascii=False),now.isoformat(' ')))

def analyze(c,events):
    goods={};timeline=[]
    for e in events:
        s=e['spu'];k=e['kind']
        if s not in goods:
            name=c.execute('SELECT name FROM product WHERE spu=?',(s,)).fetchone()
            goods[s]=dict(spu=s,name=name[0] if name else s,counts=Counter(),durations=Counter())
        item=goods[s];item['counts'][k]+=1;item['durations'][k]+=e['seconds']
        timeline.append(dict(e,name=item['name'],label=TYPES[k]))
    ranked=sorted(goods.values(),key=lambda g:(-g['durations'].get('pad',0),-g['durations'].get('gaze',0),g['spu']))
    for g in ranked:
        hits=g['counts']
        g['tip']=('核对订单和交付安排' if hits['order'] else '询问试穿后的尺码与舒适度' if hits['try'] else
                  '可询问是否需要试穿' if hits['pickup'] else '询问是否需要对比颜色与面料' if hits['pad'] else '仅记录现场信号，不推断购买意向')
    return dict(timeline=timeline,goods=ranked)

def listing(c,me,now,ready):
    """限两个业务日，登录员工、预约和在岗门店必须一致。"""
    if me.get('role') not in ('店长','顾问') or not me.get('no'):
        raise PermissionError('业务预约仅限本店店长和接待顾问')
    clause,args=pad_visit.shop_key.已绑定门店条件(c,me.get('shop'),'a')
    count=f"""(SELECT count(*) FROM visit_record v WHERE v.appt=a.id AND v.shop_code=a.shop_code
               AND v.{advisor_column(c)}=a.advisor_no AND v.party!='primary' AND EXISTS
               (SELECT 1 FROM visit_record p WHERE p.appt=a.id AND p.party='primary' AND p.customer=a.customer_id))""" if ready else '0'
    return [dict(row) for row in c.execute(f"""SELECT a.id,u.name,a.customer_id,a.start_ts,a.end_ts,
        a.status,s.name advisor,{count} companions FROM appointment a
        JOIN customer u ON u.id=a.customer_id AND u.shop_code=a.shop_code
        JOIN shop h ON h.code=a.shop_code AND h.status='有效'
        JOIN staff viewer ON viewer.no=? AND viewer.role=? AND viewer.status='启用' AND viewer.shop_code=a.shop_code
        LEFT JOIN staff s ON s.no=a.advisor_no AND s.shop_code=a.shop_code
        WHERE ({clause}) AND (viewer.role='店长' OR a.advisor_no=viewer.no)
        AND u.merged_into IS NULL AND coalesce(u.archived,0)=0
        AND a.start_ts>=? AND a.start_ts<? ORDER BY a.start_ts DESC,a.id""",
        (me['no'],me['role'],*args,(now.date()-timedelta(days=1)).isoformat(),(now.date()+timedelta(days=1)).isoformat()))]


def execute(c,me,b,now):
    if not me or me.get('must_change_pwd'):raise PermissionError('请完成登录')
    ready=bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='visit_record'").fetchone())
    if b=={'op':'session'}:
        who=c.execute("""SELECT s.no,s.name,s.role,s.shop_code,h.name shop FROM staff s JOIN shop h ON h.code=s.shop_code
            WHERE s.no=? AND s.role=? AND s.status='启用' AND h.status='有效'""",(me.get('no'),me.get('role'))).fetchone()
        if not who or who['role'] not in ('店长','顾问'):raise PermissionError('业务预约仅限本店店长和接待顾问')
        pad_visit.shop_key.已绑定门店条件(c,me.get('shop'))
        tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return dict(users=[dict(who)],day=now.date().isoformat(),since=(now.date()-timedelta(days=30)).isoformat(),
                    profiles=ready,analytics={'store_attention','store_monitor','store_layout','store_action','store_cohort'}<=tables)
    if b=={'op':'list'}:return listing(c,me,now,ready)
    if isinstance(b,dict) and b.get('op') in ('tracking','track_save','journey_save'):
        import visit_tracking
        return visit_tracking.execute(c,me,b,now)
    if not isinstance(b,dict) or not isinstance(b.get('appt'),str):raise ValueError('缺预约编号')
    aid=b['appt']
    with c:
        if b.get('op')=='revoke':c.execute('BEGIN IMMEDIATE')
        else:c.execute('BEGIN')
        a=pad_visit._scope(c,me,aid)
        if not ready:
            if b=={'op':'read','appt':aid}:return dict(ok=True,appt=aid,parties=[],pending=True)
            raise ValueError('接待明细尚未接入')
        if b.get('op')=='revoke':
            if set(b)!={'appt','op','party','confirm'} or b['confirm'] is not True or not isinstance(b['party'],str):raise ValueError('撤回须确认')
            ok=c.execute(f"""UPDATE visit_record SET revoked=?,events='[]',granted=NULL
              WHERE appt=? AND party=? AND shop_code=? AND {advisor_column(c)}=? AND (customer=? OR customer IS NULL)
              AND granted IS NOT NULL AND revoked IS NULL""",(now.isoformat(' '),aid,b['party'],a['shop_code'],a['advisor_no'],a['customer_id'])).rowcount
            if not ok:raise ValueError('无可撤回的行为授权')
            return {'ok':True}
        if b!={'op':'read','appt':aid}:raise ValueError('不允许从浏览器写入核验或行为')
        if not c.execute(f"SELECT 1 FROM visit_record WHERE appt=? AND party='primary' AND customer=? AND {advisor_column(c)}=? AND shop_code=?",(aid,a['customer_id'],a['advisor_no'],a['shop_code'])).fetchone():
            return dict(ok=True,appt=aid,parties=[])
        result=[]
        for r in c.execute(f"""SELECT * FROM visit_record WHERE appt=? AND shop_code=? AND {advisor_column(c)}=?
           AND (customer=? OR customer IS NULL) ORDER BY party='primary' DESC, party""",(aid,a['shop_code'],a['advisor_no'],a['customer_id'])):
            allowed=bool(r['granted'] and not r['revoked'])
            detail=analyze(c,json.loads(r['events']) if allowed else [])
            result.append(dict(party=r['party'],method=r['method'],entered=r['entered'],exited=r['exited'],
                allowed=allowed,revoked=bool(r['revoked']),**detail))
        return dict(ok=True,appt=aid,parties=result)
