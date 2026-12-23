const {chromium}=require('playwright'),assert=require('node:assert/strict'),path=require('node:path');
const {spawn}=require('node:child_process'),{createInterface}=require('node:readline');
const dir=path.resolve(__dirname,'../..');
(async()=>{
 const b=await chromium.launch({channel:'chrome',headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
 try{
  for(const [width,virtual] of [[1366,false],[390,true]]){
   const api=spawn('python3',['-B','page_api.py',dir],{stdio:['pipe','pipe','inherit']});
   const lines=createInterface({input:api.stdout})[Symbol.asyncIterator]();
   const ctx=await b.newContext({offline:true,viewport:{width,height:900}}),p=await ctx.newPage(),errors=[];
   const address='https://test.invalid/store?view=tracking'+(virtual?'&source=virtual':'');
   let saves=0;
   try{
    p.setDefaultTimeout(5000);
    p.on('pageerror',e=>errors.push(e.message));
    await ctx.route('**/*',async r=>{
     try{
      const req=r.request(),url=req.url().split('#')[0];
      if(url===address)return r.fulfill({path:path.resolve(dir,'agentsite/web/store.html'),contentType:'text/html;charset=utf-8'});
      assert.equal(url,'https://test.invalid/api/'+(virtual?'store-virtual':'visit-profile'));
      assert.equal(req.headers()['x-store-source'],virtual?'virtual':'business');
      const data=req.postDataJSON();
      if(virtual)assert(['/session','/api/visit-profile'].includes(data.path));
      const body=virtual?(data.path==='/session'?{op:'session'}:data.body):data;
      if(body.op==='journey_save'){assert(body.confirm);saves++}
      api.stdin.write(JSON.stringify(body)+'\n');
      const response=await lines.next();assert(!response.done);
      await r.fulfill({json:JSON.parse(response.value)});
     }catch(e){errors.push(e.message);await r.abort()}
    });
    await p.goto(address+'#filter=journey');
    const panel=p.locator('.journey-panel');
    await p.waitForSelector('.journey-links [data-filter=journey][aria-pressed=true]');
    await p.click('[data-show=journey]');
    const field=k=>panel.locator('[name='+k+']');
    const begin=async k=>{await panel.locator('.journey-entry button').click();await field('kind').selectOption(k)};
    const save=async k=>{
     p.once('dialog',d=>d.accept());
     await panel.locator('button[type=submit]').click();
     await p.waitForFunction(k=>document.querySelector('#liveNotice').textContent.includes(k),k);
     await p.click('[data-show=journey]');
    };
    await begin('grant');
    await field('source').selectOption('本人当面说明');
    await field('channel').selectOption('微信');
    await field('purpose').selectOption('续试时间');
    await field('from').fill('2026-12-22T16:30');await field('until').fill('2026-12-22T17:00');
    await save('本人同意一次联系');
    assert.match(await panel.innerText(),/约定时段内/);
    await begin('contact');await save('已按约联系一次');
    await begin('reply');await field('source').selectOption('本人微信');
    await field('result').selectOption('不再联系');await save('已收到本人回复');
    await p.reload();
    await p.click('.track-counts [data-filter=journey]');
    await p.click('.journey-links [data-filter=answered]');
    await p.click('[data-show=journey]');
    assert.match(await panel.innerText(),/停止联系/);assert.equal(saves,3);
    assert.equal(await panel.locator('.track-log li').count(),3);
    assert.equal(await panel.locator('.journey-entry button').count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS',width,virtual?'虚拟请求格式':'业务请求格式','完整工作台 / 内存接口 / 同意、联系、拒绝 / 刷新后保留并停止联系');
   }finally{api.stdin.end();await ctx.close();if(errors.length)console.error(errors)}
  }
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
