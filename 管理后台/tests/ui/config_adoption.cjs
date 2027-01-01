// Isolated rendering of the real status card. No credentials or servers.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const code = fs.readFileSync(path.resolve(__dirname,"../../apps/web/app.js"),"utf8");
function extract(start, end) {
  const i=code.indexOf(start), j=code.indexOf(end,i+1);
  assert(i>=0 && j>i);
  return code.slice(i,j);
}
async function main() {
  const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL || "chrome",headless:true});
  try {
    const page=await browser.newPage({viewport:{width:390,height:780}});
    const loads=[];
    await page.route("**/*", route => { loads.push(route.request().url()); return route.abort(); });
    await page.setContent('<div id="c-adopt"></div>');
    await page.addScriptTag({content:extract("const $ =", "const md =")+
        'const P=()=>"/isolated"; async function 请求(){if(window.offline) throw Error("仅内部诊断"); return window.snapshot;}\n'+
        extract("async function 画_生效状态(", "function 画_聊天助手(")});
    const card=page.locator("#c-adopt");
    const rows=["术语","实体识别","路由","意图"].map(项=>({项,目标:null,实际:null,状态:"一致"}));
    const full={目标版本:2, 都一致吗:true, 行:rows};
    async function show(snapshot, expected, offline=false) {
      await page.evaluate(async args => {
        window.snapshot=args.snapshot;
        window.offline=args.offline;
        await 画_生效状态("task");
      },{snapshot,offline});
      assert((await card.textContent()).includes(expected));
      assert.equal(await card.getAttribute("class"), expected==="四项配置一致"?"note":"err");
    }
    await show(full,"四项配置一致");
    await show({...full,目标版本:null},"未绑定生产版本");
    await show({...full,行:rows.slice(1)},"回执不完整");
    await show({...full,行:[...rows.slice(1),rows[1]]},"回执不完整");
    for (const 状态 of ["使用缓存","拿不到实际","不一致","聊天站还没加载","目标待核对"]) {
      await show({...full,行:[{...rows[0],状态,说明:'<img src="file">外来内容'},...rows.slice(1)]},状态);
      assert.equal(await card.locator("img").count(),0);
    }
    await show(null,"回执不完整");
    await show(null,"暂时无法核对",true);
    assert(!(await card.textContent()).includes("仅内部诊断"));
    assert.deepEqual(loads,[]);
    console.log("配置状态卡 11 种回执与异常场景通过，外部请求 0");
  } finally { await browser.close(); }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
