"""Play the independent deliveries through the real visit_profile API on :memory: only."""
from test_plan import Plan, SRC, HERE, chat, json, sys, datetime, ME, MANAGER, unittest
from pathlib import Path
import hashlib,uuid
import visit_profile as api
import visit_tracking as vt
assert Path(vt.__file__).resolve().parent==SRC/'backend'
src=HERE/'journeys.json'
source=json.loads(src.read_bytes())
NOW=datetime.fromisoformat(source['asof'])
CASES={r['id']:r for r in source['cases']}
class Flow(Plan):
    def prepare(self,caseid):
        self.setUp();c=self.c
        self.s=s=CASES[caseid]
        self.me=dict(ME,no=s['advisor_no'])
        self.ids=s['customer_id'],s['advisor_no']
        c.executescript("""
          ALTER TABLE shop ADD COLUMN name TEXT DEFAULT '测试门店';
          ALTER TABLE appointment ADD COLUMN shop TEXT DEFAULT 'SH001 测试门店';
          DELETE FROM customer;
          DELETE FROM appointment;
          DELETE FROM visit_record;
          ALTER TABLE ordr ADD COLUMN paid_at TEXT;
        """)
        c.execute("UPDATE staff SET no=? WHERE no='A1'",(self.me['no'],))
        c.execute("INSERT INTO customer(id,shop_code,name,merged_into,archived) VALUES(?,'SH001',?,null,0)",(s['customer_id'],s['name']))
        c.execute("INSERT INTO appointment(id,customer_id,shop_code,advisor_no,status,start_ts,end_ts,checkin_ts,shop) VALUES(?,?,'SH001',?,'已完成',?,?,?,'SH001 测试门店')",(s['appt'],*self.ids,s['start'],s['exit'],s['start']))
        c.execute("INSERT INTO visit_record(appt,party,shop_code,advisor_no,customer,entered,exited,granted,revoked,events) VALUES(?,'primary','SH001',?,?,?,?,?,null,'[]')",
                  (s['appt'],s['advisor_no'],s['customer_id'],s['start'],s['exit'],s['start']))
        c.commit()
    def read(self,me=None,now=NOW):
        self.c.commit()
        return api.execute(self.c,me or self.me,{'op':'tracking'},now)
    def root(self,now=NOW):
        return next(r for r in self.read(now=now)['records'] if r['id']==self.s['appt'])
    def form(self,e):
        via='本人电话' if any(x.get('channel')=='电话' for x in self.s['events']) else '本人微信'
        return dict(op='journey_save',key=uuid.uuid4().hex,appt=self.s['appt'],rev=self.root()['rev'],confirm=True,
            event=dict(e,source='导购操作记录' if e['kind']=='contact' else '本人当面说明' if e['kind'] in ('grant','decline') else via))
    def append(self,e):
        body=self.form(e)
        for i in range(2):assert api.execute(self.c,self.me,body,NOW)==dict(ok=True,saved=True)
        return body
    def next_visit(self):
        for v in self.s['visits']:
            self.c.execute("INSERT INTO appointment(id,customer_id,shop_code,advisor_no,status,start_ts,end_ts,checkin_ts,shop) VALUES(?,?,'SH001',?,?,?,?,?,'SH001 测试门店')",(v['id'],*self.ids,v['status'],v['start'],v['end'],v['checkin']))
        for o in self.s['orders']:
            self.c.execute("INSERT INTO ordr(appt_id,customer_id,shop_code,advisor_no,created,status,appt_src,refund_status,paid_at) VALUES(?,?,'SH001',?,?,?,'已关联',?,?)",(o['appt_id'],*self.ids,o['created'],o['status'],o['refund_status'],o['paid_at']))
        self.c.commit()
    def run_case(self,k):
        self.prepare(k)
        for e in self.s['events']:self.append(e)
        self.next_visit()
        r=self.root()
        j=r['journey']
        assert len(j['events'])==len(self.s['events'])
        assert self.c.execute('select count(*) from followup').fetchone()[0]==0
        b=self.read()
        assert not any(x['journey']['allowed'] for x in self.read(MANAGER)['records'] if 'journey' in x)
        text,view=chat.select(b,chat.intent('复访进展'),self.me,'business')
        card=next(x for x in view['cards'] if x['id']==self.s['appt'])
        assert j['label']==card['journey']['label']
        assert not set(card['journey']) & {'events','scope','channel','allowed'}
        assert not any(w in str(view) for w in ['导购操作记录','本人当面说明'])
        return r
class Cases(unittest.TestCase):
    def test_all(self):
        labels={'open_window':'约定时段内','phone_window':'约定时段内','withdrawn':'停止联系','declined':'停止联系',
         'no_reply':'已联系，未登记回复','stop_contact':'停止联系','deferred':'暂缓','compare_only':'只看同类款',
         'no_permission':'未登记联系许可','before_window':'未到约定时间','expired_window':'许可已过期',
         'booked':'另有已确认预约','pending_visit':'预约待确认','willing':'愿意续试','visit_cancelled':'愿意续试',
         'paid_return':'返店有付款记录','organic_paid':'返店有付款记录'}
        for name in CASES:
            with self.subTest(name=name):
                f=Flow()
                try:
                    row=f.run_case(name);j=row['journey']
                    self.assertEqual(j['label'],labels.get(name,'已返店签到'))
                    self.assertEqual('return_paid' in row['filters'],name in ('paid_return','organic_paid'))
                    expected={'refunded':'关联单已退款','unpaid':'关联单待付款','cancelled_order':'关联单已取消','different_appt':'未见有效付款'}
                    if name in expected:self.assertEqual(j['paid'],expected[name])
                    self.assertEqual('cameback' in row['filters'],name in ('returned','paid_return','organic_return','refunded','unpaid','cancelled_order','different_appt','organic_paid'))
                    if name.startswith('organic'):self.assertIn('未见复访',j['route'])
                    if j['contacted'] or j['ceased']:self.assertFalse(row['can_plan_revisit'])
                    if name=='phone_window':self.assertIn('电话 · 同类款比较',j['scope'])
                    if name=='paid_return':self.assertEqual(j['route'],'登记联系后返店')
                    print('PASS',name,j['label'],j['paid'])
                finally:f.doCleanups()
    def test_invalid(self):
        f=Flow();self.addCleanup(f.doCleanups);f.prepare('no_reply')
        e1,e2=f.s['events'];form=f.form(e1)
        for changes in [dict(confirm=False),dict(rev='x'),dict(key='x'),dict(customer_id='x'),dict(event={**form['event'],'note':'forbidden'}),dict(event={**form['event'],'channel':'未知'}),dict(event={**form['event'],'at':'2026-12-25 12:00'}),dict(event={**form['event'],'until':e1['from']})]:
            with self.assertRaises(ValueError):api.execute(f.c,f.me,{**form,**changes},NOW)
        for role in (MANAGER,dict(ME,no='A2'),dict(ME,shop='SH002'),dict(f.me,must_change_pwd=True)):
            with self.assertRaises(PermissionError):api.execute(f.c,role,form,NOW)
        with self.assertRaises(ValueError):f.append(e2)
        saved=f.append(e1)
        with self.assertRaises(ValueError):api.execute(f.c,f.me,{**saved,'event':{**saved['event'],'channel':'电话'}},NOW)
        with self.assertRaisesRegex(ValueError,'变化'):api.execute(f.c,f.me,form,NOW)
        for changes in [dict(channel='电话'),dict(at='2026-12-22 12:59')]:
            with self.assertRaises(ValueError):f.append({**e2,**changes})
        f.append(e2)
        with self.assertRaises(ValueError):f.append(e2)
        f.append(dict(kind='withdraw',at='2026-12-22 14:00'))
        with self.assertRaises(ValueError):f.append(dict(kind='reply',at='2026-12-22 14:10',result='愿意续试'))
        self.assertEqual(f.c.execute('SELECT count(*) FROM visit_journey_event').fetchone()[0],3)
    def test_queries_and_payment(self):
        f=Flow();self.addCleanup(f.doCleanups);f.run_case('paid_return')
        for q in ('复访进展','谁回复了？','哪些顾客已经返店？','哪些顾客返店后有付款记录？'):
            t,v=chat.select(f.read(),chat.intent(q),f.me,'business')
            self.assertTrue(v['count'])
        for q in ('帮我发送复访进展','导出促活进展','创建复访结果'):self.assertIsNone(chat.intent(q))
        for col,value in [('appt_src','推断关联'),('refund_status','退款中'),('paid_at','2026-12-25 14:00'),('paid_at',None),('advisor_no','other'),('customer_id','other'),('shop_code','SH002')]:
            old=f.c.execute('select '+col+' from ordr').fetchone()[0]
            f.c.execute('update ordr set '+col+'=?',(value,))
            self.assertNotIn('return_paid',f.root()['filters'])
            f.c.execute('update ordr set '+col+'=?',(old,))
        f.c.execute('alter table ordr add column received REAL DEFAULT 0')
        self.assertNotIn('return_paid',f.root()['filters'])
        f.c.execute('update ordr set received=1')
        self.assertIn('return_paid',f.root()['filters'])
        f.c.execute('alter table ordr drop column paid_at')
        text,view=chat.select(f.read(),chat.intent('复访进展'),f.me,'business')
        self.assertNotIn('付款记录 0',text)
        self.assertIn('缺少付款资料',text)
        self.assertEqual(view['cards'][0]['id'],f.s['appt'])
    def test_boundary(self):
        f=Flow();self.addCleanup(f.doCleanups);f.prepare('open_window')
        e=f.s['events'][0]
        recorded=datetime.fromisoformat(e['at'])
        body=f.form(e)
        body['rev']=f.root(recorded)['rev']
        api.execute(f.c,f.me,body,recorded)
        earlier=datetime.fromisoformat(f.s['exit'])
        self.assertEqual(f.root(earlier)['journey']['events'],[])
        with self.assertRaisesRegex(ValueError,'更晚'):
            api.execute(f.c,f.me,f.form(dict(kind='decline',at=f.s['exit'])),earlier)
        for k,label in [('from','约定时段内'),('until','已过期')]:
            self.assertEqual(f.root(datetime.fromisoformat(e[k]))['journey']['permit'],label)
        f.c.execute("UPDATE visit_record SET revoked='2026-12-22 14:00'")
        r=f.root()
        self.assertFalse(r['filters'])
        self.assertEqual(r['journey']['allowed'],['withdraw'])
        self.assertFalse(chat.select(f.read(),('journey',''),f.me,'business')[1]['cards'])
if __name__=='__main__':
    print('SH001',hashlib.sha256(src.read_bytes()).hexdigest())
    unittest.main(argv=['test_journey','Cases'],verbosity=2)
