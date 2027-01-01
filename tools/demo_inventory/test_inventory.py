"""用内存样例核对上架、收货、付款占用和回退。"""
import sqlite3
import unittest
from datetime import timedelta

from tools import daily_fresh
from . import purchase
from .example import START, sample, step


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.db = sample()
        self.addCleanup(self.db.close)

    def run_day(self, offset, **kwargs):
        self.db.commit()  # 先保存本条用例的起始条件，单日结算单独开事务。
        return step(self.db, START + timedelta(days=offset), **kwargs)

    def rows(self, sql):
        return [tuple(row) for row in self.db.execute(sql)]

    def test_receipt_timeline_and_replay(self):
        orders = self.rows("SELECT * FROM ordr ORDER BY id")
        for offset, new, received, remaining, late, free in [
            (0, 10, 0, 10, 0, 1), (4, 0, 6, 4, 0, 7),
            (7, 0, 0, 4, 1, 7), (10, 0, 4, 0, 0, 11),
        ]:
            row = self.run_day(offset)
            self.assertEqual(row, self.run_day(offset))
            stats = row["采购"]
            self.assertEqual((stats["新订数量"], stats["实收数量"], stats["未收数量"],
                              stats["延期单数"], row["可用"]), (new, received, remaining, late, free))
            self.assertEqual((row["占用"], row["在手"]), (2, free + 2))
        self.assertEqual(self.rows("SELECT count(*),count(DISTINCT ref),count(DISTINCT log_id) FROM receipt"),
                         [(2, 2, 2)])
        self.assertEqual(self.rows("SELECT * FROM ordr ORDER BY id"), orders)

    def test_one_pending_order_even_when_stock_is_low(self):
        self.run_day(0)
        self.run_day(1)
        self.assertEqual(self.rows("SELECT count(*) FROM po"), [(1,)])

    def test_skipped_days_catch_up_each_part_once(self):
        self.run_day(0)
        self.assertEqual(self.run_day(10)["采购"]["实收数量"], 10)
        self.assertEqual(self.rows("SELECT part FROM receipt ORDER BY part"), [(1,), (2,)])

    def test_stop_disabled_receipt_and_retry_next_day(self):
        self.run_day(0)
        self.db.execute("UPDATE sku SET status='停用' WHERE spu='C'")
        row = self.run_day(4)
        self.assertEqual((row["采购"]["暂缓收货行数"], row["可用"]), (1, 1))
        self.db.execute("UPDATE sku SET status='启用' WHERE spu='C'")
        self.assertEqual(self.run_day(5)["采购"]["实收数量"], 6)

    def test_no_stock_from_insufficient_history(self):
        self.db.execute("DELETE FROM ordr_item WHERE order_id NOT IN ('1','H')")
        row = self.run_day(0)
        self.assertEqual((row["采购"]["新订数量"], row["可用"]), (0, 1))

    def test_tampered_receipt_blocks_next_day(self):
        self.run_day(0)
        self.run_day(4)
        self.db.execute("UPDATE receipt SET after_n=99")
        with self.assertRaisesRegex(ValueError, "凭据"):
            self.run_day(10)
        self.assertEqual(self.rows("SELECT stock FROM sku WHERE spu='C'"), [(9,)])

    def test_chain_mismatch_blocks_before_order(self):
        self.db.execute("UPDATE sku SET stock=stock+1 WHERE spu='C'")
        with self.assertRaisesRegex(ValueError, "断链"):
            self.run_day(0)
        self.assertFalse(self.rows("SELECT id FROM po"))

    def test_rotation_failure_rolls_back_receipt(self):
        self.run_day(0)
        self.db.execute("UPDATE product SET status='待上架',plan_on_shelf='2027-01-05' WHERE spu='B'")
        with self.assertRaisesRegex(ValueError, "首发"):
            self.run_day(4)
        self.assertFalse(self.rows("SELECT ref FROM receipt"))
        self.assertEqual(self.rows("SELECT stock FROM sku WHERE spu='C'"), [(3,)])
        self.assertEqual(self.rows("SELECT max(day) FROM run"), [(str(START),)])

    def test_relist_without_new_arrival(self):
        first = self.run_day(0)
        self.assertEqual([(r["款号"], r["日期"]) for r in first["排期"]], [("A", "2027-01-12")])
        self.assertEqual(daily_fresh.到期首发(self.db, START + timedelta(days=7)), [])
        second = self.run_day(7)
        self.assertEqual([(r["款号"], r["变更"]) for r in second["变更"]],
                         [("A", "老款回架"), ("B", "轮换下架入队")])
        self.assertEqual((second["在架"], second["排期"][0]["日期"]), (3, "2027-01-19"))
        self.assertEqual(self.rows("SELECT count(*) FROM product"), [(4,)])

    def test_missing_spec_deferred_no_new_item(self):
        self.run_day(0)
        self.db.execute("UPDATE sku SET status='停用' WHERE spu='A'")
        row = self.run_day(7)
        self.assertEqual([(r["变更"], r["复核"]) for r in row["变更"]], [("延期复核", "无启用规格")])
        self.assertEqual(row["排期"][0]["日期"], "2027-01-19")

    def test_week_full_and_unchanged_future_dates(self):
        self.run_day(0)
        self.db.execute("""UPDATE product SET on_shelf_at='2027-01-12',plan_on_shelf='2027-01-12'
                        WHERE spu IN ('B','D')""")
        row = self.run_day(7)
        self.assertEqual(row["变更"][0]["变更"], "延期复核")
        self.assertEqual(row["排期"][0]["日期"], "2027-01-19")

    def test_open_order_and_protected_items_remain(self):
        self.db.execute("INSERT INTO inv.ordr_item(id, order_id, spu, sku, qty) VALUES (NULL, 'H', 'B', 'B-M', 1)")
        self.assertEqual(self.run_day(0, protected={"A"})["变更"], [])

    def test_locked_stock_not_sold_out(self):
        self.db.execute("UPDATE sku SET locked=stock WHERE spu='A'")
        self.db.execute("""INSERT INTO inv.stock_log(sku,spu,kind,delta,before_n,after_n)
                        VALUES ('A-M','A','订单占用',-5,5,0)""")
        self.assertFalse(self.run_day(0, target=4)["变更"])

    def test_partial_stockout_and_full_stockout(self):
        self.db.execute("INSERT INTO inv.sku(code, spu, spec, stock, locked, status, cost_price, supplier_code) VALUES ('A-S','A','小码',0,0,'启用',20,'SUP-OEM-04')")
        self.assertFalse(self.run_day(0, target=4)["变更"])
        self.db.execute("UPDATE sku SET stock=0 WHERE spu='A'")
        self.db.execute("""INSERT INTO inv.stock_log(sku,spu,kind,delta,before_n,after_n)
                        VALUES ('A-M','A','出库',-5,5,0)""")
        self.assertEqual(self.run_day(1, target=4)["变更"][0]["变更"], "售罄入队")

    def test_reserved_at_creation_not_held_again(self):
        self.assertEqual(daily_fresh.付款需占用(self.db, "H"), [])
        self.db.execute("UPDATE ordr_item SET qty=1 WHERE order_id='H'")
        self.assertIsNone(daily_fresh.付款需占用(self.db, "H"))
        self.db.execute("INSERT INTO inv.ordr_item(id, order_id, spu, sku, qty) VALUES (NULL, 'H','C','C-M',1)")
        self.assertEqual(daily_fresh.付款需占用(self.db, "H"), [])
        self.db.execute("DELETE FROM stock_log WHERE ref='SIM-H'")
        self.db.execute("UPDATE sku SET locked=0 WHERE spu='C'")
        self.assertEqual(daily_fresh.付款需占用(self.db, "H")[0]["qty"], 2)

    def test_old_batch_rollback_blocked_after_receipt(self):
        self.db.execute("""INSERT INTO inv.daily_fresh_batch(batch,表,主键,动作)
                        SELECT 'old','stock_log',id,'新增' FROM stock_log WHERE ref='SIM-H'""")
        self.run_day(0)
        daily_fresh.检查库存回退边界(self.db, "old")
        self.run_day(4)
        with self.assertRaisesRegex(ValueError, "采购入库"):
            daily_fresh.检查库存回退边界(self.db, "old")

    def test_new_launch_and_return_share_one_slot_each(self):
        self.run_day(0)
        self.db.execute("""UPDATE product SET status='待上架',plan_on_shelf='2027-01-12',
                        on_shelf_at=NULL WHERE spu='B'""")
        self.assertEqual(daily_fresh.到期首发(self.db, START + timedelta(days=7)), ["B"])
        self.db.execute("UPDATE product SET status='上架',on_shelf_at='2027-01-12' WHERE spu='B'")
        row = self.run_day(7, target=4)
        self.assertEqual([(r["款号"], r["变更"]) for r in row["变更"]], [("A", "老款回架")])
        self.assertEqual(row["在架"], 4)

    def test_inbound_blocks_discretionary_rotation(self):
        self.db.execute("UPDATE sku SET locked=0, stock=1 WHERE spu='C'")
        self.db.execute("DELETE FROM ordr_item WHERE order_id='H'")
        self.db.execute("DELETE FROM stock_log WHERE ref='SIM-H'")
        self.db.execute("UPDATE stock_log SET delta=1,after_n=1 WHERE sku='C-M'")
        row = self.run_day(0, protected={"A", "B"})
        self.assertEqual(row["采购"]["新订数量"], 10)
        self.assertFalse(row["变更"])

    def test_custom_item_requires_lead_time_but_no_stock(self):
        self.run_day(0)
        self.db.execute("UPDATE product SET kind='定制品' WHERE spu='A'")
        self.db.execute("UPDATE sku SET stock=0 WHERE spu='A'")
        self.db.execute("UPDATE stock_log SET delta=0,after_n=0 WHERE sku='A-M'")
        self.assertEqual(self.run_day(7)["排期"][0]["复核"], "缺定制交期")
        self.db.execute("INSERT INTO inv.product_custom(spu, lead_days) VALUES ('A', 12)")
        self.assertIn("老款回架", [r["变更"] for r in self.run_day(14)["变更"]])

    def test_reject_duplicate_hold(self):
        self.db.execute("UPDATE ordr SET status='待发货' WHERE id='H'")
        self.db.execute("""INSERT INTO inv.stock_log(sku,spu,kind,delta,before_n,after_n,ref,note)
                        VALUES ('C-M','C','订单占用',-2,3,1,'H','每日上新·付款占库')""")
        self.db.execute("UPDATE stock_log SET delta=5,after_n=5 WHERE ref='OPEN-C-M'")
        self.db.execute("UPDATE stock_log SET before_n=5,after_n=3 WHERE ref='SIM-H'")
        self.db.execute("UPDATE sku SET stock=5,locked=4 WHERE code='C-M'")
        self.db.execute("""INSERT INTO inv.daily_fresh_batch(batch,表,主键,动作)
                        SELECT 'daily_fresh/2027-01-05','stock_log',id,'新增' FROM stock_log WHERE ref='H'""")
        self.db.execute("""INSERT INTO inv.daily_fresh_batch(batch,表,主键,动作,原值)
                        VALUES ('daily_fresh/2027-01-05','ordr','H','改过','{"status":"待付款"}')""")
        with self.assertRaisesRegex(ValueError, '重复占用'):
            self.run_day(0)

    def test_cooldown_does_not_force_delisting(self):
        # 仅四款时，C 有订单，A、B、D 近 30 天内均刚上架。
        for week in range(3):
            row = self.run_day(week * 7)
        self.assertEqual(row["在架"], 4)
        self.assertFalse(row["排期"])
        self.assertEqual([x["变更"] for x in row["变更"]], ["老款回架"])

    def test_two_year_cycle_keeps_catalog_and_weekly_limit(self):
        # 为跨年测试提供足够多的老款，避免触发上架后 30 天的保护期。
        for i in range(8):
            code = f"TEST{i}"
            self.db.execute("""INSERT INTO inv.product(spu, name, category, kind, unit, status, on_shelf_at, plan_on_shelf, updated) SELECT ?, ?, category, kind, unit, status,
                             on_shelf_at, plan_on_shelf, updated FROM product WHERE spu='A'""",
                             (code, code))
            self.db.execute("""INSERT INTO inv.sku(code, spu, spec, stock, locked, status, cost_price, supplier_code) SELECT ?, ?, spec, stock, locked, status,
                             cost_price, supplier_code FROM sku WHERE spu='A'""", (code + "-M", code))
            self.db.execute("""INSERT INTO inv.stock_log(sku, spu, kind, delta, before_n, after_n, ref)
                             VALUES (?, ?, '入库', 5, 0, 5, ?)""", (code + "-M", code, "OPEN-" + code + "-M"))
        catalog = self.rows("SELECT spu FROM product ORDER BY spu")
        returns = 0
        for week in range(106):
            row = self.run_day(week * 7, target=len(catalog) - 1)
            cycle = [c for c in row["变更"] if c["变更"] == "老款回架"]
            returns += len(cycle)
            self.assertLessEqual(len(cycle) + int(week == 0), 2)
            self.assertEqual(self.rows("SELECT spu FROM product ORDER BY spu"), catalog)
            self.assertEqual(len(row["排期"]) + row["在架"], len(catalog))
            self.assertTrue(all(item["日期"] > row["日期"] for item in row["排期"]))
        self.assertEqual(returns, 105)

    def test_backwards_clock(self):
        self.run_day(0)
        with self.assertRaisesRegex(ValueError, "倒退"):
            self.run_day(-1)

    def test_no_unattached_target(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with self.assertRaisesRegex(ValueError, "内存数据库"):
            purchase.setup(db)


if __name__ == "__main__":
    unittest.main()
