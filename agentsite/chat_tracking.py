"""Chat projection of the authenticated visit board. Never send a row to a model."""
import hashlib
import json
import re
import time
import urllib.request
import uuid

import chat_live as live
import spans
import store_desk


JOURNEYS={'journey':'复访进展','answered':'已登记顾客回复','cameback':'后续到店已签到','return_paid':'返店场次有付款记录'}


def follow_intent(q):
    """Keep ambiguous personal follow-ups in the visit path, outside provider prompts."""
    if re.search('派单|发送|删除|写入|改期|创建|打电话|取消|修改|代办|导出|群发',q):
        return None
    if re.fullmatch(r'(本店|我的|顾客|离店|本店顾客)?(复访进展|促活进展|复访结果|复访情况|离店复访进展)',q):return ('journey','')
    if re.fullmatch(r'(哪些顾客|哪些客户|谁|有谁)(在)?(复访后|回访后)?(已|已经|有)?回复(过|了)?',q):return ('answered','')
    if re.fullmatch(r'(哪些顾客|哪些客户|谁|有谁)(已|已经)?(返店|回店|再次到店)(后)?(已|有)?(付款|实付|付款记录)(了)?',q):return ('return_paid','')
    if re.fullmatch(r'(哪些顾客|哪些客户|谁|有谁)(已|已经|又)?(返店|回店|再次到店)(了|签到)?',q):return ('cameback','')
    if re.fullmatch(r'(这位顾客|这个顾客|她|他|本次|这次|该客户|该顾客)(的|有|是否|有没有|已|已经|后来|又|复访后|回访后|再){0,4}(复访进展|复访结果|回复|返店|回店|再次到店|返店后付款|返店后实付)(过|了|没有|什么)?',q):
        return ('follow','journey')
    if re.fullmatch(r'(?:本店|我的)?(?:离店预约核查|离店后续预约|离店后预约情况)',q):
        return ('returning','')
    if re.fullmatch(r'(?:本店|我的)?(?:哪些离店(?:顾客|客户|客人)|离店后(?:哪些顾客|谁)|哪些顾客离店后)(?:已|已经|又)?(?:有新预约|有后续预约|另约到店|重新预约|另约了时间|重新预约了)',q):
        return ('rebooked','')
    if re.fullmatch(r'(?:这批|本店|我的)?(?:试穿|试过)?(?:后|了)?(?:已)?离店(?:的)?(?:顾客|客户|客人)?(?:中)?(?:哪些|谁)?(?:已约复访|已有复访计划|还需确认|跟进交接|跟进清单|跟进情况|需要跟进)(?:哪些还需确认)?',q):
        return ('handoff_try' if '试' in q else 'handoff','')
    if re.fullmatch(r'(?:本店|我的)?(?:接待跟进交接|离店跟进交接)(?:清单|情况)?',q):
        return ('handoff','')
    if re.fullmatch(r'(?:今天|今日)?(?:还有|有|还有哪些|还有什么|哪些|有哪些|有多少|谁|哪几位|哪几场|多少|还有谁|有谁)?(?:顾客|客户|客人|预约|预约顾客|人)?(?:还|预约|的)?(?:没来|没到店|未到店|没签到|未签到|待签到|尚未签到)(?:了|的预约|的顾客|的客户)?',q):
        return ('unsigned','')
    if re.search('跟进|回访',q) and re.search('超过约定|超时|过期|超期|逾期|已到期',q) and re.search('谁|哪些|有几',q):
        return ('due','')
    if re.search(r'谁|哪些|有几|多少|清单|名单|^(?:试穿|已离店|离店|反复看|重复看|回看)',q):
        if '试穿' in q and re.search('未下单|未成交|没下单|没成交|没有下单|没买',q):return ('trial','')
        if '离店' in q and re.search('未下单|未成交|没下单|没成交|没有下单|没买',q):return ('left','')
        if re.search('反复看|多次看|看了多次|回看|重复看|重复展示',q):return ('repeat','')
        if re.search('在试穿|试穿中|正在试衣',q):return ('fitting','')
    if re.fullmatch(r'(?:我|我的|我正在)(?:接待|对接|服务)(?:的)?(?:客人|客户|顾客)(?:现在|当前|在|到|了|处于|处在|什么|哪个|哪一步|阶段|环节|进度)+',q):
        return ('active','')
    m=re.fullmatch(r'(她|他|这位|这个|本次|这次|刚才|上一个|该顾客|该客户)(?:的|那位|客户|顾客|客人|接待|顾客的|客户的)?(.*)',q)
    if m and re.search('同行|试|拿|商品|看|款|跟进|下一步|回访|接待|订单|下单|成交|到店|离店|进度|阶段|环节|预约|联系|情况|购买|哪一步|做什么|多久|状态',q):
        return ('follow',focus(q))
    if re.fullmatch(r'(?:刚才|刚刚|刚|还|有|有没有)?(?:试穿|试了|拿了|看了|下单|成交|试过|回看|下一步|怎么跟进|什么时候到店|离店)(?:的|是|过|哪|款|什么|了|衣服|商品|建议|做|怎么|谁|跟进|了没|没有|没|没下单|订单)*',q):
        return ('follow',focus(q))
    # A named product question is exact-match only. A second visit needs an explicit choice.
    m=re.fullmatch(r'(?:顾客|客户)?([\u3400-\u9fffA-Za-z0-9·_-]{2,28}?)(?:今天|这次|刚才|刚刚|刚|之前|上次|有没有|都|又|最近|是否)*(试穿|试了|试过|拿了|看了|看上|回看|有下单|下单|成交)(?:过|了|没|没有|哪|些|一|款|件|什么|衣服|商品|的|裙子|汉服)*',q)
    if m and m[1] not in ('今天','今日','刚才','有人','哪些顾客','哪些客户','顾客','客户','现在','请问'):
        return ('named_'+focus(q),m[1])
    return None


def focus(q):
    if '同行' in q:return 'party'
    if re.search('联系|回访|复访|再约|邀约',q):return 'contact'
    if '试' in q:return 'try'
    if '拿' in q:return 'pickup'
    if re.search('看|款|商品',q):return 'view'
    if re.search('订单|成交|下单|购买',q):return 'order'
    if re.search('跟进|下一步|回访|接待|进度|阶段|环节|签到|到店|离店|哪一步|状态',q):return 'stage'
    return 'unknown'


def ref_for(r,me,shop,source):
    fields=[source,shop,me['no'],me['role'],r['id'],r.get('customer_id'),r['advisor_no'],r['start']]
    return hashlib.sha256(json.dumps(fields,ensure_ascii=True).encode()).hexdigest()


def detail(r,f,ready):
    j=r.get('journey')
    if f=='journey':
        if not j:return '本场暂无可见的复访进展，请核对签到和接待状态。',None
        return f"本场{j['label']}。联系许可{j['permit']}，{j['route']}。{j['tip']}",None
    if f=='party':
        return '同行人单独登记和授权。请到本场「到店详情」切换同行人核对。',None
    if f=='contact':
        if j and (j['ceased'] or j['contacted'] or j['returned'] or j['booking'] or j['permit'] in ('已过期','尚未到时')):
            return j['label']+'。'+j['tip']+' 不追加主动联系。',None
        if r['bucket']=='done':return '本轮已结束，不再主动邀约。',None
        if r['bucket']!='after':
            return '尚未核实本场接待结束。先确认现场进展，不发起离店邀约。',None
        if r.get('can_plan_revisit') is False:
            return r['tip']+' 当前不追加复访提醒。',None
        return '暂不能确认可以联系。店内提醒不代表顾客许可，请核对本人同意的用途、渠道、时段及最新预约、订单和联系记录。',None
    if f=='order':
        if r.get('order_tip'):return r['order_tip'],None
        return ('本次接待有已关联订单。' if r['order'] else '有下单记录，请核对正式订单。' if r.get('signal',{} ) and r['signal'].get('kind')=='order' else '当前未见本场关联订单，无法据此判定未成交。'),None
    if f=='stage':return '已按当前接待进度重新核对下一步。',r.get('signal')
    if f=='unknown':return '请问本场的试穿、拿取、订单或下一步。未调用模型。',None
    if not ready:return '本店尚未接入逐人记录，无法确认具体款式。',None
    events=r.get('observed',{})
    if f=='view':
        x=events.get('pad')
        return ('最近一次 Pad 展示见下方。展示不代表偏好或实际注视。' if x else '没有可核对的本人 Pad 展示记录，不能推断看中了哪款。'),x
    x=events.get(f)
    label={'try':'试穿','pickup':'拿取'}[f]
    return ('最近一次有依据的'+label+'见下方。' if x else '没有可核对的本人'+label+'记录，不能根据驻足或其他人的行为推断。'),x




def intent(text):
    """Recognize read-only board questions. Don't intercept CRM or action requests."""
    q = re.sub(r'[\s？?。！!，,、：:]', '', text)
    if not q or len(q)>100:
        return None
    q = re.sub(r'^(?:麻烦|请|我想|能不能|可以)?(?:帮我|给我)?', '', q)
    q = re.sub(r'(吗|呢|啊|吧)$', '', q)
    if re.search(r'派单|安排|取消|删除|创建|新增|登记|改期|修改|更新|发给|发送|导出|写入|打电话|提醒我|记录一下|生成|总结|统计|报表|日报|流程|培训|话术|技巧|教程|怎么用|如何配置|退款|投诉|画像|消费|喜欢|销售额|怎么做|如何跟进客户', q):
        return None
    target = r'[\u3400-\u9fffA-Za-z0-9·_\-]{1,48}'
    explicit = re.fullmatch(r'(?:跟踪查询|(?:查|查看|查询)(?:顾客|客户|预约)|顾客号|预约号)('+target+')', q)
    if explicit and not re.search(r'跟进|情况|在哪|谁|哪些|什么|多少|接待|到店|环节|进展|对接|业务|记录|下一步|阶段', explicit[1]):
        return ('person', explicit[1])
    q = re.sub(r'^(?:看一看|看下|看看|看一下|查一查|查询一下|查一下|查下|查询|查看|列出|告诉我)', '', q)
    if re.fullmatch(r'(?:AP|VC)\d{3,24}', q, re.I):
        return ('person', q)
    extra=follow_intent(q)
    if extra:return extra
    if not re.search(r'接待|跟进|跟踪|对接|服务|到店|来店|回访|哪一步|环节|阶段|试穿中|进展|进度|在店|店里|店内|门店|本店|我的客户|我的顾客|待签到|下一步建议|下一步该做|下一步做什么', q):
        return None
    who = re.fullmatch(r'(?:现在|目前)?谁在(?:接待|对接|跟进|服务)(?:顾客|客户)?('+target+')', q)
    if who and who[1] not in ('谁','哪些顾客','哪些客户','中','顾客','客户'):
        return ('person', who[1])
    # Only a controlled vocabulary can expand a query to the whole authorized board.
    generic = re.sub(r'今天|今日|当前|现在|目前|此刻|当下|正在|我们|门店|店铺|本店|店内|店里|全店|所有|我的|自己|个人|我|的|有哪些|哪几位|哪些|有谁|谁|需要|应该|该|优先|先|下一步|接下来|待|已到期|逾期|超期|到期|还有|在店|接待|跟进|回访|对接|服务|进行中|顾客|客户|业务跟踪|业务|到店|来店|导购|顾问|预约|有多少|几个|要|中|已|到|在|了|情况|状态|记录|进度|进展|阶段|环节|哪一步|概览|列表|什么|哪个|处于|处|各自|分别|将|未|签到|准备|怎么|做|哪位|查询|建议|和|以及|有|人|是谁|是|看|对|详细|客户名单|名单|业务|马上|重点', '', q)
    if not generic and re.search(r'接待|对接|跟进|顾客|客户|跟踪|回访|到店|待签到|谁|服务|来店', q):
        if re.search(r'到期|逾期|超期', q):
            return ('due', '')
        if re.search(r'待到店|将到店|未到店|待签到|准备接待', q):
            return ('waiting', '')
        if re.search(r'正在(?:对接|接待|服务)|接待中|在店(?:里|内)?(?:有|的)|店里(?:现在)?有哪些顾客', q):
            return ('active', '')
        if re.search(r'跟进|回访|下一步|接下来', q):
            return ('next', '')
        if re.search(r'业务跟踪|概览|情况|进度|进展|阶段|环节|哪一步|到店记录|接待列表', q):
            return ('board', '')
        if re.search(r'接待|对接|服务|在店|到店|店里|来店|顾客|客户', q):
            return ('active', '')
    # Match the surname and given name before a known tracking suffix, never a partial name.
    name = re.fullmatch(r'(?:顾客|客户|导购|顾问)?('+target+r'?)'
                        r'(?:的|现在|当前|目前|今天|正在|是|在|到|下次|该|下一步|接下来|怎么|谁|由|处于|进行|还|需要|应该|要|归|给|哪|处|个|正|什么|已)*'
                        r'(?:哪一步|接待|跟进|跟踪|回访|对接|到店|进展|进度|阶段|环节|服务|在店|试穿中|下一步)'
                        r'(?:了|中|吗|谁|什么|的|哪些|详情|情况|客户|顾客|记录|阶段|进度|进展|状态|建议|时间|哪一步|业务|跟进|接待|如何|该|怎么|做|和|下一步|要|人)*', q)
    if name and name[1] not in ('如何','怎么','如何做','查看','查询','哪些','帮我','查'):
        if re.search(r'(?:对接|接待|服务)(?:的|哪些|哪位|谁|客户|顾客)', q):
            return ('staff', name[1])
        return ('person', name[1])
    return None


def load_board(handler, backend, source, me):
    if source == 'virtual':
        return store_desk.chat_tracking_read(handler, me)
    request = urllib.request.Request(backend+'/api/visit-profile', data=b'{"op":"tracking"}',
        headers={'Cookie': handler.headers.get('Cookie',''), 'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.load(response)


def select(board, query, me, source, reference=None):
    kind, key = query
    virtual = source == 'virtual'
    guide = me['role'] == '顾问'
    shop = 'SH001' if virtual else me.get('shop_code')
    if not board.get('ok') or not board['shop'] or (shop and board['shop'] != shop):
        raise PermissionError
    rows = board['records']
    owner = 'SIMA01' if virtual else me['no']
    if guide and any(r['advisor_no'] != owner for r in rows):
        raise PermissionError
    # Business and virtual providers run independently. An older provider
    # cannot reliably confirm a negative result or a follow-up reminder.
    if ((kind in ('handoff','handoff_try','next','due','trial','left') and board.get('followup_version')!=1)
            or (kind in ('returning','rebooked') and board.get('continuation_version')!=1)
            or (kind in JOURNEYS and board.get('journey_version')!=1)):
        return '当前接待数据源尚未支持离店跟进核对，请先核对数据源版本。',dict(
            cards=[],asof=board['asof'],shop=board['shop'],guide=guide,profiles=bool(board['profiles']),
            kind=kind,count=0,unavailable=True)
    mode='';keyed=kind.startswith('named_')
    if keyed:mode=kind[6:];kind='person'
    if kind=='follow':
        mode=key
        rows=[r for r in rows if ref_for(r,me,board['shop'],source)==reference] if reference else []
    elif kind in JOURNEYS:
        rows=[r for r in rows if kind in r.get('filters',()) and r.get('journey')]
        rows.sort(key=lambda r:not r['journey'].get('has_progress'))
    elif kind in ('returning','rebooked'):
        states=('rebooked','booking_pending') if kind=='returning' else ('rebooked',)
        rows=[r for r in rows if r.get('follow_state') in states]
    elif kind in ('trial','left','repeat','unsigned','fitting'):
        rows=[r for r in rows if kind in r.get('filters',())]
    elif kind in ('person','staff'):
        def same(r, fields):
            return any(str(r.get(f) or '').casefold() == key.casefold() for f in fields)
        if kind == 'staff':
            rows = [r for r in rows if same(r, ('advisor','advisor_no')) and r['bucket']=='active']
        else:
            rows = [r for r in rows if same(r, ('name','id','customer_id'))]
        rows = sorted(rows, key=lambda x:x['start'], reverse=True)
    elif kind in ('handoff','handoff_try'):
        rows=[r for r in rows if r.get('follow_state') in ('planned','due','verify')
              and (kind=='handoff' or 'try' in r.get('observed',{}))]
        rows.sort(key=lambda r:({'due':0,'planned':1,'verify':2}[r['follow_state']],
                               (r['history'][0]['due'] or '') if r['history'] else ''))
    elif kind == 'due':
        rows = [r for r in rows if r['overdue'] and r['bucket'] != 'done']
    elif kind in ('active', 'waiting'):
        rows = [r for r in rows if r['bucket'] == kind]
    elif kind == 'next':
        rows = [r for r in rows if (r['bucket'] not in ('waiting','done') or r['overdue'])
                and (r['bucket']!='after' or r.get('follow_state') in ('due','service_due','verify'))]
        rows = sorted(rows, key=lambda r:(not r['overdue'], (r['history'][0]['due'] or '') if r['overdue'] else ''))
    else:
        rows = [r for r in rows if r['bucket'] != 'done']
    titles = dict(staff='该顾问正在接待', person='匹配到的接待', active='正在接待', due='已到期的跟进', waiting='待到店或待签到',
                  next='建议优先处理', board='待处理的接待与跟进')
    empty = dict(staff='当前范围没有这位顾问正在接待的场次。', person='当前可见范围内没有匹配的接待。请核对姓名、顾客号或预约号。',
                 active='暂时没有确认正在接待的顾客。', next='暂无需要优先跟进的接待。',
                 due='暂无到期未结的跟进。', waiting='暂无待到店或待签到的预约。', board='暂无待处理的接待或跟进。')
    titles.update(trial='有试穿记录，订单待核对',left='已离店，订单待核对',repeat='同款 Pad 重复展示',unsigned='今日未核实签到',fitting='接待处于试穿反馈阶段',follow='本次接待')
    empty.update(trial='暂无有试穿记录且订单待核对的接待。',left='暂无已确认离店且订单待核对的接待。',
                 repeat='没有同款重复展示记录。',unsigned='今日暂无待核实签到的预约。',fitting='暂无处于试穿反馈阶段的接待。',
                 follow='原场次已不可见，请重新查询并选择。' if reference else '请先查顾客，再在对应场次点「追问本次」。多场接待需要先选一场。')
    for k in ('handoff','handoff_try'):
        titles[k]='试穿离店交接' if k=='handoff_try' else '离店跟进交接'
        empty[k]='暂无可核实的'+titles[k]+'场次。请核对离店记录、授权与数据来源。'
    titles.update(returning='因后续预约暂停邀约',rebooked='另有有效预约，旧邀约已暂停')
    empty.update(returning='当前可见场次中，未见因后续预约暂停的提醒。',rebooked='当前可见场次中，未见因已确认预约暂停的提醒。')
    titles.update(JOURNEYS)
    empty.update({k:'当前可见范围没有符合「'+label+'」的接待记录。' for k,label in JOURNEYS.items()})
    text = titles[kind]+' · '+str(len(rows))+' 场' if rows else empty[kind]
    if kind in JOURNEYS:
        if kind=='journey' and rows:
            metrics=[('answered','已登记回复'),('cameback','已返店')]
            if board.get('payments_ready'):metrics.append(('return_paid','返店有付款记录'))
            text+='。'+ '，'.join(label+' '+str(sum(key in r['filters'] for r in rows))+' 场' for key,label in metrics)+'。'
        if not board.get('payments_ready'):
            if kind=='return_paid':text='当前数据源缺少付款资料，无法核实返店实付。'
            else:text+=' 缺少付款资料，无法核实返店实付。'
        text+=' 按原接待场次统计，返店与付款不能直接归功于复访。'
    if kind=='returning' and rows:
        n=sum(r['follow_state']=='rebooked' for r in rows)
        text+=f'。已预约 {n} 场，待确认 {len(rows)-n} 场。先核对预约用途，避免重复邀约。'
    if kind in ('handoff','handoff_try') and rows:
        counts={state:sum(r['follow_state']==state for r in rows) for state in ('planned','due','verify')}
        text+=f"。计划到期 {counts['due']} 场，未到期 {counts['planned']} 场，待核对 {counts['verify']} 场。每位顾客仅列最新签到场次。人工计划不能证明顾客已同意复访。"
    if kind == 'next' and rows and rows[0]['overdue']:
        text += '。先核对已到期的计划。'
    event=None
    if mode and len(rows)==1:text,event=detail(rows[0],mode,board['profiles'])
    if mode and len(rows)>1:text='有多场匹配的接待。请核对时间和预约号，点「追问本次」后再问。'
    if kind in ('trial','left') and rows:text+='。未见有效关联订单，不代表未成交。'
    if kind in ('trial','left','handoff','handoff_try') and not board['profiles']:
        text='当前来源未接入逐人到店记录，无法核实离店或试穿情况。'
    if kind in ('trial','left','next','handoff','handoff_try') and not board.get('orders_ready'):
        text=text.rstrip('。')+'。当前来源缺少可核对的订单资料，仅供内部核实，不能据此联系顾客。'
    if kind in ('due','next') and any(r['overdue'] for r in rows):
        text+=' 到期的是店内提醒，联系前须核实顾客许可。'
    if kind=='repeat' and rows:text+='。同款至少两次，每次不少于 3 秒，不能据此推断偏好。'
    if kind=='fitting' and rows:text+='。仅表示服务阶段。'
    if len(rows)>6:
        text = text.rstrip('。')+'。先展示前 6 场，其余可在业务跟踪页查看。'
    cards = []
    for r in rows[:6]:
        item = {f:r[f] for f in ('id','name','advisor','start','checkin','exit','bucket','stage','action','tip','order','overdue')}
        item['editable'] = bool(guide and r['editable'])
        if r.get('journey') and (kind in JOURNEYS or mode in ('contact','journey')):
            item['journey']={k:r['journey'][k] for k in ('label','route','tip','paid','permit','reply')}
        last = next(iter(r['history']), {})
        if r.get('follow_state'):
            item.update(follow_state=r['follow_state'],order_state=r['order_state'])
        if last.get('due'):
            item.update(due=last['due'], planned=last['action'])
        item['ref']=ref_for(r,me,board['shop'],source)
        signal=r.get('signal')
        if mode:signal=event
        elif kind in ('trial','repeat'):signal=r.get('observed',{}).get('try' if kind=='trial' else kind)
        if board['profiles'] and signal:
            item['signal']={k:signal.get(k) for k in ('label','name','spu','at','seconds','origin','times')}
        cards.append(item)
    return text, dict(cards=cards, asof=board['asof'], shop=board['shop'], guide=guide,
                      profiles=bool(board['profiles']), kind=kind, count=len(rows))


def run(handler, backend, source, query, me, reference=None):
    start = time.monotonic()
    tree = spans.一棵树(角色='业务跟踪',模型='本地查询',供应商='local',边跑边记=True)
    root = tree.开('invoke_agent','invoke_agent 业务跟踪',属性={'lanxiu.source':source,'lanxiu.role':me['role']})
    live.bind(tree.tid, root)
    args = dict(source=source, scope='mine' if me['role']=='顾问' else 'store', mode=query[0])
    tool = 'visit_tracking'
    call = tree.一次工具调用(父=root,工具=tool,参数=args,全名=tool,调用号=uuid.uuid4().hex[:16])
    label = '虚拟一店 · 模拟数据' if source=='virtual' else '业务门店'
    live.event(label+' · 按登录岗位核对可见范围', 'plan')
    live.tool_start(tool,args,call)
    try:
        board = load_board(handler, backend, source, me)
        text, view = select(board, query, me, source, reference)
    except Exception:
        live.complete(call,failed=True)
        tree.工具回来了(call,'未能读取授权接待记录',出错=True)
        text = label+'的接待记录暂时无法读取。请核对登录岗位和门店数据源后重试。'
        view = dict(cards=[],unavailable=True,guide=me['role']=='顾问')
    else:
        if view.get('unavailable'):
            live.complete(call,failed=True)
            tree.工具回来了(call,'当前接待数据源缺少离店跟进核对字段',出错=True)
        else:
            tree.工具回来了(call,dict(asof=view['asof'],count=view['count'],profiles=view['profiles']))
            live.complete(call,summary='授权范围内匹配 '+str(view['count'])+' 场接待')
            live.event('已核对可见接待，按预约场次整理下一步', 'preview')
    tree.收(root,属性={'lanxiu.answer':text,'lanxiu.cost_usd':0})
    tree.落盘()
    return dict(text=text, tracking=view, trace_id=tree.tid, trajectory=[dict(tool=tool,args=args,id=call)],
                seconds=round(time.monotonic()-start,1), usage={}, model=None, cost_usd=0, source=source,
                路由={'分流':False,'答的':'本地只读查询'})
