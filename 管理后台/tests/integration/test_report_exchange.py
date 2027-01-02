"""不访问业务库，使用临时 SQLite 和隔离回执。"""
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "管理后台/services/api/app"
sys.path[:0] = [str(ROOT / "tools"), str(APP), str(APP / "jobs"), str(APP / "contract")]
import sync_store_report as client
from report_exchange import _args, _period


class ReportExchangeTest(unittest.TestCase):
    def test_reconcile_advances_without_repeating_first_page(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for number in range(1, 102):
                key = f"{number:064x}"
                record = root / ("receipt-" + key)
                record.write_text("a"*64 + "\n" + key + "\n")
                record.chmod(0o600)
            seen = []

            def check(profile, method, suffix, payload):
                self.assertEqual((method, suffix), ("POST", "receipt"))
                seen.append(int(payload["proof"], 16))
                return {"proof":payload["proof"], "accepted":seen[-1] == 101}

            with patch.dict(os.environ,{client.RI.CLIENT:str(root / "client.json")}), \
                 patch.object(client.RI,"preflight",return_value={}), \
                 patch.object(client.RI,"exchange",side_effect=check), \
                 patch.object(client,"collect",side_effect=AssertionError):
                self.assertEqual("待核对", client.reconcile())
                self.assertEqual(seen, list(range(1, 101)))
                self.assertEqual("待核对", client.reconcile())
                self.assertEqual(seen, list(range(1, 102)))
                self.assertTrue((root / ("receipt-" + key + ".accepted")).is_file())
                self.assertEqual(len(client.pending_records()), 100)

    def test_page_wraps_and_refuses_unsafe_cursor(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            files = [root / f"receipt-{n:064x}" for n in range(201)]
            for page in (files[:100], files[100:200], files[200:], files[:100]):
                self.assertEqual(client.receipt_page(files), page)
            cursor = root / ".receipt-cursor"
            self.assertEqual(cursor.stat().st_mode & 0o077, 0)
            cursor.write_bytes(b"bad")
            with self.assertRaises(client.RI.Denied):
                client.receipt_page(files)


    def test_page_shrinks_during_confirmation(self):
        with tempfile.TemporaryDirectory() as folder:
            files = [Path(folder) / f"receipt-{n:064x}" for n in range(101)]
            self.assertEqual(client.receipt_page(files), files[:100])
            self.assertEqual(client.receipt_page(files[1:]), files[100:])
            self.assertEqual(client.receipt_page(files[1:]), files[1:])

    def test_calendar_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "calendar.sqlite"
            day = "2028-02-29"
            self.assertFalse(client.business_day_ready(db, day))
            self.assertFalse(db.exists())
            c = sqlite3.connect(db)
            try:
                self.assertFalse(client.business_day_ready(db, day))
                c.execute("create table world_meta(k, v)")
                self.assertFalse(client.business_day_ready(db, day))
                for value in ("2028-02-28", "2028-03-01", None, "20280229", day):
                    c.execute("delete from world_meta")
                    c.execute("insert into world_meta values('world_today', ?)", (value,))
                    c.commit()
                    self.assertEqual(client.business_day_ready(db, day), value == day)
                c.execute("insert into world_meta values('world_today', ?)", (day,))
                c.commit()
                self.assertFalse(client.business_day_ready(db, day))
                self.assertFalse(client.business_day_ready(db, None))
            finally:
                c.close()

    def test_guard_before_and_after(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "new"
            client.RI.create(root,project="p",store="T1",principal="u",version="v1",
                             hours=1,port=18971,shop="样例店")
            pending = {"business_day":"2028-02-29",
                       "item":{"staff":"S","call":"x","ticket":"a"*64,"args":{"kind":"日"}}}
            with patch.dict(os.environ,{client.RI.CLIENT:str(root / "client.json")}):
                profile = client.RI.load_profile(server=False)
                with patch.object(client.RI,"preflight",return_value=profile), \
                     patch.object(client.RI,"exchange",return_value=pending) as exchange, \
                     patch.object(client,"business_day_ready",side_effect=[False,True,False]) as guard, \
                     patch.object(client,"collect",return_value={"截至":"2028-02-29"}) as read:
                    self.assertEqual(client.once(None),client.CALENDAR_WAIT)
                    read.assert_not_called()
                    self.assertFalse(client.pending_records())
                    self.assertEqual(client.once(None),"待核对")
                    self.assertEqual(len(client.pending_records()),1)
                    self.assertEqual(client.once(None),"待核对")
                    read.assert_called_once()
                    self.assertEqual(guard.call_count,3)
                    self.assertEqual(exchange.call_count,3)
                    for call in exchange.call_args_list:
                        self.assertEqual(call.args[1:], ("GET", "next"))


    def test_arguments(self):
        for x in (None, [], {}, {"kind":"日","store":"T1"}, {"kind":"周","date":"2027-02-29"}, {"kind":"季"}):
            for f in (client.arguments, _args):
                with self.assertRaises(client.RI.Denied):
                    f(x)
        for x in ({"kind":"月"}, {"kind":"周","date":"2028-02-29"}):
            self.assertEqual(client.arguments(x), _args(x))

    def test_previous_period(self):
        for k, period in (("日","2026-12-31 ~ 2026-12-31"),("周","2026-12-21 ~ 2026-12-27"),
                          ("月","2026-12-01 ~ 2026-12-31")):
            data = {"种类":k,"区间":period,"截至":"2027-01-01"}
            self.assertTrue(_period({"kind":k}, data))
            self.assertFalse(_period({"kind":k,"date":"2026-11-01"}, data))

    def test_staff(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "fixture.db"
            c = sqlite3.connect(db)
            c.execute("create table staff(no,name,role,shop,shop_code,status)")
            c.execute("insert into staff values('A','fixture','店长','样例店','T1','启用')")
            c.commit()
            self.assertEqual("样例店",client.staff(db,"A","T1")["shop"])
            for store,role in (("OTHER","店长"),("T1","总部运营"),("T1","导购")):
                c.execute("update staff set role=?",(role,))
                c.commit()
                with self.assertRaises(client.RI.Denied):
                    client.staff(db,"A",store)
            c.close()

    def test_no_default(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(client.RI.Denied):
                client.source_path()

    def test_persistent_reservation(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder).resolve() / "scope"
            client.RI.create(directory,project="p",store="T1",principal="u",version="v1",
                             hours=1,port=18971,shop="样例店")
            with patch.dict(os.environ,{client.RI.CLIENT:str(directory / "client.json")}):
                profile = client.RI.load_profile(server=False)
                item = {"ticket":"a"*64, "call":"report-1"}
                path = client.reserve(profile,item)
                self.assertEqual(path.read_text().strip(),item["ticket"])
                self.assertIsNone(client.reserve(profile,dict(item,ticket="b"*64)))
                self.assertNotEqual(client.RI.shop_digest("另一家店"),profile["shop_digest"])

    def test_proof_is_exact(self):
        from report_exchange import _proof
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pending"
            path.write_text("b"*64 + "\n")
            payload = {"ticket":"b"*64,"call":"c","data":{"指标":16}}
            proof = client.seal(path,payload)
            self.assertEqual(_proof(payload),proof)
            self.assertNotEqual(_proof(dict(payload,call="d")),proof)
            self.assertNotIn("指标",path.read_text())

    def test_recover_without_business(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pending"
            path.write_text("b"*64 + "\n" + "c"*64 + "\n")
            path.chmod(0o600)
            with patch.object(client.RI,"preflight",return_value={}), \
                 patch.object(client,"pending_records",return_value=[path]), \
                 patch.object(client.RI,"exchange") as check, \
                 patch.object(client,"collect",side_effect=AssertionError) as read:
                check.return_value = {"proof":"a"*64,"accepted":True}
                self.assertEqual("待核对",client.reconcile())
                check.return_value = {"proof":"c"*64,"accepted":False}
                self.assertEqual("待核对",client.reconcile())
                check.return_value = {"proof":"c"*64,"accepted":True}
                self.assertEqual("已核实签收",client.reconcile())
                self.assertFalse(path.exists())
                read.assert_not_called()
                check.assert_called_with({},"POST","receipt",{"proof":"c"*64})

    def test_uncertain_ack(self):
        pending = {"business_day":"2028-02-29","item":{"staff":"S","call":"c","ticket":"a"*64,"args":{"kind":"日"}}}
        with patch.object(client.RI,"preflight",return_value={}), \
             patch.object(client.RI,"exchange",side_effect=[pending,client.RI.Denied()]), \
             patch.object(client,"seal",return_value="a"*64), \
             tempfile.TemporaryDirectory() as tmp, \
             patch.object(client,"receipt_path",return_value=Path(tmp) / "ticket"), \
             patch.object(client,"business_day_ready",return_value=True), \
             patch.object(client,"reserve",return_value=True), \
             patch.object(client,"collect",return_value={"截至":"2028-02-29"}) as collect:
            self.assertEqual("待核对",client.once(None))
            collect.assert_called_once()


if __name__ == "__main__":
    unittest.main()
