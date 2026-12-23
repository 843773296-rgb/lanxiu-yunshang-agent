"""Visit-scoped, staff-confirmed receipts. This module has no sending or booking capability."""
from collections import defaultdict
from datetime import datetime,timedelta
import hashlib
import json
import re

TABLE='visit_journey_event'
FIELDS={'grant':{'from','until','channel','purpose'},'withdraw':set(),'decline':set(),
        'contact':{'channel'},'reply':{'result'}}
LABELS={'grant':'本人同意一次联系','withdraw':'本人撤回许可','decline':'本人拒绝联系',
        'contact':'导购已联系一次','reply':'收到本人回复'}
RESULTS=('愿意续试','暂缓','不再联系','只看同类款')
PURPOSES=('续试时间','同类款比较')
CHANNELS=('微信','电话')
PROOF=('本人当面说明','本人微信','本人电话','导购操作记录')
def minute(raw):
    try:
        d=datetime.fromisoformat(raw)
        if not d.tzinfo and d.isoformat(' ',timespec='minutes')==raw:return d
    except (TypeError,ValueError):pass
    raise ValueError('请核实当地时间，精确到分钟')

def ensure(c):
    c.execute("""CREATE TABLE IF NOT EXISTS visit_journey_event(
        seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, appt TEXT NOT NULL,
        shop_code TEXT NOT NULL, advisor_no TEXT NOT NULL, customer_id TEXT NOT NULL,
        happened TEXT NOT NULL, recorded TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)""")
    c.execute('CREATE INDEX IF NOT EXISTS vje_scope ON visit_journey_event(shop_code,appt,advisor_no,customer_id,seq)')

def load(c,shop,ids,now):
    out=defaultdict(list)
    for i in range(0,len(ids),300):
        chunk=ids[i:i+300]
        marks=','.join('?'*len(chunk))
        for x in c.execute(f"""SELECT e.appt,e.payload FROM visit_journey_event e
              JOIN appointment a ON e.appt=a.id AND e.customer_id=a.customer_id
              AND e.shop_code=a.shop_code AND e.advisor_no=a.advisor_no
              WHERE e.shop_code=? AND e.appt IN ({marks}) AND e.recorded<=? ORDER BY e.seq""",
              (shop,*chunk,now.isoformat(' ',timespec='seconds'))):
            out[x['appt']].append(json.loads(x['payload']))
    return out

def paid_visits(c,shop,cols,return_ids,now,stamp):
    # Only an explicit link to the new appointment, never a same-name or time-only match.
    required={'appt_id','shop_code','customer_id','advisor_no','status','appt_src','created','paid_at','refund_status'}
    if not required<=cols:return None
    evidence=defaultdict(set)
    received="typeof(o.received) IN ('integer','real') AND o.received>0" if 'received' in cols else '1'
    ids=list(return_ids)
    for i in range(0,len(ids),300):
        chunk=ids[i:i+300]
        marks=','.join('?'*len(chunk))
        for o in c.execute(f"""SELECT a.id,a.checkin_ts,o.created,o.paid_at,o.status,o.refund_status,
               ({received}) AS positive
            FROM appointment a JOIN ordr o ON o.appt_id=a.id AND o.customer_id=a.customer_id
               AND o.advisor_no=a.advisor_no AND o.shop_code=a.shop_code
            WHERE a.shop_code=? AND a.id IN ({marks}) AND o.appt_src='已关联'""",(shop,*chunk)):
            t,created,p=map(stamp,(o['checkin_ts'],o['created'],o['paid_at']))
            if not (t and created and t<=created<=now):continue
            if p and not created<=p<=now:continue
            facts=evidence[o['id']]
            if o['refund_status']=='已退款':facts.add('关联单已退款')
            elif o['refund_status']!='未退款':facts.add('退款状态待核')
            elif o['status']=='已取消':facts.add('关联单已取消')
            elif o['status']=='待付款':facts.add('关联单待付款')
            elif p and o['positive'] and o['status'] in ('待生产','生产中','已生产','待发货','已发货','待完成','完成'):
                facts.add('有付款记录')
            else:facts.add('付款状态待核')
    return {aid:'有付款记录' if '有付款记录' in facts else next(iter(facts)) if len(facts)==1
            else '多笔订单待核' for aid,facts in evidence.items() if facts}

def describe(e):
    k=e['kind']
    detail=LABELS[k]
    if k=='grant':detail+=' · '+e['channel']+' · '+e['purpose']+' · '+e['from'][5:]+' 至 '+e['until'][5:]
    if k=='contact':detail+=' · '+e['channel']
    if k=='reply':detail+=' · '+e['result']
    return dict(at=e['at'],label=detail,source=e['source'])

def project(row,events,now,booking,returned,payment,revoked):
    by={e['kind']:e for e in events}
    grant=by.get('grant')
    reply=by.get('reply',{}).get('result')
    contact=by.get('contact')
    stop='decline' in by or 'withdraw' in by or reply=='不再联系'
    if stop:permit='已撤回' if 'withdraw' in by else '已拒绝'
    elif contact:permit='已用一次'
    elif not grant:permit='未登记'
    elif now<minute(grant['from']):permit='尚未到时'
    elif now>=minute(grant['until']):permit='已过期'
    else:permit='约定时段内'
    state=row.get('follow_state')
    # A CRM entry is only a stop signal, not a verified reply or even a successful delivery.
    crm=bool(row.get('last_contact') and row['exit'] and row['last_contact']>=row['exit'])
    route='未见复访联系记录'
    if contact or crm:
        route='已登记联系' if contact else '有跟进记录，结果待核'
    if returned:
        if contact and contact['at']<returned:route='登记联系后返店'
        elif contact or crm:route='已返店，联系先后待核'
        else:route='已返店，未见复访联系记录'
    blocked=(row['bucket']=='done' or revoked or state in ('blocked','superseded','order','service_due','service_planned')
             or row['order_state']!='unmatched')
    if stop:label,tip='停止联系','以本人最新意愿为准，不换渠道补发。'
    elif returned:label,tip=('返店有付款记录' if payment=='有付款记录' else '已返店签到'),'转到新接待核对需求。付款和联系时间只能说明先后。'
    elif booking=='confirmed':label,tip='另有已确认预约','核对是否续试原款，准备尺码和试衣位。'
    elif booking=='pending':label,tip='预约待确认','先核实预约，不重复邀约。'
    elif reply:
        label,tip=reply,{'愿意续试':'请本人确认时段，未建预约前不计为已约。','暂缓':'等本人主动提出新安排。','只看同类款':'仅按本人提出的品类比较，不转成试穿邀约。'}[reply]
    elif contact:label,tip='已联系，未登记回复','等待本人回应，不补发，不推断离店原因。'
    elif crm:label,tip='跟进结果待核','请核对原记录，不能推断已接通或已回复。'
    elif not grant:label,tip='未登记联系许可','先核对本人意愿，不凭店内提醒发起联系。'
    elif permit=='已过期':label,tip='许可已过期','本次约定不顺延。'
    elif permit=='尚未到时':label,tip='未到约定时间','等约定时间再核对，当前不打扰。'
    else:label,tip='约定时段内','先核对原始许可、预约、订单和其他联系记录，仅限约定内容。'
    if not stop and not returned and not booking and blocked:
        tip='本场仅作内部核查，不能据此发起联系。'
    allowed=[]
    if row['editable'] and not stop:
        allowed=['withdraw' if grant else 'decline']
        if not grant and not (returned or booking or revoked or crm or row['bucket']=='done') and row['order_state'] in ('unmatched','missing'):
            allowed.append('grant')
        if grant and not contact and not revoked and now>=minute(grant['from']):
            allowed.append('contact')
        if contact and not reply and not revoked:allowed.append('reply')
    return dict(label=label,tip=tip,permit=permit,scope=describe(grant)['label'].split(' · ',1)[1] if grant and not stop else '',
                has_progress=bool(events or crm or booking or returned),route=route,contacted=bool(contact),
                reply=reply or '',booking=booking,returned=bool(returned),
                paid=payment,events=[describe(e) for e in events],allowed=allowed,
                channel=grant['channel'] if grant and not stop else '',ceased=stop)

def apply(row,events,now,booking,returned,payment,revoked,suspend):
    info=project(row,events,now,booking,returned,payment,revoked)
    row['journey']=info
    if not revoked:
        row['filters'].append('journey')
        if info['returned']:row['filters'].append('cameback')
        if info['paid']=='有付款记录':row['filters'].append('return_paid')
        if info['reply']:row['filters'].append('answered')
    pause=info['ceased'] or info['contacted'] or info['permit']=='已过期'
    if pause:
        row['can_plan_revisit']=False
        if row.get('follow_state') in ('planned','due','verify','contacted'):
            suspend(row)
            row.update(follow_state='receipt',action='核对订单',tip=info['tip'])
    row['rev']=hashlib.sha256((row['rev']+json.dumps(info,sort_keys=True)).encode()).hexdigest()

def validate(e):
    if not isinstance(e,dict) or not all(isinstance(x,str) for x in e.values()):raise ValueError('请核对事件字段')
    k=e.get('kind')
    if k not in FIELDS or set(e)!={'at','kind','source'}|FIELDS[k]:raise ValueError('事件字段不匹配')
    if e['source'] not in PROOF or (k=='contact')!=(e['source']=='导购操作记录'):
        raise ValueError('请确认记录依据')
    if 'channel' in e and e['channel'] not in CHANNELS:raise ValueError('请核实联系渠道')
    if k=='reply' and e['result'] not in RESULTS:raise ValueError('请核对回复结果')
    at=minute(e['at'])
    if k=='grant':
        begin,end=minute(e['from']),minute(e['until'])
        if e['purpose'] not in PURPOSES or not at<=begin<end<=at+timedelta(days=30):
            raise ValueError('请核实用途和联系时段，须在同意后 30 天内')
    return at

def save(c,me,b,now,board,scope,cancelled):
    if me.get('role')!='顾问' or not me.get('no'):raise PermissionError('仅原接待顾问可登记')
    if (set(b)!={'op','key','appt','event','rev','confirm'} or b['confirm'] is not True
        or not all(isinstance(b[x],str) for x in ('key','appt','rev'))
        or not re.fullmatch('[0-9a-f]{32}',b['key'])):raise ValueError('请核实本人意愿和登记内容')
    e=b['event']
    at=validate(e)
    if at>now:raise ValueError('不能把未来的动作登记为已发生')
    payload=json.dumps(e,ensure_ascii=False,sort_keys=True)
    with c:
        c.execute('BEGIN IMMEDIATE')
        aid=b['appt']
        a=scope(c,me,aid)
        if a['status'] in cancelled:raise PermissionError('该场次已失效')
        tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if TABLE in tables:
            if c.execute('SELECT 1 FROM visit_journey_event WHERE appt=? AND shop_code=? AND recorded>? LIMIT 1',
                         (aid,a['shop_code'],now.isoformat(' ',timespec='seconds'))).fetchone():
                raise ValueError('已有更晚的登记，请核对系统时间')
            old=c.execute('SELECT appt,shop_code,advisor_no,customer_id,payload FROM visit_journey_event WHERE request_id=?',(b['key'],)).fetchone()
            if old:
                if list(old)!=[aid,a['shop_code'],me['no'],a['customer_id'],payload]:raise ValueError('登记编号冲突')
                return dict(ok=True,saved=True)
        row=next(iter(board(c,me,now,tables,aid)['records']),None)
        if not row or not row['editable'] or not row.get('journey'):raise PermissionError('仅限已签到且已结束接待的本人场次')
        if row['rev']!=b['rev']:raise ValueError('接待已有变化，请刷新后再登记')
        if e['kind'] not in row['journey']['allowed']:raise ValueError('本场当前不能登记该结果，请核对已有记录')
        prior=load(c,a['shop_code'],[aid],now)[aid] if TABLE in tables else []
        if at<minute(prior[-1]['at'] if prior else row['checkin']):raise ValueError('请按实际先后顺序登记')
        if e['kind']=='contact':
            grant=next(v for v in prior if v['kind']=='grant')
            if not (grant['channel']==e['channel'] and minute(grant['from'])<=at<minute(grant['until'])):
                raise ValueError('实际联系时间或渠道与本次约定不符')
        ensure(c)
        c.execute("""INSERT INTO visit_journey_event(request_id,appt,shop_code,advisor_no,customer_id,
                  happened,recorded,kind,payload) VALUES(?,?,?,?,?,?,?,?,?)""",
                  (b['key'],aid,a['shop_code'],me['no'],a['customer_id'],e['at'],now.isoformat(' ',timespec='seconds'),e['kind'],payload))
        return dict(ok=True,saved=True)
