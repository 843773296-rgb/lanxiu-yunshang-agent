"""本地合成回执与内存数据，不使用任何服务或真实顾客记录。"""
from pathlib import Path
import sqlite3
import sys
import unittest

base = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(base/"services"/"api"/"app"), str(base.parent/"backend")]
import call_receipt
import workflow_call_scope as scope

CLIENT, CALL = "EX014", "TEL008"
TEXT = "周二下午回电，了解样式。"
ROW = dict(customer_id=CLIENT, call_id=CALL, text=TEXT)
CARD = {"运行":"RUN-A", "工具":"assign_task", "办事人澜绣工号":"TEST", "状态":"待执行",
        "参数":{"type":"电话回电", "ref_id":CLIENT, "note":"周二回电"}}


def receipt(card=CARD, source=ROW):
    return call_receipt._proof(card, [(CALL, CLIENT, source)])


class CallProof(unittest.TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
          create table staff(no text,role text,status text);
          create table customer(id text);
          create table call_audio(id text,customer_id text);
          create table call_transcript(audio_id text,text text);
          insert into staff values ('TEST','总部运营','启用');
        """)
        db.execute("insert into customer values (?)", (CLIENT,))
        db.execute("insert into call_audio values (?,?)", (CALL, CLIENT))
        db.execute("insert into call_transcript values (?,?)", (CALL, TEXT))
        db.commit()
        db.execute("BEGIN IMMEDIATE")

    def test_changed(self):
        proof = receipt()
        self.assertNotIn(TEXT, str(proof))
        with scope.scope(dict(CARD, 录音核对=proof)):
            self.assertIsNone(scope.check(self.db, CLIENT))
            self.db.execute("UPDATE call_transcript SET text='不需要回电'")
            self.assertEqual(scope.check(self.db, CLIENT)["code"], "CALL_EVIDENCE_CHANGED")
            self.assertTrue(self.db.in_transaction)
        self.assertIsNone(scope.check(self.db, CLIENT))

    def test_old_or_wrong(self):
        for item in (CARD, dict(CARD, 录音核对=receipt(source=dict(ROW,text="撤销电话"))),
                     dict(CARD, 录音核对=receipt(source=dict(ROW,customer_id="other"))),
                     dict(CARD, 录音核对=receipt(source=dict(ROW,call_id="other")))):
            with scope.scope(item):
                self.assertFalse(scope.check(self.db,CLIENT)["ok"])
        row = (CALL, CLIENT, ROW)
        self.assertEqual(call_receipt._proof(CARD, [row, row])["状态"], "需重新核对")

    def test_write(self):
        data = dict(CARD, 工具="写跟进", 参数=dict(call_id=CALL, customer_id=CLIENT, 内容="周二回电"))
        with scope.scope(dict(data, 录音核对=receipt(data))):
            self.assertIsNone(scope.check(self.db,CLIENT,CALL))
            self.assertFalse(scope.check(self.db,"other",CALL)["ok"])
            self.assertFalse(scope.check(self.db,CLIENT,"other")["ok"])
            self.db.execute("UPDATE staff SET status='停用'")
            self.assertFalse(scope.check(self.db,CLIENT,CALL)["ok"])

    def test_unrelated(self):
        with scope.scope(dict(CARD, 参数={"type":"订单跟踪"})):
            self.assertIsNone(scope.check(self.db, CLIENT))
        with scope.scope(dict(CARD, 录音核对=call_receipt._proof(CARD, [(None, CLIENT, None)]))):
            self.assertIsNone(scope.check(self.db, CLIENT))


if __name__ == "__main__":
    unittest.main()
