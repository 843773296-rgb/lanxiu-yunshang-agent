const {chromium}=require('playwright'),assert=require('node:assert/strict'),path=require('node:path'),{pathToFileURL}=require('node:url'),fs=require('node:fs');
(async()=>{
 const b=await chromium.launch({channel:'chrome',headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--use-fake-device-for-media-stream']});
 try{
 for(const width of [1366,390]){
 const ctx=await b.newContext({offline:true,viewport:{width,height:width===390?844:932}});
 const p=await ctx.newPage(),errors=[];
 p.setDefaultTimeout(5600);p.on('pageerror',e=>errors.push(e.message));
 p.on('request',r=>{if(!/^(file|data):/.test(r.url()))errors.push('unexpected request')});
 await p.goto(pathToFileURL(path.join(__dirname,'门店接待复盘.html')).href);
 const val=id=>p.innerText('#'+id),hit=id=>p.click('#'+id),clickRow=i=>p.locator('#timeline button').nth(i).click();
 await p.waitForSelector('#outcomeBook');
 const data=JSON.parse(fs.readFileSync('branches.json')),engine=require('./interruption.js');

 assert.equal(await p.locator('#pathList button').count(),16);
 assert.match(await p.innerText('#draft'),/「绫影」的试穿时间/);
 assert.match(await p.innerText('#conditions'),/续试时间/);
 await p.click('#quick [data-kind=leave]');assert.match(await p.innerText('#fact'),/未确认/);
 await p.click('#advance');assert.match(await p.innerText('#fact'),/本人说明有事/);
 await p.click('#rewind');assert.match(await p.innerText('#fact'),/未确认/);
 for(const t of ['formal','layered','single']){
    await p.click('#timings [data-category='+t+']');assert.match(await p.innerText('#durationDetails'),/净试穿/);
 }
 let visited=0;
 for(let j=0;j<data.cases.length;j++){
   const c=data.cases[j];
   if(width===390)await p.selectOption('#smallList',String(j));else await p.locator('#pathList button').nth(j).click();
   assert.equal(await p.locator('#breakEvents button').count(),c.events.length);
   const actual=await p.evaluate(()=>{
     const a=[];let n=document.querySelectorAll('#breakEvents button').length;
     for(let k=0;k<n;k++){
       document.querySelectorAll('#breakEvents button')[k].click();
       const read=id=>document.getElementById(id).innerText;
       a.push([read('advice'),read('draft'),read('analysisClock'),document.documentElement.scrollWidth<=innerWidth,read('outcomeBook')])
     }
     return a
   });
   actual.forEach(([action,draft,stamp,fit,full],i)=>{
       const r=engine.project(c,i,data.ranges);assert(fit);
       assert.equal(action,r.action);assert(stamp.includes(r.clock));
       if(r.draft)assert.equal(draft,r.draft);
       assert(!/undefined|null|NaN/.test(full));visited++;
   });
 }
 assert.equal(visited,143);
 console.log('PASS',width,'16 个分支 / 143 个节点 / 时长选择 / 暂离与复核时点 / 不外联');
 await hit('compareView');
 assert.equal(await p.locator('#compareGrid article').count(),3);
 for(let k=0;k<4;k++){
   await p.locator('#comparisonGroups button').nth(k).click();
   for(const point of ['leave','close','check']){
     await p.click('#comparisonPoints [data-point='+point+']');
     const text=await val('compareGrid');
     assert.doesNotMatch(text,/undefined|NaN|null/);
     assert.equal(await p.locator('.compareWords').count(),point==='check'?[3,1,0,0][k]:0);
     assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
     if(point==='leave'){
        assert.equal((text.match(/原因未确认/g)||[]).length,3);
        assert.doesNotMatch(text,/微信|已另约|已撤回|本人提过预算|已有关联订单|明天|接孩子|次日/);
     }
     if(point==='close'){
       const facts=await p.locator('#compareGrid h3,#compareGrid .compareEvidence,#compareGrid dl').allInnerTexts();
       assert.doesNotMatch(facts.join(' '),/已经改约|已另约时间|已撤回|暂未回复|已有订单/);
     }
     if(k===0&&point==='check'){
       const drafts=await p.locator('.compareWords').allTextContents();
       assert.match(drafts[1],/价位/);assert.doesNotMatch(drafts[0]+drafts[2],/预算|价位/);
     }
     if(k===2&&point==='check')assert.match(text,/已另约时间[\s\S]*订单服务[\s\S]*等待回复/);
   }
 }
 await p.click('#comparisonPoints [data-point=leave]');
 await p.locator('#compareGrid button').nth(1).click();
 assert.match(await val('analysisClock'),/14:14/);
 assert.equal(await p.locator('#breakEvents button[aria-pressed=true]').getAttribute('data-kind'),'leave');
 console.log('PASS',width,'4 组同场景对照 / 12 次时点切换 / 无未来结论 / 同步返回分支');
 await hit('journeyView');
 const scenarios=JSON.parse(fs.readFileSync('复访样例.json')).cases;
 assert.equal(await p.locator('#journeyChoice option').count(),23);
 assert.equal(await val('journeyHeadline'),'返店有付款记录');
 for(const s of scenarios){
   await p.selectOption('#journeyChoice',s.key);
   assert.equal(await val('journeyHeadline'),s.label);
   assert.equal(await val('journeyExplain'),s.explain);
   assert.deepEqual(await p.locator('#journeyStages dd').allTextContents(),s.stages);
   assert.equal(await p.locator('#journeyList li').count(),s.facts.length);
   assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
 }
 await p.click('#journeyQuick [data-key=organic_paid]');
 assert.match(await val('journeyExplain'),/主动返店/);
 await p.click('#journeyQuick [data-key=different_appt]');
 assert.match(await val('journeyExplain'),/关联原场次/);
 assert.equal(await p.locator('#journeyStages dd').last().textContent(),'未见有效付款');
 await p.click('#journeyQuick [data-key=refunded]');
 assert.match(await val('journeyStages'),/关联单已退款/);
 console.log('PASS',width,'复访进展 / 23 个案例 / 5 项核对 / 主动返店、原场挂单、退款');
 await p.goto(pathToFileURL(path.join(__dirname,'门店接待复盘.html')).href+'#journey');
 await p.waitForSelector('#journeyBook');
 assert.deepEqual(errors,[]);
 console.log('PASS',width,'复访入口 / 无外部请求');
 await ctx.close();
 }
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
