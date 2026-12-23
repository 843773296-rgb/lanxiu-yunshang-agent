// Pure projections over the supplied branch, never create an outreach action or an event.
const VisitBreaks=(()=>{
 const kinds={
   arrive:'顾客到店',select:'选中商品',phone:'接听电话',leave:'暂时离店',return:'重新到店',close:'门店闭店',
   try_start:'开始试穿',try_end:'结束试穿',pause:'暂停试穿',resume:'继续试穿',
   busy:'本人说明有事',budget:'本人谈及预算',unknown:'原因未明',consent:'约定联系',decline:'拒绝或撤回',
   no_order:'已核对订单',ordered:'已有关联订单',prior:'已有联系',no_reply:'暂未回复',booked:'已另约时间',check:'导购核查'
 };
 const types={single:'单件试穿',layered:'多层搭配',formal:'婚服礼服'};
 function mins(v){
   if(!/^\d{4}-\d\d-\d\d \d\d:\d\d$/.test(v))throw Error('时间格式不符');
   const d=new Date(v.replace(' ','T')+':00Z');
   if(!Number.isFinite(+d)||d.toISOString().slice(0,16).replace('T',' ')!==v)throw Error('时间无效');
   return +d/60000
 }
 function verifiedWindow(e){
   if(!e||e.channel!=='微信'||!e.from||!e.until)return false;
   try{return mins(e.from)<mins(e.until)&&mins(e.at)<mins(e.until)}catch{return false}
 }
 // This is the frozen training vocabulary only. Never accept a free-text
 // suffix as authorization, or let a channel/time mismatch create a draft.
 function consentPurpose(e,budget){
   const next=mins(e.at.slice(0,10)+' 00:00')+1440;
   if(mins(e.from)<next||mins(e.until)>=next+1440)return '';
   const prefix='顾客主动留言，约定次日 '+e.from.slice(11)+' 至 '+e.until.slice(11)+' 通过微信联系一次，只谈';
   if(e.note===prefix+'续试时间。')return '续试时间';
   if(budget&&e.note===prefix+'预算内的百迭裙款式。')return '预算内的百迭裙款式';
   return ''
 }
 function project(item,idx,ranges){
    if(!Number.isInteger(idx)||idx<0||idx>=item.events.length)throw Error('无此节点');
    const past=item.events.slice(0,idx+1);
    const last=past.at(-1),now=mins(last.at);
    const has=k=>past.some(e=>e.kind===k);
    const latest=k=>past.findLast(e=>e.kind===k);
    const [lo,hi]=ranges[item.type];
    if(!(Number.isFinite(lo)&&Number.isFinite(hi)&&lo>0&&hi>lo))throw Error('时长需设定为正数区间');
    let active=null,fitted=0,fit='none',outside=null,away=0,closed=false,previous=-Infinity,pauses=0;
    const intervals=[];
    let window=null,selected=false,firstFit=null,lastFit=null;
    for(const e of past){
      const k=e.kind,t=mins(e.at);
      if(!Object.hasOwn(kinds,k)||t<previous)throw Error('无效事件序列 '+item.id+' '+k);
      previous=t;
      if(k==='select')selected=true;
      if(k==='consent')window=e;
      if(k==='decline')window=null;
      if(k==='leave'){
        if(outside!==null)throw Error('重复离店');
        outside=t;closed=false;
      }
      if(k==='return'){
        if(outside===null)throw Error('未离店就返店');
        away+=t-outside;outside=null;closed=false;
      }
      if(k==='close'&&outside!==null)closed=true;
      if(k==='try_start'||k==='resume'){
        if(outside!==null||active!==null||(k==='resume'&&fit!=='paused'))throw Error('试穿开始顺序不符');
        if(lastFit!==null&&t>lastFit)intervals.push({gap:true,minutes:t-lastFit});
        active=t;fit='active';firstFit??=t;
      }
      if(k==='pause'||k==='leave'||k==='try_end'||k==='close'){
        if((k==='pause'||k==='try_end')&&active===null)throw Error('缺少试穿开始时间');
        if(active!==null){
          intervals.push({gap:false,minutes:t-active});
          fitted+=t-active;active=null;lastFit=t;
          fit=k==='try_end'?'done':'paused';if(fit==='paused')pauses++;
        }
      }
    }
    if(active!==null){fitted+=now-active;intervals.push({gap:false,minutes:now-active})}
    const off=outside!==null,denied=has('decline'),contacted=has('prior')||has('no_reply');
    const booked=has('booked'),ordered=has('ordered'),noOrder=has('no_order')&&!ordered;
    const timed=verifiedWindow(window)&&!denied;
    // The fixture has a fixed, verified vocabulary. Unknown purposes need clarification.
    const purpose=timed?consentPurpose(window,has('budget')):'';
    const early=timed&&now<mins(window.from),late=timed&&now>=mins(window.until);
    const fitState={none:'还未试穿',paused:'试穿暂停',active:'试穿进行中',done:'已完成试穿'}[fit];
    const visit=off?(closed?'闭店时未回':'暂离，待确认'):has('return')?'已返店':'接待中';
    const state=booked?'已改约':ordered?'已有订单':visit;
    const fact=!off?(has('return')?'返店后继续接待':'按现场记录判断'):has('budget')&&has('busy')?'时间与预算均有提及':has('budget')?'本人提过预算':has('busy')?'本人说明有事':'离店原因未确认';
    const reason=!off?(fit==='done'?'试穿完成只代表体验过商品，是否下单需要独立核对。':has('return')?'等待时间不计入试穿。重新进店不等于已经开始试穿。':has('phone')?'接听电话不等于离店，也不能据此推断预算。':'选款、开始试穿和完成试穿分别记录，不用固定分钟数代替实际进度。'):has('budget')&&has('busy')?'两条陈述可同时成立。先问何时方便，再确认是否需要比较价格。':
      has('budget')?'只认本人表达的预算约束，不能认定价格是离店的唯一原因。':
      has('busy')?'先解决时间安排。没有预算证据，不先降价。':
      has('phone')?'接电话只说明沟通被打断。临时有事、价格顾虑、犹豫款式都仍有可能。':
      '没有本人明确说明，不记录推测性的流失标签。';
    const short=item.product.match(/「[^」]+」/)?.[0]||item.product;
    let code,action,guide,draft='';
    function decision(k,title,body){code=k;action=title;guide=body}
    if(denied)decision('declined','停止主动联系','取消本场邀约提醒，不换渠道追问。顾客主动回来时按新的需求接待。');
    else if(ordered)decision('ordered','转入订单服务','停止试穿邀约，核实是否仍有交付、尺码或改衣事项。');
    else if(booked)decision('booked','按新预约备款','结束原邀约，核对新的到店时间、接待人和可用尺码，不重复约。');
    else if(!off){
       if(fit==='active')decision('trying','给顾客留出试穿时间','只累计正在试穿的时段。超过参考上限也不自动催促或标记流失。');
       else if(fit==='done')decision('feedback','确认试穿体验',item.type==='formal'?'确认礼服活动量、搭配和使用日期，再约定后续服务。':'询问松紧、活动感受与长度，按本人反馈决定调整或换款。');
       else if(fit==='paused')decision('paused','等待本人确认继续','暂停计时。返店或重新接待后，只有确认继续试穿才恢复计时。');
       else if(has('return'))decision('returned','接续上次选款','停止离店提醒。确认是否还想试这款，重新查尺码和试衣位，不把离店时间计入试穿。');
       else if(last.kind==='phone')decision('phone','暂停介绍，等顾客方便','先不追问电话内容，也不记录价格异议。');
       else if(selected)decision('ready','询问是否试穿','选中商品不会自动开始计时。本人确认开始试穿后再计时。');
       else decision('arrived','确认穿着需求','先了解适用场合与时间，再帮助选款。');
    }else if(contacted)decision('contacted',has('no_reply')?'已联系，等待回复':'先核对已有联系','不重复发送，不换渠道补发。对方主动回复后再按新意愿处理。');
    else if(!timed)decision('permission',closed?'保留选款，等待顾客主动回来':'暂存接待进度','没有明确的联系渠道和有效时段。只在店内保留本次接待摘要，不发送提醒。');
    else if(late)decision('expired','约定窗口已过','关闭这次提醒，不自动顺延。等顾客主动提出新的安排。');
    else if(early)decision('wait','等待约定时段','现在不打扰。到时先核对是否已回店、已改约、已成交、已联系或已撤回。');
    else if(!purpose)decision('purpose','核实沟通范围','未能确认本次约定用途，暂停准备邀约。');
    else if(!noOrder||mins(latest('no_order').at)<outside||latest('no_order').at.slice(0,10)!==last.at.slice(0,10))decision('verify','先核对订单','未确认订单状态，不能断言未成交。核对订单和其他导购的联系记录后再判断。');
    else if(!closed)decision('reconcile','核对是否已返店','缺闭店核查，先确认是否有漏登记的返店或改约。');
    else if(last.kind!=='check')decision('recheck','等原导购完成核查','仍需检查其他预约、联系记录及最新顾客意愿。');
    else {
      decision('review','交给原导购复核', '仅按约定渠道和内容准备一次。联系前再核对本人意愿、订单、改约和其他导购的联系记录。');
      if(purpose==='预算内的百迭裙款式'){
        draft='您好，您上次想找比'+short+'价位低一些的百迭裙。您有偏好的价格范围吗？我可以按这个范围筛款，方便您比较。';
      }else if(has('busy')){
        draft='您好，上次我们约好今天再聊聊'+short+'的试穿时间。您哪天方便？如果还不确定，等您有空再约就好。';
      }else{
        draft='您好，您上次说想另约时间试'+short+'。您想哪天过来？如果暂时不安排，也可以等需要时再约。';
      }
    }
    const scope=denied?'已撤回或拒绝':!timed?'未约定有效渠道与时间':window.channel+' · '+window.from.slice(5)+' 至 '+(window.from.slice(0,10)===window.until.slice(0,10)?window.until.slice(11):window.until.slice(5));
    const checks=[
      ['接待状态',visit],['顾客约定',scope],
      ['关联订单',ordered?'已有订单':noOrder?'已查无关联订单':'待核对'],
      ['其他进展',booked?'已经改约':has('no_reply')?'已联系未回复':has('prior')?'已有联系记录':'未见记录，联系前需复核']
    ];
    return {code,action,guide,draft,purpose,state,intervals,fit,fitState,fitted,away:away+(off?now-outside:0),off,closed,pauses,
      fitGap:firstFit===null?0:(active!==null?now:lastFit)-firstFit-fitted,lo,hi,fact,reason,checks,scope,
      causeEvidence:past.filter(e=>['busy','budget'].includes(e.kind)).map(e=>e.note),
      within:fit==='done'?(fitted<lo?'短于参考区间':fitted>hi?'长于参考区间':'在参考区间内'):'',
      clock:last.at.slice(5),contacted,denied}
 }
 return {project,types,kinds,mins}
})();
if(typeof module!=='undefined')module.exports=VisitBreaks;
