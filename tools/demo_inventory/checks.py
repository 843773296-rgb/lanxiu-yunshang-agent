"""仅对独立演练库核对占用和库存流水，不写回任何外部数据库。"""
import datetime as dt


def memory_only(db):
    files = {row[1]: row[2] for row in db.execute("PRAGMA database_list")}
    if files.get("main") != "" or files.get("inv") != "" or any(files.values()):
        raise ValueError("演练仅支持内存数据库")


def balances(c):
    # 待付款是需求，不保证已锁。差额只用来筛查，不能单独作为修正凭据。
    return {sku: (stock, lock, qty, opened, logs) for sku, stock, lock, qty, opened, logs in c.execute("""
        WITH demand AS (
            SELECT i.sku, sum(i.qty) n FROM ordr o JOIN ordr_item i ON i.order_id=o.id
            WHERE o.kind='标品订单' AND o.status IN ('待付款','待发货') GROUP BY i.sku
        ), history AS (
            SELECT sku, count(*) cnt, sum(CASE WHEN ref='OPEN-'||sku AND kind='入库'
                AND before_n=0 AND delta=after_n THEN 1 ELSE 0 END) AS opened
            FROM stock_log GROUP BY sku
        )
        SELECT s.code,s.stock,s.locked,coalesce(d.n,0),coalesce(h.opened,0),coalesce(h.cnt,0)
        FROM sku s LEFT JOIN demand d ON s.code=d.sku LEFT JOIN history h ON h.sku=s.code
    """)}


def broken_chains(c, selected, book):
    tail, broken = {}, set()
    for sku, delta, start, end in c.execute("SELECT sku,delta,before_n,after_n FROM stock_log ORDER BY id"):
        if sku not in selected:
            continue
        if (any(type(x) is not int for x in (delta,start,end)) or min(start,end)<0
                or start+delta!=end or tail.get(sku,start)!=start):
            broken.add(sku)
        tail[sku] = end
    for sku in selected:
        if sku not in book or tail.get(sku) != book[sku][0]-book[sku][1]:
            broken.add(sku)
    return broken


def business_day(c):
    return dt.date.fromisoformat(c.execute("SELECT v FROM world_meta WHERE k='world_today'").fetchone()[0]).isoformat()


MATCHED = """
        WITH paid AS (
            SELECT l.ref AS order_id, l.sku, l.id AS log_id, -l.delta AS qty, b.batch
            FROM daily_fresh_batch b
            JOIN stock_log l ON l.id = b.主键
            JOIN ordr o ON o.id = l.ref
            WHERE b.表 = 'stock_log' AND b.动作 = '新增'
              AND o.kind = '标品订单' AND o.status = '待发货'
              AND l.kind = '订单占用' AND l.note LIKE '每日上新·付款占库%' AND l.delta < 0
              AND EXISTS (SELECT 1 FROM sim_batch s WHERE s.order_id = o.id)
              AND EXISTS (SELECT 1 FROM daily_fresh_batch change
                          WHERE change.batch = b.batch AND change.表 = 'ordr'
                            AND change.动作 = '改过' AND change.主键 = o.id
                            AND json_extract(change.原值, '$.status') = '待付款')
            GROUP BY l.id, b.batch
        ), matched AS (
            SELECT p.*
            FROM paid p
            WHERE p.qty = (SELECT sum(i.qty) FROM ordr_item i
                           WHERE i.order_id = p.order_id AND i.sku = p.sku)
              AND EXISTS (SELECT 1 FROM stock_log s
                          WHERE s.ref = 'SIM-' || p.order_id AND s.sku = p.sku
                            AND s.kind = '订单占用' AND s.delta = -p.qty AND s.id < p.log_id)
              AND NOT EXISTS (SELECT 1 FROM stock_log r
                              WHERE r.ref IN (p.order_id, 'SIM-' || p.order_id)
                                AND r.sku = p.sku AND r.kind LIKE '%释放%')
        )
"""


def duplicate_holds(db, world):
    """统计仍待发货、同单同规格在模拟下单和每日付款时各占过一次的已知情形。"""
    return db.execute(MATCHED + """, pairs AS (
            SELECT order_id, sku, sum(qty) AS units,
                   sum(CASE WHEN batch = ? THEN qty ELSE 0 END) AS today_units
            FROM matched GROUP BY order_id, sku
        )
        SELECT count(DISTINCT order_id), count(DISTINCT sku), count(*),
               coalesce(sum(units), 0), coalesce(sum(today_units), 0) FROM pairs
    """, ('daily_fresh/' + world,)).fetchone()
