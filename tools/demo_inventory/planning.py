"""虚拟采购选品。只读销售和库存，按同款汇总，保留到规格的依据。"""
from collections import defaultdict, Counter
from datetime import timedelta
from math import ceil
import re
from pathlib import Path
import sys

# stockalert 和 ecom 沿用知识库的顶层导入约定。导入后还原调用方的搜索路径。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'knowledge'))
try:
    import stockalert as rules
finally:
    sys.path.pop(0)

WINDOW = 30
TRANSIT = 2
REVIEW = 7
MAX_COVER = 60
DAY = timedelta(days=1)


def sales(c, today):
    start = today - WINDOW*DAY
    history = defaultdict(Counter)
    for sku, d, status, refund, n in c.execute("""
        SELECT i.sku,substr(o.created,1,10),o.status,o.refund_status,sum(i.qty)
        FROM inv.ordr o JOIN inv.ordr_item i ON i.order_id=o.id
        WHERE o.kind='标品订单' AND o.created>=? AND o.created<?
        AND o.received>0 AND o.paid_at IS NOT NULL AND o.paid_at<? AND i.qty>0
        GROUP BY i.sku,2,o.status,o.refund_status""", (str(start),str(today),str(today))):
        if rules.卖掉了(status,refund)[0]:
            history[sku][d] += n
    return history


def source(row, suppliers):
    # 原虚拟库配饰沿用成衣编码。仅在本采购台账映射到既有配饰供应商。
    group = row['category'][:3]
    code = row['supplier_code']
    if group=='C04' and code=='SUP-OEM-04':
        code='SUP-OEM-05'
    vendor=suppliers.get(code)
    if not vendor or vendor['status']!='合作中':
        return code,0,0,'供应商不可用'
    if group=='C05' or row['unit'] in ('米','卷'):
        return code,0,0,'面料或部件需匹配单位和供应商'
    if (group,code) not in {('C01','SUP-OEM-04'),('C02','SUP-OEM-04'),('C03','SUP-OEM-04'),
                           ('C04','SUP-OEM-05')}:
        return code,0,0,'供货范围需复核'
    moq=re.fullmatch(r'(\d+)\s*件(?:/款)?',vendor['moq'] or '')
    if not moq or int(moq[1])<=0 or not vendor['lead_days'] or vendor['lead_days']<=0:
        return code,0,0,'缺可用起订量或交期'
    if not row['cost_price'] or row['cost_price']<=0:
        return code,0,0,'进价待核'
    return code,vendor['lead_days'],int(moq[1]),''


def allocate(rows, minimum):
    """同款不同规格合单。补齐起订差额时优先覆盖可售天数最短的规格。"""
    eligible=[r for r in rows if r['缺口']>0]
    if not eligible:
        return {}
    ordered={r['规格号']:r['缺口'] for r in eligible}
    extra=minimum-sum(ordered.values())
    if extra<=0:
        return ordered
    # 没有断码或未留货需求时，不为小缺口大量压货。
    if 2*sum(ordered.values())<minimum and all(r['净可用']>0 for r in eligible):
        return {}
    candidates=[r for r in rows if r['上限']>0 and r['补货点'] is not None]
    if sum(r['上限'] for r in candidates)<minimum:
        return {}
    for _ in range(extra):
        options=[r for r in candidates if ordered.get(r['规格号'],0)<r['上限']]
        best=min(options,key=lambda r:(
            (r['净可用']+ordered.get(r['规格号'],0))*r['窗口天数']/r['销量'], r['规格号']))
        code=best['规格号']
        ordered[code]=ordered.get(code,0)+1
    return ordered


def plan(c,today):
    suppliers={v['code']:dict(v) for v in c.execute(
        'SELECT code,status,moq,lead_days FROM inv.supplier')}
    history=sales(c,today)
    demand=dict(c.execute("""SELECT i.sku,sum(i.qty) FROM inv.ordr o JOIN inv.ordr_item i
       ON o.id=i.order_id WHERE o.kind='标品订单' AND o.status IN ('待付款','待发货')
       AND coalesce(o.refund_status,'')<>'已退款' GROUP BY i.sku"""))
    transit=dict(c.execute("SELECT sku,sum(remaining) FROM open_lines GROUP BY sku"))
    live={x[0] for x in c.execute('SELECT DISTINCT spu FROM open_lines')}
    grouped=defaultdict(list)
    start=str(today-WINDOW*DAY)
    end=str(today-DAY)
    for row in c.execute("""
        SELECT s.code,s.spu,s.spec,s.stock,s.locked,s.cost_price,s.supplier_code,
               p.unit,p.name,p.category,p.on_shelf_at,p.status,p.plan_on_shelf
        FROM inv.sku s JOIN inv.product p ON p.spu=s.spu
        JOIN inv.category cat ON cat.code=p.category AND cat.status='启用'
        WHERE p.kind='标品' AND s.status='启用' AND (p.status='上架'
           OR (p.status='待上架' AND p.plan_on_shelf IS NOT NULL AND
               EXISTS(SELECT 1 FROM inv.daily_fresh_batch b WHERE b.表='product'
                      AND b.主键=p.spu AND b.batch GLOB 'codex_shelf/*')))
        ORDER BY p.spu,s.code"""):
        sku=row['code']
        vendor,lead,moq,hold=source(row,suppliers)
        n,_,_=rules.可卖窗口(row['on_shelf_at'],start,end)
        trace=history[sku]
        daily=[trace[str(today-DAY*j)] for j in range(n or 0,0,-1)]
        sold=sum(daily)
        days=sum(x>0 for x in daily)
        free=rules.可用(row['stock'],row['locked'])
        owed=max(0,demand.get(sku,0)-row['locked'])
        inbound=transit.get(sku,0)
        net=free+inbound-owed
        point=None
        shortage=capacity=0
        if not hold:
            point,_=rules.补货点(daily,lead+TRANSIT)
        if row['status']=='待上架' and (not lead or
                row['plan_on_shelf']>str(today+(lead+TRANSIT+REVIEW)*DAY)):
            hold='等待回架备货窗口'
        elif not hold and point is None:
            hold='销量天数不足'
        if point is not None and not hold:
            # 补货点之外再留一周。起订差额最多覆盖 60 天预计销量和安全量。
            target=point+ceil(sold*REVIEW/n)
            if net<=point:
                shortage=max(0,target-net)
            capacity=max(shortage,point+ceil(sold*(MAX_COVER-lead-TRANSIT)/n)-net,0)
        if row['status']=='待上架' and free>0 and not owed:
            continue
        item=dict(款号=row['spu'],商品=row['name'],规格号=sku,规格=row['spec'],单位=row['unit'],
                  供应商=vendor,原供应商=row['supplier_code'],起订=moq,生产天数=lead,
                  进价分=round((row['cost_price'] or 0)*100),销量=sold,销售天数=days,
                  窗口天数=n or 0,在手=row['stock'],占用=row['locked'],可用=free,未留货需求=owed,
                  在途=inbound,净可用=net,补货点=point,缺口=shortage,上限=capacity,原因=hold,采购量=0)
        grouped[row['spu'],vendor].append(item)
    orders=[]
    review=[]
    for (spu,vendor),rows in sorted(grouped.items()):
        eligible=[r for r in rows if not r['原因']]
        minimum=eligible[0]['起订'] if eligible else 0
        chosen=allocate(eligible,minimum) if spu not in live else {}
        for r in rows:
            r['采购量']=chosen.get(r['规格号'],0)
            if r['采购量']:
                r['原因']='补足起订量' if r['采购量']>r['缺口'] else '达到补货点'
            elif r['在途'] or (spu in live and r['缺口']):
                r['原因']='同款已有未收采购'
            elif r['缺口']:
                r['原因']='未达起订量，等待合单'
            if r['采购量'] or r['在途'] or r['缺口'] or r['可用']<=0 or r['未留货需求'] or (
                    not r['生产天数'] and r['销量'] and r['可用']<r['销量']):
                review.append(r)
        if chosen:
            orders.append([r for r in rows if r['采购量']])
            live.add(spu)
    return orders,review
