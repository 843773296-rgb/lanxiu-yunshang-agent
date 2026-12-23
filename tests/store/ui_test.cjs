const fs=require('node:fs'),assert=require('node:assert/strict'),path=require('node:path'),{chromium}=require('playwright');
const dir=path.resolve(__dirname,'../..');
const store=fs.readFileSync(path.join(dir,'agentsite/web/store.html'),'utf8');
const chat=fs.readFileSync(path.join(dir,'agentsite/web/station.html'),'utf8');
const data=JSON.parse(require('node:child_process').execFileSync('python3',['-B','ui_data.py',dir],{encoding:'utf8'}));
const section=(src,from,to)=>{const n=src.indexOf(from),j=src.indexOf(to,n+1);assert(n>=0&&j>n);return src.slice(n,j)};
const board=section(store,'const steps={journey:',"$('#track').onclick");
const cards=section(chat,'function visitCards(','function visitShortcuts(');
assert(chat.includes('data-sample="离店预约核查"'));
for(const file of [store,chat])for(const tag of file.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)){
 if(tag[1].trim()&&!tag[0].startsWith('<script type='))new Function(tag[1])
}
const init=section(store,'const $=s=>document.querySelector(s),esc=',"$(virtual?");
(async()=>{
 const b=await chromium.launch({channel:'chrome',headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
 try{
 for(const width of [1366,390]){
  const ctx=await b.newContext({offline:true,viewport:{width,height:930}});
  const p=await ctx.newPage(),errors=[];p.setDefaultTimeout(3500);
  const origin='https://test.invalid/';
  p.on('pageerror',e=>errors.push(String(e)));p.on('request',r=>{if(r.url()!==origin&&!r.url().includes('/img/'))errors.push(r.url())});
  await p.route('**/*',r=>r.request().url()===origin?
     r.fulfill({contentType:'text/html; charset=utf-8',body:store.split('<script>')[0]+'<section id="cards"></section>'}):r.abort());
  await p.goto(origin);
  await p.evaluate(d=>window.fixture=d,data);
  await p.addScriptTag({content:init+board+cards+`
   window.saves=[];
   const post=async (url,body)=>{
     if(url==='/api/visit-profile'&&body.op==='journey_save'){window.saves.push(body);return {ok:true}}
     if(url!=='/api/visit-profile'||body.op!=='tracking')throw Error('unexpected request');
     return window.item.board;
   };
   window.show=async key=>{
     window.item=fixture[key];session={users:[{no:'A1',role:key==='manager'?'店长':'顾问'}]};
     user.replaceChildren(new Option('顾问','A1'));user.value='A1';
     document.querySelector('#sections').hidden=false;
     await tracking();
     document.querySelector('#cards').innerHTML=visitCards({tracking:item.cards,source:'business'},0);
   };`});
  for(const key of ['planned','pending','confirmed','manager']){
     await p.evaluate(key=>show(key),key);
     const boardText=await p.innerText('#tracking-board'),chatText=await p.innerText('#cards');
     assert.doesNotMatch(boardText+chatText,/undefined|NaN|null|已约定 ·/);
     if(key==='planned'){
       for(const t of [boardText,chatText])assert.match(t,/店内提醒 · 12-18 17:00/);
     }else{
       await p.click('[data-filter=returning]');
       assert.equal(await p.locator('.track-row').count(),1);
       for(const t of [boardText,chatText]){
         assert.match(t,key==='pending'?/预约待确认 · 暂停邀约/:/另有预约 · 暂停邀约/);
         assert.doesNotMatch(t,/17:00|AP002/);
       }
       assert.match(await p.locator('#cards .vc-links a').getAttribute('href'),/filter=returning/);
       await p.click('[data-show=log]');assert.match(await p.innerText('.track-log'),/原提醒已暂停 · 2026-12-18 17:00/);
       await p.click('[data-show=log]');
     }
     if(key==='manager'){
        assert.equal(await p.locator('[data-show=edit]').count(),0);
     }else{
       await p.click('[data-show=edit]');
       const options=await p.locator('[name=action] option').allTextContents();
       assert.equal(options.includes('约定复访'),key==='planned');
       assert(options.includes('确认交付')&&options.includes('核对订单')&&options.includes('结束跟进'));
       assert.match(await p.innerText('.track-form'),/不会自动联系顾客/);
     }
     assert(await p.evaluate(()=>document.querySelector('#tracking-board').scrollWidth<=innerWidth));
  }
  for(const [key,d] of Object.entries(data).filter(([key,d])=>d.base)){
    await p.evaluate(key=>show(key),key);
    await p.click('.track-counts [data-filter=journey]');
    const r=d.board.records.find(r=>r.id===d.base),scope=p.locator('[data-booking="'+d.base+'"]');
    if(key==='paid_return')assert.equal(await p.locator('.track-row').first().getAttribute('data-booking'),d.base);
    await scope.locator('[data-show=journey]').click();
    const text=await scope.innerText();
    assert(text.includes(r.journey.label)&&text.includes(r.journey.paid));
    assert((await p.innerText('#cards')).includes(r.journey.label));
    assert.equal(await scope.locator('.journey-entry button').count(),r.journey.allowed.length?1:0);
    assert.doesNotMatch(text,/undefined|NaN|null/);
    assert(await p.evaluate(()=>document.querySelector('#tracking-board').scrollWidth<=innerWidth));
    if(key==='no_permission'){
      await scope.locator('.journey-entry button').click();
      const field=k=>scope.locator('[name='+k+']');
      await field('kind').selectOption('grant');
      await field('source').selectOption('本人当面说明');
      await field('channel').selectOption('微信');
      await field('purpose').selectOption('续试时间');
      await field('from').fill('2026-12-22T17:00');
      await field('until').fill('2026-12-22T17:30');
      assert(await p.evaluate(()=>document.querySelector('#tracking-board').scrollWidth<=innerWidth));
      const submit=scope.locator('button[type=submit]');
      p.once('dialog',d=>d.dismiss());
      await submit.click();
      assert.equal(await p.evaluate(()=>saves.length),0);
      p.once('dialog',d=>d.accept());
      await submit.click();
      const saved=await p.evaluate(()=>saves[0]);
      assert.equal(saved.rev,r.rev);assert.equal(saved.appt,d.base);assert(saved.confirm);
      assert.equal(saved.event.from,'2026-12-22 17:00');
      assert.equal(saved.event.kind,'grant');
    }
  }
  assert.equal(await p.evaluate(()=>saves.length),1);
  console.log('PASS',width,'23 个独立案例 / 复访进展明细 / Chat / 确认和取消 / 仅模拟提交');
  assert.deepEqual(errors,[]);
  console.log('PASS',width,'顾问/店长 · 已预约/待确认 · 旧提醒记录 · 编辑选项 · 聊天卡片和筛选跳转');
  await ctx.close();
 }
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
