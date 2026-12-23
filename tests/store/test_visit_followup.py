"""Run with python3 -B tests/test_visit_followup.py. No live services or project database."""
import importlib.util
import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0,str(ROOT/'backend'))
NOW=datetime(2026,12,18,16)
ME=dict(no='A1',role='顾问',shop='SH001',shop_code='SH001')
MANAGER=dict(ME,no='M1',role='店长')


def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/(name+'.py'))
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


STUBS=dict(chat_live=NS(),spans=NS(),store_desk=NS(),
           pad_visit=NS(shop_key=NS(已绑定门店条件=lambda c,shop,a:('a.shop_code=?',[shop]))),
           visit_profile=NS(SOURCES={'advisor':{'try','order','pickup','pad'}}))
with patch.dict('sys.modules',STUBS):
    tracking=load('backend/visit_tracking')
    chat=load('agentsite/chat_tracking')


class Board(unittest.TestCase):
    def setUp(self):
        c=self.c=sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        c.row_factory=sqlite3.Row
        c.executescript("""
        CREATE TABLE shop(code,status);
        INSERT INTO shop(code,status) VALUES ('SH001','有效'),('SH002','有效');
        CREATE TABLE staff(no,shop_code,role,status,name);
        INSERT INTO staff(no,shop_code,role,status,name) VALUES ('A1','SH001','顾问','启用','甲'),('A2','SH001','顾问','启用','乙'),
          ('M1','SH001','店长','启用','丙'),('A3','SH002','顾问','启用','丁');
        CREATE TABLE customer(id,shop_code,name,merged_into,archived);
        CREATE TABLE appointment(id,customer_id,shop_code,advisor_no,status,start_ts,end_ts,checkin_ts);
        CREATE TABLE visit_record(appt,party,shop_code,advisor_no,customer,entered,exited,granted,revoked,events);
        CREATE TABLE product(spu,name);
        CREATE TABLE ordr(appt_id,customer_id,shop_code,advisor_no,created,status,appt_src,refund_status);
        CREATE TABLE followup(appt_id,customer_id,advisor_no,ts,channel);
        """)
        tracking.ensure(c)
        self.visit()

    def visit(self,aid='AP001',cid='C1',advisor='A1',shop='SH001',hour=9):
        start=f'2026-12-18 {hour:02d}:00'
        end=f'2026-12-18 {hour+1:02d}:00'
        self.c.execute('INSERT INTO customer(id,shop_code,name,merged_into,archived) SELECT ?,?,"同名",null,0 WHERE NOT EXISTS(SELECT 1 FROM customer WHERE id=?)',(cid,shop,cid))
        self.c.execute("INSERT INTO appointment(id,customer_id,shop_code,advisor_no,status,start_ts,end_ts,checkin_ts) VALUES(?,?,?,?,'已完成',?,?,?)",(aid,cid,shop,advisor,start,end,start))
        ev=json.dumps([dict(at=start,seconds=2,kind='try',binding='advisor',spu='lxys_123')])
        self.c.execute("INSERT INTO visit_record(appt,party,shop_code,advisor_no,customer,entered,exited,granted,revoked,events) VALUES(?,'primary',?,?,?,?,?,?,NULL,?)",(aid,shop,advisor,cid,start,end,start,ev))

    def board(self,me=ME):
        self.c.commit()
        with patch.dict('sys.modules',STUBS):
            return tracking.execute(self.c,me,{'op':'tracking'},NOW)

    def row(self):
        return self.board()['records'][0]

    def chat(self,q,me=ME):
        return chat.select(self.board(me),chat.intent(q),me,'business')

    def plan(self,aid='AP001',action='约定复访',due='2026-12-18 14:00'):
        self.c.execute("""INSERT INTO visit_follow_action(request_id,appt,shop_code,advisor_no,customer_id,ts,stage,next_action,due,note)
           VALUES(?,?,'SH001','A1','C1','2026-12-18 11:00','离店跟进',?,?,'隐藏备注')""",(aid,aid,action,due))

    def order(self,aid='AP001',status='完成',src='已关联',refund='未退款',created='2026-12-18 12:00',cid='C1',advisor='A1',shop='SH001'):
        self.c.execute("INSERT INTO ordr(appt_id,customer_id,shop_code,advisor_no,created,status,appt_src,refund_status) VALUES(?,?,?,?,?,?,?,?)",(aid,cid,shop,advisor,created,status,src,refund))

    def test_order_priority(self):
        self.plan()
        self.order(status='待付款')
        self.assertEqual(self.row()['order_state'],'pending')
        self.assertFalse(self.row()['order'])
        self.order(src='推断关联')
        self.assertEqual(self.row()['order_state'],'possible')
        self.order()
        r=self.row()
        self.assertTrue(r['order'])
        self.assertFalse(r['overdue'])
        self.assertFalse(r['history'][0]['due'])
        self.assertEqual(self.chat('今天应该先跟进谁？')[1]['count'],0)
        self.assertEqual(self.chat('哪些顾客试穿了还没下单？')[1]['count'],0)
        self.assertEqual(self.c.execute('SELECT due FROM visit_follow_action').fetchone()[0],'2026-12-18 14:00')

    def test_indirect_or_bad_order(self):
        for kwargs,state in [({'aid':None},'possible'),({'aid':'AP999'},'possible'),
            ({'status':'未知'},'unknown'),({'created':'坏时间'},'unknown'),
            ({'src':'未接入'},'unknown'),({'created':'2026-12-18 08:00'},'unknown')]:
            with self.subTest(kwargs=kwargs):
                self.c.execute('DELETE FROM ordr')
                self.order(**kwargs)
                self.assertEqual(self.row()['order_state'],state)
                self.assertFalse(self.row()['order'])
                self.assertNotIn('left',self.row()['filters'])

    def test_bad_matches(self):
        self.order(refund='已退款')
        self.order(status='已取消')
        self.order(cid='C2')
        self.order(advisor='A2')
        self.order(shop='SH002')
        self.order(created='2026-12-18 20:00')
        self.order(aid=None,created='2026-12-18 01:00')
        self.assertEqual(self.row()['order_state'],'unmatched')
        self.assertIn('trial',self.row()['filters'])

    def test_missing_source(self):
        self.c.execute('DROP TABLE ordr')
        self.plan()
        row=self.row()
        self.assertEqual(row['order_state'],'missing')
        self.assertFalse(row['overdue'])
        self.assertEqual(row['action'],'核对订单')
        self.assertIn('缺少',self.chat('哪些顾客试穿了还没下单？')[0])
        self.assertIn('缺少',chat.detail(row,'order',True)[0])
        self.c.execute('CREATE TABLE ordr(id)')
        self.assertEqual(self.row()['order_state'],'missing')

    def test_contact_vs_automatic_log(self):
        self.plan()
        self.c.executemany("INSERT INTO followup(appt_id,customer_id,advisor_no,ts,channel) VALUES(?,'C1','A1',?,?)",[
            ('AP001','2026-12-18 11:00','业务跟踪'),('AP001','2026-12-18 08:00','微信'),
            ('AP001','2026-12-18 19:00','电话'),('AP002','2026-12-18 12:00','电话')])
        self.assertTrue(self.row()['overdue'])
        self.c.execute("INSERT INTO followup(appt_id,customer_id,advisor_no,ts,channel) VALUES(NULL,'C1','A1','2026-12-18 12:00','电话')")
        self.assertEqual(self.row()['follow_state'],'contacted')
        self.assertFalse(self.row()['overdue'])
        self.assertEqual(self.chat('今天应该先跟进谁？')[1]['count'],0)

    def test_revocation_or_no_consent(self):
        self.plan()
        self.c.execute("UPDATE visit_record SET revoked='2026-12-18 15:59'")
        for i in range(2):
            row=self.row()
            self.assertFalse(row['signal'] or row['filters'] or row['overdue'])
            self.assertEqual(row['follow_state'],'blocked')
            self.assertEqual(self.chat('离店跟进交接')[1]['count'],0)
            self.c.execute("UPDATE visit_record SET revoked=NULL,granted=NULL")

    def test_future_plan_and_handoff(self):
        self.plan(due='2026-12-18 18:00')
        self.assertEqual(self.chat('今天应该先跟进谁？')[1]['count'],0)
        text,cards=self.chat('这批试穿离店的顾客，哪些已约复访，哪些还需确认？')
        self.assertIn('未到期 1',text)
        self.assertIn('不能证明',text)
        self.assertNotIn('隐藏备注',str(cards))
        self.assertEqual(cards['cards'][0]['planned'],'约定复访')
        self.assertIsNone(chat.intent('发送离店跟进交接'))

    def test_latest_only_keeps_cards_and_scopes(self):
        self.plan()
        self.visit('AP002',hour=12)
        self.visit('AP003','C2')
        self.visit('AP004','C3','A2')
        self.visit('AP005','C4','A3','SH002')
        self.assertEqual(len(self.board()['records']),3)
        self.assertEqual(len(self.board(MANAGER)['records']),4)
        self.assertEqual(self.chat('今天应该先跟进谁？')[1]['count'],2)
        self.assertEqual(self.chat('接待跟进交接',MANAGER)[1]['count'],3)
        self.assertEqual(self.chat('顾客号C1')[1]['count'],2)
        self.assertFalse(any(r['overdue'] for r in self.board()['records']))
        with self.assertRaises(PermissionError):
            chat.select(self.board(MANAGER),('next',''),ME,'business')
        with self.assertRaises(PermissionError):
            self.board(dict(ME,must_change_pwd=True))

    def test_absent_followup_source_and_stale_onsite_plan(self):
        self.plan(action='安排试穿')
        self.c.execute("UPDATE visit_follow_action SET stage='试穿反馈'")
        self.assertEqual(self.row()['follow_state'],'verify')
        self.assertFalse(self.row()['overdue'])
        self.c.execute("UPDATE visit_follow_action SET stage='离店跟进',next_action='约定复访'")
        self.c.execute('DROP TABLE followup')
        self.assertIn('无法核实联系记录',self.row()['tip'])
        self.assertFalse(self.row()['overdue'])

    def test_lost_departure_evidence_and_revoke(self):
        self.plan()
        self.c.execute("UPDATE visit_record SET exited=NULL,revoked='2026-12-18 15:00'")
        self.assertFalse(self.row()['overdue'])
        self.c.execute("UPDATE appointment SET status='已到店'")
        self.assertFalse(self.row()['overdue'])
        self.c.execute("UPDATE appointment SET status='已完成'")
        self.c.execute("DROP TABLE visit_record")
        self.assertFalse(self.row()['overdue'])
        self.assertEqual(self.chat('接待跟进交接')[1]['count'],0)

    def test_old_source_never_reports_false_zero(self):
        old=self.board()
        old.pop('followup_version')
        for kind in ('handoff','handoff_try','due','next','trial','left'):
            text,view=chat.select(old,(kind,''),ME,'business')
            self.assertIn('版本',text)
            self.assertTrue(view['unavailable'])
        self.assertEqual(chat.select(old,('person','C1'),ME,'business')[1]['count'],1)

    def test_order_service_survives_missing_sensors_and_new_visit(self):
        self.plan(action='确认交付')
        self.order()
        self.visit('AP002',hour=13)
        self.c.execute("DROP TABLE visit_record")
        self.c.execute("INSERT INTO followup(appt_id,customer_id,advisor_no,ts,channel) VALUES(NULL,'C1','A1','2026-12-18 12:00','微信')")
        row=next(r for r in self.board()['records'] if r['id']=='AP001')
        self.assertEqual(row['follow_state'],'service_due')
        self.assertEqual(self.chat('今天应该先跟进谁？')[1]['count'],1)
        self.assertIn('未接入逐人',self.chat('接待跟进交接')[0])
        self.assertEqual(self.chat('接待跟进交接')[1]['count'],0)
        self.assertTrue(row['overdue'])

    def test_minute_precision_and_business_clock(self):
        self.plan()
        self.c.execute("UPDATE visit_follow_action SET ts='2026-12-18 11:00:45'")
        self.c.execute("INSERT INTO followup(appt_id,customer_id,advisor_no,ts,channel) VALUES(NULL,'C1','A1','2026-12-18 11:00','微信')")
        self.assertEqual(self.row()['follow_state'],'contacted')
        self.assertEqual(self.board()['asof'],'2026-12-18 16:00')
        self.assertIsNone(tracking.stamp('2026-12-18T16:00:00+08:00'))

    def test_virtual_role_and_missing_evidence(self):
        self.c.execute('DROP TABLE ordr')
        self.c.execute('DROP TABLE followup')
        self.c.execute("UPDATE staff SET no='SIMA01' WHERE no='A1'")
        self.c.execute("UPDATE appointment SET advisor_no='SIMA01'")
        self.c.execute("UPDATE visit_record SET advisor_no='SIMA01'")
        board=self.board(dict(ME,no='SIMA01'))
        text,view=chat.select(board,('handoff_try',''),ME,'virtual')
        self.assertEqual(view['count'],1)
        self.assertIn('缺少',text)
        self.assertIn('无法核实联系记录',view['cards'][0]['tip'])
        self.assertFalse(board['orders_ready'] or board['contacts_ready'])
        with self.assertRaises(PermissionError):
            chat.select(board,('handoff_try',''),ME,'business')

    def test_intents_leave_store_questions_and_writes_alone(self):
        for query in ('今天店里哪件商品拿取最多','今天哪件汉服被看得最久','发送离店跟进交接',
                      '取消离店跟进','生成接待跟进交接','接待跟进交接导出'):
            self.assertIsNone(chat.intent(query))
        self.assertEqual(chat.intent('请查看接待跟进交接清单'),('handoff',''))
        self.assertEqual(chat.intent('这批试穿离店的顾客，哪些已约复访，哪些还需确认？'),('handoff_try',''))

    def test_ended(self):
        self.plan(action='结束跟进',due=None)
        self.assertEqual(self.row()['bucket'],'done')
        self.assertEqual(self.chat('接待跟进交接')[1]['count'],0)

    def test_service_still_due(self):
        self.order()
        self.plan(action='确认交付')
        self.assertTrue(self.row()['overdue'])
        self.assertEqual(self.row()['action'],'确认交付')

if __name__=='__main__':
    unittest.main(verbosity=2)
