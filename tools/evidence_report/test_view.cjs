// Usage: node test_view.cjs /path/to/a/synthetic/example.html
const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

async function test(){
  const b = await chromium.launch({ channel:process.env.BROWSER_CHANNEL || "chrome", headless:true });
  try {
    for (const width of [1440,390]) {
      const page = await b.newPage({viewport:{width,height:900},serviceWorkers:"block"});
      page.setDefaultTimeout(5000);
      const unexpected=[];
      page.on("pageerror", e=>unexpected.push(e.message));
      await page.route(/^https?:/, r => {unexpected.push(r.request().method());return r.abort();});
      await page.goto(pathToFileURL(process.argv[2]).href);
      const records=page.locator("#rows button"), info=page.locator("#detail");
      await records.first().waitFor();
      assert.equal(await records.count(),40);
      await records.first().click();
      assert.match(await info.innerText(),/<img src=x>待核对/);
      assert.equal(await page.locator("img").count(),0);
      assert.match(await info.locator("a").getAttribute("href"), /%20/);
      await info.getByText(/补充 · 40/).click();
      assert.match(await info.locator("h2").innerText(),/对照项40/);
      if (width<760) await page.locator("#back").click();
      await page.selectOption("#state","open");
      assert.equal(await records.count(),1);
      await page.locator("#clear").click();
      await page.fill("#query","本页没有该词");
      assert.equal(await records.count(),0);
      await page.fill("#query","对照项1");
      assert.equal(await records.count(),11);
      await records.first().click();
      await info.locator("summary").click();
      assert.match(await info.innerText(),/已写入吗/);
      if(width<760)await page.locator("#back").click();
      await page.locator("#clear").click();
      await page.locator("#next").click();
      assert.equal(await records.count(),1);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth), true);
      const last=await records.first().getAttribute("data-id");
      const firstURL=pathToFileURL(process.argv[2]).href;
      await page.goto(firstURL+"#item="+encodeURIComponent(last));
      await page.locator('#rows [aria-current="true"]').waitFor({state:"attached"});
      assert.equal(await page.locator('#rows [aria-current="true"]').getAttribute("data-id"),last);
      assert.match(await info.locator("h2").innerText(),/对照项40/);
      await page.goto(firstURL+"#item=unknown%3Cimg%3E");
      await page.locator("#missing").waitFor();
      assert.equal(await records.count(),0);
      assert.equal(await info.locator("h2").count(),0);
      await page.locator("#clear").click();
      assert.equal(await records.count(),40);
      assert.equal(await page.locator("#missing").isVisible(),false);
      for(const key of ["firstOpen","followOpen"]){
        await page.selectOption("#state",key);
        assert.equal(await records.count(),key==="firstOpen"?1:0);
      }
      assert.deepEqual(unexpected,[]);
      console.log(JSON.stringify({width, ok:true}));
      await page.close();
    }
  } finally {await b.close();}
}
test().catch(e=>{console.error(e);process.exitCode=1;});
