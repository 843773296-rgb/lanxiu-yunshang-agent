// 两种宽度下只使用合成页面和拦截响应。依赖 Playwright 和本机 Chrome。
const path = require('node:path');
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const root = path.join(__dirname, '../web');
const origin = 'http://127.0.0.1:47983';
async function scenario(browser, width, mode) {
  const ctx = await browser.newContext({viewport:{width,height:870},serviceWorkers:'block',acceptDownloads:false});
  const errors = [], writes = [], reads = [];
  const rid = 'rr_fixture';
  const draft = {试跑id:rid, 类型:'过期', 说明:'合成 " 示例 <注> & 文本'};
  try {
    let release, notify;
    const wait = new Promise(resolve=>{release=resolve});
    const seen = new Promise(resolve=>{notify=resolve});
    await ctx.route('**/*', async route=>{
      const req = route.request(), u = new URL(req.url()), p = u.pathname;
      if(u.origin !== origin){errors.push('unexpected origin'); return route.abort()}
      if(p === '/') return route.fulfill({path:path.join(root,'station.html')});
      if(p === '/md.js') return route.fulfill({path:path.join(root,'_md.js')});
      if(p === '/api/me') return route.fulfill({json:{no:'fixture',name:'顾问',role:'门店顾问'}});
      if(p === '/api/kb-issue-type'){
        const n = writes.push(req.postDataJSON());
        if(n === 1){notify(); await wait; return route.abort()}
        if(mode === 'conflict') return route.fulfill({status:409,json:{ok:false,conflict:true}});
        return route.fulfill({json:{ok:true,试跑id:rid,状态:'处理中',重复:true}});
      }
      if(p === '/api/kb-issue-check'){
        if(req.method() !== 'POST' || u.search) errors.push('draft in URL');
        const n = reads.push(req.postDataJSON());
        const body = {ok:true,试跑id:rid,状态:'处理中',核对:'一致'};
        if(n === 1) return route.fulfill({json:{...body,试跑id:'other'}});
        if(mode === 'check') return route.fulfill({json:body});
        return route.fulfill({json:{ok:true,试跑id:rid,核对:n === 2 ? '暂未查到' : '内容不同'}});
      }
      return route.fulfill({json:{rows:[]}});
    });
    const page = await ctx.newPage();
    page.setDefaultTimeout(5000);
    page.on('pageerror', e=>errors.push(String(e)));
    await page.addInitScript(rid=>localStorage.setItem('lanxiu.chat.fixture', JSON.stringify({cur:'c',convs:[
      {id:'c',kind:'kb',title:'合成问答',msgs:[{role:'user',text:'合成问题'},
        {role:'assistant',text:'合成答案',trajectory:[{tool:'kb_rag',result:{试跑id:rid,hit:1}}]}]}
    ]})), rid);
    await page.goto(origin,{waitUntil:'networkidle'});
    const send = page.locator('[data-issue-send]'), read = page.locator('[data-issue-check]');
    const note = page.locator('[data-issue-note]');
    const alert = page.locator('.rate [role=alert]');
    await note.fill(draft.说明);
    await page.locator('[data-issue-type]').selectOption(draft.类型);
    await send.click(); await seen;
    assert(await send.isDisabled()); assert(await read.isDisabled());
    release();
    await alert.filter({hasText:'尚未确认'}).waitFor();
    assert.equal(await note.inputValue(),draft.说明);
    assert(await note.isDisabled());
    assert(!(await page.evaluate(()=>Object.values(localStorage).join(' '))).includes('示例 <注>'));
    await read.click();
    await alert.filter({hasText:'尚未确认'}).waitFor();
    assert.equal(writes.length,1);
    await read.click();
    if(mode !== 'check'){
      await alert.filter({hasText:'暂未查到'}).waitFor();
      await send.click();
    }
    if(mode === 'conflict'){
      await alert.filter({hasText:'停止重试'}).waitFor();
      await read.click();
      await alert.filter({hasText:'停止重试'}).waitFor();
      assert.equal(await note.inputValue(),draft.说明);
    }else{
      await page.getByText(/已报.*处理中/).first().waitFor();
    }
    assert.equal(await send.count(),0);
    assert.equal(writes.length,mode === 'check' ? 1 : 2);
    assert.equal(reads.length,mode === 'conflict' ? 3 : 2);
    for(const saved of writes) assert.deepEqual(saved,{...draft,仅新增:true});
    for(const checked of reads) assert.deepEqual(checked,draft);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,mode,writes:writes.length,reads:reads.length}));
  } finally {await ctx.close()}
}
(async()=>{
  const browser = await chromium.launch({channel:'chrome',headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try {
    for(const width of [390,1380]){
      for(const mode of ['check','retry','conflict']) await scenario(browser,width,mode);
    }
  } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
