/* Workflow 编辑器 · 图操作逻辑层(交互控件详细设计 V1.0 §12「所有入口统一走图编辑命令层」)
 *
 * 这一层**不碰页面**:连线合不合法、删一步会影响什么、撤销恢复、复制粘贴、整理布局、变量从哪条路来 ——
 * 鼠标拖线、右侧「下一步」下拉、快捷键、右键菜单都调这里。**同一件事只有一份判断**:
 * 鼠标删线和下拉改去向各写一套的话,总有一套判松,而判松的那套看起来完全正常。
 *
 * 规则对齐服务端校验器(services/api/app/runtime/validator.py),**不另立一套**:
 *   · 不许有环(循环用有界循环 / 列表迭代容器表达)· 每个出口只接一个去向 · 开始节点没有进线 · 结束节点没有出线
 *   · 连线不能跨作用域(容器子图只能从容器进出)
 * 前端这层只是**及时反馈**;服务端「检查配置」才是最终依据(§12)。
 *
 * 连线没有 id(DSL 没有 edge id)。编辑层用「起点|出口|分支|终点」当身份 —— 同一个出口只接一个去向,
 * 所以它唯一;它只活在编辑层,**不写进定义**,不往运行器发新字段(§12)。
 */
(function (根) {
  "use strict";
  const 逻 = {};
  const 深拷 = (x) => JSON.parse(JSON.stringify(x));

  // ── 身份 ─────────────────────────────────────────────────────────
  逻.边键 = (e) => `${e.source}|${e.port}|${e.branch_key == null ? "" : e.branch_key}|${e.target}`;
  逻.同口 = (e, o) => e.port === o.port && (e.branch_key || null) === (o.branch_key || null);
  逻.找边 = (定义, 键) => (定义.edges || []).find((e) => 逻.边键(e) === 键) || null;
  逻.节点 = (定义, id) => (定义.nodes || []).find((n) => n.id === id) || null;

  /* 这一步从哪几个口出去。元(type) 给节点库那一行({端口:[...]}) */
  逻.出口们 = function (n, 元) {
    if (!n || n.type === "end") return [];
    if (n.type === "condition") {
      return [...((n.config || {}).branches || []).map((b) => ({ port: "branch", branch_key: b.key, 名: 逻.分支名(b.key) })),
              { port: "branch", branch_key: "else", 名: "都不满足" }];
    }
    if (n.type === "classifier") {   // 10-27 问题分类器:每个类别一个出口,类别名就是出口名
      return [...((n.config || {}).classes || []).map((c) => ({ port: "branch", branch_key: c.key, 名: c.key || "(没起名)" })),
              { port: "error", branch_key: null, 名: "失败时" }];
    }
    if (n.type === "loop") {   // 10-27 有界循环:进循环体 / 循环结束后 / 失败时
      return [{ port: "loop_body", branch_key: null, 名: "进循环体" }, { port: "loop_exit", branch_key: null, 名: "循环结束后" },
              { port: "error", branch_key: null, 名: "失败时" }];
    }
    if (n.type === "foreach") {   // 11-12 列表迭代:每一项做 / 全部做完后 / 失败时(端口和有界循环同一套)
      return [{ port: "loop_body", branch_key: null, 名: "每一项做" }, { port: "loop_exit", branch_key: null, 名: "全部做完后" },
              { port: "error", branch_key: null, 名: "失败时" }];
    }
    if (n.type === "human" && ((n.config || {}).actions || []).some((a) => a && a.id)) {   // 11-20 四期 4-1:配了按钮 → 每个按钮一个出口
      return [...((n.config || {}).actions || []).filter((a) => a && a.id).map((a) => ({ port: "branch", branch_key: a.id, 名: a.文字 || a.id })),
              { port: "timeout", branch_key: null, 名: "超时" }, { port: "error", branch_key: null, 名: "失败时" }];
    }
    if (n.type === "human") {   // 11-21 用户拍(照 Dify):人工介入多一个「超时」出口 —— 到期没人处理接了线就走它,没接这次运行照旧失败
      return [{ port: "success", branch_key: null, 名: "完成后" }, { port: "timeout", branch_key: null, 名: "超时" }, { port: "error", branch_key: null, 名: "失败时" }];
    }
    if (n.type === "parallel") {   // 11-16 并行与汇总:每条支路一个出口(支路名就是出口名)/ 全部做完后 / 失败时
      return [...((n.config || {}).branches || []).filter((b) => b && b.key).map((b) => ({ port: "parallel", branch_key: b.key, 名: `支路 · ${b.key}` })),
              { port: "success", branch_key: null, 名: "全部做完后" }, { port: "error", branch_key: null, 名: "失败时" }];
    }
    const 口 = [{ port: "success", branch_key: null, 名: "完成后" }];
    if (((元(n.type) || {})["端口"] || []).includes("error")) 口.push({ port: "error", branch_key: null, 名: "失败时" });
    return 口;
  };
  /* 分支名给人看(10-26 改版):approve / same 这类内部键换成业务话;认不出的照原样带引号,不猜 */
  const 分支中文 = { approve: "通过了", reject: "退回了", same: "数据没变", changed: "数据变了", yes: "是", no: "否" };
  逻.分支名 = function (k) { return k === "else" ? "都不满足" : 分支中文[k] ? `${分支中文[k]}` : `满足「${k}」`; };
  逻.口名 = function (e) {
    if (e.port === "branch") return 逻.分支名(e.branch_key);
    if (e.port === "parallel") return `支路 · ${e.branch_key || "(没起名)"}`;
    return { error: "失败时", timeout: "超时", loop_body: "进循环体", loop_exit: "循环结束后" }[e.port] || "完成后";
  };

  // ── 走图 ─────────────────────────────────────────────────────────
  function 后继表(定义, 忽略键) {
    const 表 = new Map();
    (定义.edges || []).forEach((e) => {
      if (忽略键 && 逻.边键(e) === 忽略键) return;
      if (!表.has(e.source)) 表.set(e.source, []);
      表.get(e.source).push(e.target);
    });
    return 表;
  }
  /* 从 a 走得到 b 吗 */
  function 走得到(表, a, b) {
    const 见 = new Set([a]), 栈 = [a];
    while (栈.length) {
      const x = 栈.pop();
      if (x === b) return true;
      (表.get(x) || []).forEach((y) => { if (!见.has(y)) { 见.add(y); 栈.push(y); } });
    }
    return false;
  }

  /* 连一条 源 --口--> 目标,合不合法。→ {可以, 为什么, 替换(被换掉的那条线,或 null)}
   * 忽略键:重连时把原来那条线当成不存在再判(不然「换目标」会被它自己挡住)。 */
  逻.连接校验 = function (定义, 源id, 口, 目标id, 元, 忽略键 = null) {
    const a = 逻.节点(定义, 源id), b = 逻.节点(定义, 目标id);
    const 不 = (为什么) => ({ 可以: false, 为什么, 替换: null });
    if (!a || !b) return 不("这一步已经不在图里了");
    if (源id === 目标id) return 不("不能连到自己");
    if (b.type === "start") return 不("「开始」没有进线 —— 流程只能从它出发");
    if (a.type === "end") return 不("「结束」没有出线");
    const 口们 = 逻.出口们(a, 元);
    if (!口们.some((o) => 逻.同口(o, 口))) return 不(`「${a.name || a.type}」没有「${逻.口名(口)}」这个出口`);
    if (["loop", "foreach", "parallel"].includes(a.type)) {
      const 进组 = 口.port === "loop_body" || 口.port === "parallel";
      if (进组 && b.container !== a.id) return 不("进入分组的出口必须连到本组内的步骤");
      if (!进组 && b.container === a.id) return 不("完成或失败出口必须连到分组外的步骤");
    }
    if ((a.container || null) !== (b.container || null) && b.container !== a.id && a.container !== b.id)
      return 不("跨了作用域 —— 循环 / 迭代里的步骤只能从容器节点进出");
    const 已有 = (定义.edges || []).filter((e) => 逻.边键(e) !== 忽略键 && e.source === 源id && 逻.同口(e, 口));
    if (已有.some((e) => e.target === 目标id)) return 不("这两步已经这样连着了");
    // 环:新线 a→b 之后,从 b 走得回 a 就成环。把这个出口原来那条线去掉再判(它会被替换掉)
    const 表 = 后继表({ edges: (定义.edges || []).filter((e) => !已有.includes(e)) }, 忽略键);
    if (走得到(表, 目标id, 源id))
      return 不("这条连接会形成当前不支持的循环 —— 循环要用「有界循环」或「列表迭代」步骤表达");
    return { 可以: true, 为什么: "", 替换: 已有[0] || null };
  };

  /* 真的连上。单目标出口:**原子替换**(先删原来那条,再加新的;不留两条线假装同时执行 §6.2) */
  逻.连 = function (定义, 源id, 口, 目标id) {
    定义.edges = (定义.edges || []).filter((e) => !(e.source === 源id && 逻.同口(e, 口)));
    const e = { source: 源id, target: 目标id, port: 口.port };
    if (口.branch_key != null) e.branch_key = 口.branch_key;
    定义.edges.push(e);
    return e;
  };

  逻.删边 = function (定义, 键) {
    const 前 = (定义.edges || []).length;
    定义.edges = (定义.edges || []).filter((e) => 逻.边键(e) !== 键);
    return 定义.edges.length < 前;
  };

  /* 拖端点重连:改目标 / 改起点(连出口)。不合法 → 原线保持,返回为什么(§6.4:重连失败不等于删线) */
  逻.重连 = function (定义, 键, 改, 元) {
    const e = 逻.找边(定义, 键);
    if (!e) return { 可以: false, 为什么: "这条线已经不在了" };
    const 源 = 改.source || e.source, 口 = 改.口 || { port: e.port, branch_key: e.branch_key ?? null };
    const 目 = 改.target || e.target;
    if (源 === e.source && 逻.同口(口, e) && 目 === e.target) return { 可以: false, 为什么: "未更改连接", 没变: true };
    const v = 逻.连接校验(定义, 源, 口, 目, 元, 键);
    if (!v.可以) return v;
    逻.删边(定义, 键);
    const 新 = 逻.连(定义, 源, 口, 目);
    return { 可以: true, 为什么: "", 新键: 逻.边键(新), 换了起点: 源 !== e.source || !逻.同口(口, e), 替换: v.替换 };
  };

  // ── 引用 ─────────────────────────────────────────────────────────
  /* 一个配置里所有结构化引用 {source:"node", node_id, pointer} 的路径 */
  function 扫引用(v, 路, 出) {
    if (!v || typeof v !== "object") return;
    if (v.source === "node" && v.node_id) 出.push({ 路径: 路, 引用: v });
    for (const [k, x] of Object.entries(v)) 扫引用(x, 路 ? `${路}.${k}` : k, 出);
  }
  逻.引用们 = function (n) { const 出 = []; 扫引用(n.config || {}, "", 出); return 出; };

  /* 谁在用 id 这一步的结果 → [{节点id, 路径, 字段}] */
  逻.引用了 = function (定义, id) {
    const 出 = [];
    (定义.nodes || []).forEach((n) => {
      if (n.id === id) return;
      逻.引用们(n).forEach((r) => {
        if (r.引用.node_id === id) 出.push({ 节点id: n.id, 路径: r.路径, 字段: String(r.引用.pointer || "").replace(/^\//, "") });
      });
    });
    return 出;
  };

  /* 失效引用:指向已经不在图里的步骤。**保留原名称,不改成空串或别的步骤**(§7.1) */
  逻.失效引用 = function (定义) {
    const 在 = new Set((定义.nodes || []).map((n) => n.id)), 出 = [];
    (定义.nodes || []).forEach((n) => 逻.引用们(n).forEach((r) => {
      if (!在.has(r.引用.node_id)) 出.push({ 节点id: n.id, 路径: r.路径, 原来源: r.引用.node_id,
        原名: r.引用.原名 || r.引用.node_id, 字段: String(r.引用.pointer || "").replace(/^\//, "") });
    }));
    return 出;
  };

  // ── 删除 ─────────────────────────────────────────────────────────
  /* 删之前算影响 —— **来自当前图,不显示固定模板数字**(§7.1)。
   * 是敏感(n) 由页面给:人工核对、写入类业务动作 —— 这些不提供快捷桥接。 */
  逻.删除影响 = function (定义, ids, 是敏感 = () => false) {
    const 要删 = [], 跳过 = [];
    new Set(ids).forEach((id) => {
      const n = 逻.节点(定义, id);
      if (!n) return;
      if (n.type === "start") 跳过.push({ id, 为什么: "「开始」受保护,不能删 —— 流程只能从它出发" });
      else 要删.push(n);
    });
    const 集 = new Set(要删.map((n) => n.id));
    // 历史草稿也可能有嵌套或环。用编号去重，避免遗漏后代或重复计数。
    const 孩子 = new Map(), 未选成员 = [], 范围 = new Set(集);
    for (const n of 定义.nodes || []) {
      if (!n.container) continue;
      if (!孩子.has(n.container)) 孩子.set(n.container, []);
      孩子.get(n.container).push(n.id);
    }
    for (const id of 范围) for (const 子 of 孩子.get(id) || []) {
      if (范围.has(子)) continue;
      范围.add(子);
      未选成员.push(子);
    }
    const 删边 = (定义.edges || []).filter((e) => 集.has(e.source) || 集.has(e.target));
    const 引用 = [];
    要删.forEach((n) => 逻.引用了(定义, n.id).forEach((r) => { if (!集.has(r.节点id)) 引用.push({ ...r, 引用的: n.id }); }));
    const 敏感 = 要删.filter((n) => 是敏感(n));
    // 桥接只在「删一步、一进一出、它不敏感、接上后合法」时提供,且要单独选(§7.1:默认不桥接)
    let 可桥接 = null;
    if (要删.length === 1 && !敏感.length && !未选成员.length) {
      const id = 要删[0].id;
      const 进 = (定义.edges || []).filter((e) => e.target === id), 出 = (定义.edges || []).filter((e) => e.source === id);
      if (进.length === 1 && 出.length === 1 && 出[0].port === "success") 可桥接 = { 从: 进[0], 到: 出[0].target };
    }
    const 删结束 = 要删.some((n) => n.type === "end");
    return { 要删: 要删.map((n) => n.id), 跳过, 未选成员, 删边, 引用, 敏感: 敏感.map((n) => n.id), 可桥接, 删结束 };
  };

  /* 真删:节点 + 关联线 + 布局。**引用不动**(保留失效引用,检查配置会点名;撤销能恢复) */
  逻.删节点 = function (定义, 布局, ids, { 桥接 = false, 元 = () => ({}), 是敏感 = () => false } = {}) {
    const 影 = 逻.删除影响(定义, ids, 是敏感);       // 桥接与否照影响里的 可桥接 —— 敏感节点那里就是 null
    if (影.未选成员.length) return 影;
    const 集 = new Set(影.要删);
    const 桥 = 桥接 && 影.可桥接;
    定义.edges = (定义.edges || []).filter((e) => !集.has(e.source) && !集.has(e.target));
    定义.nodes = (定义.nodes || []).filter((n) => !集.has(n.id));
    集.forEach((id) => { delete 布局[id]; });
    if (布局.$线) Object.keys(布局.$线).forEach((k) => { const [s, , , t] = k.split("|"); if (集.has(s) || 集.has(t)) delete 布局.$线[k]; });
    if (桥) {
      const 口 = { port: 桥.从.port, branch_key: 桥.从.branch_key ?? null };
      const v = 逻.连接校验(定义, 桥.从.source, 口, 桥.到, 元);
      if (v.可以) 逻.连(定义, 桥.从.source, 口, 桥.到);
    }
    return 影;
  };

  // ── 插入 ─────────────────────────────────────────────────────────
  /* 在 A→B 这条线上插一步 X:预览 A→X→B。X 没有「完成后」出口或不能有进线 → 拒,不硬插(§5.2) */
  逻.能插入吗 = function (类型, 元) {
    if (类型 === "start") return { 可以: false, 为什么: "「开始」不能插在中间" };
    if (类型 === "end") return { 可以: false, 为什么: "「结束」没有出线,插进去后面那一步就断了" };
    if (类型 === "condition") return { 可以: false, 为什么: "条件判断没有「完成后」出口 —— 插进去不知道原来的下一步该接在哪一路;改用普通新建再自己连" };
    if (!((元(类型) || {})["端口"] || []).includes("success")) return { 可以: false, 为什么: "这类步骤没有「完成后」出口,接不上原来的下一步" };
    return { 可以: true, 为什么: "" };
  };
  // 同时服务于「出口加一步」和「在连线上插入」。两段连线都成立后再改原图。
  逻.接入步骤 = function (定义, 源id, 口, 新节点, 元) {
    const 不 = 为什么 => ({ 可以:false, 为什么 });
    const 源 = 逻.节点(定义, 源id);
    if (!源) return 不("起点已经不在图里了");
    if (!新节点?.id || 保留编号(定义).has(新节点.id)) return 不("新步骤需要独立的编号");
    const 组 = ["loop_body", "parallel"].includes(口.port) ? 源id : 源.container;
    if (新节点.container && 新节点.container !== 组) return 不("这一步属于其他分组");
    if (组 && ["loop", "parallel", "foreach", "start", "end"].includes(新节点.type))
      return 不("组内不能嵌套循环、迭代、并行、开始或结束步骤");
    const n = 组 ? {...新节点,container:组} : 新节点;
    const 临时 = {nodes:[...定义.nodes,n], edges:定义.edges || []};
    const 进 = 逻.连接校验(临时, 源id, 口, n.id, 元);
    if (!进.可以) return 进;
    const 原 = 进.替换;
    if (原) {
      const 能 = 逻.能插入吗(n.type, 元);
      if (!能.可以) return 能;
    }
    逻.连(临时, 源id, 口, n.id);
    if (原) {
      const 完成 = { port:"success", branch_key:null };
      const 出 = 逻.连接校验(临时, n.id, 完成, 原.target, 元);
      if (!出.可以) return 出;
      逻.连(临时, n.id, 完成, 原.target);
    }
    定义.nodes.push(n);
    定义.edges = 临时.edges;
    return { 可以:true, id:n.id };
  };
  逻.插入到线 = function (定义, 键, 新节点, 元) {
    const e = 逻.找边(定义, 键);
    if (!e) return { 可以:false, 为什么:"这条线已经不在了" };
    return 逻.接入步骤(定义, e.source, e, 新节点, 元);
  };

  // 被下游引用的来源即便已被删除，也不能借给新节点。只有用户重选才可改变取值对象。
  function 保留编号(定义, 待粘贴 = []) {
    const 占 = new Set();
    for (const n of 定义.nodes || []) 占.add(n.id);
    for (const n of [...(定义.nodes || []), ...待粘贴]) {
      if (n.container) 占.add(n.container);
      for (const r of 逻.引用们(n)) 占.add(r.引用.node_id);
    }
    for (const e of 定义.edges || []) { 占.add(e.source); 占.add(e.target); }
    return 占;
  }
  function 可用编号(类型, 占, 已占) {
    let i = 1, id;
    do { id = `${类型}_${i++}`; } while (占.has(id) || 已占?.has(id));
    return id;
  }
  逻.新id = (定义, 类型, 已占) => 可用编号(类型, 保留编号(定义), 已占);

  // ── 复制粘贴(§5.3)────────────────────────────────────────────────
  /* 复制:配置 + 集合内部的线;**不复制**外部连线、运行结果、审核回执、密钥。开始节点跳过 */
  逻.复制 = function (定义, 布局, ids) {
    const 跳过 = [], 节点们 = [];
    new Set(ids).forEach((id) => {
      const n = 逻.节点(定义, id);
      if (!n) return;
      if (n.type === "start") { 跳过.push("已跳过开始节点"); return; }
      节点们.push(深拷(n));
    });
    const 集 = new Set(节点们.map((n) => n.id));
    const 线 = (定义.edges || []).filter((e) => 集.has(e.source) && 集.has(e.target)).map(深拷);
    const 位 = {};
    节点们.forEach((n) => { 位[n.id] = { ...(布局[n.id] || { x: 0, y: 0 }) }; });
    return { 节点们, 线, 位, 跳过 };
  };
  逻.缺少所属组 = function (板) {
    const ids = new Set((板.节点们 || []).map(n => n.id));
    return [...new Set(板.节点们.filter(n => n.container && !ids.has(n.container)).map(n => n.container))];
  };
  /* 粘贴:新 id 唯一;集合内部的引用重映射到新 id;**外部引用照旧指原步骤,并列出来让人核对**(不悄悄换来源) */
  /* 外部处理:跨流程导入时给(第三批)—— 原步骤不在这张图里,**同名步骤可能恰好存在**(两条流程都有 llm_1),
   * 照旧指 node_id 就会无声地挂到另一个步骤上。由调用方把外部引用改成一个明确不存在的来源。 */
  逻.粘贴 = function (定义, 布局, 板, 偏移 = { x: 40, y: 40 }, 外部处理 = null) {
    if (!板 || !板.节点们 || !板.节点们.length) return { 新ids: [], 外部引用: [] };
    if (外部处理 && 逻.缺少所属组(板).length)
      return { 新ids: [], 外部引用: [], 错误: "子步骤需要和所属循环、迭代或并行组一起导入" };
    if (逻.缺少所属组(板).some(id => !["loop","foreach","parallel"].includes(逻.节点(定义,id)?.type)))
      return { 新ids: [], 外部引用: [], 错误: "找不到原分组，请先恢复分组，或连同分组一起复制" };
    const 映 = Object.create(null), 占 = 保留编号(定义, 板.节点们);
    板.节点们.forEach((n) => { 映[n.id] = 可用编号(n.type, 占); 占.add(映[n.id]); });
    const 外部引用 = [];
    const 改引用 = (v, 新id, 路) => {
      if (!v || typeof v !== "object") return;
      if (v.source === "node" && v.node_id) {
        if (映[v.node_id]) v.node_id = 映[v.node_id];
        else { 外部引用.push({ 节点id: 新id, 路径: 路, 仍引用: v.node_id }); if (外部处理) 外部处理(v); }
      }
      for (const [k, x] of Object.entries(v)) 改引用(x, 新id, 路 ? `${路}.${k}` : k);
    };
    板.节点们.forEach((n0) => {
      const n = 深拷(n0);
      n.id = 映[n0.id];
      if (n.container && 映[n.container]) n.container = 映[n.container];
      if (n.name) n.name = `${n.name}(副本)`;
      改引用(n.config, n.id, "");
      定义.nodes.push(n);
      const p = 板.位[n0.id] || { x: 0, y: 0 };
      布局[n.id] = { x: p.x + 偏移.x, y: p.y + 偏移.y };
    });
    定义.edges = 定义.edges || [];
    板.线.forEach((e) => 定义.edges.push({ ...深拷(e), source: 映[e.source], target: 映[e.target] }));
    return { 新ids: 板.节点们.map((n) => 映[n.id]), 外部引用 };
  };

  // ── 条件分支(§7.2)──────────────────────────────────────────────
  /* 分路的那张表:条件分支是 branches、问题分类器是 classes(10-27)—— 改名 / 删一路两种步骤共用,线跟着走 */
  逻.分路 = (n) => !n ? null : n.type === "condition" ? ((n.config = n.config || {}).branches = n.config.branches || [])
    : n.type === "classifier" ? ((n.config = n.config || {}).classes = n.config.classes || []) : null;
  /* 改分支名:**连线的 branch_key 跟着改**,不留旧键(否则线和分支对不上,运行时那一路没人接) */
  逻.分支改名 = function (定义, 节点id, 旧, 新) {
    const n = 逻.节点(定义, 节点id);
    新 = String(新 || "").trim();
    if (!n || !逻.分路(n)) return { 可以: false, 为什么: "这一步不是条件判断或问题分类器" };
    if (!新) return { 可以: false, 为什么: "分支名不能为空" };
    if (新 === "else") return { 可以: false, 为什么: "「else」留给「都不满足」那一路" };
    if (新 === 旧) return { 可以: false, 为什么: "未更改", 没变: true };
    const bs = 逻.分路(n);
    if (bs.some((b) => b.key === 新)) return { 可以: false, 为什么: `已经有一路叫「${新}」了` };
    const b = bs.find((x) => x.key === 旧);
    if (!b) return { 可以: false, 为什么: `没有「${旧}」这一路` };
    b.key = 新;
    (定义.edges || []).forEach((e) => { if (e.source === 节点id && e.port === "branch" && e.branch_key === 旧) e.branch_key = 新; });
    return { 可以: true };
  };
  /* 调优先级:从上往下,第一个满足的生效 —— **调顺序就是改执行逻辑** */
  逻.分支移动 = function (定义, 节点id, i, 步) {
    const bs = ((逻.节点(定义, 节点id) || {}).config || {}).branches || [];
    const j = i + 步;
    if (i < 0 || j < 0 || i >= bs.length || j >= bs.length) return false;
    [bs[i], bs[j]] = [bs[j], bs[i]];
    return true;
  };
  /* 删一路:那一路的线一起删;目标节点和其余分支保留 */
  逻.删分支 = function (定义, 节点id, i) {
    const n = 逻.节点(定义, 节点id), bs = 逻.分路(n) || [];
    if (!bs[i]) return { 删边: [] };
    const 键 = bs[i].key;
    const 删边 = (定义.edges || []).filter((e) => e.source === 节点id && e.port === "branch" && e.branch_key === 键);
    定义.edges = (定义.edges || []).filter((e) => !删边.includes(e));
    bs.splice(i, 1);
    return { 删边, 键 };
  };

  /* 人工介入的按钮(11-20 四期 4-1):每个按钮一个「分支」出口,改名 / 删除要把挂在它上面的线一起带上 —— 和条件分支那套同一个做法 */
  逻.人工按钮改名 = function (定义, 节点id, 旧, 新) {
    const n = 逻.节点(定义, 节点id);
    新 = String(新 || "").trim();
    if (!n || n.type !== "human") return { 可以: false, 为什么: "这一步不是人工介入" };
    if (!新) return { 可以: false, 为什么: "按钮标识不能为空" };
    if (新 === 旧) return { 可以: false, 为什么: "未更改", 没变: true };
    const as = (n.config || {}).actions || [];
    if (as.some((a) => a && a.id === 新)) return { 可以: false, 为什么: `已经有一个按钮叫「${新}」了` };
    const a = as.find((x) => x && x.id === 旧);
    if (!a) return { 可以: false, 为什么: `没有「${旧}」这个按钮` };
    a.id = 新;
    (定义.edges || []).forEach((e) => { if (e.source === 节点id && e.port === "branch" && e.branch_key === 旧) e.branch_key = 新; });
    return { 可以: true };
  };
  逻.删人工按钮 = function (定义, 节点id, i) {
    const n = 逻.节点(定义, 节点id), as = ((n && n.config) || {}).actions || [];
    if (!as[i]) return { 删边: [] };
    const 键 = as[i].id;
    const 删边 = (定义.edges || []).filter((e) => e.source === 节点id && e.port === "branch" && e.branch_key === 键);
    定义.edges = (定义.edges || []).filter((e) => !删边.includes(e));
    as.splice(i, 1);
    return { 删边, 键 };
  };

  // ── 变量从哪来(§8.2):祖先 ≠ 必经 ──────────────────────────────────
  /* 每个前驱步骤标「必经 / 仅部分路径有值」。必经 = 从开始到这一步的**每一条路**都经过它(支配) */
  逻.前驱与必经 = function (定义, id) {
    const 起 = (定义.nodes || []).find((n) => n.type === "start");
    const 前 = new Set(), 栈 = [id];
    while (栈.length) {
      const x = 栈.pop();
      (定义.edges || []).filter((e) => e.target === x).forEach((e) => { if (!前.has(e.source)) { 前.add(e.source); 栈.push(e.source); } });
    }
    const 必经 = new Set();
    if (起) {
      const 表 = 后继表(定义);
      前.forEach((d) => {
        if (d === 起.id) { 必经.add(d); return; }
        // 去掉 d 之后,从开始还走得到 id → d 不是必经
        const 剪 = new Map([...表].filter(([k]) => k !== d).map(([k, v]) => [k, v.filter((y) => y !== d)]));
        if (!走得到(剪, 起.id, id)) 必经.add(d);
      });
    }
    return { 前驱: 前, 必经 };
  };

  // ── 整理布局(§W11):按从开始走的层数排列,不改逻辑 ──────────────────
  逻.整理布局 = function (定义, 旧布局 = {}, 宽 = 176, 列距 = 240, 行距 = 100) {
    const 起 = (定义.nodes || []).find((n) => n.type === "start");
    const 层 = {}, 表 = 后继表(定义);
    if (起) {
      // 最长路径分层(无环图上成立;有环时用访问次数兜底,不死循环)
      const 队 = [起.id]; 层[起.id] = 0; let 步 = 0;
      while (队.length && 步++ < 10000) {
        const x = 队.shift();
        (表.get(x) || []).forEach((y) => { if ((层[y] ?? -1) < 层[x] + 1 && 层[x] + 1 < (定义.nodes || []).length) { 层[y] = 层[x] + 1; 队.push(y); } });
      }
    }
    const 列 = {};
    let 散列 = Math.max(0, ...Object.values(层)) + 1;
    (定义.nodes || []).forEach((n) => { if (层[n.id] == null) 层[n.id] = 散列; });
    const 新 = { ...旧布局 };
    (定义.nodes || []).forEach((n) => {
      const c = 层[n.id];
      列[c] = (列[c] || 0) + 1;
      新[n.id] = { ...(旧布局[n.id] || {}), x: 40 + c * 列距, y: 40 + (列[c] - 1) * 行距 };
    });
    if (新.$线) 新.$线 = {};        // 折点按新位置不再成立 —— 一起恢复自动布线
    return 新;
  };

  // ── 撤销 / 重做(§10.1)───────────────────────────────────────────
  /* 一条命令 = 一次完整编辑动作的前后快照({定义, 布局})。连续文本输入按合并键并成一段。
   * 上限 100 条 + 总字数上限,超了丢最旧的,**不影响草稿内容**。 */
  逻.历史 = function (上限 = 100, 字数上限 = 30_000_000) {
    const 撤 = [], 重 = [];
    const 字数 = () => 撤.reduce((s, x) => s + x.前.length + x.后.length, 0);
    return {
      记(名, 前, 后, 合并键 = null, 时 = Date.now()) {
        if (前 === 后) return false;
        const 顶 = 撤[撤.length - 1];
        if (合并键 && 顶 && 顶.合并键 === 合并键 && 时 - 顶.时 < 1500) { 顶.后 = 后; 顶.时 = 时; 重.length = 0; return true; }
        撤.push({ 名, 前, 后, 合并键, 时 });
        重.length = 0;
        while (撤.length > 上限 || (撤.length > 1 && 字数() > 字数上限)) 撤.shift();
        return true;
      },
      撤销() { const x = 撤.pop(); if (!x) return null; 重.push(x); return { 快照: x.前, 名: x.名 }; },
      重做() { const x = 重.pop(); if (!x) return null; 撤.push(x); return { 快照: x.后, 名: x.名 }; },
      能撤: () => 撤.length > 0, 能重: () => 重.length > 0,
      下一撤: () => (撤[撤.length - 1] || {}).名 || null, 下一重: () => (重[重.length - 1] || {}).名 || null,
      条数: () => 撤.length,
    };
  };
  逻.快照 = (定义, 布局) => JSON.stringify({ 定义, 布局 });

  // ── 冲突时看差异(§10.3)────────────────────────────────────────────
  逻.差异 = function (本地, 远端) {
    const 按 = (d) => new Map((d.nodes || []).map((n) => [n.id, JSON.stringify(n)]));
    const a = 按(本地), b = 按(远端);
    const 线 = (d) => new Set((d.edges || []).map(逻.边键));
    const la = 线(本地), lb = 线(远端);
    return {
      只在本地的步骤: [...a.keys()].filter((k) => !b.has(k)),
      只在对方的步骤: [...b.keys()].filter((k) => !a.has(k)),
      两边都改了的步骤: [...a.keys()].filter((k) => b.has(k) && a.get(k) !== b.get(k)),
      只在本地的线: [...la].filter((k) => !lb.has(k)),
      只在对方的线: [...lb].filter((k) => !la.has(k)),
    };
  };

  /* 定义有没有变(布局变不算):决定旧的检查报告还算不算数(§10.4) */
  逻.逻辑变了 = (前快照, 后快照) => {
    try { return JSON.stringify(JSON.parse(前快照).定义) !== JSON.stringify(JSON.parse(后快照).定义); }
    catch (e) { return true; }
  };

  // ── 变量唤出 + 变量标签(11-15,工作流一期第四件;照 Dify「输 { 或 / 弹选择器、选中渲染成标签、失效标红」)────
  // 存的格式**不变**:模板里还是 {{名字}},名字 → 来源 还在「用到的数据」那张映射里 —— 老流程不用迁。
  // 这里只管三件纯计算(页面那层只摆弹层、接键盘):光标前是不是在唤出、插进去之后文本和光标在哪、名字撞了怎么办。

  /* 光标前是不是正在唤出变量:`{{词` / `{词` / `/词`(词里不含空白和括号,最多 20 字)。→ null | {起, 词, 触发} */
  逻.变量唤出 = function (文本, 光标) {
    const 前 = String(文本 || "").slice(0, 光标 == null ? undefined : 光标);
    const m = 前.match(/(\{\{|\{|\/)([^\s{}\/]{0,20})$/);
    if (!m) return null;
    // 「/」只在开头或空白 / 标点后面才算唤出 —— 「1/2」「和/或」这种正常写字别弹
    if (m[1] === "/" && m.index > 0 && !/[\s,，。;；:：(（]/.test(前[m.index - 1])) return null;
    return { 起: m.index, 词: m[2], 触发: m[1] };
  };

  /* 把唤出那一段换成 {{名字}}。→ {文本, 光标}(光标落在插进去的标签后面) */
  逻.插入变量 = function (文本, 光标, 唤, 名) {
    const t = String(文本 || ""), 尾 = t.slice(光标 == null ? t.length : 光标);
    const 头 = t.slice(0, 唤.起) + `{{${名}}}`;
    return { 文本: 头 + 尾, 光标: 头.length };
  };

  /* 给新插的变量起名:来源已经在映射里 → 复用那个名字;名字被别的来源占了 → 加 2、3…(**不覆盖已有的那一项**) */
  逻.变量名 = function (想要, 已有, 引用) {
    const 同 = (a, b) => JSON.stringify(a || null) === JSON.stringify(b || null);
    for (const [k, v] of Object.entries(已有 || {})) if (v && 同(v, 引用)) return k;
    const 基 = String(想要 || "变量").replace(/[\s{}]/g, "") || "变量";
    let 名 = 基, i = 2;
    while (已有 && 名 in 已有 && 已有[名] != null && !同(已有[名], 引用)) 名 = 基 + i++;
    return 名;
  };

  /* 模板里每个 {{名字}} 的标签:来源说得出就是好的;没选来源 / 来源那一步不在图里 / 来源不在上游 → 坏(标红)。
   * `可选` = 上游字段那张 [值, 标签] 表(只列在这一步之前的)—— 「不在可选里」包括引用了下游、被删的步骤 */
  逻.变量标签 = function (模板, 绑定, 可选, 定义, 引用值) {
    const 名们 = [...new Set([...String(模板 || "").matchAll(/\{\{\s*([^{}\s]+)\s*\}\}/g)].map((m) => m[1]))];
    const 表 = new Map(可选 || []), 在 = new Set(((定义 || {}).nodes || []).map((n) => n.id));
    return 名们.map((名) => {
      const r = (绑定 || {})[名];
      if (!r) return { 名, 坏: true, 原因: "还没选来源" };
      if (r.source === "constant") return { 名, 坏: false, 标签: `固定值 · ${r.value ?? ""}` };
      if (r.source === "node" && !在.has(r.node_id)) return { 名, 坏: true, 原因: "无效的变量:来源那一步已经删了" };
      const 值 = 引用值(r);
      if (!表.has(值)) return { 名, 坏: true, 原因: "无效的变量:来源不在这一步前面(运行时取不到)" };
      return { 名, 坏: false, 标签: 表.get(值) };
    });
  };

  // ── 注释(11-15,工作流一期第五件;照 Dify「注释节点:默认 240×88、6 种底色、显示作者、不参与执行」)────────
  // **存在布局里(布局.$注释),不进定义** —— 和手动折点 $线 同一个做法:加一条注释不改逻辑哈希,
  // 之前的跑通、验证记录照样算数;运行器、校验器、编译都看不到它,天然「不参与执行」。
  逻.注释色 = { 黄: "#FEF7C3", 蓝: "#D1E9FF", 绿: "#D3F8DF", 粉: "#FCE7F6", 紫: "#EBE9FE", 灰: "#F2F4F7" };
  逻.加注释 = function (布局, { x = 0, y = 0, 作者 = "" } = {}) {
    const 表 = (布局.$注释 = 布局.$注释 || {});
    let i = Object.keys(表).length + 1, id;
    do { id = `note_${i++}`; } while (表[id]);
    表[id] = { x: Math.max(0, Math.round(x)), y: Math.max(0, Math.round(y)), w: 240, h: 88, 文: "", 色: "黄", 作者 };
    return id;
  };
  逻.改注释 = function (布局, id, 改) {
    const 原 = (布局.$注释 || {})[id]; if (!原) return false;
    const 可改 = {};
    if ("文" in 改) 可改.文 = String(改.文 ?? "").slice(0, 2000);
    if ("色" in 改 && 改.色 in 逻.注释色) 可改.色 = 改.色;
    ["x", "y"].forEach((k) => { if (k in 改) 可改[k] = Math.max(0, Math.round(+改[k] || 0)); });
    ["w", "h"].forEach((k) => { if (k in 改) 可改[k] = Math.max(k === "w" ? 120 : 48, Math.round(+改[k] || 0)); });
    Object.assign(原, 可改);
    return true;
  };
  /* 注释的格式(照 Dify 注释工具栏:加粗 / 斜体 / 删除线 / 链接 / 列表)。**存的还是纯文字**,用最小一套标记:
   * **粗** · *斜* · ~~删~~ · [字](https://…) · 行首「- 」是列表。先整段转义再认标记 —— 注释里写 <script> 只会原样显示。
   * 链接只认 http / https:javascript: 这类不给链接,原样当字显示 */
  逻.注释渲染 = function (文) {
    const 转 = (t) => String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    const 行内 = (t) => 转(t)
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (m, 字, 址) => `<a href="${址}" target="_blank" rel="noopener noreferrer">${字}</a>`)
      .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/~~([^~]+)~~/g, "<s>$1</s>").replace(/(^|[^*])\*([^*]+)\*/g, "$1<i>$2</i>");
    const 出 = []; let 列 = [];
    const 收 = () => { if (列.length) { 出.push(`<ul>${列.map((x) => `<li>${x}</li>`).join("")}</ul>`); 列 = []; } };
    String(文 || "").split("\n").forEach((行) => {
      const m = 行.match(/^\s*[-•]\s+(.*)$/);
      if (m) 列.push(行内(m[1])); else { 收(); 出.push(行内(行)); }
    });
    收();
    return 出.join("<br>").replace(/<br><ul>/g, "<ul>").replace(/<\/ul><br>/g, "</ul>");
  };
  /* 工具栏按钮:把选中的那段包上标记(没选就插一对空标记,光标落中间)→ {文本, 起, 止} */
  逻.注释加格式 = function (文, 起, 止, 种) {
    const t = String(文 || ""), 选 = t.slice(起, 止);
    if (种 === "列表") {
      const 行首 = t.lastIndexOf("\n", 起 - 1) + 1;
      return { 文本: t.slice(0, 行首) + "- " + t.slice(行首), 起: 起 + 2, 止: 止 + 2 };
    }
    const [左, 右] = { 粗: ["**", "**"], 斜: ["*", "*"], 删: ["~~", "~~"], 链接: ["[", "](https://)"] }[种] || ["", ""];
    return { 文本: t.slice(0, 起) + 左 + 选 + 右 + t.slice(止), 起: 起 + 左.length, 止: 起 + 左.length + 选.length };
  };
  逻.删注释 = function (布局, id) {
    if (!(布局.$注释 || {})[id]) return false;
    delete 布局.$注释[id];
    return true;
  };

  根.图逻辑 = 逻;
  if (typeof module !== "undefined" && module.exports) module.exports = 逻;
})(typeof globalThis !== "undefined" ? globalThis : this);
