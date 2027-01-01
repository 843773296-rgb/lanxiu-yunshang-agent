// Run with Node and Playwright from an isolated checkout. No server or external requests.
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("playwright");
const web = path.resolve(__dirname, "../../apps/web");
const origin = "http://127.0.0.1:47983";
const rows = [
  {一致依据: "文字相同", 比了几段文字: 1},
  {一致依据: "语义一致", 比了几段文字: 2, 原因: ["请按运行号核对用量"]},
  {一致依据: "无文本比对", 比了几段文字: 0},
  {比了几段文字: 3},
  {结论: "没法比", 等判官: true, 原因: ["尚无结论"]},
  {结论: "没法比", 原因: []},
].map((data, i) => ({结论:"一致", 源运行:"old"+i, 回放运行:"new"+i, ...data}));
const schedule = [
  {生产版本:{版本号:1}, 执行快照:{运行:"past", 版本号:7, 状态:"failed", 需核对连接:true,
    发起时间:"2032-02-04T03:00:00Z", 执行环境:"开发", 模式:"实际调用模式", 与当前绑定:"版本已切换"}, 记录:[{结果:"已运行", 运行:"past", 起:"上周", 止:"上周"}]},
  {生产版本:null, 执行快照:{运行:"past2", 版本号:4, 状态:"succeeded", 发起时间:"2032-02-03T03:00:00Z",
    执行环境:"开发", 模式:"模拟", 与当前绑定:"当前未绑定"}, 记录:[{起:"下期", 止:"下期", 结果:"跳过"}]},
  {生产版本:{}, 记录:[]},
].map((data, i) => ({开着:false, 名称:"任务"+i, 工作流:"flow"+i, 说法:"每周一", ...data}));
async function main() {
  const b = await chromium.launch({channel:process.env.BROWSER_CHANNEL || "chrome", headless:true});
  try {
    const ctx = await b.newContext({serviceWorkers:"block"});
    const unexpected = [];
    await ctx.route("**/*", async route => {
      const req = route.request(), u = new URL(req.url()), p = u.pathname;
      if (u.origin !== origin || req.method() !== "GET") {
        unexpected.push(req.method()+" "+p);
        return route.abort();
      }
      if (p === "/" || /^\/static\/(wf_graph\.js|wf_canvas\.js|app\.js|app\.css|logo-96\.jpg)$/.test(p)) {
        return route.fulfill({path:path.join(web, p === "/" ? "index.html" : path.basename(p))});
      }
      if (p === "/api/healthz") return route.fulfill({json:{env:"development"}});
      if (p === "/api/v1/projects") return route.fulfill({json:{items:[{id:"fixture",name:"合成场景",role:"editor"}]}});
      if (p.endsWith("/acceptance")) return route.fulfill({json:{items:[],时间线:[],可选结论:[]}});
      if (p.endsWith("/readiness")) return route.fulfill({status:503,json:{message:"离线"}});
      if (p.endsWith("/replays")) return route.fulfill({json:{
        每场景条数:10, 场景们:[{场景:"合成",能回放:rows.length,批:{
          发起人:"offline",汇总:{样本:6,一致:4,有出入:0,没法比:2},条们:rows
        }}]
      }});
      if (p.endsWith("/schedules")) return route.fulfill({json:{items:schedule}});
      unexpected.push(p);
      return route.abort();
    });
    const page = await ctx.newPage();
    page.setDefaultTimeout(8000);
    page.on("pageerror", e => unexpected.push(e.message));
    await page.goto(origin + "/#/acceptance");
    const read = i => page.locator('#main tr').filter({has:page.locator('a[href="#/wfrun/new'+i+'"]')}).innerText();
    assert.match(await read(0), /文字相同，无需语义评审/);
    assert.match(await read(1), /通过语义核对[\s\S]*核对用量/);
    assert.match(await read(2), /没有需要比对的文字/);
    assert.doesNotMatch(await read(3), /判官都对得上|通过语义核对/);
    assert.match(await read(4), /等待语义评审/);
    assert.doesNotMatch(await read(5), /一致|都对得上/);
    await page.goto(origin + "/#/schedules");
    const main = page.locator("#main");
    await main.getByText("当前生产版本", {exact:true}).waitFor();
    const versions = await main.locator("tbody tr td:nth-child(3)").allTextContents();
    assert.deepEqual(versions.map(x=>x.trim()), ["v1", "未绑定生产版本", "版本号待核对"]);
    const cells = await main.locator("tbody tr td:nth-child(6)").allTextContents();
    assert.match(cells[0], /v7.*失败/s);
    assert.match(cells[0], /开发.*版本已切换.*凭据/s);
    assert.match(cells[1], /v4.*模拟.*当前未绑定/s);
    assert.match(cells[2], /暂无可核验/);
    assert.equal(await main.locator('a[href="#/wfrun/past2"]').count(), 1);
    assert.equal(await main.locator('a[href="#/wfrun/past"]').count(),1);
    assert.deepEqual(unexpected, []);
    console.log(JSON.stringify({回放:rows.length, 定时:schedule.length, 非预期请求:unexpected.length}));
  } finally {
    await b.close();
  }
}
main().catch(e => { console.error(e); process.exitCode = 1; });
