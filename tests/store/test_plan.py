"""Offline regression tests for the appointment board. Run as a standalone script."""
import sys, sqlite3, unittest, json, importlib.util
from pathlib import Path
from unittest.mock import patch
from datetime import datetime
HERE=Path(__file__).resolve().parent
SRC=HERE.parents[1]
def deny(key,args):
    if key in ('socket.connect','subprocess.Popen') or (key=='sqlite3.connect' and args[0]!=':memory:'):
        raise RuntimeError('只允许内存测试')
sys.addaudithook(deny)
from test_visit_followup import Board, tracking, chat, ME, MANAGER, NOW, STUBS
class Plan(unittest.TestCase):
    setUp=Board.setUp
    board=Board.board
    plan=Board.plan
    visit=Board.visit
    order=Board.order
    chat=Board.chat
    def first(self,me=ME):
        return next(r for r in self.board(me)['records'] if r['id']=='AP001')
    def book(self,aid='AP002',status='已预约',advisor='A1',cid='C1',shop='SH001',start='2026-12-19 10:00'):
        self.c.execute("INSERT INTO appointment(id,customer_id,shop_code,advisor_no,status,start_ts,end_ts,checkin_ts) VALUES(?,?,?,?,?,?,?,NULL)",(aid,cid,shop,advisor,status,start,'2026-12-19 11:00'))
    def save(self,row,action='约定复访',key='a'):
        self.c.commit()
        form=dict(op='track_save',appt='AP001',stage='离店跟进',action=action,due='2026-12-18 19:00' if action!='结束跟进' else '',note='',key=key*32,confirm=True,rev=row['rev'])
        with patch.dict('sys.modules',STUBS),patch.object(tracking.pad_visit,'_scope',lambda c,m,a:dict(c.execute('SELECT * FROM appointment WHERE id=?',(a,)).fetchone()),create=True):
            return tracking.execute(self.c,ME,form,NOW)
    def prepare_save(self):
        for col in ['id','content']:self.c.execute('ALTER TABLE followup ADD COLUMN '+col+' TEXT')
    def test_next_booking(self):
        self.plan();self.book()
        r=self.first()
        self.assertEqual(r['follow_state'],'rebooked')
        self.assertIn('returning',r['filters'])
        self.assertFalse(r['overdue'] or r['history'][0]['due'])
        self.assertEqual(r['history'][0]['previous_due'],'2026-12-18 14:00')
        self.assertEqual(self.chat('今天应该先跟进谁？')[1]['count'],0)
        self.assertEqual(self.chat('离店跟进交接')[1]['count'],0)
        self.assertEqual(self.chat('哪些跟进已到期？')[1]['count'],0)
        self.assertEqual(self.c.execute('select due from visit_follow_action').fetchone()[0],'2026-12-18 14:00')
    def test_old_provider(self):
        current=self.board();current.pop('continuation_version',None)
        for kind in ('rebooked','returning'):
            text,detail=chat.select(current,(kind,''),ME,'business')
            self.assertTrue(detail['unavailable'])
            self.assertIn('版本',text)
    def test_booking_vs_request(self):
        self.book(status='待确认')
        text,result=self.chat('离店预约核查')
        self.assertIn('待确认 1 场',text)
        self.assertEqual(result['cards'][0]['follow_state'],'booking_pending')
        self.assertEqual(self.chat('哪些离店顾客已有新预约？')[1]['count'],0)
    def test_return_blocks_even_after_history_window(self):
        self.plan();self.visit('AP002',hour=12)
        self.c.commit()
        with patch.dict('sys.modules',STUBS):
            result=tracking.execute(self.c,ME,{'op':'tracking'},datetime(2026,12,23,16))
        self.assertEqual(len(result['records']),1)
        self.assertEqual(result['records'][0]['follow_state'],'superseded')
        self.assertFalse(result['records'][0]['overdue'])
    def test_isolated_customer_with_same_name(self):
        self.plan();self.visit('AP999','C2',hour=14)
        self.book(cid='C2')
        self.assertEqual(self.first()['follow_state'],'due')
        self.assertEqual([r['id'] for r in self.chat('离店预约核查')[1]['cards']],['AP999'])
    def test_after_not_authorized(self):
        self.book();self.c.execute("UPDATE visit_record SET granted=NULL")
        self.assertEqual(self.first()['follow_state'],'blocked')
        self.assertFalse(self.first()['filters'])
        self.assertEqual(self.chat('离店预约核查')[1]['count'],0)
    def test_contact_query_lost_scope(self):
        answer,payload=chat.select(self.board(),('follow','contact'),ME,'business','bad')
        self.assertIn('重新查询',answer)
        self.assertFalse(payload['cards'])
    def test_latest_order_win(self):
        self.plan();self.book();self.order()
        self.assertEqual(self.first()['follow_state'],'order')
        self.assertEqual(self.chat('离店预约核查')[1]['count'],0)
    def test_pending_to_confirmed(self):
        self.prepare_save();self.book(status='待确认')
        before=self.first()
        self.c.execute("UPDATE appointment SET status='已预约' WHERE id='AP002'")
        with self.assertRaisesRegex(ValueError,'变化'):self.save(before,'核对订单')
        self.assertTrue(self.save(self.first(),'核对订单')['saved'])
    def test_tentative(self):
        self.plan();self.book(status='待确认')
        self.assertEqual(self.first()['follow_state'],'booking_pending')
        self.assertFalse(self.first()['overdue'])
        self.book(aid='AP003')
        self.assertEqual(self.first()['follow_state'],'rebooked')
    def test_scope(self):
        self.plan()
        self.book(advisor='A2')
        self.assertTrue(self.first()['overdue'])
        self.assertEqual(self.first(MANAGER)['follow_state'],'rebooked')
        self.assertNotIn('AP002',str(self.first()))
    def test_irrelevant(self):
        self.plan()
        for i,kw in enumerate([dict(shop='SH002'),dict(cid='C2'),dict(status='已取消'),dict(status='已过期'),dict(start='2026-12-17 14:00'),dict(start='bad')]):
            self.book('X'+str(i),**kw)
        self.assertTrue(self.first()['overdue'])
    def test_keep_order(self):
        self.plan(action='确认交付');self.order();self.book()
        self.assertEqual(self.first()['follow_state'],'service_due')
        self.assertTrue(self.first()['overdue'])
        self.assertFalse(self.first()['can_plan_revisit'])
    def test_old_card(self):
        self.prepare_save();oldrow=self.first();self.book()
        with self.assertRaisesRegex(ValueError,'变化'):self.save(oldrow)
        with self.assertRaisesRegex(ValueError,'复访'):self.save(self.first())
        self.assertEqual(self.c.execute('select count(*) from followup').fetchone()[0],0)
        self.assertTrue(self.save(self.first(),'核对订单')['saved'])
        self.assertTrue(self.save(self.first(),'核对订单')['saved'])
        self.assertEqual(self.c.execute('select count(*) from followup').fetchone()[0],1)
    def test_returned_after_read(self):
        self.prepare_save();old=self.first();self.visit('AP002',hour=12)
        with self.assertRaisesRegex(ValueError,'变化'):self.save(old)
        self.assertEqual(self.first()['follow_state'],'superseded')
        with self.assertRaisesRegex(ValueError,'复访'):self.save(self.first())
        self.assertTrue(self.save(self.first(),'结束跟进')['saved'])
    def test_suppressed_order_missing_contact_revoke(self):
        for reason in ('order','contact','no_consent','no_orders','no_history'):
            with self.subTest(reason=reason):
                self.setUp();self.prepare_save()
                if reason=='order':self.order()
                elif reason=='contact':self.c.execute("INSERT INTO followup(appt_id,customer_id,advisor_no,ts,channel) VALUES('AP001','C1','A1','2026-12-18 10:30','微信')")
                elif reason=='no_consent':self.c.execute("UPDATE visit_record SET revoked='2026-12-18 12:00'")
                elif reason=='no_orders':self.c.execute('DROP TABLE ordr')
                else:self.c.execute('DROP TABLE followup')
                with self.assertRaisesRegex(ValueError,'复访'):self.save(self.first())
    def test_chat(self):
        self.book()
        text,obj=self.chat('哪些离店顾客已有新预约？')
        self.assertEqual(obj['count'],1)
        self.assertNotIn('AP002',str(obj))
        self.assertEqual(chat.intent('她离店后还能再联系吗？'),('follow','contact'))
        self.assertEqual(chat.intent('她没试穿就离店了，还能回访吗？'),('follow','contact'))
        self.assertIsNone(chat.intent('帮我发送回访消息'))
        self.assertIsNone(chat.intent('给她打电话'))
        reply,detail=chat.select(self.board(),('follow','contact'),ME,'business',obj['cards'][0]['ref'])
        self.assertIn('预约',reply)
        self.assertNotIn('隐藏备注',str(detail))
    def test_contact_before_plan(self):
        self.plan();self.c.execute("INSERT INTO followup(appt_id,customer_id,advisor_no,ts,channel) VALUES('AP001','C1','A1','2026-12-18 10:10','微信')")
        self.assertEqual(self.first()['follow_state'],'contacted')
    def test_plan_is_not_permission(self):
        self.prepare_save()
        self.assertTrue(self.save(self.first())['saved'])
        self.assertEqual(self.first()['follow_state'],'planned')
        self.assertIn('许可',chat.detail(self.first(),'contact',True)[0])
    def test_log_preserved(self):
        self.plan();self.book()
        self.assertEqual(self.first()['history'][0].get('previous_due'),'2026-12-18 14:00')
        self.c.execute("UPDATE appointment SET status='已取消' WHERE id='AP002'")
        self.assertEqual(self.first()['follow_state'],'due')
if __name__=='__main__':
    unittest.main()
