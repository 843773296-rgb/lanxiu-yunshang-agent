/* 编排页 · 编辑器的保存与命令层(交互控件详细设计 V1.0 §10 · T13 T14 T20,外加撤销 / 只读),不起服务。
 *
 * 照 index.html 的顺序把 wf_graph.js → wf_canvas.js → app.js 跑进 vm,fetch 整个桩掉:
 *   · 草稿 PATCH 可以「挂住」—— 用来造「保存发出去之后用户又改了」(T13)
 *   · 可以回 500 / 409 —— 失败和冲突时本页修改不许丢、不许自动刷新(T14)
 * 拖拽、连线这些手势在 test_workflow_editor_browser.py 里用真浏览器验;这一份验的是**状态对不对**。
 */
"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm");
const 读 = (f) => fs.readFileSync(path.join(__dirname, "..", "..", "apps", "web", f), "utf8");
const src = ["wf_graph.js", "wf_canvas.js", "app.js"].map(读).join("\n;\n");

let 过 = 0; const 挂 = []; let 跑完了 = false;
// ⚠️ 某个保存永远等不到返回时,脚本到不了结尾,而 node 会在事件循环空了之后**以 0 退出** ——
// 「卡住了」和「全过了」在退出码上一模一样(咬合重放时逮到的)。没跑到结尾一律算失败
process.on("exit", (码) => { if (!跑完了 && 码 === 0) { console.log("\n❌ 没跑到结尾(有个等待永远没回来)—— 不算通过"); process.exitCode = 1; } });
function ck(名, 真, 补) {
  console.log(`  ${真 ? "✅" : "❌"} ${名}${真 || 补 === undefined ? "" : "  " + JSON.stringify(补).slice(0, 200)}`);
  if (真) 过++; else 挂.push(名);
}
function 造(id) {
  return { id, value: "", textContent: "", style: {}, dataset: {}, disabled: false, hidden: false, className: "", checked: false,
    classList: { add() {}, remove() {}, contains: () => false }, addEventListener() {}, removeEventListener() {},
    appendChild() {}, remove() {}, querySelectorAll: () => [], querySelector: () => null, focus() {}, blur() {}, click() {},
    setAttribute() {}, getAttribute: () => null, insertAdjacentHTML() {}, scrollIntoView() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 600, right: 800, bottom: 600 }),
    set innerHTML(v) { this._h = String(v); }, get innerHTML() { return this._h || ""; } };
}
const 池 = new Map();
const 取 = (sel) => { const k = String(sel); if (!池.has(k)) 池.set(k, 造(k)); return 池.get(k); };
let 请求们 = [], 草稿回 = 200, 挂住 = null, 弹层们 = [], 弹框 = [];
const 回 = (status, body) => Promise.resolve({ ok: status < 400, status, headers: { get: () => "application/json" },
  json: async () => body, text: async () => JSON.stringify(body) });
const ctx = {
  console, setTimeout, clearTimeout, Promise, JSON, Math, String, Number, Array, Object, Map, Set, Date, Error, Event: function () {},
  encodeURIComponent, decodeURIComponent, URLSearchParams, CSS: { escape: (s) => s }, innerWidth: 1440,
  document: { querySelector: 取, querySelectorAll: () => [], getElementById: (id) => (id === "mask" ? null : 取(id)),
    createElement: () => 造("new"), addEventListener() {}, removeEventListener() {}, activeElement: null,
    body: { classList: { add() {}, remove() {}, contains: () => false }, appendChild: (el) => 弹层们.push(String(el.innerHTML || "")) } },
  window: { addEventListener() {}, removeEventListener() {} }, location: { hash: "#/workflows" },
  localStorage: { getItem: (k) => ({ "aimc.user": "U002", "aimc.proj": "p" })[k] ?? null, setItem() {}, removeItem() {} },
  crypto: { randomUUID: () => "k" + Math.random() }, URL: { createObjectURL: () => "blob:x" }, Blob: function () {},
  alert: (m) => 弹框.push(String(m)), confirm: () => true, prompt: () => "x",
  requestAnimationFrame: (f) => setTimeout(f, 0),
  fetch: (u, o) => {
    const 方法 = (o && o.method) || "GET", 地址 = String(u);
    请求们.push({ 方法, 地址, 体: o && o.body ? JSON.parse(o.body) : null, 头: (o && o.headers) || {} });
    if (方法 === "GET" && 地址.includes("/versions/v_old"))
      return 回(200, { id: "v_old", 版本: "v1", 定义: { nodes: [{ id: "start", type: "start", config: {} }, { id: "end", type: "end", config: {} }],
        edges: [{ source: "start", target: "end", port: "success" }] }, 布局: { start: { x: 0, y: 0 }, end: { x: 200, y: 0 } }, 只读: true });
    if (方法 === "GET" && 地址.includes("/execution-runs?workflow_id="))
      return 回(200, { items: [{ id: "r9", 执行状态: "failed", 执行状态中文: "失败", 种类: "整条试运行", 请求人: "U002", 开始: new Date(Date.now() - 5 * 60000).toISOString() },
                                { id: "r8", 执行状态: "succeeded", 执行状态中文: "成功", 种类: "单独测一步", 请求人: "U003", 开始: new Date(Date.now() - 2 * 3600000).toISOString() }], total: 2 });
    if (方法 === "GET" && 地址.endsWith("/execution-runs/r9"))
      return 回(200, { id: "r9", 执行状态中文: "失败", 步骤: [{ 节点: "llm_1", 状态: "failed", 错误码: "RATE_LIMIT" }] });
    if (方法 === "PATCH" && 地址.includes("/draft")) {
      if (挂住) return new Promise((r) => { 挂住.放 = () => r(回(200, { revision: 挂住.rev })); });
      if (草稿回 !== 200) return 回(草稿回, { code: 草稿回 === 409 ? "REVISION_CONFLICT" : "BOOM", message: "桩", advice: "桩" });
      return 回(200, { revision: (请求们.filter((x) => x.方法 === "PATCH").length) + 10 });
    }
    return 回(200, {});
  },
};
ctx.globalThis = ctx; ctx.window = Object.assign(ctx.window, ctx); ctx.addEventListener = () => {};
vm.createContext(ctx);
try { vm.runInContext(src, ctx); } catch (e) { /* 加载路径里碰到桩没覆盖的 DOM 不要紧 */ }
const 跑 = (code) => vm.runInContext(code, ctx);

ck("三份脚本加载后,命令层和保存都挂出来了", 跑("typeof 改图 === 'function' && typeof 做_存草稿 === 'function' && typeof 图逻辑 === 'object'"));

function 新图态() {
  跑(`我的角色 = "editor";`);     // 桩里没走登录那一步;只读那条下面单独验
  跑(`图态 = { wid: "wf_t", 名称: "t", 页签: "概览", 视图: "步骤", revision: 7, 脏: false, 编辑序号: 0, 保存态: "已保存",
    定义: { nodes: [{ id: "start", type: "start", config: {} }, { id: "llm_1", type: "llm", name: "整理", config: {} },
                    { id: "end", type: "end", config: {} }],
            edges: [{ source: "start", target: "llm_1", port: "success" }, { source: "llm_1", target: "end", port: "success" }] },
    布局: { start: { x: 0, y: 0 }, llm_1: { x: 200, y: 0 }, end: { x: 400, y: 0 } },
    节点库: [{ 名: "llm", 端口: ["success", "error"], 可用: true }, { 名: "start", 端口: ["success"] }, { 名: "end", 端口: [] }],
    资源: { 模型: [], 处理要求: [], 工具: [], 角色: [] }, 报告: null, 版本们: [] };`);
}

(async () => {
  新图态();
  跑(`图态.定义.nodes.push({id:"round",type:"loop",config:{}});
      节点("llm_1").container="round";
      图态.定义.edges=[{source:"round",target:"llm_1",port:"loop_body"}]`);
  const 入前=跑("图逻辑.快照(图态.定义,图态.布局)");
  跑('加节点("llm",{在后:"round",口:{port:"loop_body"}})');
  ck("在入口插入写稿步骤，同一组保留后续步骤",跑('节点("llm_2")?.container==="round" && 图态.定义.edges.length===2'));
  跑("撤销()");
  ck("插入后一次撤销恢复整图与布局",跑("图逻辑.快照(图态.定义,图态.布局)")===入前);
  跑("重做()");
  ck("重做恢复组内引用",跑('节点("llm_2")?.container==="round"'));
  跑('加节点("llm",{在后:"llm_1",口:{port:"success"}})');
  ck("未连接的出口加一步也进入分组",跑('节点("llm_3")?.container==="round"'));
  新图态();
  跑(`图态.定义.nodes.push({id:"grp",type:"loop",config:{}},{id:"judge",type:"human",name:"人审<1>",container:"grp",config:{}});
      图态.定义.edges=[]; 图态.布局.judge={x:22,y:44};`);
  const 删前=跑("图逻辑.快照(图态.定义,图态.布局)");
  跑('弹_删除(["grp"])');
  ck("未选人审步骤先显示完整影响入口并转义名称",跑('!!节点("grp")') && 弹层们.at(-1)?.includes('dl-group') && 弹层们.at(-1)?.includes("人审&lt;1&gt;"));
  取("#dl-group").onclick?.();
  ck("查看整组影响不直接删除，提醒人审并禁止桥接",跑('!!节点("grp")') && 弹层们.at(-1)?.includes("人工核对") && !弹层们.at(-1)?.includes("dl-br"));
  取("#dl-no").onclick?.();
  ck("取消后原图不变",跑("图逻辑.快照(图态.定义,图态.布局)")===删前);
  跑('弹_删除(["grp","judge"])');
  取("#dl-ok").onclick?.();
  ck("明确整组删除也清除成员布局",跑('!节点("grp")&&!节点("judge")&&!图态.布局.judge'));
  跑("撤销()");
  ck("一次撤销恢复成员与布局",跑("图逻辑.快照(图态.定义,图态.布局)")===删前);
  跑('弹_删除(["judge"])');
  ck("单独删除无连线的人审也要确认",跑('!!节点("judge")') && 弹层们.at(-1)?.includes("dl-ok"));
  跑('if(节点("grp")) 节点("grp").name="更新分组"');
  取("#dl-ok").onclick?.();
  ck("草稿已变化，旧确认失效",跑('!!节点("judge")'));
  跑("重做()");
  ck("重做整组删除",跑('!节点("grp")&&!节点("judge")'));
  新图态();
  跑(`节点("end").config={bindings:{稿:{source:"node",node_id:"llm_1",pointer:"/text"}}};
     弹_删除(["llm_1"])`);
  取("#dl-ok").onclick();
  跑('加节点("llm")');
  ck("删除写稿再新建，不替换旧稿来源",跑('!!节点("llm_2") && 图逻辑.失效引用(图态.定义).length===1'));
  跑("撤销();撤销()");
  ck("撤销两步后重新指向原稿",跑('!!节点("llm_1") && !图逻辑.失效引用(图态.定义).length'));
  新图态();
  const 旧选择=跑("选节点");
  跑('选节点 = ()=>{};图态.定义.nodes.push({id:"grp",type:"foreach",config:{}});节点("llm_1").container="grp";复制选中(["llm_1"]);图逻辑.删节点(图态.定义,图态.布局,["grp","llm_1"]);粘贴()');
  ck("原组已删，保留剪贴板和偏移，不产生脏更改",跑('!图态.脏 && 画态().粘贴次===0 && 画态().剪贴板.节点们.length===1'));
  let 只读异常=false;
  try{跑('我的角色="viewer";粘贴()')}catch{只读异常=true}
  ctx.选节点=旧选择;
  ck("只读粘贴安全退出",!只读异常 && 跑('!图态.脏 && !节点("llm_1")'));
  const 原盯运行 = 跑("盯运行"), 原盯单测 = 跑("盯单测");
  跑("盯运行=async()=>{};盯单测=async()=>{}");
  // 异步保存属于发起时的流程。切换草稿或继续修改均不得把旧动作发到错误版本。
  for (const [名,动作] of [["校验","做_校验()"],["冻结","做_冻结('测试说明')"],["试跑","做_试运行({})"],["单测","做_单测('llm_1')"]]) {
    for (const kind of ["切流程","切项目","切账号","编辑"]) {
      新图态();
      跑('图态.脏=true;图态.编辑序号=1;项目="p";我="U002"');
      请求们=[];挂住={rev:8};
      const action=跑(动作);
      if(kind==="切流程"){新图态();跑('图态.wid="wf_next"')}
      if(kind==="切项目") 跑('项目="p2"');
      if(kind==="切账号") 跑('我="U003"');
      if(kind==="编辑") 跑('节点("llm_1").name="更新内容";图态.编辑序号++;图态.脏=true');
      挂住.放();挂住=null;
      await action.catch(()=>{});
      ck(名+" · 保存中"+kind+"，不执行过期动作",请求们.filter(x=>x.方法!=="GET").length===1 && 请求们[0].方法==="PATCH" &&
         (kind!=="编辑"||跑("图态.脏")) && (kind!=="切流程"||跑('图态.revision===7&&!图态.最近测试&&!图态.报告')),请求们.map(x=>x.地址));
    }
  }
  跑('项目="p";我="U002"');
  新图态(); 请求们=[];挂住={rev:8};
  跑("图态.脏=true");
  const oldSave=跑("做_存草稿()"), queued=跑("做_存草稿()");
  新图态(); 跑('图态.wid="wf_next";图态.脏=true');
  挂住.放(); 挂住=null;
  await Promise.all([oldSave,queued]);
  ck("保存排队不向新草稿发 PATCH",请求们.length===1 && 跑("图态.脏 && 图态.revision===7"));
  请求们=[];
  ctx.盯运行=原盯运行;ctx.盯单测=原盯单测;

  新图态();请求们=[];
  const 原定时=ctx.setTimeout;
  let 自存回调;
  ctx.setTimeout=(fn,ms)=>{if(ms===1500){自存回调=fn;return 0}return 原定时(fn,ms)};
  跑('图态.脏=true;自动保存排队()');
  ctx.setTimeout=原定时;
  新图态();跑('图态.wid="later";图态.脏=true');
  if(自存回调)自存回调();
  await Promise.resolve();
  ck("旧流程自动保存不写入后来打开的草稿",!!自存回调 && !请求们.some(x=>x.方法==="PATCH"));
  新图态(); 请求们=[]; 挂住={rev:8};
  跑('图态.脏=true; _放行一次=false; _上个地址="#/workflow/wf_t/搭建"; location.hash="#/workflows"; 离开拦截()');
  const leaving=取("#lv-save").onclick();
  跑('图态.编辑序号++;图态.脏=true;节点("llm_1").name="最后输入"');
  挂住.放();挂住=null;await leaving;
  ck("保存并离开期间又有输入，保持在原页",跑('图态.脏 && location.hash==="#/workflow/wf_t/搭建"'));
  跑('location.hash="#/workflows";_放行一次=false'); 请求们=[];
  console.log("\n▸ 命令层:改图记撤销、标未保存;撤销 / 重做回到完整状态");
  新图态();
  跑(`改图("改名称", () => { 节点("llm_1").name = "整理问题"; })`);
  ck("改了 → 标未保存、记一条历史", 跑("图态.脏 && 图态.保存态 === '未保存' && 历史().条数() === 1"));
  跑(`改图("什么都没改", () => {})`);
  ck("什么都没改 → 不记历史", 跑("历史().条数() === 1"));
  跑(`改图("校验没过", () => { 节点("llm_1").name = "坏的"; return false; })`);
  ck("fn 返回 false → 回到改之前(不留半次修改)", 跑("节点('llm_1').name === '整理问题' && 历史().条数() === 1"));
  try { 跑(`改图("抛错", () => { 节点("llm_1").name = "半截"; throw new Error("x"); })`); } catch (e) { /* 预期 */ }
  ck("fn 抛错 → 也回到改之前", 跑("节点('llm_1').name === '整理问题'"));
  跑("撤销()");
  ck("撤销 → 名称回到原来", 跑("节点('llm_1').name === '整理'"));
  跑("重做()");
  ck("重做 → 又回来", 跑("节点('llm_1').name === '整理问题'"));

  console.log("\n▸ 删除步骤:默认不桥接;无影响的直接删 + 可撤销(W28)");
  新图态();
  跑(`弹_删除(["llm_1"])`);
  ck("有连线的步骤 → 先弹影响,不直接删", 跑("!!节点('llm_1')") && 弹层们.some((h) => h.includes("2</b> 条连线")), 弹层们.slice(-1));
  跑(`关弹层(); 图逻辑.删节点(图态.定义, 图态.布局, ["llm_1"]); `);
  ck("默认删除 → 开始 和 结束 之间没有被自动接上", 跑("!图态.定义.edges.some((e) => e.source === 'start' && e.target === 'end')"));
  新图态();
  跑(`图态.定义.nodes.push({ id: "llm_9", type: "llm", config: {} }); 弹_删除(["llm_9"])`);
  ck("没有连线、没人引用的步骤 → 直接删,不弹确认,能撤销", 跑("!节点('llm_9') && 历史().能撤()"));
  跑("撤销()");
  ck("撤销 → 它回来了", 跑("!!节点('llm_9')"));

  console.log("\n▸ T13 保存中继续编辑:旧响应不覆盖新内容");
  新图态();
  跑(`改图("改名称", () => { 节点("llm_1").name = "第一版"; })`);
  挂住 = { rev: 8 };
  const p = 跑("做_存草稿()");
  ck("保存发出 → 状态「保存中」", 跑("图态.保存态 === '保存中'"));
  const 发的 = 请求们.filter((r) => r.方法 === "PATCH").pop();
  ck("发出去的是发起那一刻的快照(If-Match 带着当时的 revision)", 发的.体.定义.nodes[1].name === "第一版" && 发的.头["If-Match"] === "7");
  跑(`改图("又改", () => { 节点("llm_1").name = "第二版"; })`);
  const p2 = 跑("做_存草稿()");
  ck("保存中再点保存 → 不并发发第二个 PATCH", 请求们.filter((r) => r.方法 === "PATCH").length === 1);
  挂住.放(); 挂住 = null;
  ck("第一个保存成功", await p === true);
  await p2;
  const 两次 = 请求们.filter((r) => r.方法 === "PATCH");
  ck("第一个回来后,才接着存第二版(串行),而且带的是新 revision",
     两次.length === 2 && 两次[1].体.定义.nodes[1].name === "第二版" && 两次[1].头["If-Match"] === "8", 两次.map((x) => x.头["If-Match"]));
  ck("第二版也存上了 → 已保存", 跑("!图态.脏 && 图态.保存态 === '已保存'"));
  新图态();
  跑(`改图("改名称", () => { 节点("llm_1").name = "A"; })`);
  挂住 = { rev: 8 };
  const p3 = 跑("做_存草稿()");
  跑(`改图("保存中又改", () => { 节点("llm_1").name = "B"; })`);
  挂住.放(); 挂住 = null; await p3;
  ck("保存期间又改了 → 成功回来后仍标「有未保存的修改」(不被成功响应盖掉)", 跑("图态.脏 && 图态.保存态 === '未保存' && 节点('llm_1').name === 'B'"));

  console.log("\n▸ T14 保存失败 / 冲突:本页修改保留,不自动刷新,不冒充已保存");
  for (const 码 of [500, 409]) {
    新图态(); 草稿回 = 码; 弹层们 = []; 弹框 = [];
    跑(`改图("改名称", () => { 节点("llm_1").name = "未存的"; })`);
    const 前 = 请求们.length;
    const r = await 跑("做_存草稿()");
    ck(`${码}:保存返回 false`, r === false);
    ck(`${码}:本页修改还在、仍标未保存`, 跑("节点('llm_1').name === '未存的' && 图态.脏"));
    ck(`${码}:没有自动重新拉详情`, !请求们.slice(前).some((x) => x.方法 === "GET"));
    ck(`${码}:状态写成${码 === 409 ? "冲突" : "失败"},不是已保存`, 跑(`图态.保存态 === '${码 === 409 ? "冲突" : "失败"}'`));
  }
  ck("409 → 弹「查看差异 / 保留本地副本 / 重新载入」,没有强制覆盖", 弹层们.some((h) => h.includes("查看差异") && h.includes("保留本地副本") && h.includes("重新载入"))
     && !弹层们.some((h) => h.includes("强制")));
  草稿回 = 200;

  console.log("\n▸ 检查报告过期 / 只读");
  新图态();
  跑(`图态.报告 = { 问题: [] }; 图态.报告定义 = JSON.stringify(图态.定义);`);
  ck("刚检查完 → 不过期", !跑("检查过期()"));
  跑(`改图("挪位置", () => { 图态.布局.llm_1 = { x: 999, y: 0 }; })`);
  ck("只挪位置 → 检查报告不过期(布局不进逻辑)", !跑("检查过期()"));
  跑(`改图("改连线", () => { 图逻辑.删边(图态.定义, "llm_1|success||end"); })`);
  ck("改了连线 → 「配置已修改,需重新检查」", 跑("检查过期()"));
  跑("撤销()");
  ck("撤销回到检查时的图 → 又不过期了(按内容判,不按「改过没有」)", !跑("检查过期()"));
  跑(`我的角色 = "viewer"`);
  const 前名 = 跑("节点('llm_1').name");
  ck("只读角色 → 改图被拒,定义不动", 跑(`改图("x", () => { 节点("llm_1").name = "改了"; }) === false`) && 跑("节点('llm_1').name") === 前名);
  跑(`我的角色 = "editor"`);

  console.log("\n▸ 资源选择器 / 换业务动作(§8.1 W22 W24 T18)");
  新图态();
  跑(`图态.资源.工具 = [
    { 版本id: "tv_a", 名: "建跟进", 读写: "写入", 版本: 1, 入参: { properties: { 客户: { type: "string" }, 内容: { type: "string" }, 时间: { type: "string" } }, required: ["客户"] } },
    { 版本id: "tv_b", 名: "建跟进2", 读写: "写入", 版本: 2, 入参: { properties: { 客户: { type: "string" }, 时间: { type: "number" }, 渠道: { type: "string" } }, required: ["客户", "渠道"] } }];
    图态.定义.nodes.push({ id: "tool_1", type: "tool", name: "建跟进", config: { tool_version_id: "tv_a",
      bindings: { 客户: { source: "input", pointer: "/客户" }, 内容: { source: "constant", value: "x" }, 时间: { source: "constant", value: "1" } } } });`);
  const 差 = 跑(`入参差异(工具资源("tv_a").入参, 工具资源("tv_b").入参)`);
  ck("换版本前算出真实差异:新增必填 1(渠道)、移除 1(内容)、类型变化 1(时间)",
     差.新增必填.join() === "渠道" && 差.移除.join() === "内容" && 差.类型变化.join() === "时间", 差);
  弹层们 = [];
  跑(`换业务动作(节点("tool_1"), "tv_b")`);
  ck("换业务动作 → 先弹差异,没确认之前定义不动", 跑("节点('tool_1').config.tool_version_id === 'tv_a'") && 弹层们.some((h) => h.includes("新增必填 <b>1</b>")), 弹层们.slice(-1));
  跑(`document.querySelector("#tw-ok").onclick()`);
  ck("确认 → 换成新版本;同名兼容的绑定保留(客户),新的不要的去掉(内容)",
     跑("节点('tool_1').config.tool_version_id === 'tv_b' && !!节点('tool_1').config.bindings.客户 && !节点('tool_1').config.bindings.内容"));
  ck("类型变了的(时间)绑定保留并标待核对,不悄悄转字符串", 跑("!!节点('tool_1').config.bindings.时间 && (图态.待核对.tool_1 || []).includes('时间')"));
  跑("撤销()");
  ck("撤销一次 → 回到旧版本和原来的三项绑定", 跑("节点('tool_1').config.tool_version_id === 'tv_a' && !!节点('tool_1').config.bindings.内容"));
  跑("控件表 = []");
  const 失败 = 跑(`图态.资源.拉取失败 = true; 资源选择器("业务动作", "tv_a", [], () => {}, "空")`);
  ck("T18 列表拉取失败 → 保留当前选择 + 重试,不说「不存在」", 失败.includes("已保留当前选择") && 失败.includes("重试") && 失败.includes("不是「原来那个不存在了」"), 失败.slice(0, 120));
  跑("图态.资源.拉取失败 = false");
  const 历史版 = 跑(`资源选择器("业务动作", "tv_old", [{ id: "tv_b", 名: "建跟进2", 版: "v2", 说: "", 标: "写入" }], () => {}, "空")`);
  ck("T18 当前选的是历史版本 / 已停用(不在列表里)→ 原值保留并说明", 历史版.includes("不在可选列表里") && 历史版.includes("原值保留"), 历史版.slice(0, 160));
  const 空 = 跑(`资源选择器("模型", "", [], () => {}, "这个项目还没有可用的模型")`);
  ck("T18 空列表 → 说清为什么空、去哪补", 空.includes("还没有可用的模型"));
  const 契 = 跑(`图态.选中 = "tool_1"; 控件表 = []; 绑定编辑(节点("tool_1"), "bindings", 工具资源("tv_a").入参)`);
  ck("业务动作的参数行按它的契约生成:必填的不给删除,只能移除来源(W24)", 契.includes("必填参数不能删") && 契.includes("移除来源"));

  console.log("\n▸ T20 冻结版本只读 + 复制为草稿");
  新图态(); 弹层们 = [];
  const 前PATCH = 请求们.filter((r) => r.方法 === "PATCH").length;
  await 跑(`看冻结版本("v_old")`);
  const 看 = 跑(`document.querySelector("#vview").innerHTML`);
  ck("只读查看:写着「冻结版本不可原地编辑」,只有「复制为草稿」一个改动入口", 看.includes("不可原地编辑") && 看.includes("复制为草稿") && !看.includes("data-k="), 看.slice(0, 120));
  ck("只读查看本身不改草稿", 跑("节点('llm_1') !== undefined && !图态.脏"));
  跑(`document.querySelector("#vv-copy").onclick()`);
  ck("点「复制为草稿」→ 先确认(说明会替换当前草稿、冻结版本不受影响)", 弹层们.some((h) => h.includes("冻结的") && h.includes("不受影响")));
  跑(`document.querySelector("#vc-ok").onclick()`);
  ck("确认后草稿换成那一版(本地、未保存),没有自动发保存", 跑("!节点('llm_1') && 图态.定义.nodes.length === 2 && 图态.脏")
     && 请求们.filter((r) => r.方法 === "PATCH").length === 前PATCH);
  跑("撤销()");
  ck("撤销一次 → 回到复制之前的草稿", 跑("!!节点('llm_1')"));

  console.log("\n▸ T20 运行结果固定到发起时的定义");
  新图态();
  跑(`图态.最近测试 = "r1"; 图态.最近测试定义 = JSON.stringify(图态.定义);`);
  ck("没改过 → 不算旧版本结果", 跑("图态.最近测试定义 === JSON.stringify(图态.定义)"));
  跑(`改图("改", () => { 节点("llm_1").name = "新"; })`);
  ck("改了图 → 这份运行结果是修改前版本的(页面会标出来)", 跑("图态.最近测试定义 !== JSON.stringify(图态.定义)"));

  console.log("\n▸ 快捷键 + 画布右键菜单(11-15,工作流一期第五件;照 Dify)");
  新图态();
  const 键 = (k, 补 = {}) => 跑(`画布按键(${JSON.stringify({ key: k, code: 补.code || "", ctrlKey: !!补.ctrl, metaKey: false, shiftKey: !!补.shift, altKey: !!补.alt })}
    && Object.assign(${JSON.stringify({ key: k, code: 补.code || "", ctrlKey: !!补.ctrl, metaKey: false, shiftKey: !!补.shift, altKey: !!补.alt })},
      { target: { closest: () => null, tagName: "DIV" }, preventDefault() {}, isComposing: false }))`);
  // 画画的那几步碰的是真 DOM(缩放下拉的 options 之类),桩里没有 —— 这一节验的是「按了键做了哪件事」,画面交给真浏览器那份
  跑(`画_视口 = () => {}; 画_节点 = () => {}; 画_线 = () => {}; 画_面板 = () => {}; 画_状态栏 = () => {}; 画_小地图 = () => {}; 定位到 = () => {};`);
  跑(`画态().选 = new Set(["llm_1"]);`);
  键("d", { ctrl: true });
  ck("Ctrl+D → 选中那一步复制一份(多一步、能撤销)", 跑("图态.定义.nodes.length === 4 && 历史().能撤()"), 跑("图态.定义.nodes.map((n) => n.id)"));
  弹层们 = [];
  键("o", { ctrl: true });
  ck("Ctrl+O → 弹出「整理布局」确认(只改位置)", 弹层们.some((h) => h.includes("整理布局") && h.includes("只改位置")), 弹层们.slice(-1));
  键("!", { shift: true, code: "Digit1" });
  ck("Shift+1 → 缩放到 100%(按 e.code 认,不认 e.key)", Math.abs(跑("视口().z") - 1) < 1e-9, 跑("视口().z"));
  键("%", { shift: true, code: "Digit5" });
  ck("Shift+5 → 50%", Math.abs(跑("视口().z") - 0.5) < 1e-9, 跑("视口().z"));
  键("=", { ctrl: true });
  ck("Ctrl+= → 放大一档", 跑("视口().z") > 0.5, 跑("视口().z"));
  let 点了 = 0; 跑(`document.querySelector("#trun").click = () => { globalThis.__点了 = (globalThis.__点了 || 0) + 1; }`);
  键("®", { alt: true, code: "KeyR" });
  点了 = 跑("globalThis.__点了 || 0");
  ck("Alt+R → 点了「试运行」(按 e.code,Mac 上 Alt+R 打出来是 ®)", 点了 === 1, 点了);
  弹层们 = [];
  跑(`画态().剪贴板 = null; 画布菜单(10, 10)`);
  const 菜 = 弹层们.slice(-1)[0] || "";
  ck("空白处右键菜单:添加步骤 / 整理布局 / 适应画布 / 试运行都在;剪贴板空时不摆「粘贴」", /添加步骤/.test(菜) && /整理布局/.test(菜) && /适应画布/.test(菜)
     && /试运行/.test(菜) && !/粘贴/.test(菜), 菜);

  console.log("\n▸ 注释:右键「添加注释」、能撤销、画在画布上(11-15)");
  新图态();
  跑(`画_视口 = () => {}; 画_线 = () => {}; 画_面板 = () => {}; 画_状态栏 = () => {}; 画_小地图 = () => {}; 定位到 = () => {};`);
  弹层们 = [];
  跑(`画布菜单(10, 10)`);
  ck("空白处右键菜单里有「添加注释」", /添加注释/.test(弹层们.slice(-1)[0] || ""));
  const nid = 跑(`加注释在(100, 100)`);
  ck("加了一条注释(在布局里、带作者),记一条可撤销的修改", 跑(`!!(图态.布局.$注释 || {})["${nid}"] && 图态.布局.$注释["${nid}"].作者 === "U002" && 历史().能撤()`), nid);
  ck("画布上画出来了(带文字框、作者)", /data-notet/.test(跑(`注释们HTML(true)`)) && /U002/.test(跑(`注释们HTML(true)`)));
  ck("只读时不给换色 / 删除 / 格式按钮,也没有文字框(只看排好版的)", !/data-notex/.test(跑(`注释们HTML(false)`)) && !/data-notef/.test(跑(`注释们HTML(false)`))
     && !/data-notet/.test(跑(`注释们HTML(false)`)) && /data-notev/.test(跑(`注释们HTML(false)`)));
  ck("能改时有五个格式按钮(粗 / 斜 / 删 / 链接 / 列表)", (跑(`注释们HTML(true)`).match(/data-notef=/g) || []).length === 5);
  跑("撤销()");
  ck("撤销 → 注释没了", 跑(`!(图态.布局.$注释 || {})["${nid}"]`));

  console.log("\n▸ 导出图片(SVG,11-15)");
  新图态();
  跑(`节点("llm_1").name = "整理 <A&B>"; 图态.布局.$注释 = { note_1: { x: 10, y: 200, w: 240, h: 88, 文: "先人工核对", 色: "蓝", 作者: "U002" } };`);
  const 图 = 跑("画布SVG()");
  ck("导出:是一张 svg,三步都画了框,两条线都画了", /^<svg /.test(图) && (图.match(/<rect [^>]*stroke="#D0D5DD"/g) || []).length === 3
     && (图.match(/<path /g) || []).length === 2, 图.slice(0, 200));
  ck("导出:步骤名里的 < & 被转义(不会把图弄坏),注释和它的文字也画了", 图.includes("整理 &lt;A&amp;B&gt;") && !图.includes("<A&B>") && 图.includes("先人工核对") && 图.includes("#D1E9FF"));
  ck("导出:不带内部编号(llm_1 不出现在图里)", !图.includes("llm_1"));
  跑(`画布菜单(10, 10)`);
  ck("空白处右键菜单里有「导出图片」", /导出图片/.test(弹层们.slice(-1)[0] || ""));

  console.log("\n▸ 运行历史 + 只读回放(11-15,工作流一期第五件;照 Dify 顶栏的时钟)");
  const 现 = Date.parse("2026-11-15T22:00:00Z");
  ck("多久前:30 秒 → 刚刚 / 5 分钟 / 2 小时 / 3 天", 跑(`多久前("2026-11-15T21:59:30Z", ${现})`) === "刚刚" && 跑(`多久前("2026-11-15T21:55:00Z", ${现})`) === "5 分钟前"
     && 跑(`多久前("2026-11-15T20:00:00Z", ${现})`) === "2 小时前" && 跑(`多久前("2026-11-12T22:00:00Z", ${现})`) === "3 天前");
  新图态(); 弹层们 = [];
  await 跑(`弹_运行历史(null)`);
  const 历 = 弹层们.slice(-1)[0] || "";
  ck("弹层列出两次运行:第 2 次(最新)在前,带种类、谁跑的、多久前", /第 2 次 · 整条试运行/.test(历) && /第 1 次 · 单独测一步/.test(历) && /5 分钟前/.test(历) && /U003/.test(历), 历);
  await 跑(`回放运行("r9", 2)`);
  ck("回放:画布上那一步标成失败(用的是运行详情里的步骤)", 跑("图态.运行态.llm_1 && 图态.运行态.llm_1.状态 === 'failed'"));
  ck("回放时只读:改图被拒、草稿没动", 跑(`!能改图() && 改图("回放时改", () => { 节点("llm_1").name = "不该改"; }) === false && 节点("llm_1").name === "整理"`));
  跑("退出回放()");
  ck("返回编辑模式:能改了,画布上的回放状态清掉", 跑("能改图() && !图态.回放 && !Object.keys(图态.运行态).length"));
  跑(`改图("改", () => { 节点("llm_1").name = "未存"; })`);
  await 跑(`回放运行("r9", 2)`);
  ck("有没保存的修改 → 不进回放(不然回放时只读、修改悬着)", 跑("!图态.回放"));

  跑完了 = true;
  console.log(`\n${挂.length ? "❌" : "✅"} 编辑器保存与命令层 ${过} 条过${挂.length ? `,挂 ${挂.length} 条:${挂.join(" / ")}` : ""}`);
  process.exit(挂.length ? 1 : 0);
})();
