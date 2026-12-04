// 从 packages/contracts/openapi.json 生成 —— **不要手改**。
// 改契约请改 services/api/app/contract/,然后 `make gen`。
//
// ⚠️ 这里**只有信封、路径和权限**,没有业务字段 —— 因为契约还没登记
// 每条接口的请求体形状。硬编一份出来的话,那份类型会看起来很完整,
// 而它描述的是猜的形状。**一份看起来完整的假类型,比一份明显不完整的真类型危险。**

/* ── 信封 ─────────────────────────────────────────── */

/** 分页列表。`total` 未知时是 `null` —— **不是 0**(0 会被读成「一条都没有」)。 */
export interface ListEnvelope<T> {
  items: T[];
  next_cursor: string | null;
  total: number | null;
}

/** 异步受理。**不会返回「已完成」来冒充同步执行**;去 status_url 看进度。 */
export interface AsyncAccepted {
  job_id: string;
  status: "排队中" | "执行中" | "已完成" | "失败" | "取消请求中" | "已取消" | "状态待核实";
  resource_id: string | null;
  status_url: string;
  trace_id: string | null;
}

/** 统一错误。`advice` 必填 —— 一个只说「失败了」的错误,和没有提示是一回事。 */
export interface ApiError {
  code: string;
  message: string;
  field_errors: Record<string, string>;
  /** 能不能重试由服务端说 —— 客户端猜错的两个方向代价都很大。 */
  retryable: boolean;
  trace_id: string | null;
  /** 下一步该干什么。 */
  advice: string;
}

/* ── 角色与能力(和权限矩阵同源)────────────────────── */

export type Role = "viewer" | "editor" | "annotator" | "trainer" | "approver" | "admin";

export const ROLE_LABEL: Record<Role, string> = {
  viewer: "查看者",
  editor: "编辑 / 知识运营",
  annotator: "标注 / 测试",
  trainer: "训练操作员",
  approver: "审核发布者",
  admin: "管理员",
};

export type Capability =
  | "查看有权配置"
  | "改 Prompt/知识候选"
  | "改训练样本"
  | "运行评测"
  | "受理意见"
  | "提交真实训练"
  | "生产审核/发布/回滚"
  | "查看敏感输入/独立测试答案"
  | "配置密钥与预算"
  | "查看审计"
  | "改编排草稿"
  | "运行编排测试"
  | "审批工具动作"
  | "改筛选策略";

/* ── 接口:路径 + 它要的权限 ───────────────────────── */

/** 每条接口要哪条权限 —— **前端据此决定按钮显示成「无权」还是隐藏**,
  * 但**授权由服务端每次请求执行**:前端藏起来不等于挡住了。 */
export interface EndpointSpec {
  method: string;
  path: string;
  summary: string;
  capability: Capability;
  /** 部分字段要额外授权才返回(如 trace 原文、独立测试答案)。 */
  fieldCapabilities: Capability[];
  /** 异步动作:返回 202 + AsyncAccepted,不要指望它直接给结果。 */
  isAsync: boolean;
  /** 要 Idempotency-Key 请求头。 */
  needsIdempotencyKey: boolean;
  /** 要 If-Match 请求头(拿列表/详情里的 revision 填)。 */
  needsIfMatch: boolean;
}

export const API_PREFIX = "/api/v1/projects/{project_id}";

export const ENDPOINTS = [
  { method: "GET", path: "/model-connections", summary: "模型连接列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/model-connections", summary: "建模型连接", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/model-connections/{id}/probe", summary: "探测连接", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/model-connections/{id}/archive", summary: "停用模型连接", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/model-connections/{id}/unarchive", summary: "启用模型连接", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/prompts", summary: "Prompt 列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/prompts", summary: "建 Prompt", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/prompts/{id}/draft", summary: "改草稿", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/prompts/{id}/versions", summary: "从草稿发正式版本", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/glossaries", summary: "术语表列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/glossaries", summary: "建术语表", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/glossaries/{id}", summary: "术语表详情(含格式检查)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/glossaries/{id}/draft", summary: "改术语草稿", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/glossaries/{id}/versions", summary: "冻结术语版本", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/glossary-versions/{id}", summary: "术语版本(一次给全:项目 / 版本号 / 冻结时间 / 内容哈希 / 全部术语)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/glossary-versions/{id}/preview", summary: "试一下(命中了哪些术语、模型会收到什么)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/entity-dicts", summary: "实体词典列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/entity-dicts", summary: "建实体词典", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/entity-dicts/{id}", summary: "实体词典详情(含配置检查)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/entity-dicts/{id}/draft", summary: "改实体识别草稿", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/entity-dicts/{id}/versions", summary: "冻结实体识别版本", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/entity-dict-versions/{id}", summary: "实体识别版本(一次给全:项目 / 版本号 / 冻结时间 / 内容哈希 / 整份配置)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/entity-dict-versions/{id}/preview", summary: "试一句(这句话拆成哪几段、每段去哪、模型会收到什么)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/intents", summary: "意图配置列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/intents", summary: "建意图配置", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/intents/{id}", summary: "意图配置详情(含配置检查)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/intents/{id}/draft", summary: "改意图草稿", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/intents/{id}/versions", summary: "冻结意图版本", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/intent-versions/{id}", summary: "意图版本(一次给全)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/intent-versions/{id}/preview", summary: "试一句(模型会收到的分类提示)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/routes", summary: "查询路由列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/routes", summary: "建查询路由", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/routes/{id}", summary: "查询路由详情(含配置检查)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/routes/{id}/draft", summary: "改路由草稿", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/routes/{id}/versions", summary: "冻结路由版本", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/route-versions/{id}", summary: "路由版本(一次给全:项目 / 版本号 / 冻结时间 / 内容哈希 / 整份配置)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/route-versions/{id}/preview", summary: "试一句(实体识别认出哪几段、每段走哪条规则、模型会收到什么)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/prompt-runs", summary: "Prompt 调试跑一次", capability: "运行评测", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/runs/{id}", summary: "看一次运行", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/uploads", summary: "要一个受限上传地址", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PUT", path: "/uploads/{id}/bytes", summary: "把字节传上来", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/uploads/{id}/complete", summary: "上传完成,服务端校验", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/uploads", summary: "上传列表(含校验失败的)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/knowledge-bases", summary: "知识库列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/knowledge-bases", summary: "建知识库", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/knowledge-bases/{id}/documents", summary: "加资料", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/documents/{id}/versions", summary: "发文档新版本", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/document-versions/{id}/revisions", summary: "改片段(出新候选)", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/knowledge-bases/{id}/index-builds", summary: "某个知识库的索引构建", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/knowledge-bases/{id}/index-builds", summary: "建索引", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/knowledge-bases/{id}/chunks", summary: "某个知识库的切片", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/knowledge-bases/{id}/documents", summary: "某个知识库的文档", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chunks/{id}", summary: "一个切片的详情", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/documents/{id}/split", summary: "把几个切片拆成独立文档", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/retrieval-tests", summary: "检索实验室跑一次", capability: "运行评测", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/retrieval-runs", summary: "检索试跑列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/retrieval-runs/{id}", summary: "检索试跑详情", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/retrieval-runs/{id}/rating", summary: "给检索试跑打分(5 档)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/knowledge-revisions/files", summary: "knowledge/ 下的文件和段标题(提申请时选)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/knowledge-revisions", summary: "提知识修订申请(文件 / 段 / 原来写的 要真找得到)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/knowledge-revisions", summary: "修订申请清单(待审排前)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/knowledge-revisions/{rid}", summary: "修订申请详情(含能做的动作)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/knowledge-revisions/{rid}/review", summary: "审修订(采纳 / 驳回)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/knowledge-revisions/{rid}/merged", summary: "标已合并(开发改完 md 后)", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/knowledge-queries", summary: "chat 问一次知识库", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/datasets", summary: "数据集列表", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/datasets", summary: "建数据集", capability: "改训练样本", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/datasets/{id}", summary: "改数据集(补脱敏声明 / 改用途)", capability: "改训练样本", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/datasets/{id}/samples", summary: "样本列表(每条带自己的 revision)", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/datasets/{id}/samples/{sample_id}", summary: "改样本", capability: "改训练样本", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/datasets/{id}/versions", summary: "冻结数据集", capability: "改训练样本", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/datasets/{id}/export", summary: "导出训练数据", capability: "改训练样本", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/training-jobs", summary: "训练任务列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/training-jobs", summary: "提交训练", capability: "提交真实训练", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/training-jobs/{id}", summary: "训练详情", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/training-jobs/{id}/cancel", summary: "请求取消", capability: "提交真实训练", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/model-artifacts", summary: "产物列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/model-artifacts", summary: "登记产物", capability: "提交真实训练", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/deployments", summary: "部署产物", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/feedback", summary: "应用层上报一次人工判读", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/artifacts", summary: "应用层上报一份产出(报告 / 建议)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/artifacts", summary: "产出列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/artifacts/{id}", summary: "产出详情(规矩 / 输入 / 输出 / 版本 / 打回历史 / 调用链)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/artifacts/{id}/reject", summary: "打回一份产出", capability: "改训练样本", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/artifact-decisions", summary: "待执行的打回决定(给澜绣拉取)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/artifact-decisions/{id}/ack", summary: "澜绣确认执行了一条打回", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/bridge-calls", summary: "待执行的澜绣桥请求(取转写 / 写跟进,给澜绣拉取)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/bridge-calls/{id}", summary: "一张桥请求的详情(发了什么 / 回了什么 / 运行还在不在等它)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/bridge-calls/{id}/ack", summary: "澜绣回执一张桥请求(回执到了运行才接着走)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/agent-health", summary: "智能体健康(采纳率)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/evaluations", summary: "评测列表", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/evaluations/compare", summary: "实验对比(同一套题两个版本并排)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/evaluations", summary: "建评测", capability: "运行评测", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/evaluations/{id}/items", summary: "登记逐题结果与评分(外部跑完的)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/evaluations/{id}/reviews", summary: "人工复核", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/evaluations/{id}/progress", summary: "评测派发进度(每边每轮派了几次、收回几次、回执、心跳、截止、费用)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/evaluations/{id}/cancel", summary: "取消一次后台派发的评测(要写理由)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/applications", summary: "应用列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/applications/{id}", summary: "应用详情(各环境指针**带 revision**)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/applications/{id}/releases", summary: "发布清单历史", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/releases/{id}", summary: "发布清单详情(含审核结论)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/applications/{id}/archive", summary: "归档应用(软删,e2e 夹具收尾用)", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/applications", summary: "建应用", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/applications/{id}/draft", summary: "改应用候选配置", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/applications/{id}/releases", summary: "出发布候选(冻结依赖)", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/releases/{id}/reviews", summary: "审核发布", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/releases/{id}/deploy", summary: "发布(切环境指针)", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: true },
  { method: "POST", path: "/applications/{id}/rollbacks", summary: "回滚到历史清单", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/applications/{id}/runs", summary: "按环境绑定执行", capability: "查看有权配置", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/traces", summary: "运行记录列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/traces/{id}", summary: "运行详情(脱敏)", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-annotations", summary: "聊天标注列表", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-annotations/active", summary: "启用中的标注(给聊天站)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-annotations", summary: "标一轮问答成标准答案", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/chat-annotations/{id}", summary: "改标注(答案 / 备注 / 启用停用)", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/chat-annotations/{id}/archive", summary: "归档标注", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "PUT", path: "/chat-annotations/switch", summary: "标注回复项目总开关", capability: "改 Prompt/知识候选", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-annotations/{id}/hits", summary: "聊天站上报一次命中", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-task-templates", summary: "定时任务模板按钮", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-tasks", summary: "员工定时任务列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-tasks", summary: "建员工定时任务", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/chat-tasks/{id}", summary: "改员工定时任务(含启用 / 停用)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/chat-tasks/{id}/archive", summary: "归档员工定时任务", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/chat-tasks/{id}/run-now", summary: "立即跑一次(排队,不算一期)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-tasks/{id}/runs", summary: "一条任务的执行记录", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-task-inbox", summary: "站内收件箱(未读数 + 最近结果)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-task-runs/{id}/read", summary: "标一条结果已读", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-task-feishu", summary: "飞书送达:接收方 + 最近送达结果(一期统一发到一个接收方)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/trace-imports", summary: "聊天站推一轮执行记录进来", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/trace-incidents", summary: "执行故障上报:换模型也没用、要平台管理员处理的", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/trace-incidents/{id}/handle", summary: "把一张执行故障单标成已处理", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/jobs/{id}", summary: "任务详情", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/jobs/{id}/events", summary: "任务事件(SSE)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/model-calls", summary: "应用层上报一次模型调用", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/usage", summary: "用量与成本", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/budgets", summary: "预算", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/budgets", summary: "设预算", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/memberships", summary: "成员与权限", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/memberships", summary: "加成员/改权限", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/audit-events", summary: "审计记录", capability: "查看审计", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows", summary: "工作流列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflow-templates", summary: "新建工作流的模板卡片(每张写明要哪些资源、这个项目里有没有)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflow-resources", summary: "搭建页的下拉:模型 / 处理要求 / 业务动作 / 角色", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-takeovers/{skill}/runs", summary: "聊天站发起一条被接管的工作流", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/chat-takeovers/runs/{rid}/replies", summary: "聊天站取一条从聊天发起的运行说了什么、跑到哪了", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/staff-bindings", summary: "管理后台账号和澜绣员工的绑定", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PUT", path: "/staff-bindings/{user_id}", summary: "绑定 / 改绑一个账号的澜绣工号", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "DELETE", path: "/staff-bindings/{user_id}", summary: "解绑", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-takeovers", summary: "现在哪些技能被工作流接管了(给澜绣聊天站问)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/workflows/{id}", summary: "改工作流的名称 / 用途 / 负责人 / 对应技能 / 聊天接管(不碰定义)", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/workflows", summary: "建工作流", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}", summary: "工作流详情", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/export", summary: "导出整条流程(我们自己的 JSON 备份;?版本id= 导冻结版,不给导草稿)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflow-documents", summary: "工作流文档列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflow-documents/{id}", summary: "工作流文档详情", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflow-documents/{id}/download", summary: "下载工作流文档", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/workflows/import", summary: "从备份导入成一条新流程(只建草稿)", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/workflows/{id}/import", summary: "从备份导入覆盖当前草稿", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "PATCH", path: "/workflows/{id}/draft", summary: "改图草稿", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/workflows/{id}/validate", summary: "校验图", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/versions/{vid}", summary: "看一个冻结版本的图(只读)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/workflows/{id}/versions/{vid}", summary: "给一个版本起名字", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "DELETE", path: "/workflows/{id}/versions/{vid}", summary: "删掉一个版本(从列表里藏起来)", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/workflows/{id}/archive", summary: "归档一条工作流(连同它的应用)", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/workflows/{id}/versions", summary: "冻结图版本", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/execution-policy-versions", summary: "冻结一版执行策略", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/execution-policy-versions", summary: "执行策略版本列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/policy-instance-receipts", summary: "实例回报已加载哪一版", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/agents", summary: "Agent 列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/agents", summary: "建 Agent", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/agents/{id}", summary: "Agent 详情", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/agents/{id}/draft", summary: "改 Agent 草稿", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/agents/{id}/validate", summary: "校验 Agent", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/agents/{id}/versions", summary: "冻结 Agent 版本", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/tools", summary: "工具目录", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/tools", summary: "注册工具", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/tools/{id}", summary: "工具详情(草稿 + 版本历史)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/tools/{id}/draft", summary: "改工具草稿", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/tools/{id}/versions", summary: "冻结工具版本", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/capability-connections", summary: "工具连接列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/capability-connections", summary: "建工具连接", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/lanxiu-knobs", summary: "有哪些旋钮(连落点核对)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/knob-plans", summary: "旋钮方案列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/knob-plans", summary: "建旋钮方案", capability: "改筛选策略", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/knob-plans/{key}", summary: "旋钮方案详情", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/knob-plans/{key}/draft", summary: "改旋钮方案", capability: "改筛选策略", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/capability-connections/{id}/discovery-jobs", summary: "发现连接里的工具", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/tool-discoveries/{id}/import", summary: "把发现的工具导入成草稿", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/tool-groups", summary: "工具组列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/tool-groups", summary: "建工具组", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/tool-groups/{id}", summary: "工具组详情(草稿 + 版本历史)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/tool-groups/{id}/draft", summary: "改工具组草稿", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/tool-groups/{id}/versions", summary: "冻结工具组版本", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/tool-selection-policies", summary: "筛选策略列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/tool-selection-policies", summary: "建筛选策略", capability: "改筛选策略", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/tool-selection-policies/{id}", summary: "筛选策略详情(草稿 + 版本历史)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/tool-selection-policies/{id}/draft", summary: "改筛选策略草稿", capability: "改筛选策略", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/tool-selection-policies/{id}/validate", summary: "校验筛选策略草稿", capability: "改筛选策略", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/tool-selection-policies/{id}/versions", summary: "冻结筛选策略版本", capability: "改筛选策略", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/tool-catalog-snapshots/build-jobs", summary: "建工具目录索引", capability: "改编排草稿", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/tool-catalog-snapshots", summary: "工具目录快照列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/tool-selection-previews", summary: "只筛一遍(不执行)", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/tool-selection-test-runs", summary: "沙箱或授权的真实试跑", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/execution-runs/{id}/tool-selection", summary: "看这次运行的筛选证据", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/skills", summary: "Skill 指南列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/skills", summary: "建 Skill 指南", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/skills/{id}/versions", summary: "冻结指南版本", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/policies", summary: "规则策略列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/policies", summary: "建规则策略", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/execution-runs", summary: "发起一次运行", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/workflows/{id}/steps/{node_id}/test-runs", summary: "单步测试(只跑草稿里的这一步)", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/test-samples", summary: "测试样例列表", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/workflows/{id}/test-samples", summary: "存测试样例", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "DELETE", path: "/workflows/{id}/test-samples/{sid}", summary: "删测试样例", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/recent-inputs", summary: "最近几次运行收到的输入", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/schedule", summary: "这条工作流的定时", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PUT", path: "/workflows/{id}/schedule", summary: "开 / 关定时", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/schedule-preview", summary: "定时规则预览(说法 + 接下来 5 次)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-assistants", summary: "聊天助手列表(澜绣聊天站上的角色助手)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-assistants/import", summary: "从代码导入基线版本", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-assistants/by-role/{role}/production", summary: "按角色取生产那一版(给聊天站拉)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-assistants/by-role/{role}/adoption", summary: "生效状态:目标版本(生产指着的)/ 实际版本(聊天站进程里加载的)并排", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-assistants/{id}", summary: "聊天助手详情(草稿 / 推算出的规矩 / 版本)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-assistants/{id}/skills-sync", summary: "只同步草稿的技能清单(别的配置不碰)", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/chat-assistants/{id}/draft", summary: "改草稿(开头 / 结尾 / 模型 / 工具开关)", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/chat-assistants/{id}/versions", summary: "出版本", capability: "改编排草稿", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/access-keys", summary: "这条工作流的访问密钥(列表 + 今天花了多少 + 最近 20 次调用)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/access-keys", summary: "这个项目里所有的访问密钥(不含原文)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/workflows/{id}/access-keys", summary: "发一把访问密钥(原文只显示这一次)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/access-keys/{id}", summary: "改小每天上限(只许改小)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/access-keys/{id}/revoke", summary: "吊销(立刻生效)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/access-doc", summary: "这条工作流对外的接入文档(按生产那一版的 schema 现生成)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/access-keys/{id}/rotate", summary: "轮换:发一把绑同一对象的新钥,旧的再留 24 小时", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/apps/{id}/runs", summary: "对外:带访问密钥发起一次运行(跑生产那一版)", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/apps/{id}/webhook", summary: "对外:Webhook 触发(跑生产那一版,必须是 Webhook 开头)", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/apps/{id}/webhook/debug", summary: "对外:Webhook 调试地址(只跑草稿)", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/chat-assistants/{id}/access-keys", summary: "这个聊天助手的访问密钥", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-assistants/{id}/access-keys", summary: "给聊天助手发一把访问密钥(原文只显示这一次)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-assistants/{id}/messages", summary: "对外:带访问密钥问聊天助手一轮(写工具不挂)", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/runs/{id}/events", summary: "对外:订阅进度(按事件序号续传)", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/runs/{id}/cancel", summary: "对外:取消这把密钥发起的运行", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/runs/{id}", summary: "对外:查这把密钥发起的那次运行", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-handoffs", summary: "聊天站建一条转人工待办", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-handoffs", summary: "聊天转人工列表(不含原话)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/chat-handoffs/{id}", summary: "一条聊天转人工(原话要「受理意见」)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-handoffs/{id}/resolve", summary: "处理一条聊天转人工(只能处理一次)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/opinions", summary: "聊天站转来一条意见(有帮助 / 有问题,记提问人工号)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/opinions/mine", summary: "我的意见(提的人看自己的意见和进度)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/monitoring", summary: "监测:可用性 / 业务办成 / 性能 / 成本 + 按应用×版本分组", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/alert-rules", summary: "告警规则(带评估状态)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/alert-rules", summary: "建一条告警规则", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/alert-rules/{id}/evaluate", summary: "立即评估一次(和 worker 走同一个评估)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/alert-rules/{id}/pause", summary: "暂停 / 恢复评估", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/log-policy", summary: "日志采集策略 + 用量 + 到期会清哪些", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PUT", path: "/log-policy", summary: "改日志采集策略(保留天数 / 容量 / 告警比例 / 到期清理开关)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/alert-incidents", summary: "告警待办(站内;触发中排前)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/alert-incidents/{id}/handle", summary: "把一条告警标成已处理(要写怎么处理的)", capability: "配置密钥与预算", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/opinions/{id}", summary: "一条意见 + 处理时间线 + 这一步能做的动作", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/opinions/{id}/actions", summary: "受理一步(开始核实 / 请求补充 / 答复 / 不采纳 / 重开 / 关联问题 / 重新归并)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/issues", summary: "建问题单(可从一条核实中的意见直接建并关联)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/issues", summary: "问题单清单(按状态 / 根因类别筛)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/issues/{id}", summary: "一张问题单 + 时间线 + 这一步能做的动作 + 关联的意见", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/issues/{id}", summary: "改问题单字段(根因 / 方案 / 验收 / 负责人 / 时限 …)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/issues/{id}/actions", summary: "问题单流转一步(确认 / 处理 / 验证 / 发布 / 关闭 / 复发 / 搁置 / 重复)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/issues/{id}/verifications", summary: "在问题单上建改进验证记录(待验证)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/issue-verifications", summary: "改进验证记录清单(按问题单筛)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/issue-verifications/{id}", summary: "一条验证记录 + 三组评测现查 + 现在能不能点验证通过", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/issue-verifications/{id}", summary: "改验证记录(补三组评测等;只有待验证的能改)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/issues/{id}/releases", summary: "在问题单上建改进发布记录(待生效;只记不发布)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/issue-releases", summary: "改进发布记录清单(按问题单筛)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/issue-releases/{id}", summary: "一条发布记录 + 关联的发布现在什么样 + 实际采用", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/issue-releases/{id}", summary: "改发布记录(只有待生效的发布能改)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/issue-releases/{id}/rollbacks", summary: "记一次回滚(新的一行;不替人回滚)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/capability-profiles", summary: "建能力档案(在「配置中」)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/capability-profiles", summary: "能力档案清单(按状态筛)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/capability-profiles/{id}", summary: "一份能力档案 + 依赖 + 关联问题单 + 评测 / 样本 / 运行量 + 时间线", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/capability-profiles/{id}", summary: "改能力档案字段(业务目标 / 输入输出 / 角色 / 负责人 / 已验证范围 / 依赖 …)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/capability-profiles/{id}/actions", summary: "能力档案改状态(提交验证 / 试点 / 启用 / 限制 / 停用 …)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/capability-board", summary: "改进看板:问题单按根因 / 能力 / 状态的数", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/acceptance", summary: "上线验收:十条核心场景(PRD 13.4)+ 顶部「做完」三项判定", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "PATCH", path: "/acceptance/{id}", summary: "改一条验收记录(验的人 / 日期 / 结论 / 证据链接 / 备注)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "POST", path: "/acceptance/{id}/sign", summary: "店长签字(只签结论「通过」的)", capability: "审批工具动作", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "PATCH", path: "/acceptance-pilot", summary: "设真数据导入日(试点起算日)", capability: "审批工具动作", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/readiness", summary: "运行就绪:日报 / 派单 / 商机各一行 + 全项目费用,每项 可用 / 受限 / 未验证", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/readiness/waivers", summary: "放行运行就绪上没通过的一项(总部管理员或店长)", capability: "审批工具动作", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/replays", summary: "场景回放:日报 / 派单 / 商机各有几条历史运行能回放、最近一批的逐条结论", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/replays", summary: "给一个场景发起一批回放(模型真调、取数用当时的快照、写入只演练)", capability: "运行编排测试", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/opinions/{id}/promote", summary: "把意见提成待复核的评测样本(总部运营提)", capability: "受理意见", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: true },
  { method: "GET", path: "/opinion-samples/pending", summary: "待我复核的样本(店长在聊天站看)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/opinion-samples/{id}/review", summary: "店长复核样本(通过 / 退回)", capability: "运行评测", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/opinions", summary: "意见清单(受理台用;待受理排前)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/chat-assistants/{id}/production", summary: "审核上生产(改生产指针)", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/switches", summary: "开关现状 + 最近谁把什么从什么改成了什么(聊天接管 / 生产版本 / 定时;给工作台)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/schedules", summary: "所有定时(给「定时」页)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/releases", summary: "工作流各环境在跑哪一版", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/workflows/{id}/releases", summary: "把某一版发到某个环境", capability: "生产审核/发布/回滚", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/execution-runs", summary: "运行列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/workflows/{id}/nodes/{nid}/last-run", summary: "这一步上次运行", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/execution-runs/{id}", summary: "运行详情", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/execution-runs/{id}/raw-log", summary: "原始日志(只读库里已记下的原始记录)", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/execution-runs/{id}/raw-log/export", summary: "导出原始日志", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/execution-runs/{id}/events", summary: "运行事件(SSE)", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/execution-runs/{id}/pause", summary: "请求暂停", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: true },
  { method: "POST", path: "/execution-runs/{id}/resume", summary: "继续", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: true },
  { method: "POST", path: "/execution-runs/{id}/cancel", summary: "请求取消", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: true },
  { method: "POST", path: "/execution-runs/{id}/reconcile", summary: "核实外部状态", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/execution-runs/{id}/steps/{step_id}/retry", summary: "安全重试这一步", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "POST", path: "/execution-runs/{id}/fork-test", summary: "从历史点另开调试", capability: "运行编排测试", fieldCapabilities: [], isAsync: true, needsIdempotencyKey: true, needsIfMatch: false },
  { method: "GET", path: "/human-requests", summary: "人工待办列表", capability: "查看有权配置", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "GET", path: "/human-requests/{id}", summary: "待办详情", capability: "查看有权配置", fieldCapabilities: ["查看敏感输入/独立测试答案"], isAsync: false, needsIdempotencyKey: false, needsIfMatch: false },
  { method: "POST", path: "/human-requests/{id}/decisions", summary: "处理待办", capability: "审批工具动作", fieldCapabilities: [], isAsync: false, needsIdempotencyKey: true, needsIfMatch: true },
] as const satisfies readonly EndpointSpec[];

/** 共 311 条接口 · 24 条异步 · 34 条要幂等键 · 48 条要 If-Match */
