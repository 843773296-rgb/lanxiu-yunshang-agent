"""可独立复核的四款小店。库存与采购各用一个内存库，关闭连接后消失。"""
import sqlite3
from datetime import date, datetime, time, timedelta

from . import purchase, shelf
from .checks import memory_only

START = date(2027, 1, 5)  # 周二，新品已经由首发流程放出。
SCHEMA = """
CREATE TABLE inv.world_meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE inv.category(code TEXT PRIMARY KEY, status TEXT);
CREATE TABLE inv.supplier(code TEXT PRIMARY KEY, status TEXT, moq TEXT, lead_days INTEGER);
CREATE TABLE inv.product(
    spu TEXT PRIMARY KEY, name TEXT, category TEXT, kind TEXT, unit TEXT,
    status TEXT, on_shelf_at TEXT, plan_on_shelf TEXT, updated TEXT);
CREATE TABLE inv.product_custom(spu TEXT PRIMARY KEY, lead_days INTEGER);
CREATE TABLE inv.sku(
    code TEXT PRIMARY KEY, spu TEXT, spec TEXT, stock INTEGER, locked INTEGER,
    status TEXT, cost_price REAL, supplier_code TEXT);
CREATE TABLE inv.ordr(
    id TEXT PRIMARY KEY, kind TEXT, created TEXT, status TEXT,
    refund_status TEXT, received REAL, paid_at TEXT);
CREATE TABLE inv.ordr_item(
    id INTEGER PRIMARY KEY, order_id TEXT, spu TEXT, sku TEXT, qty INTEGER);
CREATE TABLE inv.stock_log(
    id INTEGER PRIMARY KEY, sku TEXT, spu TEXT, kind TEXT, delta INTEGER,
    before_n INTEGER, after_n INTEGER, ref TEXT, operator TEXT, ts TEXT, note TEXT);
CREATE TABLE inv.daily_fresh_batch(
    id INTEGER PRIMARY KEY, batch TEXT, 表 TEXT, 主键 TEXT, 动作 TEXT, 原值 TEXT);
CREATE TABLE inv.aftersale(order_id TEXT, status TEXT, exchange_sku TEXT);
CREATE TABLE inv.opportunity_recall(spu TEXT, created TEXT);
CREATE TABLE inv.sim_batch(order_id TEXT);
"""


def sample():
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH DATABASE ':memory:' AS inv")
    purchase.setup(db)
    db.executescript(SCHEMA)
    with db:
        db.execute("INSERT INTO inv.world_meta(k, v) VALUES ('world_today', ?)", (str(START),))
        db.execute("INSERT INTO inv.category(code, status) VALUES ('C01', '启用')")
        db.execute("INSERT INTO inv.supplier(code, status, moq, lead_days) VALUES ('SUP-OEM-04', '合作中', '10件/款', 2)")
        for key, name, since, stock in [
            ("A", "素色短衫", "2026-08-01", 5),
            ("B", "印花短衫", "2026-09-01", 5),
            ("C", "常销短衫", "2026-10-01", 3),
            ("D", "新款短衫", str(START), 5),
        ]:
            db.execute("""INSERT INTO inv.product(spu, name, category, kind, unit, status, on_shelf_at, plan_on_shelf, updated) VALUES
                (?, ?, 'C01', '标品', '件', '上架', ?, ?, ?)""",
                (key, name, since, since if key == "D" else None, since))
            db.execute("""INSERT INTO inv.sku(code, spu, spec, stock, locked, status, cost_price, supplier_code) VALUES
                (?, ?, '中码', ?, 0, '启用', 20, 'SUP-OEM-04')""",
                (key + "-M", key, stock))
            db.execute("""INSERT INTO inv.stock_log(sku, spu, kind, delta, before_n, after_n, ref)
                VALUES (?, ?, '入库', ?, 0, ?, ?)""", (key + "-M", key, stock, stock, "OPEN-" + key + "-M"))

        # 期初结存另有两件已留货。过去 30 天的已结订单只为提供需求历史。
        for i in range(1, 31):
            when = str(START - timedelta(days=i))
            db.execute("INSERT INTO inv.ordr(id, kind, created, status, refund_status, received, paid_at) VALUES (?, '标品订单', ?, '完成', '未退款', 60, ?)",
                       (str(i), when, when))
            db.execute("INSERT INTO inv.ordr_item(id, order_id, spu, sku, qty) VALUES (NULL, ?, 'C', 'C-M', 1)", (str(i),))
        db.execute("INSERT INTO inv.ordr(id, kind, created, status, refund_status, received, paid_at) VALUES ('H', '标品订单', ?, '待付款', '未退款', 0, NULL)",
                   (str(START),))
        db.execute("INSERT INTO inv.ordr_item(id, order_id, spu, sku, qty) VALUES (NULL, 'H', 'C', 'C-M', 2)")
        db.execute("INSERT INTO inv.sim_batch(order_id) VALUES ('H')")
        db.execute("UPDATE sku SET locked=2 WHERE code='C-M'")
        db.execute("""INSERT INTO inv.stock_log(sku, spu, kind, delta, before_n, after_n, ref)
                    VALUES ('C-M','C','订单占用',-2,3,1,'SIM-H')""")
    return db


def step(db, day, *, protected=(), target=3):
    """按当前业务日模拟先收货、再采购、再轮换。失败时整步回滚。"""
    memory_only(db)
    if db.in_transaction:
        raise ValueError('日结需单独开启事务，请先处理已有变更')
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE world_meta SET v=? WHERE k='world_today'", (str(day),))
        fresh, report = purchase.process(db, datetime.combine(day, time(8)), modes=("分批延迟",))
        if fresh:
            incoming = {row[0] for row in db.execute("SELECT DISTINCT spu FROM open_lines")}
            shelf.run_cycle(db, day, incoming, protected=protected, target=target)
        state = shelf.snapshot(db, day)
        balance = db.execute("SELECT stock, locked, stock-locked FROM sku WHERE code='C-M'").fetchone()
        return {"日期": str(day), "采购": report["汇总"], "在手": balance[0], "占用": balance[1],
                "可用": balance[2], "在架": state["在架"], "变更": state["变更"], "排期": state["排期"]}
