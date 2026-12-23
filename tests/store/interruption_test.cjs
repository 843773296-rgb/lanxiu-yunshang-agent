const fs=require('node:fs'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {project,kinds,mins}=require('./interruption.js');
const bytes=fs.readFileSync(require('node:path').join(__dirname,'branches.json')),data=JSON.parse(bytes);
assert.equal(crypto.createHash('sha256').update(bytes).digest('hex'),'b53e3a075b80e7ba8372803585884cb262b67d5c3a525c698a73cbcd78135546');
const expected={short_return:'feedback',busy_consent:'review',budget_consent:'review',unknown_consent:'review',
 no_consent:'permission',withdrawn:'declined',ordered:'ordered',no_reply:'contacted',booked:'booked',before_window:'wait',expired:'expired',same_day:'permission',declined:'declined',order_unchecked:'verify',layered_pause:'feedback',formal_pause:'feedback'};
const durations={single:12,layered:22,formal:38};
const run=(c,i=c.events.length-1)=>project(c,i,data.ranges);
const get=id=>data.cases.find(c=>c.id===id);
const event=(c,k)=>run(c,c.events.findIndex(x=>x.kind===k));
let count=0,eligible=0;
assert.deepEqual(Object.keys(expected).sort(),data.cases.map(c=>c.id).sort());
for(const c of data.cases){
 const end=run(c);
 assert.equal(end.code,expected[c.id],c.id);
 if(end.fit==='done'){assert.equal(end.fitted,durations[c.type]);assert(end.fitted>=end.lo&&end.fitted<=end.hi)}
 else {assert.equal(end.fit,'none');assert.equal(end.fitted,0);assert.equal(end.within,'')}
 if(c.type==='single'){
   assert.deepEqual(c.events.slice(0,4),data.cases[0].events.slice(0,4));
   assert.deepEqual(run(c,3),run(data.cases[0],3),'未来记录改变了离店判断');
   assert.equal(event(c,'phone').code,'phone');assert.equal(event(c,'leave').fact,'离店原因未确认');
 }
 if(c.id==='short_return'){assert.equal(end.away,9);assert.equal(end.fitGap,0);assert.equal(event(c,'return').code,'returned')}
 if(c.id==='formal_pause'){assert.equal(end.away,12);assert.equal(end.fitGap,17);assert.equal(event(c,'return').fitted,15);assert.equal(event(c,'return').fit,'paused')}
 if(c.id==='layered_pause'){assert.equal(end.fitGap,7);assert.equal(event(c,'resume').fitted,9)}
 let prev=-Infinity;
 for(let i=0;i<c.events.length;i++){
   const e=c.events[i],s=run(c,i);count++;
   assert(kinds[e.kind]);assert(mins(e.at)>=prev);prev=mins(e.at);
   assert.deepEqual(s,run({...c,events:c.events.slice(0,i+1)}),'后续信息回流');
   if(s.draft){
     eligible++;assert.equal(s.code,'review');assert.equal(e.kind,'check');assert(s.off&&s.closed);
     assert(['busy_consent','budget_consent','unknown_consent'].includes(c.id));
     assert.doesNotMatch(s.draft,/接孩子|电话|家里|优惠|折扣|留货/);
     if(c.id==='budget_consent'){assert.match(s.draft,/价位/);assert.doesNotMatch(s.draft,/试穿|预约/)}
     else{assert.doesNotMatch(s.draft,/预算|价位|尺码|面料|图片/);assert.match(s.draft,/试/)}
   }else assert.notEqual(s.code,'review');
 }
 console.log('PASS',c.id,end.action,end.fit==='done'?end.fitted+' 分钟':'未试穿')
}
assert.equal(count,143);assert.equal(eligible,3);
assert.equal(new Set(data.cases.map(c=>run(c).draft).filter(Boolean)).size,3);
console.log('PASS',count,'个节点逐步回放，14 条离店判断一致，仅 3 个终点可供人工核查草稿');
// Protocol checks on isolated copies. Never add records to the virtual manager's delivery.
const base=get('busy_consent');
const edited=(kind,fields)=>({...base,events:base.events.map(e=>e.kind===kind?{...e,...fields}:e)});
const now=base.events.at(-1).at;
const consent=base.events.find(e=>e.kind==='consent');
assert.equal(run(edited('consent',{from:now,note:consent.note.replace('10:00','10:15')})).code,'review');
assert.equal(run(edited('consent',{until:now,note:consent.note.replace('11:00','10:15')})).code,'expired');
assert.equal(run(edited('consent',{channel:'电话'})).code,'permission');
assert.equal(run(edited('consent',{from:now})).code,'purpose');
assert.equal(run(edited('consent',{note:'不再联系。'+consent.note})).code,'purpose');
assert.equal(run(edited('consent',{note:null})).code,'purpose');
assert.equal(run({...base,events:base.events.filter(e=>e.kind!=='close')}).code,'reconcile');
console.log('PASS 联系渠道、时段和文字不一致、冲突前缀、空内容、未做闭店核查均无草稿');
assert.equal(run(edited('consent',{note:''})).code,'purpose');
assert.equal(run(edited('consent',{channel:''})).code,'permission');
assert.equal(run(edited('consent',{until:''})).code,'permission');
assert.equal(run(edited('consent',{note:get('budget_consent').events.find(e=>e.kind==='consent').note})).code,'purpose');
assert.throws(()=>project(base,0,{single:[4,4]}));
assert.throws(()=>run(edited('select',{at:now})));
assert.throws(()=>run(edited('phone',{kind:'try_end'})));
assert.throws(()=>run(edited('busy',{kind:'returning_maybe'})));
console.log('PASS 窗口起点、终点、缺用途、缺渠道、缺结束时间、越范围、固定时长、时间倒序、未开始先结束、未知事件');
