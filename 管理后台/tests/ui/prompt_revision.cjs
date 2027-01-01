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
   if(!opt)return {草稿:{key:"sim",revision:5, messages:window.data,variable_schema:[]},版本历史:[],能存版本吗:{行:true,原因:[]}};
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
