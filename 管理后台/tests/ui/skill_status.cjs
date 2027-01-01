const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const {chromium}=require("playwright");
const code=fs.readFileSync(path.resolve(__dirname,"../../../backend/web/index.html"),"utf8");
const start=code.indexOf('let SK_F=');
const stop=code.indexOf('\n}',code.indexOf('async function skillDetail(',start));
assert(start>=0 && stop>start);
const mock=`
 const M=document.querySelector("main");
 const 治理内页=true, 治理身份=()=>"", chrome=(p,content)=>content;
 const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
 const get=async key=>key==="/api/skills"?window.list:window.detail;
 const view=()=>{};
`;
const rows=[
 {名称:"trial",状态:"试运行",状态来源:"后台登记",依赖就绪:true,来源:"自有",版本:2},
 {名称:"external",状态:"已安装待审查",状态来源:"默认配置",来源:"第三方",依赖就绪:false},
 {名称:"check",状态:"待核对",状态来源:"登记不可读",来源:"自有",依赖就绪:false},
].map(x=>({...x,依赖缺口:[],说明:"",调用次数:0,被拦次数:0}));
async function main(){
 const b=await chromium.launch({channel:process.env.BROWSER_CHANNEL||"chrome",headless:true});
 try{
  for(const width of [1440,390]){
   const p=await b.newPage({viewport:{width,height:840}});
   const errors=[];
   p.on("pageerror",e=>errors.push(e.message));
   await p.route("**/*",r=>{errors.push(r.request().url());return r.abort();});
   await p.setContent('<main></main>');
   await p.addScriptTag({content:"(()=>{"+mock+code.slice(start,stop+2)+"; window.display=skillList;window.info=skillDetail;})()"});
   await p.evaluate(async rows=>{window.list={rows,状态们:rows.map(x=>x.状态)};await window.display()},rows);
   const select=p.locator('[data-skf="登记"]');
   const body=p.locator("tbody");
   assert.equal(await body.locator("tr").count(),3);
   for(const [state,name] of [["后台登记","trial"],["默认配置","external"],["待核对","check"]]){
      await select.selectOption({label:state});
      await p.waitForFunction(name=>document.querySelector("tbody").innerText.includes(name),name);
      assert.equal(await body.locator("tr").count(),1);
   }
   assert((await body.innerText()).includes("拦下"));
   for(const i of [0,2]){
    const detail={...rows[i],执行闸:i===2?"拦下":"放行",配置:{},依赖:{就绪:true,缺的脚本:[],外部能力:[],本系统工具:[],工具:[]},
       使用:{次数:0},日志:[],日志可读:i===0,可走到:[],正文:""};
    await p.evaluate(async d=>{window.detail=d;await window.info(d.名称)},detail);
    assert.equal(await p.locator("[data-sksave]").isDisabled(),i===2);
    if(i===2){
      assert((await p.locator("main").innerText()).includes("改动记录暂不可读"));
      assert((await p.locator('[role="alert"]').first().innerText()).includes("执行已拦下"));
    }
   }
   assert.deepEqual(errors,[]);
   await p.close();
   console.log(width,"登记筛选与保存限制通过");
  }
 }finally{await b.close()}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
