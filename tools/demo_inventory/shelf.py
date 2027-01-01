"""复用既有款号和排期。调用者显式传入陈列保护名单、在途款号与目标款数。"""
from collections import Counter
from datetime import date, timedelta
import json

from .checks import business_day, memory_only

PREFIX = 'codex_shelf/'
WEEK = timedelta(days=7)
LIMIT = 2
COOLDOWN = timedelta(days=30)
FIELDS = ('status', 'on_shelf_at', 'plan_on_shelf', 'updated')


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def records(db, sql, args=()):
    cursor = db.execute(sql, args)
    keys = [d[0] for d in cursor.description]
    return [dict(zip(keys, row)) for row in cursor]


def shelf(db):
    rows = records(db, """
        SELECT p.spu,p.name,p.status,p.kind,p.on_shelf_at,p.plan_on_shelf,p.updated,
            cat.status category_state,pc.lead_days,
            COUNT(CASE WHEN k.status='启用' THEN 1 END) enabled,
            SUM(CASE WHEN k.status='启用' THEN k.stock-k.locked ELSE 0 END) available,
            SUM(COALESCE(k.locked,0)) locked
        FROM product p LEFT JOIN sku k ON p.spu=k.spu
        LEFT JOIN category cat ON p.category=cat.code
        LEFT JOIN product_custom pc ON pc.spu=p.spu
        GROUP BY p.spu ORDER BY p.spu""")
    require(rows and all(r['status'] in ('上架', '待上架', '下架') and
                         r['kind'] in ('标品', '定制品') for r in rows), '未知商品状态或种类')
    return {r['spu']: r for r in rows}


def blocked(row):
    if row['category_state'] != '启用':
        return '分类未启用'
    if not row['enabled']:
        return '无启用规格'
    if row['kind'] == '标品' and row['available'] <= 0:
        return '无可用库存'
    if row['kind'] == '定制品' and not row['lead_days']:
        return '缺定制交期'
    return ''


def trading(db, today, protected):
    # 只读汇总，不取顾客字段。订单、换货和正在跟进的商品优先保留。
    stats = db.execute("""
        SELECT i.spu, SUM(CASE WHEN o.status NOT IN ('完成','取消') THEN 1 ELSE 0 END),
            SUM(CASE WHEN o.status!='取消' AND o.created>=? THEN i.qty ELSE 0 END)
        FROM ordr_item i JOIN ordr o ON i.order_id=o.id GROUP BY i.spu""",
        ((today-COOLDOWN).isoformat(),)).fetchall()
    busy = {spu for spu, active, _ in stats if active}
    busy.update(x[0] for x in db.execute("""
        SELECT i.spu FROM aftersale a JOIN ordr_item i ON i.order_id=a.order_id
        WHERE a.status NOT IN ('已完成','审批拒绝')
        UNION SELECT k.spu FROM aftersale a JOIN sku k ON k.code=a.exchange_sku
        WHERE a.status NOT IN ('已完成','审批拒绝')
        UNION SELECT spu FROM opportunity_recall WHERE created>=?""",
        ((today-COOLDOWN).isoformat(),)))
    return busy | set(protected), {spu: qty for spu, _, qty in stats}


def managed_ids(db):
    return {x[0] for x in db.execute(
        "SELECT DISTINCT 主键 FROM daily_fresh_batch WHERE batch GLOB 'codex_shelf/*' AND 表='product'")}


def changes_today(db, day):
    return {k: json.loads(v) for k, v in db.execute(
        "SELECT 主键,原值 FROM daily_fresh_batch WHERE batch=? AND 表='product' ORDER BY id", (PREFIX+day,))}


def run_cycle(db, today, purchases=(), *, protected=(), target=307):
    """在调用方持有的事务内，重排和商品状态、历史凭据一次提交。"""
    memory_only(db)
    day = today.isoformat()
    require(db.in_transaction and business_day(db) == day, '请核对事务和演示业务日')
    require(not db.execute("""SELECT 1 FROM sku WHERE stock<locked OR locked<0
                           OR stock IS NULL OR locked IS NULL LIMIT 1""").fetchone(), '库存基础数异常')
    items = shelf(db)
    managed = managed_ids(db)
    require(managed <= items.keys(), '已轮换款号缺失')
    if changes_today(db, day):
        return 0
    week = today - timedelta(days=(today.weekday()-1) % 7)
    dates = Counter()
    waiting, new, active = [], [], []
    for sku, row in items.items():
        plan = row['plan_on_shelf']
        if row['status'] == '待上架':
            if not plan:
                if sku in managed:
                    raise ValueError('轮换排期缺失 '+sku)
                continue  # 未排期草稿留给商品维护人员
            scheduled = date.fromisoformat(plan)
            require(scheduled.weekday() == 1, '待上架日期应为周二')
            dates[scheduled] += 1
            if scheduled <= today:
                require(sku in managed, '首发商品到期未上架，请先核对首发回执')
                waiting.append(sku)
        elif row['status'] == '上架':
            active.append(sku)
            if plan and row['on_shelf_at'] and week.isoformat() <= row['on_shelf_at'] <= day:
                new.append(sku)

    require(all(n <= LIMIT for n in dates.values()), '同一排期超过两款，需先复核原计划')
    history = {}

    def change(sku, status, plan, launched=None):
        row = items[sku]
        require(sku not in history, '同一款当日重复变更')
        prev = {f:row[f] for f in FIELDS}
        history[sku] = prev
        row.update(status=status, plan_on_shelf=plan, on_shelf_at=launched, updated=day)
        db.execute("""INSERT INTO inv.daily_fresh_batch(batch,表,主键,动作,原值)
                      VALUES(?,'product',?,'改过',?)""", (PREFIX+day, sku, dump(prev)))
        cursor = db.execute("""UPDATE product SET status=?,on_shelf_at=?,plan_on_shelf=?,updated=?
                            WHERE spu=? AND status=?""", (*(row[f] for f in FIELDS), sku, prev['status']))
        require(cursor.rowcount == 1, '商品状态变化')

    require(len(new) <= LIMIT, '本周已上架超过两款')
    # 原机新品占用本周名额。过期老款按最早计划优先，缺货和停用款重新排至队尾。
    queued = []
    for sku in sorted(waiting, key=lambda k:(items[k]['plan_on_shelf'], k)):
        row = items[sku]
        if blocked(row) or len(new) >= LIMIT:
            queued.append(sku)
        else:
            change(sku, '上架', row['plan_on_shelf'], day)
            new.append(sku)
            active.append(sku)

    for sku, row in items.items():
        if row['status']=='下架':
            queued.append(sku)
        elif (row['status']=='上架' and row['kind']=='标品' and row['enabled']
              and row['available']==0 and row['locked']==0 and sku not in new):
            # 暂时全被订单锁定不算售罄。已售罄只停新售，不碰历史履约。
            queued.append(sku)
    live = set(active) - set(queued)
    gap = max(0, len(live)-target)
    if gap and new:
        busy, sold = trading(db, today, protected)
        busy.update(purchases)
        options = [k for k in live if k not in busy and k not in new and not blocked(items[k])
                   and not items[k]['locked'] and items[k]['on_shelf_at']
                   and items[k]['on_shelf_at'] <= (today-COOLDOWN).isoformat()]
        for arriving in new[:gap]:
            if not options:
                break
            # 同类型优先，再按最近销量、在架日和款号稳定排序。
            key = lambda k:(items[k]['kind']!=items[arriving]['kind'], sold.get(k,0),
                            items[k]['on_shelf_at'], k)
            leaving = min(options, key=key)
            queued.append(leaving)
            options.remove(leaving)

    # 只向队尾追加，保留既有日期。每周二最多两款。
    tail = max([week+WEEK] + [d for d in dates if d>today])
    tail += timedelta(days=(1-tail.weekday()) % 7)
    for sku in sorted(queued, key=lambda k:(bool(blocked(items[k])), k)):
        while dates[tail] >= LIMIT:
            tail += WEEK
        change(sku, '待上架', tail.isoformat())
        dates[tail] += 1

    # 使用原商品表和独立批次前值，不改 SKU、订单及库存账。
    require(items == shelf(db), '变更后商品明细不一致')
    require(changes_today(db, day) == history, '轮换台账无法回读')
    return len(history)


def snapshot(db, today):
    day = today.isoformat()
    items = shelf(db)
    managed = managed_ids(db)
    before = changes_today(db, day)
    queue, changes, arrivals = [], [], []
    for sku, r in items.items():
        info = dict(款号=sku, 商品=r['name'], 类型=r['kind'], 日期=r['plan_on_shelf'])
        if r['status']=='待上架':
            queue.append(dict(info, 来源='老款轮换' if sku in managed else '原排期',
                              复核=blocked(r) or '当前可排'))
        if r['status']=='上架' and r['on_shelf_at']==day and r['plan_on_shelf']:
            arrivals.append(dict(info, 来源='老款回架' if sku in managed else '原排期'))
        if sku in before:
            prev = before[sku]
            if r['status']=='上架':
                reason = '老款回架'
            elif prev['status']=='待上架':
                reason = '延期复核'
            elif prev['status']=='下架':
                reason = '历史下架入队'
            else:
                reason = '售罄入队' if blocked(r) else '轮换下架入队'
            changes.append(dict(info, 变更=reason, 原计划=prev['plan_on_shelf'],
                                原上架日=prev['on_shelf_at'], 复核=blocked(r) or '当前可排'))
    queue.sort(key=lambda x:(x['日期'] or '9999', x['款号']))
    return dict(业务日=day,商品总数=len(items),在架=sum(r['status']=='上架' for r in items.values()),
                待上架=len(queue),需复核=sum(r['复核']!='当前可排' for r in queue),
                今日上架=arrivals,变更=changes,排期=queue)
