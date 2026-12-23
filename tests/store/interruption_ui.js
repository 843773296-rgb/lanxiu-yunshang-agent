(()=>{
 const data=__BRANCH_DATA__,{project,kinds,types}=VisitBreaks;
 const branches=data.cases;
 const by=id=>document.getElementById(id);
 const show=(id,value)=>by(id).textContent=value;
 const element=(tag,label='',cls='')=>{const x=document.createElement(tag);x.textContent=label;x.className=cls;return x};
 const button=(label,fn)=>{const b=element('button',label);b.onclick=fn;return b};
 const labelNum=i=>('0'+(i+1)).slice(-2);
 let index=0,when=0;
 const views={newView:'scenarioBook',compareView:'compareBook',journeyView:'journeyBook'};
 const visits=__JOURNEY_DATA__;
 const choice=by('journeyChoice'),quick=by('journeyQuick');
 function showVisit(key){
   const item=visits.cases.find(x=>x.key===key);
   choice.value=key;
   for(const b of quick.children)b.setAttribute('aria-pressed',String(b.dataset.key===key));
   show('journeyName',item.name+'　/　'+item.group);
   show('journeyAsOf','截至 '+visits.asof);
   show('journeyHeadline',item.label);
   show('journeyExplain',item.explain);
   show('journeyTip',item.tip);
   const fields=['本人许可','导购联系','本人回复','预约与签到','返店付款'];
   by('journeyStages').replaceChildren(...fields.map((field,i)=>{
     const pair=element('div');
     pair.append(element('dt',field),element('dd',item.stages[i]));
     return pair
   }));
   show('journeyCount',item.facts.length+' 条记录');
   by('journeyList').replaceChildren(...item.facts.map(([at,text])=>{
      const row=element('li'),time=element('time',at.slice(5));
      time.dateTime=at.replace(' ','T');
      row.append(time,element('span',text));
      return row
   }))
 }
 for(const group of new Set(visits.cases.map(v=>v.group))){
   const opt=element('optgroup');opt.label=group;
   for(const c of visits.cases.filter(c=>c.group===group))opt.append(new Option(c.title,c.key));
   choice.append(opt)
 }
 choice.onchange=()=>showVisit(choice.value);
 for(const [key,label] of [['no_reply','未回复'],['willing','愿意续试'],['booked','另有预约'],['paid_return','联系后返店付款'],['organic_paid','自行返店付款'],['refunded','付款后退款'],['different_appt','订单挂在原场']]){
   const b=button(label,()=>showVisit(key));b.dataset.key=key;quick.append(b)
 }
 showVisit('paid_return');
 function view(active){
   for(const [id,section] of Object.entries(views)){
      by(section).hidden=id!==active;
      by(id).setAttribute('aria-pressed',String(id===active))
   }
   if(active==='compareView')compare()
 }
 for(const id of Object.keys(views))by(id).onclick=()=>view(id);
 const themes=[
   ['离店原因','顾客自己说了什么？','只有本人反馈可以作为原因依据。即使都约好微信联系，也要按各自约定的内容准备。',['busy_consent','budget_consent','unknown_consent']],
   ['联系许可','昨天同意，今天还能联系吗？','行为采集和对客联系分别确认。按最新意愿处理，撤回后不沿用原许可。',['unknown_consent','no_consent','withdrawn']],
   ['后续进展','原邀约应该继续吗？','重新核查预约、订单和联系记录。已下单转订单服务，已有联系记录先等回复。',['booked','ordered','no_reply']],
   ['时段与核单','到了第二天，还缺哪一步？','约定有起止时间，过时不能自动顺延。没有订单核查结果时，先核对再决定。',['before_window','expired','order_unchecked']]
 ];
 let theme=0,point='check';
 const points=by('comparisonPoints');
 themes.forEach(([name],i)=>by('comparisonGroups').append(button(name,()=>{theme=i;compare()})));
 for(const b of points.children)b.onclick=()=>{point=b.dataset.point;compare()};
 function compare(){
   const [,question,rule,ids]=themes[theme];
   const cohort=ids.map(id=>branches.find(c=>c.id===id));
   const first=cohort[0];
   show('sameVisit',first.name+' · '+first.product+' · 选款后未试穿，接听电话暂时离店');
   [...by('comparisonGroups').children].forEach((b,i)=>b.setAttribute('aria-pressed',String(i===theme)));
   for(const b of points.children)b.setAttribute('aria-pressed',String(b.dataset.point===point));
   show('compareQuestion',point==='leave'?'刚刚离店，可以判断原因吗？':question);
   show('compareRule',point==='leave'?'三条路径目前只有相同的现场记录。接电话和交还衣服无法解释离店原因。':point==='close'?'闭店只核对是否回来。次日的订单、撤回或改约仍需到时复核。':rule);
   const grid=by('compareGrid');grid.replaceChildren();
   for(const c of cohort){
     const j=branches.indexOf(c),i=c.events.findIndex(e=>e.kind===point);
     const r=project(c,i,data.ranges);
     const events=c.events.slice(0,i+1);
     const decisive=events.findLast(e=>['prior','no_reply','ordered','booked','decline'].includes(e.kind));
     const evidence=decisive||events.findLast(e=>['busy','budget','unknown','leave'].includes(e.kind));
     const card=element('article','','box'),meta=element('div','','line');
     meta.append(element('span','分支 '+labelNum(j),'eyebrow'),element('time',r.clock,'sub'));
     const title=point==='leave'?'原因未确认':decisive?kinds[decisive.kind]:r.fact;
     const note=evidence.kind==='busy'?'顾客主动留言，临时有事，今天赶不回店。':evidence.note;
     card.append(meta,element('h3',title),element('p',note,'compareEvidence'));
     const dl=element('dl');
     for(const [tag,value] of [['接待',r.state],['联系',r.scope],['范围',r.purpose],['订单',r.checks[2][1]]]){
       if(!value)continue;
       dl.append(element('dt',tag),element('dd',value))
     }
     const advice=element('div','',r.draft?'compareAdvice permitted':'compareAdvice');
     const plan=r.purpose==='预算内的百迭裙款式'?
       ['先确认预算，再筛同类款','核实价格与库存，只谈约定品类。不推销优惠，也不趁机约到店。']:
       evidence.kind==='busy'?['另约方便的试穿时间','保留原款与裙长需求，让顾客自行选时间。无需提及临时离店的私事。']:
       ['只问是否需要续试','不追问原因，不主动降价。顾客可以暂时不作安排。'];
     const [heading,body]=r.draft?plan:[r.action,r.guide];
     advice.append(element('strong',heading),element('p',body));
     card.append(dl,advice);
     if(r.draft)card.append(element('small','限定草稿 · 待原导购复核'),element('p',r.draft,'compareWords'));
     const detail=button('查看此时的接待记录 →',()=>{
       view('newView');choose(j,i);by('eventBook').scrollIntoView({block:'start'});
     });
     detail.setAttribute('aria-label','查看分支 '+labelNum(j)+' 对应时点');
     card.append(detail);grid.append(card)
   }
 }
 function casesNav(){
   branches.forEach((c,i)=>{
      const b=button('',()=>choose(i));b.append(element('span',labelNum(i)),element('div',c.title));b.dataset.branch=c.id;
      by('pathList').append(b);by('smallList').add(new Option(labelNum(i)+'　'+c.title,i))
   });
   by('smallList').onchange=()=>choose(+by('smallList').value);
   show('pathsTotal',branches.length+' 个分支');
   const top=Math.max(...Object.values(data.ranges).map(x=>x[1]));
   for(const [k,label] of Object.entries(types)){
     const [lo,hi]=data.ranges[k];
     const idx=branches.findIndex(c=>c.type===k&&c.events.some(e=>e.kind==='try_end'));
     const b=button('',()=>choose(idx));b.dataset.category=k;b.title='查看'+label+'的完整计时';
     const range=element('strong',lo+'–'+hi);range.append(element('small','分钟'));
     const strip=element('span','','rangeStrip'),bar=element('i');
     bar.style.width=(hi-lo)/top*100+'%';bar.style.marginLeft=(lo/top*100)+'%';strip.append(bar);
     b.append(element('b',label),range,strip);by('timings').append(b)
   }
   for(const [title,info,confirm] of [
     ['临时有事','离店前不追问通话内容。顾客明确提出改天再试时，保留款号和关注点。','只在约定的时间对接续试。'],
     ['超出预算','先听本人是否主动谈到价格。需要替代款时再核实预算、面料和实际售价。','不推断消费能力，不擅自承诺优惠。'],
     ['原因不明','允许对方暂时不做决定。接电话、未回店和未回复都不能单独作为价格异议。','没有联系约定，就等顾客主动回来。'],
     ['尺码或穿着顾虑','顾客主动提出裙长、穿脱或活动不便时，准备相应尺码，安排走动试穿。','用实际穿着反馈确认，不能从停留时长推断。'],
     ['需要和同行人商量','只有本人提出需要比较或共同决定时，才提供对比资料。','不把同行人的拿取当成本人偏好。'],
     ['等候太久或缺货','核对排队记录、试衣位和可售库存。能解决问题后，再按约定告知进度。','没有可核对的库存，不承诺留货。']
   ]){
     const part=element('div');part.append(element('b',title),element('p',info),element('small',confirm));by('hypotheses').append(part)
   }
 }
 function choose(i,step=branches[i].events.length-1){
    index=i;by('smallList').value=String(i);
    [...by('pathList').children].forEach((b,j)=>b.setAttribute('aria-pressed',String(j===i)));
    [...by('timings').children].forEach(b=>b.classList.toggle('currentType',branches[i].type===b.dataset.category));

    goStep(step)
 }
 function goStep(i,follow=false){
    const c=branches[index],evs=c.events;
    when=i;const r=project(c,i,data.ranges),current=evs[i];
    show('whatBranch',labelNum(index)+'　'+c.title);
    show('customer',c.name+' · '+types[c.type]);show('whichProduct',c.product+'　'+c.spu);
    by('quick').replaceChildren();
    for(const k of ['leave','close','return','try_start','pause','try_end','check']){
       const ix=evs.findIndex(x=>x.kind===k);if(ix<0)continue;
       const b=button(k==='check'?'最终核查':kinds[k],()=>goStep(ix,true));
       b.setAttribute('aria-pressed',String(ix===i));b.dataset.kind=k;by('quick').append(b)
    }
    const events=by('breakEvents');events.replaceChildren();
    let day='';
    evs.forEach((e,j)=>{
       if(day!==e.at.slice(0,10)){
          day=e.at.slice(0,10);events.append(element('div',day+(j?' · 次日':'')+'　门店时间','day'))
       }
       const b=button('',()=>goStep(j,true));b.dataset.kind=e.kind;b.setAttribute('aria-pressed',String(i===j));
       if(j>i)b.className='later';
       b.append(element('time',e.at.slice(11)),element('i'),element('b',kinds[e.kind]),element('small',e.note));
       events.append(b)
    });
    const active=events.querySelector('[aria-pressed=true]');
    if(events.scrollHeight>events.clientHeight&&events.clientHeight){
       const box=active.getBoundingClientRect(),display=events.getBoundingClientRect();
       if(box.bottom>display.bottom||box.top<display.top)events.scrollTop+=box.top-display.top-display.height*.48
    }
    by('rewind').disabled=i===0;by('advance').disabled=i===evs.length-1;
    show('analysisClock',r.clock+' · 判断');
    const prog=by('progressState');
    prog.replaceChildren(element('span',r.state),element('span',r.fitState));
    if(r.fit!=='none')prog.append(element('span','净试穿 '+r.fitted+' 分钟'));
    show('decisionLabel',r.code==='review'?'可准备一次草稿':r.off?'店内处理':'现场服务');
    show('contactLabel',r.code==='review'?'待人工核实 · 未发送':'不触发外呼或消息');
    by('nextCard').classList.toggle('noOut',r.off&&r.code!=='review');
    show('advice',r.action);show('instructions',r.guide);
    show('fact',r.fact);show('reason',r.reason);
    const list=by('conditions');list.replaceChildren();
    for(const [label,text] of r.checks){
      const row=element('div');row.append(element('span',label),element('b',text));list.append(row)
    }
    if(r.purpose){const row=element('div');row.append(element('span','限定内容'),element('b',r.purpose));list.append(row)}
    show('decisionEvidence',r.causeEvidence.length?'本人反馈　'+r.causeEvidence.join(' '):'');
    let internal={
      declined:'停止本次联系，不把拒绝解释为反感商品。',ordered:'仅核对已有订单的服务需求，避免重复推款。',booked:'核对新预约，旧邀约到此结束。',contacted:'保留一次记录。无回复不代表嫌贵，也不安排第二次补发。',
      permission:'顾客主动回来时，先问是否继续试刚才这款。无需顾客重新介绍需求。',wait:'约定时间到后重新核对可联系条件，当前不生成消息。',expired:'此次约定已失效，不能顺延至下一工作日。',verify:'订单核对完成前，不生成联系文案。',recheck:'完成本次核查后，才判断是否能准备话术。',
      phone:'把选中的衣服放回指定位置。顾客方便后再接着介绍。',returned:'欢迎回来。刚才选的这件还想继续试吗？',arrived:'先确认场合、活动需求和使用时间。',ready:'可以先确认试衣需求和尺码，无需催促。',paused:'标注暂停原因，不把等待或外出的时间算进净试穿。',trying:'在顾客需要时提供整理帮助，等待开始后的实际反馈。',
      feedback:c.type==='formal'?'穿婚鞋落座、起身和敬茶时，衣摆、领口和袖子方便吗？':c.type==='layered'?'两种内搭的透色和活动感受，您更喜欢哪一种？':'搭配演出鞋上下台阶时，您觉得裙长合适吗？'
    };
    show('draftTitle',r.draft?'按约定拟写 · 仅供导购审核':r.code==='feedback'||r.code==='returned'?'店内话术示例':'内部备忘');
    show('draft',r.draft||internal[r.code]||'核对本次顾客约定，不主动追问离店原因。');
    let detail=r.fit==='none'?'未开始试穿，不记录试穿时长。':r.fit==='done'?'换装至结束共 '+(r.fitted+r.fitGap)+' 分钟，扣除暂停 '+r.fitGap+' 分钟，净试穿 '+r.fitted+' 分钟。'+r.within+'。':'截至当前节点累计试穿 '+r.fitted+' 分钟。';
    if(r.fit==='done'&&r.away&&r.fitGap)detail+='离店 '+r.away+' 分钟包含在暂停内，只扣一次。';
    if(r.fit==='done'&&r.away&&!r.fitGap)detail+='开始前离店 '+r.away+' 分钟另计。';
    show('durationDetails',detail);
    const bar=by('stageBar');bar.replaceChildren();
    for(const seg of r.intervals){
       if(!seg.minutes)continue;
       const swatch=element('i','',seg.gap?'gap':'');swatch.style.flex=String(seg.minutes);
       swatch.title=(seg.gap?'暂停 ':'试穿 ')+seg.minutes+' 分钟';bar.append(swatch)
    }
    show('returnTip',r.code==='review'?(r.purpose==='续试时间'?'如本人回复愿意续试，再确认时段、试衣位与尺码。没有回复就停止。':'若本人回复预算，先核实同类款价格和库存，不直接转为到店邀约。'):
       r.code==='phone'?'不观察通话内容。如顾客需要离开，待方便时再询问是否希望保留选款清单。':
       r.code==='permission'&&r.closed?'若顾客自行回店，可从本人此前选中的商品继续，无须再次询问离店原因。':'');
    if(follow&&innerWidth<=730)by('outcomeBook').scrollIntoView({block:'start'})
 }
 by('rewind').onclick=()=>goStep(when-1);by('advance').onclick=()=>goStep(when+1);
 casesNav();choose(branches.findIndex(c=>c.id==='busy_consent'));
 function openView(){view(location.hash==='#journey'?'journeyView':location.hash==='#compare'?'compareView':'newView')}
 openView();
 window.addEventListener('hashchange',openView);
})();
