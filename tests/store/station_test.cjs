// Exercise the complete Chat page against in-memory tracking replies.
const { chromium } = require('playwright');
const { execFileSync } = require('node:child_process');
const path = require('node:path');
const assert = require('node:assert/strict');
const data = JSON.parse(execFileSync('python3', ['-B', 'ui_data.py'], {cwd: __dirname}));
const view = data.paid_return.cards;
const appt = view.cards[0];
assert(appt.ref);
(async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true,
    args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try {
    for (const width of [1366,390]) {
      const ctx = await browser.newContext({offline:true, viewport:{width,height:900}});
      const page = await ctx.newPage();
      page.setDefaultTimeout(5000);
      const errors = [], requests = [];
      page.on('pageerror',err=>errors.push(err.message));
      const origin = 'https://test.invalid';
      await ctx.route('**/*', async r => {
        const url = new URL(r.request().url());
        if (url.origin !== origin) return r.abort();
        if (url.pathname === '/') return r.fulfill({
          path: path.resolve(__dirname,'../../agentsite/web/station.html'), contentType:'text/html;charset=utf-8'
        });
        if (url.pathname === '/md.js') return r.fulfill({
          path:path.resolve(__dirname,'../../agentsite/web/_md.js'), contentType:'text/javascript;charset=utf-8'
        });
        if (url.pathname === '/api/me') return r.fulfill({json:{no:'SIMA01',role:'顾问',name:'演练顾问'}});
        if (url.pathname === '/roles') return r.fulfill({json:{rows:[{kind:'all',name:'演练助手',who:'顾问',intro:'仅供演练',tools:1,rules:1}]}});
        if (url.pathname === '/run') {
          requests.push(r.request().postDataJSON());
          return r.fulfill({json:{text:'核对复访进展',tracking:view,source:'business',
            usage:{},seconds:0.1,model:null,cost_usd:0,trajectory:[{tool:'visit_tracking',args:{}}]}});
        }
        return r.fulfill({json:{rows:[]}});
      });
      try {
        await page.goto(origin);
        await page.waitForFunction(()=>document.querySelector('#me').textContent.includes('演练顾问'));
        await page.locator('[data-act=go]').first().click();
        await page.fill('#q','复访进展');
        await page.click('#send');
        await page.locator('[data-pick]').first().click();
        await page.fill('#q','她的复访进展');
        await page.click('#send');
        await page.waitForFunction(()=>document.querySelectorAll('.vc-row').length >= 2);
        assert.equal(requests.length,2);
        assert.equal(requests[0].store_source,'business');
        assert.equal(requests[1].visit_ref,appt.ref);
        assert.equal(requests[1].tracking_only,true);
        const saved=await page.evaluate(()=>localStorage.getItem('lanxiu.chat.SIMA01'));
        assert(saved && !saved.includes(appt.name) && !saved.includes(appt.ref));
        await page.reload();
        await page.getByText('接待快照已清除',{exact:false}).first().waitFor();
        assert.equal(await page.locator('[data-pick]').count(),0);
        assert.deepEqual(errors,[]);
        console.log('PASS',width,'完整聊天页 / 当前场次追问 / 刷新清除顾客卡片');
      } finally {
        if(errors.length) console.error(errors);
        await ctx.close();
      }
    }
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1});
