const {chromium}=require("playwright");
const fs=require("node:fs");
const path=require("node:path");
const assert=require("node:assert/strict");
const code=fs.readFileSync(path.join(__dirname,"../../apps/web/app.js"),"utf8");
const first=code.indexOf("async function 页_prompt详情(");
const last=code.indexOf("\n}",first);
assert(first>0&&last>first);
const mocks=String.raw`
 const $=sel=>document.querySelector(sel);
 const esc=s=>String(s??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
 const md=esc,P=()=>"/local", 画模型连接=async()=>{}, 选中的连接=()=>null;
 const 问一句=async()=>false, 运行结果html=()=>"", 等任务=async()=>({status:"完成",是终态吗:true});
 window.log=[];
 const 请求=async(url,opt)=>{
   if(!opt)return {草稿:{key:window.key||"sim",revision:5, messages:window.data,variable_schema:[]},版本历史:[],能存版本吗:{行:true,原因:[]}};
   window.log.push([url,opt]);
   if(opt.method==="PATCH")return new Promise(resolve=>window.saved=()=>resolve({revision:6,能存版本吗:{行:true,原因:[]}}));
   if(url.endsWith("/versions"))return {content_hash:"00000000",version_no:1};
   return {job_id:"sim"};
 };
`;
(async()=>{
 const browser=await chromium.launch({headless:true, args:["--no-sandbox"]});
 try{
  for(const width of [1440,390]){
   const p=await browser.newPage({viewport:{width,height:870}});
   await p.route("**/*",route=>route.abort());
   const errors=[];
   p.on("pageerror",e=>errors.push(String(e)));
   await p.setContent('<main id="main"></main>');
   await p.addScriptTag({content:"(()=>{"+mocks+code.slice(first,last+2)+";window.show=页_prompt详情})()"});
   for (const [key, pattern] of [
     ["delivery_risk_list_write", /截至本次查询的风险存量/],
     ["store_daily_draft_write", /经营报告取数/],
     ["store_report_write", /待结异常/],
     ["rating_review", /责任待核实/]]) {
     await p.evaluate(async k=>{window.key=k;window.data={system:"自定义保留\n", user:"合成输入"};await window.show("x")},key);
     await p.click("#format-hints summary");
     const content=await p.innerText("#hint-preview");
     assert.match(content,pattern);
     if(key==="store_daily_draft_write")assert.match(content,/## 经营概况.*[\s\S]*净额是 0/);
     if(key==="store_daily_draft_write")assert.match(content,/另一项和净额.*不能确认.*不计算任何均摊/);
     if(key==="delivery_risk_list_write"){
       assert.match(content,/factory_chase.*delay_pending/);
       assert.match(content,/日期含义和每单理由/);
       assert.match(content,/缺通知回执不能填为延期原因/);
     }
     if(key==="store_report_write")assert.match(content,/异常数待核实/);
     const line=content.split("\n")[0];
     await p.fill("#e-system","手工保留\n"+line);
     await p.click("#append-hint");
     assert.equal((await p.inputValue("#e-system")).split("\n").filter(x=>x===line).length,1);
     await p.click("#undo-hint");
     assert.equal(await p.inputValue("#e-system"),"手工保留\n"+line);
     await p.fill("#e-system","自定义保留\n");
     await p.click("#append-hint");
     assert.ok(await p.locator("#append-hint").isDisabled());
     assert.equal(await p.inputValue("#e-system"),"自定义保留\n\n\n"+content);
     assert.equal(await p.inputValue("#e-user"),"合成输入");
     await p.click("#undo-hint");
     assert.equal(await p.inputValue("#e-system"),"自定义保留\n");
     await p.click("#append-hint");
     await p.fill("#e-system","新的手工内容");
     assert.ok(await p.locator("#undo-hint").isHidden());
     assert.equal(await p.evaluate(()=>log.length),0);
   }
   await p.evaluate(async()=>{window.key="rating_review";window.data={system:"初始"};await window.show("x")});
   await p.click("#format-hints summary");
   await p.click("#append-hint");
   assert.match(await p.inputValue("#e-system"),/前三项为字符串/);
   await p.click("#b-draft");
   await p.waitForFunction(()=>!!window.saved);
   await p.evaluate(()=>window.saved());
   await p.waitForFunction(()=>document.querySelector("#rev").textContent==="6");
   assert.match(await p.innerText("#hint-result"), /已保存/);
   await p.click("#undo-hint");
   assert.match(await p.innerText("#hint-result"), /尚未保存/);
   await p.evaluate(()=>{window.key="sim";window.log.length=0;window.saved=null});
   const legacy=[{role:"user",content:"示例 <b>原文</b>"}];
   await p.evaluate(async d=>{window.data=d;await window.show("x")},legacy);
   assert.equal(await p.locator("main pre").textContent(),JSON.stringify(legacy,null,2));
   assert.equal(await p.locator("main pre b, #b-draft, #b-ver, #b-run").count(),0);
   await p.evaluate(async()=>{window.data={system:"示例",user:"合成"};await window.show("x")});
   await p.fill("#e-user","修改内容");
   await p.click("#b-run");
   assert.match(await p.innerText("#runmsg"),/保存草稿/);
   assert.equal(await p.evaluate(()=>log.length),0);
   await p.click("#b-draft");
   await p.waitForFunction(()=>!!window.saved);
   await p.fill("#e-system","保存期间的新改动");
   await p.evaluate(()=>window.saved());
   await p.waitForFunction(()=>document.querySelector("#rev").textContent==="6");
   await p.click("#b-run");
   assert.equal(await p.evaluate(()=>log.length),1);
   await p.evaluate(async()=>{await window.show("x")});
   await p.click("#b-run");
   await p.waitForFunction(()=>window.log.length===2);
   assert.equal(await p.evaluate(()=>log[1][1].headers["If-Match"]),"5");
   await p.click("#b-ver");
   assert.equal(await p.evaluate(()=>log[2][1].headers["If-Match"]),"5");
   assert.deepEqual(errors,[]);
   await p.close();
   console.log("旧格式只读、保存期间新增编辑、测试及存版修订号",width);
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
