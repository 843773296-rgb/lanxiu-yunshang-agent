"""不访问业务库，使用临时 SQLite 和隔离回执。"""
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import sync_store_report as client
from report_exchange import _args, _period


class ReportExchangeTest(unittest.TestCase):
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

    def test_uncertain_ack(self):
        pending = {"item":{"staff":"S","call":"c","ticket":"a"*64,"args":{"kind":"日"}}}
        with patch.object(client.RI,"preflight",return_value={}), \
             patch.object(client.RI,"exchange",side_effect=[pending,client.RI.Denied()]), \
             patch.object(client,"reserve",return_value=True), \
             patch.object(client,"collect",return_value={}) as collect:
            self.assertEqual("待核对",client.once(None))
            collect.assert_called_once()


if __name__ == "__main__":
    unittest.main()
