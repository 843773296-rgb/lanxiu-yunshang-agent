// Render the deployed version-card function with local fixtures only.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const {chromium} = require("playwright");
const web=path.resolve(__dirname,"../../apps/web");
const code=fs.readFileSync(path.join(web,"app.js"),"utf8");
function snippet(a,b){
  const start=code.indexOf(a),end=code.indexOf(b,start);
  assert(start>=0 && end>start);
  return code.slice(start,end);
}
async function main(){
  const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||"chrome",headless:true});
  try {
    for(const width of [1440,390]){
      const page=await browser.newPage({viewport:{width,height:890}});
      const unexpected=[];
      await page.route("**/*", r=>{unexpected.push(r.request().url());return r.abort();});
      await page.setContent('<main class="cards"></main>');
      await page.addStyleTag({path:path.join(web,"app.css")});
      await page.addScriptTag({content:snippet("const $ =","const md =")+
        snippet("const 环境中文 = { test:", "async function 画_版本()")});
      const d={各环境:{production:{版本id:"p",版本号:1},test:{版本id:"t",版本号:2}},模型通道:{
        p:{通道:[{类型:"Anthropic Messages",节点数:2}]},t:{通道:[{类型:"DeepSeek Flash · 仅合成验证",节点数:1}],子流程数:1}
      }};
      async function show(data){
        await page.evaluate(x=>document.querySelector("main").innerHTML=版本环境卡(x),data);
        const cards=page.locator("main .envcard");
        assert.equal(await cards.count(),3);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
        return await cards.allTextContents();
      }
      const a=await show(d);
      assert.match(a[2],/v1.*Anthropic Messages × 2/s);
      assert(!a[2].includes("DeepSeek"));
      assert.match(a[0],/v2.*仅合成验证.*子流程另核/s);
      assert(a[1].includes("未绑定"));
      d.各环境.staging={revision:3};
      d.模型通道.t={通道:[]};
      d.模型通道.p={通道:[{类型:"<img src=x>",节点数:1}]};
      const b=await show(d);
      assert(b[1].includes("绑定待核对"));
      assert(b[0].includes("本层无模型节点"));
      assert(b[2].includes("<img src=x>"));
      assert.equal(await page.locator("img").count(),0);
      delete d.模型通道;
      assert((await show(d))[2].includes("通道待核对"));
      assert.deepEqual(unexpected,[]);
      await page.close();
      console.log(width,"环境与版本独立、缺失、通道、子流程、转义均通过");
    }
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
