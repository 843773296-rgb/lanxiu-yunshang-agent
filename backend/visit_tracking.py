"""Appointment-scoped service board. Business clock and staff identity come from the server."""
from collections import defaultdict
from datetime import datetime, timedelta
import hashlib
import json
import re
import pad_visit
import visit_journey

STAGES = ['接待沟通','选款对比','试穿反馈','方案报价','交付沟通','离店跟进']
ACTIONS = ['确认需求','准备对比款','安排试穿','核对尺码','确认报价','约定复访','核对订单','确认交付','结束跟进']
CANCELLED = {'已取消','取消','未到店','已爽约','爽约','已过期','作废'}
KIND = {'pad':'Pad 展示','dwell':'区域驻足','gaze':'估计注视','pickup':'拿取','try':'试穿','order':'下单记录'}
TIPS = {
    'order':('下单待核对','核对订单','核对订单是否已创建，再确认尺码与交付安排。'),
    'try':('试穿反馈','核对尺码','询问试穿后的松紧、裙长和活动感受，按反馈调整尺码。'),
    'pickup':('拿取看款','安排试穿','先问是否需要试穿，再准备合适的尺码。'),
    'pad':('选款对比','准备对比款','询问喜欢的版型与颜色，选一件相近款供对比。'),
}
MANUAL = {
    '确认需求':'确认穿着场合、时间和预算。','准备对比款':'准备不同面料或版型，请顾客说说偏好。',
    '安排试穿':'确认试穿意愿和尺码，安排试衣间。','核对尺码':'确认试穿反馈和需调整的尺寸。',
    '确认报价':'分开说明基础款、定制加价和预计交期。','约定复访':'按顾客意愿确定下次沟通的时间与方式。',
    '核对订单':'核对订单状态、款号与尺码。','确认交付':'核对取货方式、交期和注意事项。',
    '结束跟进':'本轮已结束，无需继续提醒。'
}


def ensure(c):
    c.execute("""CREATE TABLE IF NOT EXISTS visit_follow_action(
        seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, appt TEXT NOT NULL,
        shop_code TEXT NOT NULL, advisor_no TEXT NOT NULL, customer_id TEXT NOT NULL,
        ts TEXT NOT NULL, stage TEXT NOT NULL, next_action TEXT NOT NULL,
        due TEXT, note TEXT NOT NULL, follow_id TEXT)""")
    c.execute('CREATE INDEX IF NOT EXISTS vfa_scope ON visit_follow_action(shop_code,appt,advisor_no,customer_id,seq)')


def stamp(raw):
    try:
        v=datetime.fromisoformat(raw)
        return v if not v.tzinfo else None
    except (ValueError,TypeError):
        return None


def clock(v):
    return v.strftime('%Y-%m-%d %H:%M') if v else None


def _evidence(c, row, now, names):
    # Only the checked-in, consenting primary. Never elevate a companion or store heat map.
    entered=stamp(row['entered'])
    left=stamp(row['exited'])
    grant=stamp(row['granted'])
    if not entered or not (stamp(row['checkin_ts'])<=entered<=now) or row['revoked'] or not grant or not entered<=grant<=now:
        return None
    try:
        items=json.loads(row['events'])
    except (TypeError,ValueError):
        return None
    if not isinstance(items,list):return None
    end=stamp(row['end_ts'])
    from visit_profile import SOURCES
    valid=[]
    for e in items:
        if not isinstance(e,dict):continue
        ts=stamp(e.get('at'))
        sec=e.get('seconds')
        k=e.get('kind')
        spu=e.get('spu')
        if not ts or not max(grant,stamp(row['start_ts']))<=ts<=now or type(sec)!=int or not 0<=sec<=14400:continue
        if not isinstance(spu,str) or not re.fullmatch('lxys_[0-9]{1,24}',spu):continue
        if not isinstance(k,str) or not isinstance(e.get('binding'),str) or k not in KIND or k not in SOURCES.get(e['binding'],set()):continue
        stop=ts+timedelta(seconds=sec)
        if stop>now or any(t and (ts>=t or stop>t) for t in (left,end)):continue
        valid.append((ts,e))
    if not valid:return None
    # Prefer the last confirmed service action over incidental gaze afterwards.
    actions=[x for x in valid if x[1]['kind'] in TIPS]
    orders=[x for x in actions if x[1]['kind']=='order']
    ts,e=max(orders or actions or valid,key=lambda x:x[0])
    observed={}
    displays=defaultdict(int)
    for at,event in sorted(valid,key=lambda pair:pair[0]):
        kind=event['kind']
        if kind=='pad' and event['seconds']>=3:displays[event['spu']]+=1
        observed[kind]=(at,event)
    def project(at,e):
        spu=e['spu']
        if spu not in names:
            product=c.execute('SELECT name FROM product WHERE spu=?',(spu,)).fetchone()
            names[spu]=product[0] if product else spu
        return dict(kind=e['kind'],label=KIND[e['kind']],at=clock(at),spu=spu,name=names[spu],seconds=e['seconds'],
                    origin={'advisor':'顾问登记','pad':'Pad 展示记录','exclusive':'专属区域记录'}[e['binding']])
    summary={k:project(*v) for k,v in observed.items()}
    for at,event in sorted(valid,key=lambda pair:pair[0],reverse=True):
        if event['kind']=='pad' and event['seconds']>=3 and displays[event['spu']]>=2:
            summary['repeat']=dict(project(at,event),label='Pad 重复展示',times=displays[event['spu']])
            break
    return project(ts,e),summary


def _classify(r,now,signal,ordered):
    start,end,check=map(stamp,(r['start_ts'],r['end_ts'],r['checkin_ts']))
    entered,left=stamp(r['entered']),stamp(r['exited'])
    checked=check and check<=now
    ended=(left and checked and check<=left<=now and entered and entered<=left)
    if ended or (r['status'] in ('已完成','已离店') and start<=now and (not check or checked)):
        if ordered or (signal and signal['kind']=='order'):
            return 'after','已离店' if ended else '接待已完成','核对订单','核对订单与交付安排，避免重复邀约。'
        if signal and signal['kind']=='try':
            return 'after','已离店' if ended else '接待已完成','约定复访','复核试穿反馈。仅在顾客同意的时间和方式下回访。'
        return 'after','已离店' if ended else '接待已完成','约定复访','整理本次需求，核实是否已约定回访，未获同意不联系。'
    if not checked:
        if start>now:
            return 'waiting','待到店','确认需求','提前核对预约信息，准备接待。'
        if end and now>=end:
            return 'verify','到店待核实','确认需求','预约时段已过，先核实是否到店，未确认前不标记爽约。'
        return 'waiting','待签到','确认需求','核对预约人和接待安排，等待实际签到。'
    if not end or now>=end or r['status']!='已到店':
        return 'verify','接待待核实','确认需求','核实是否仍在店，补齐离店或接待完成记录。'
    if ordered:
        return 'active','订单已关联','确认交付','核对订单内容、交付时间和取货方式。'
    if signal and signal['kind'] in TIPS:
        return ('active',*TIPS[signal['kind']])
    return 'active','到店接待','确认需求','询问穿着场合和偏好。驻足或注视不能说明购买意愿。' if signal else '先确认穿着场合、时间和预算，再推荐合适的款式。'


# Keep in sync with knowledge/stockalert.py 卖掉了. A sales state does not
# establish payment, delivery, or that an unlinked sale came from this visit.
_SALES = {'待审核','待生产','生产中','已生产','待发货','已发货','待完成','完成'}
_ORDER_TEXT = {
    'linked':'本场有有效关联订单，先核对履约进度，停止重复邀约。',
    'pending':'有待付款记录，不能认定已购，不重复邀约或催付。',
    'possible':'同店同顾问名下有该顾客的后续订单，不能确认归属本场，先核对订单。',
    'unknown':'订单状态或关联依据不足，先核对原单，不按未购处理。',
    'event':'有下单登记，尚未确认正式订单，先核对原单。',
    'missing':'当前数据源缺少可核对的订单资料，不能判定未成交。',
    'unmatched':'未见本场有效关联订单，不能判定未成交。',
}


def _fields(c,tables,table):
    return {r[1] for r in c.execute(f'PRAGMA table_info({table})')} if table in tables else set()


def _orders(c,cols,part,shop,now,states):
    marks=','.join('?'*len(part))
    refund='o.refund_status' if 'refund_status' in cols else 'NULL'
    source='o.appt_src' if 'appt_src' in cols else 'NULL'
    # Include another appointment or a direct checkout only as a stop signal.
    # Never match a name, companion, product, other shop or another advisor.
    for o in c.execute(f"""SELECT a.id,a.checkin_ts,o.appt_id,o.created,o.status,
                 {refund} refund,{source} origin
          FROM appointment a JOIN ordr o ON o.customer_id=a.customer_id
             AND o.shop_code=a.shop_code AND o.advisor_no=a.advisor_no
          WHERE a.id IN ({marks}) AND a.shop_code=?""",(*part,shop)):
        aid,when,check=o['id'],stamp(o['created']),stamp(o['checkin_ts'])
        if when and when>now:continue
        exact=o['appt_id']==aid
        if not exact and (not when or not check or when<check):continue
        if o['status'] in ('已取消','已关闭','取消','作废','已退款') or o['refund']=='已退款':continue
        if not when or not check or when<check:
            state='unknown'
        elif o['status']=='待付款':
            state='pending'
        elif o['status'] not in _SALES:
            state='unknown'
        elif not exact or o['origin']=='推断关联':
            state='possible'
        elif o['origin']!='已关联' or 'refund_status' not in cols:
            state='unknown'
        else:
            state='linked'
        states[aid].add(state)


def _after(row,now,authorized,contact,departed,has_followups):
    """Project a read-only reminder. The stored plan and its audit log stay intact."""
    last=next(iter(row['history']),{})
    due=stamp(last.get('due'))
    state=row['order_state']
    text=_ORDER_TEXT[state]
    # A manually scheduled order check or delivery task is internal service.
    # Do not erase it when a sensor is absent or a later appointment exists.
    service=bool(due and row['checkin'] and row['advisor'] and last.get('action') in ('核对订单','确认交付'))
    # CRM follows use minute precision; sensor events and saved plans use seconds.
    # A same-minute record is a reason to verify, not proof of a second contact.
    # A later internal note cannot erase a previous attempt to reach the customer.
    contacted=contact and departed and clock(contact)>=clock(departed)
    if service:
        status='service_due' if due<=now else 'service_planned'
        action=last['action'] if state=='linked' else '核对订单'
        tip=text+' 保留原有订单服务计划，仅供内部核对。'
    elif not departed:
        status,action,tip='blocked','核对订单','未核实本人离店时间，停止离店提醒。'
    elif not authorized:
        status,action,tip='blocked','核对订单','缺少有效的本人行为授权或授权已撤回，停止离店提醒。'
    elif not row['advisor']:
        status,action,tip='verify','确认需求','先核实接待归属，不发起回访。'
    elif contacted:
        status,action,tip='contacted','核对订单','已有同一时段或更晚的跟进记录，不代表已接通。先核对结果，不重复提醒。'
    elif state not in ('unmatched','missing'):
        status,action,tip='order','核对订单',text
    elif state=='missing' or not has_followups:
        status,action,tip='verify','核对订单',text+' 仅作内部核查，暂停回访提醒。'
    elif due and last.get('stage')=='离店跟进':
        status='due' if due<=now else 'planned'
        action=last['action']
        tip=text+' 这是店内提醒。联系前需另核本人许可、用途、渠道和有效时段。'
    else:
        status,action,tip='verify','核对订单',text+' 先核对已有跟进与复访约定。'
    if not has_followups:tip+=' 当前来源无法核实联系记录。'
    if not service and status not in ('due','planned'):
        if status=='verify' and due:tip+=' 原计划时间为'+clock(due)+'，请先核实。'
        _suspend_plan(row)
    row.update(follow_state=status,action=action,tip=tip,overdue=status in ('due','service_due'))


def _suspend_plan(row):
    # The existing clients display history[0].due as an active appointment.
    last=next(iter(row['history']),{})
    if last.get('due'):
        last['previous_due']=last['due']
        last['due']=None
    row['overdue']=False


def _continuations(c,rows,me,shop,clause,args,now,follow_ready,tables,orders,appointments):
    """Recheck the same visible scope even on single-card writes and older open plans.

    A later booking may be unrelated to the interrupted visit. Never return its
    id, time or owner on this card, or treat it as proof of an agreed callback.
    """
    after=[r for r in rows if r['bucket'] in ('after','done') and r['checkin']]
    logs=visit_journey.load(c,shop,[r['id'] for r in after],now) if visit_journey.TABLE in tables else {}
    signed=defaultdict(list)
    customers=sorted({r['customer_id'] for r in after})
    latest,bookings={},{}
    for i in range(0,len(customers),300):
        part=customers[i:i+300]
        marks=','.join('?'*len(part))
        for a in c.execute(f"""SELECT a.id,a.customer_id,a.start_ts,a.end_ts,a.status,a.checkin_ts
            FROM appointment a WHERE a.shop_code=? AND ({clause})
            AND (?='店长' OR a.advisor_no=?) AND a.customer_id IN ({marks})
            AND (a.checkin_ts IS NOT NULL OR a.status IN ('已预约','待确认'))""",
            (shop,*args,me['role'],me['no'],*part)):
            start,check=stamp(a['start_ts']),stamp(a['checkin_ts'])
            if not start or a['status'] in CANCELLED:continue
            cid=a['customer_id']
            if check and check<=now:
                candidate=(check,start,a['id'])
                if a['status'] in ('已到店','已完成','已离店'):signed[cid].append(candidate)
                if cid not in latest or candidate>latest[cid]:latest[cid]=candidate
            elif a['status'] in ('已预约','待确认') and (start>=now or (stamp(a['end_ts']) or start)>now):
                key=(cid,a['status'])
                if key not in bookings or start>bookings[key]:bookings[key]=start
    # Pair adjacent check-ins only. No single return can be credited to several earlier visits.
    following={}
    for items in signed.values():
        items.sort()
        for earlier,later in zip(items,items[1:]):
            if later[0]>earlier[0]:following[earlier[2]]=later
    paid=visit_journey.paid_visits(c,shop,orders,{v[2] for v in following.values()},now,stamp)
    for row in after:
        cid=row['customer_id']
        state=row.get('follow_state','done')
        cutoff=stamp(row['exit']) or now
        confirmed=bookings.get((cid,'已预约'),datetime.min)>=cutoff
        pending=bookings.get((cid,'待确认'),datetime.min)>=cutoff
        if state not in ('done','service_due','service_planned','blocked','order','contacted'):
            if cid in latest and latest[cid][2]!=row['id']:
                state='superseded'
                row.update(action='核对订单',tip='同一顾客已有更新的签到场次，转到最新接待，不再提醒本场。')
            elif (confirmed or pending) and row['advisor']:
                state='rebooked' if confirmed else 'booking_pending'
                row['filters'].append('returning')
                row.update(action='确认需求',tip=('另有有效预约，先核对是否续试原款，准备尺码和试衣位。'
                           if confirmed else '另有待确认预约，先在预约页核对结果，不能当作已约好。')+' 暂停旧场次邀约。')
            if state!=row['follow_state']:
                row['follow_state']=state
                _suspend_plan(row)
        # This permits an internal reminder only. No contact permission is inferred.
        row['can_plan_revisit']=bool(state in ('planned','due','verify') and row['advisor']
                                      and follow_ready and row['order_state']=='unmatched')
        row['rev']=hashlib.sha256((row['rev']+'|'+state).encode()).hexdigest()
        original=appointments[row['id']]
        if original['revoked'] or (original['entered'] and not original['granted']) or (original['entered'] and state=='blocked'):
            # Never use revoked observations for the new filters. Retain the ability to log a withdrawal.
            if logs.get(row['id']):
                visit_journey.apply(row,logs[row['id']],now,'',None,'不可核实',True,_suspend_plan)
            continue
        nxt=following.get(row['id'])
        returned=None
        if nxt and (not row['exit'] or nxt[0]>cutoff):
            returned=clock(nxt[0])
        payment=('暂无返店证据' if not returned else '缺付款资料' if paid is None else
                 paid.get(nxt[2],'未见有效付款'))
        booking='' if returned else 'confirmed' if confirmed else 'pending' if pending else ''
        visit_journey.apply(row,logs.get(row['id'],[]),now,booking,returned,payment,
                            bool(appointments[row['id']]['revoked']),_suspend_plan)


def _board(c,me,now,tables,aid=None):
    if me.get('role') not in ('店长','顾问') or not me.get('no'):raise PermissionError('仅限在岗店长和顾问')
    clause,args=pad_visit.shop_key.已绑定门店条件(c,me.get('shop'),'a')
    viewer=c.execute("""SELECT s.shop_code FROM staff s JOIN shop h ON h.code=s.shop_code AND h.status='有效'
        WHERE s.no=? AND s.role=? AND s.status='启用'""",(me['no'],me['role'])).fetchone()
    if not viewer:raise PermissionError('请核对在岗门店')
    shop=viewer[0]
    today=now.date()
    since=(today-timedelta(days=1)).isoformat()
    tomorrow=(today+timedelta(days=1)).isoformat()
    ready='visit_record' in tables
    fields="v.entered,v.exited,v.granted,v.revoked,v.events" if ready else "NULL entered,NULL exited,NULL granted,NULL revoked,NULL events"
    if ready:
        # Read legacy snapshots in place, without touching their schema.
        columns={r[1] for r in c.execute("PRAGMA table_info(visit_record)")}
        advisor_col='advisor_no' if 'advisor_no' in columns else 'advisor'
    join=f"""LEFT JOIN visit_record v ON v.appt=a.id AND v.party='primary' AND v.shop_code=a.shop_code
        AND v.{advisor_col}=a.advisor_no AND v.customer=a.customer_id""" if ready else ''
    pending=""" OR (SELECT vfa.due FROM visit_follow_action vfa WHERE vfa.shop_code=a.shop_code AND vfa.appt=a.id
        AND vfa.advisor_no=a.advisor_no AND vfa.customer_id=a.customer_id ORDER BY vfa.seq DESC LIMIT 1) IS NOT NULL""" if 'visit_follow_action' in tables else ''
    history_args=[]
    if visit_journey.TABLE in tables:
        pending+=""" OR (a.start_ts>=? AND EXISTS (SELECT 1 FROM visit_journey_event e
              WHERE e.shop_code=a.shop_code AND e.appt=a.id AND e.advisor_no=a.advisor_no AND e.customer_id=a.customer_id AND e.recorded<=?))"""
        history_args.extend([(today-timedelta(days=29)).isoformat(),now.isoformat(' ',timespec='seconds')])
    sql=f"""SELECT a.id,a.start_ts,a.end_ts,a.status,a.shop_code,a.customer_id,u.name,a.advisor_no,
        s.name advisor, a.checkin_ts,{fields} FROM appointment a
        JOIN customer u ON u.id=a.customer_id AND u.shop_code=a.shop_code
        LEFT JOIN staff s ON s.no=a.advisor_no AND s.shop_code=a.shop_code AND s.role='顾问' AND s.status='启用'
        {join} WHERE a.shop_code=? AND ({clause}) AND (?='店长' OR a.advisor_no=?)
        AND u.merged_into IS NULL AND coalesce(u.archived,0)=0
        AND a.start_ts<? AND (a.start_ts>=? {pending})"""
    params=[shop,*args,me['role'],me['no'],tomorrow,since,*history_args]
    if aid is not None:
        sql+=' AND a.id=?'
        params.append(aid)
    appointments={r['id']:dict(r) for r in c.execute(sql,params)
                  if r['status'] not in CANCELLED and stamp(r['start_ts'])}
    logs=defaultdict(list)
    order_cols=_fields(c,tables,'ordr')
    orders_ready={'appt_id','shop_code','customer_id','advisor_no','created','status'}<=order_cols
    orders_complete=orders_ready and {'appt_src','refund_status'}<=order_cols
    states=defaultdict(set)
    follow_cols=_fields(c,tables,'followup')
    follow_ready={'appt_id','customer_id','advisor_no','channel','ts'}<=follow_cols
    recent={}
    ids=list(appointments)
    for i in range(0,len(ids),300):
        part=ids[i:i+300]
        marks=','.join('?'*len(part))
        if 'visit_follow_action' in tables:
            for log in c.execute(f"""SELECT f.* FROM visit_follow_action f JOIN appointment a ON a.id=f.appt
               AND a.shop_code=f.shop_code AND a.customer_id=f.customer_id AND a.advisor_no=f.advisor_no
               WHERE f.appt IN ({marks}) AND f.shop_code=? ORDER BY seq DESC""",(*part,shop)):
                if not stamp(log['ts']) or stamp(log['ts'])>now:continue
                if len(logs[log['appt']])<8:
                    logs[log['appt']].append(dict(seq=log['seq'],ts=log['ts'],stage=log['stage'],action=log['next_action'],due=log['due'],note=log['note']))
        if orders_ready:
            _orders(c,order_cols,part,shop,now,states)
        if follow_ready:
            for f in c.execute(f"""SELECT a.id,f.ts FROM followup f JOIN appointment a
               ON a.advisor_no=f.advisor_no AND a.customer_id=f.customer_id
               WHERE a.id IN ({marks}) AND a.shop_code=? AND f.channel!='业务跟踪'
               AND (f.appt_id=a.id OR coalesce(f.appt_id,'')='')""",(*part,shop)):
                at=stamp(f['ts'])
                if at and at<=now and at>recent.get(f['id'],datetime.min):recent[f['id']]=at
    result=[]
    names={}
    for aid,r in appointments.items():
        check=stamp(r['checkin_ts'])
        signed=bool(check and check<=now)
        signal,observed=(_evidence(c,r,now,names) if signed and ready else None) or (None,{})
        if 'order' in observed:states[aid].add('event')
        state=next((k for k in ('linked','possible','pending','unknown','event') if k in states[aid]),
                   'unmatched' if orders_complete else 'missing')
        ordered=state=='linked'
        bucket,stage,suggest,tip=_classify(r,now,signal,ordered)
        logs_here=logs[aid]
        last=logs_here[0] if logs_here else {}
        due=stamp(last.get('due'))
        if r['start_ts']<today.isoformat() and not due and bucket not in ('active','after','verify'):continue
        basis=stage
        entered=stamp(r['entered'])
        left=stamp(r['exited'])
        visible_exit=left if signed and entered and check<=entered<=now and left and entered<=left<=now else None
        if last:
            if last['action']=='结束跟进':
                bucket,stage='done','跟进已结束'
            elif bucket=='active' and not ordered and (not signal or signal['at']<=last['ts']):
                stage=last['stage']
            # A later order or departure supersedes a plan from the fitting room.
            on_site=bucket=='active' and stage==last['stage']
            post_visit=(bucket=='after' and (not visible_exit or clock(visible_exit)<=last['ts'])
                        and last['stage'] in ('交付沟通','离店跟进'))
            if bucket=='done' or on_site or post_visit:
                suggest,tip=last['action'],MANUAL[last['action']]
        if not r['advisor'] and bucket!='done':
            suggest,tip='确认需求','先核对接待归属，安排在岗顾问。'
        filters=[]
        if bucket!='done':
            if not signed and bucket in ('waiting','verify') and r['start_ts']>=today.isoformat():filters.append('unsigned')
            if 'repeat' in observed:filters.append('repeat')
            if bucket=='active' and stage=='试穿反馈':filters.append('fitting')
            if state in ('unmatched','missing') and not r['revoked']:
                if 'try' in observed:filters.append('trial')
                if visible_exit and bucket=='after':filters.append('left')
        rev=hashlib.sha256(json.dumps([r['id'],r['shop_code'],r['customer_id'],r['advisor_no'],bucket,
            stage,last.get('seq'),r['status'],r['checkin_ts'],r['revoked'],visible_exit and clock(visible_exit),
            signal,observed,state,r['granted'],follow_ready,str(recent.get(aid))],sort_keys=True).encode()).hexdigest()
        result.append(dict(id=aid,customer_id=r['customer_id'],name=r['name'],advisor=r['advisor'],advisor_no=r['advisor_no'],
              start=r['start_ts'],end=r['end_ts'],checkin=clock(check) if signed else None,exit=clock(visible_exit),
              bucket=bucket,stage=stage,basis=basis,action=suggest,tip=tip,signal=signal,observed=observed,filters=filters,
              order=ordered,order_state=state,order_tip=_ORDER_TEXT[state],history=logs_here,rev=rev,overdue=bool(due and due<=now),
              last_contact=clock(recent.get(aid)),editable=bool(me['role']=='顾问' and r['advisor_no']==me['no'] and r['advisor'] and signed)))
        if bucket=='after':
            grant=stamp(r['granted'])
            authorized=bool(visible_exit and grant and entered<=grant<=visible_exit and not r['revoked'])
            _after(result[-1],now,authorized,recent.get(aid),visible_exit,follow_ready)
            if not authorized:filters.clear()
        elif bucket!='done' and r['revoked'] and last.get('action')=='约定复访':
            _suspend_plan(result[-1])
            result[-1].update(action='核对订单',tip='本人已撤回行为授权，停止复访提醒。')
        elif bucket=='active' and state in ('possible','pending','unknown'):
            result[-1].update(action='核对订单',tip=_ORDER_TEXT[state])
    _continuations(c,result,me,shop,clause,args,now,follow_ready,tables,order_cols,appointments)
    priorities={'active':0,'verify':1,'waiting':2,'after':3,'done':4}
    result.sort(key=lambda r:(-int(r['overdue']),priorities[r['bucket']],r['start'] if r['bucket']=='waiting' else -stamp(r['start']).timestamp(),r['id']))
    return dict(ok=True,asof=clock(now),records=result,shop=shop,profiles=ready,stages=STAGES,actions=ACTIONS,
                followup_version=1,continuation_version=1,journey_version=1,orders_ready=orders_complete,
                payments_ready=orders_complete and 'paid_at' in order_cols,contacts_ready=follow_ready)


def execute(c,me,b,now):
    if not me or me.get('must_change_pwd'):raise PermissionError('请完成登录')
    if b.get('op')=='journey_save':
        return visit_journey.save(c,me,b,now,_board,pad_visit._scope,CANCELLED)
    write=b.get('op')=='track_save'
    if not write and b!={'op':'tracking'}:raise ValueError('跟踪范围按当前账号确定')
    if write:
        if me.get('role')!='顾问':raise PermissionError('仅接待顾问本人可以登记')
        if set(b)!={'op','appt','rev','stage','action','due','note','confirm','key'} or b['confirm'] is not True:
            raise ValueError('请核对跟进信息后确认')
        if any(not isinstance(b[k],str) for k in ('appt','rev','stage','action','due','note','key')):raise ValueError('跟进格式错误')
        if not re.fullmatch('[a-f0-9]{32}',b['key']) or b['stage'] not in STAGES or b['action'] not in ACTIONS or len(b['note'])>180:
            raise ValueError('请检查环节、行动和备注长度')
    with c:
        c.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not write:return _board(c,me,now,tables)
        aid=b['appt']
        a=pad_visit._scope(c,me,aid)
        if a['status'] in CANCELLED:raise PermissionError('该预约已失效')
        if 'visit_follow_action' in tables:
            old=c.execute('SELECT * FROM visit_follow_action WHERE request_id=?',(b['key'],)).fetchone()
            if old:
                if [old[k] for k in ('appt','advisor_no','shop_code','customer_id','stage','next_action','due','note')]!=[aid,me['no'],a['shop_code'],a['customer_id'],b['stage'],b['action'],b['due'] or None,b['note'].strip()]:
                    raise ValueError('提交编号已使用，请刷新')
                return dict(ok=True,saved=True)
        board=_board(c,me,now,tables,aid)
        row=next(iter(board['records']),None)
        if not row or not row['editable']:raise PermissionError('该场次尚未签到或不可登记')
        if row['rev']!=b['rev']:raise ValueError('接待已有变化，请刷新后再登记')
        if b['action']=='约定复访' and (row.get('can_plan_revisit') is False or row['bucket']=='done'):
            raise ValueError('本场暂停复访提醒，请先核对最新接待、预约、订单及联系记录。')
        if row['bucket']=='done' and b['action']=='结束跟进':raise ValueError('该跟进已结束')
        if b['action']=='结束跟进':
            if b['due']:raise ValueError('结束后无需提醒时间')
            if row['bucket']=='active':raise ValueError('顾客仍在接待时段，请先核对接待结束状态')
        else:
            due=stamp(b['due'])
            if not due or clock(due)!=b['due'] or not now<due<=now+timedelta(days=30):
                raise ValueError('请设置未来 30 天内的跟进时间')
            if c.execute('PRAGMA application_id').fetchone()[0]==0x4c585653 and due.date()>stamp(row['start']).date()+timedelta(days=1):
                raise ValueError('虚拟预约只保留两日，请在样本有效期内选择时间')
        ensure(c)
        ts=now.strftime('%Y-%m-%d %H:%M:%S')
        fid=None
        if 'followup' in tables:
            fid='FUV'+b['key']
            content=' · '.join(x for x in (b['stage'],b['note'].strip(),b['action'],b['due']) if x)
            c.execute("""INSERT INTO followup(id,customer_id,appt_id,ts,channel,content,advisor_no)
                     VALUES(?,?,?,?,?,?,?)""",(fid,a['customer_id'],aid,ts,'业务跟踪',content,me['no']))
        c.execute("""INSERT INTO visit_follow_action(request_id,appt,shop_code,advisor_no,customer_id,ts,
                   stage,next_action,due,note,follow_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (b['key'],aid,a['shop_code'],me['no'],a['customer_id'],ts,b['stage'],b['action'],b['due'] or None,b['note'].strip(),fid))
        return dict(ok=True,saved=True)
