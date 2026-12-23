"""Project frozen synthetic visits using this checkout in separate in-memory databases."""
from test_journey import Flow,CASES,src,source,HERE,SRC,json,hashlib
def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
assert digest(src)=='df85d2252e77d38de8e25a7a397fe8557326b1cc7e79afcfda1262f57e546e95'
groups={
    '联系许可':{'no_permission':'未登记许可','before_window':'还没到约定时间','open_window':'可以微信约续试','phone_window':'电话比较同类款','expired_window':'联系时段已过','declined':'拒绝联系','withdrawn':'同意后又撤回'},
    '联系和回复':{'no_reply':'联系后未回复','compare_only':'只想看同类款','deferred':'想再等等','stop_contact':'明确不再联系','willing':'愿意续试，尚未约时间'},
    '再约和签到':{'pending_visit':'新预约待确认','booked':'已约明天试穿','visit_cancelled':'已取消新预约','returned':'已返店，正在接待','organic_return':'未见联系，已返店'},
    '核对付款':{'paid_return':'联系后返店付款','organic_paid':'未见联系，返店付款','different_appt':'订单关联原场次','unpaid':'返店后待付款','cancelled_order':'未付款就取消','refunded':'付款后已退款'}
}
out=[]
for group,items in groups.items():
    for key,title in items.items():
        f=Flow()
        try:
            j=f.run_case(key)['journey']
            case=f.s
            facts=[[case['start'],'原接待开始'],[case['exit'],'本次离店']]
            facts.extend([e['at'],e['label']] for e in j['events'])
            for v in case['visits']:
                if v['checkin']:facts.append([v['checkin'],'新场次签到 · '+v['status']])
                else:facts.append([v['start'],'预约时段 · '+v['status']+'（未签到）'])
            for o in case['orders']:
                which='原场次' if o['appt_id']==case['appt'] else '返店场次'
                facts.append([o['created'],'下单 · 关联'+which+' · 当前'+o['status']])
                if o['paid_at']:facts.append([o['paid_at'],'付款 · 当前'+o['refund_status']])
            stages=[j['permit'],'已联系一次' if j['contacted'] else '未见联系记录',j['reply'] or '未登记回复',
                    '已返店签到' if j['returned'] else {'pending':'预约待确认','confirmed':'已确认预约'}.get(j['booking'],'未见返店签到'),j['paid']]
            out.append(dict(key=key,group=group,title=title,name=case['name'],facts=sorted(facts),stages=stages,
                            label=j['label'],route=j['route'],tip=j['tip'],explain=case['expected']))
        finally:f.doCleanups()
assert len(out)==len(CASES)==23 and {r['key'] for r in out}==set(CASES)
result=dict(asof=source['asof'],source=digest(src),cases=out,
            code={p:digest(SRC/'backend'/p) for p in ('visit_tracking.py','visit_journey.py','visit_profile.py')})

# Standalone, offline casebook. No historical capture, video or external assets.
def inline(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':')).replace('<',r'\u003c')
branches=HERE/'branches.json'
assert digest(branches)=='b53e3a075b80e7ba8372803585884cb262b67d5c3a525c698a73cbcd78135546'
page=(HERE/'casebook.html.in').read_text()
for marker,filename in [('/*BREAK_CSS*/','interruption.css'),('<!--BREAK_VIEW-->','interruption.html'),
                       ('/*BREAK_LOGIC*/','interruption.js'),('/*BREAK_UI*/','interruption_ui.js')]:
    assert page.count(marker)==1
    page=page.replace(marker,(HERE/filename).read_text())
assert page.count('__BRANCH_DATA__')==page.count('__JOURNEY_DATA__')==1
page=page.replace('__BRANCH_DATA__',inline(json.loads(branches.read_bytes())))
page=page.replace('__JOURNEY_DATA__',inline(dict(asof=source['asof'],cases=out)))
(HERE/'门店接待复盘.html').write_text(page)
(HERE/'复访样例.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
print('门店接待复盘.html 已在本目录生成，含 16 个中断分支及 23 个独立复访案例。')
