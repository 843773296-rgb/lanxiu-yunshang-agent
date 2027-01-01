"""只处理本机虚拟采购。采购库 main 和商品库 inv 在同一个 SQLite 事务里过账。"""
import json
import sqlite3

from .shelf import require,dump
from .planning import plan,DAY,TRANSIT
from .checks import balances, broken_chains, duplicate_holds, memory_only

TAG='CDXPO1'
BATCH='codex_receipt/'
VERSION=1
DDL="""
CREATE TABLE po(
 id TEXT PRIMARY KEY, spu TEXT NOT NULL, name TEXT NOT NULL, vendor TEXT NOT NULL,
 placed TEXT NOT NULL, lead INTEGER NOT NULL CHECK(lead>0), minimum INTEGER NOT NULL CHECK(minimum>0),
 mode TEXT NOT NULL, UNIQUE(spu,placed));
CREATE TABLE line(
 id TEXT NOT NULL REFERENCES po(id), sku TEXT NOT NULL, spec TEXT, unit TEXT,
 qty INTEGER NOT NULL CHECK(qty>0), cents INTEGER NOT NULL CHECK(cents>0),
 PRIMARY KEY(id,sku));
CREATE TABLE shipment(
 id TEXT NOT NULL, sku TEXT NOT NULL, part INTEGER NOT NULL,
 qty INTEGER NOT NULL CHECK(qty>0),depart TEXT NOT NULL, promised TEXT NOT NULL, due TEXT NOT NULL,
 PRIMARY KEY(id,sku,part), FOREIGN KEY(id,sku) REFERENCES line(id,sku),
 CHECK(part IN (1,2) AND depart<promised AND promised<=due));
CREATE TABLE receipt(
 id TEXT NOT NULL, sku TEXT NOT NULL, part INTEGER NOT NULL, received TEXT NOT NULL,
 ref TEXT UNIQUE NOT NULL, log_id INTEGER UNIQUE NOT NULL, before_n INTEGER NOT NULL, after_n INTEGER NOT NULL,
 PRIMARY KEY(id,sku,part), FOREIGN KEY(id,sku,part) REFERENCES shipment(id,sku,part));
CREATE TABLE run(day TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE VIEW open_lines AS SELECT p.id,p.spu,b.sku,sum(b.qty) remaining,min(b.due) next_due
 FROM po p JOIN shipment b USING(id) LEFT JOIN receipt r USING(id,sku,part)
 WHERE r.log_id IS NULL GROUP BY p.id,b.sku;
CREATE VIEW orders AS SELECT p.*, sum(b.qty) qty,sum(b.qty*l.cents) cents,
 sum(CASE WHEN r.log_id IS NOT NULL THEN b.qty ELSE 0 END) arrived,
 min(CASE WHEN r.log_id IS NULL THEN b.due END) next_due,
 min(b.depart) depart,min(b.promised) promised,max(b.due) eta
 FROM po p JOIN line l USING(id) JOIN shipment b USING(id,sku) LEFT JOIN receipt r USING(id,sku,part)
 GROUP BY p.id;
PRAGMA user_version=1;
"""


def setup(c):
    memory_only(c)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA trusted_schema=OFF')
    if not c.execute("SELECT 1 FROM main.sqlite_master WHERE type='table'").fetchone():
        c.executescript("BEGIN;"+DDL+"COMMIT;")
    require(c.execute('PRAGMA main.user_version').fetchone()[0]==VERSION and
            not c.execute("SELECT 1 FROM main.sqlite_master WHERE type='trigger'").fetchone(),
            '采购库版本或结构不符')


def order(c,day,lines,mode):
    memory_only(c)
    row=lines[0]
    ident='PO'+day.strftime('%Y%m%d')+'-'+row['款号']
    qty=sum(r['采购量'] for r in lines)
    require(qty>=row['起订']>0 and not c.execute('SELECT 1 FROM open_lines WHERE spu=?',
            (row['款号'],)).fetchone(),'同款有未收货采购，或未达起订量')
    c.execute('INSERT INTO po(id, spu, name, vendor, placed, lead, minimum, mode) VALUES(?,?,?,?,?,?,?,?)',
              (ident,row['款号'],row['商品'],row['供应商'],str(day),row['生产天数'],row['起订'],mode))
    for r in lines:
        require(r['供应商']==row['供应商'] and r['款号']==row['款号'] and
                0<r['采购量']<=r['上限'],'采购行不符')
        c.execute('INSERT INTO line(id, sku, spec, unit, qty, cents) VALUES(?,?,?,?,?,?)',
                  (ident,r['规格号'],r['规格'],r['单位'],r['采购量'],r['进价分']))
        n=r['采购量']
        first=max(1,n*3//5) if '分批' in mode else n
        for part,amount in enumerate((first,n-first),1):
            if not amount:
                continue
            depart=day+DAY*(row['生产天数']+(part-1)*3)
            promise=depart+DAY*TRANSIT
            delay=3 if '延迟' in mode and (part==2 or '分批' not in mode) else 0
            c.execute('INSERT INTO shipment(id, sku, part, qty, depart, promised, due) VALUES(?,?,?,?,?,?,?)',
                      (ident,r['规格号'],part,amount,str(depart),str(promise),str(promise+DAY*delay)))
    return ident


def audit(c,day):
    require(c.execute('SELECT v FROM inv.world_meta WHERE k=?', ('world_today',)).fetchone()[0]==str(day),
            '业务日不一致')
    require(not c.execute("SELECT 1 FROM inv.sqlite_master WHERE type='trigger' AND tbl_name IN "
                          "('sku','stock_log','daily_fresh_batch')").fetchone(), '库存表存在未预期触发器')
    require(not c.execute('PRAGMA main.foreign_key_check').fetchone(),'采购明细外键不符')
    require(not c.execute("""SELECT 1 FROM line l LEFT JOIN shipment b USING(id,sku)
          GROUP BY l.id,l.sku HAVING l.qty<>coalesce(sum(b.qty),0)""").fetchone(),'分批数量与采购不符')
    require(not c.execute("""SELECT 1 FROM po p LEFT JOIN orders o USING(id)
          WHERE coalesce(o.qty,0)<p.minimum OR p.placed>?""",(str(day),)).fetchone(),'采购数或业务日期异常')
    require(not c.execute("""SELECT 1 FROM open_lines GROUP BY spu HAVING count(distinct id)>1""").fetchone(),
            '同款出现多份未结采购')
    count=c.execute("SELECT count(*) FROM receipt").fetchone()[0]
    logs=c.execute("SELECT count(*) FROM inv.stock_log WHERE operator=?",(TAG,)).fetchone()[0]
    matched=c.execute("""SELECT count(*) FROM receipt r JOIN shipment b USING(id,sku,part)
        JOIN po p USING(id) JOIN inv.stock_log g ON g.id=r.log_id
        JOIN inv.daily_fresh_batch a ON a.表='stock_log' AND a.主键=CAST(g.id AS TEXT)
        JOIN inv.daily_fresh_batch t ON t.id=a.id+1 AND t.表='sku' AND t.主键=r.sku AND t.batch=a.batch
        WHERE g.kind='入库' AND g.operator=? AND g.ref=r.ref AND g.sku=r.sku AND g.spu=p.spu
          AND g.delta=b.qty AND g.before_n=r.before_n AND g.after_n=r.after_n
          AND r.after_n-r.before_n=b.qty AND g.ts=r.received AND substr(r.received,1,10)>=b.due
          AND a.batch=?||substr(r.received,1,10) AND a.动作='新增' AND t.动作='改过'""",(TAG,BATCH)).fetchone()[0]
    require(count==logs==matched and c.execute("SELECT count(*) FROM inv.daily_fresh_batch WHERE batch GLOB 'codex_receipt/*'").fetchone()[0]==count*2,
            '采购收货与库存凭据不一致，禁止自动补记')
    book=balances(c)
    tracked={s for s,v in book.items() if v[4]}
    require(not broken_chains(c,tracked,book) and not any(duplicate_holds(c,str(day))) and
            all(stock>=locked>=0 for stock,locked,*_ in book.values()),'库存断链、重复占用或负库存')
    require(not c.execute("""SELECT 1 FROM inv.stock_log g WHERE g.operator=?
        GROUP BY g.ref HAVING count(*)>1""",(TAG,)).fetchone(),'重复收货流水')


def receive(c,stamp):
    memory_only(c)
    day=stamp[:10]
    rows=c.execute("""SELECT b.*,p.spu,p.vendor FROM shipment b JOIN po p USING(id)
       LEFT JOIN receipt r USING(id,sku,part) WHERE r.log_id IS NULL AND b.due<=?
       ORDER BY b.due,b.id,b.part,b.sku""",(day,)).fetchall()
    hold=[]
    for r in rows:
        sku=r['sku']
        s=c.execute("""SELECT k.stock,k.locked,k.status,p.spu,p.kind,p.status listing,v.status vendor
             FROM inv.sku k JOIN inv.product p ON p.spu=k.spu LEFT JOIN inv.supplier v ON v.code=?
             WHERE k.code=?""",(r['vendor'],sku)).fetchone()
        if (not s or s['spu']!=r['spu'] or s['kind']!='标品' or s['status']!='启用'
                or s['vendor']!='合作中' or s['listing'] not in ('上架','待上架')):
            hold.append(dict(采购单=r['id'],规格号=sku,批次=r['part'],数量=r['qty'],原因='规格或供应商状态变化，暂停收货'))
            continue
        before=s['stock']-s['locked']
        tail=c.execute('SELECT after_n FROM inv.stock_log WHERE sku=? ORDER BY id DESC LIMIT 1',(sku,)).fetchone()
        # 无流水且账面存量非零时不编造期初。
        if tail is None and s['stock']!=0:
            hold.append(dict(采购单=r['id'],规格号=sku,批次=r['part'],数量=r['qty'],原因='期初库存无流水，待核'))
            continue
        require((tail is None and before==0) or (tail and tail[0]==before),'链尾与可用量不同')
        ref=f"VP-{r['id']}-{sku}-{r['part']}"
        require(not c.execute('SELECT 1 FROM inv.stock_log WHERE ref=?',(ref,)).fetchone(),'已有同收货编号')
        n=r['qty']
        current=c.execute("""UPDATE inv.sku SET stock=stock+? WHERE code=? AND stock=? AND locked=?
                         AND status='启用'""",(n,sku,s['stock'],s['locked']))
        require(current.rowcount==1,'库存已变动')
        lid=c.execute("""INSERT INTO inv.stock_log(sku,spu,kind,delta,before_n,after_n,ref,operator,ts,note)
            VALUES(?,?,'入库',?,?,?,?,?,?,?)""",
            (sku,s['spu'],n,before,before+n,ref,TAG,stamp,'本机模拟采购到货')).lastrowid
        c.executemany('INSERT INTO inv.daily_fresh_batch(batch,表,主键,动作,原值) VALUES(?,?,?,?,?)',
            [(BATCH+day,'stock_log',str(lid),'新增',None),(BATCH+day,'sku',sku,'改过',dump({'stock':s['stock']}))])
        c.execute('INSERT INTO receipt(id, sku, part, received, ref, log_id, before_n, after_n) VALUES(?,?,?,?,?,?,?,?)',
                  (r['id'],sku,r['part'],stamp,ref,lid,before,before+n))
    return hold


def stage(r,day,late):
    if r['arrived']==r['qty']:
        return '已收齐'
    if r['id'] in late:
        return '部分到货·余货延期' if r['arrived'] else '运输延期'
    if r['arrived']:
        return '部分到货'
    if day>=r['depart']:
        return '运输中'
    return '生产中' if day>r['placed'] else '已下单'


def report(c,day,review,hold):
    late={r[0] for r in c.execute("""SELECT b.id FROM shipment b LEFT JOIN receipt r USING(id,sku,part)
          WHERE r.log_id IS NULL AND promised<=? AND due>?""",(day,day))}
    blocked={x['采购单'] for x in hold}
    current=[]
    for r in c.execute("""SELECT * FROM orders WHERE arrived<qty OR placed=? OR id IN (
         SELECT id FROM receipt WHERE substr(received,1,10)=?) ORDER BY placed,id""",(day,day)):
        current.append(dict(采购单=r['id'],款号=r['spu'],商品=r['name'],供应商=r['vendor'],下单日=r['placed'],
                 状态='到货待核' if r['id'] in blocked else stage(r,day,late),模拟安排=r['mode'],
                 数量=r['qty'],已收=r['arrived'],未收=r['qty']-r['arrived'],预计发运=r['depart'],
                 首批约定=r['promised'],下批预计=r['next_due'],末批预计=r['eta'],模拟成本分=r['cents']))
    receipts=[dict(采购单=r[0],规格号=r[1],批次=r[2],数量=r[3],时间=r[4],入库凭据=r[5])
          for r in c.execute("""SELECT id,sku,part,qty,received,ref FROM receipt JOIN shipment USING(id,sku,part)
                               WHERE substr(received,1,10)=? ORDER BY id,part,sku""",(day,))]
    issued=[p for p in current if p['下单日']==day]
    stats=dict(新增采购单=len(issued),新增规格=sum(r['采购量']>0 for r in review),
               新订数量=sum(p['数量'] for p in issued),未收数量=sum(p['未收'] for p in current),
               实收数量=sum(r['数量'] for r in receipts),延期单数=len(late),暂缓收货行数=len(hold),
               待合单规格=sum('等待合单' in r['原因'] for r in review),
               未留货需求=sum(r['未留货需求'] for r in review))
    return dict(业务日=day,汇总=stats,采购单=current,收货=receipts,暂缓收货=hold,补货明细=review)


def process(c, now, *, modes=("整批", "分批", "延迟", "分批延迟")):
    memory_only(c)
    require(c.in_transaction,'必须在同一事务中执行')
    today=now.date()
    ds=str(today)
    previous=c.execute("SELECT day,data FROM run ORDER BY day DESC LIMIT 1").fetchone()
    require(not previous or previous[0]<=ds,'禁止倒退采购日期')
    audit(c,today)
    if previous:
        snapshot=json.loads(previous[1])
        stored={p['采购单']:p['未收'] for p in snapshot['采购单'] if p['未收']}
        actual=dict(c.execute('SELECT id,sum(remaining) FROM open_lines GROUP BY id'))
        require(stored==actual,'未收数量与上次结账不一致，暂停下单')
    if previous and previous[0]==ds:
        return False,snapshot
    hold=receive(c,now.isoformat(sep=' ',timespec='seconds'))
    groups,details=plan(c,today)
    offset=c.execute('SELECT count(*) FROM po').fetchone()[0]
    require(modes and set(modes) <= {'整批', '分批', '延迟', '分批延迟'}, '未知模拟安排')
    for i,lines in enumerate(groups):
        order(c,today,lines,modes[(offset+i)%len(modes)])
    audit(c,today)
    data=report(c,ds,details,hold)
    c.execute('INSERT INTO run(day, data) VALUES(?,?)',(ds,dump(data)))
    return True,data
