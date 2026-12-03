#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLAlchemy 表定义 —— **从契约登记表派生,不手写**。

## 为什么不手写模型

手写一遍 36 张表的后果不是抄错,是**它会和契约分家**,而分家时两边都能建表成功。
所以这里只做一件事:把 `contract/entities.py` 的登记翻译成 SQLAlchemy Table。
改表请改契约。

## 两条落成结构的规矩

① **跨对象引用用含项目范围的复合外键。**
   规格 §18:「跨对象引用使用包含项目/组织范围的外键或等效约束;
   **仅靠前端传 project_id 不够**」。
   所以项目级表的主键是 `(project_id, id)`,外键也是复合的 ——
   这样「拿 A 项目的 ID 去 B 项目下引用」在**数据库层**就不成立,
   而不是靠每个 handler 记得检查。

   > 一道靠「每个人都记得检查」成立的边界,等于没有边界。

② **只追加的表不给 UPDATE 留位置。**
   审计/Trace/用量/任务事件没有 `revision` 也没有 `archived_at` ——
   字段都不存在,改它就得先改表(而改表会被看见)。
   规格 §15.4:「审计追加写入,不允许普通编辑删除」。
"""
import os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "contract"))
import entities as EN, fieldtypes as FT
import importlib.util as _ilu
_桥spec = _ilu.spec_from_file_location("桥工具", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                            "runtime", "桥工具.py"))
_桥 = _ilu.module_from_spec(_桥spec); _桥spec.loader.exec_module(_桥)
# 问题单的状态 / 根因类别 / 时间线动作只在 issue_flow.py 写一次(11-12)—— 库 CHECK 从那里拼,和上面桥工具名单同一个做法
_问spec = _ilu.spec_from_file_location("问题单口径", os.path.join(os.path.dirname(os.path.abspath(__file__)), "issue_flow.py"))
_问 = _ilu.module_from_spec(_问spec); _问spec.loader.exec_module(_问)
# 能力档案的状态 / 时间线动作只在 capability_flow.py 写一次(11-12)—— 同一个加载法
_能spec = _ilu.spec_from_file_location("能力档案口径", os.path.join(os.path.dirname(os.path.abspath(__file__)), "capability_flow.py"))
_能 = _ilu.module_from_spec(_能spec); _能spec.loader.exec_module(_能)
# 改进验证记录 / 发布记录的状态 / 种类只在 improvement_flow.py 写一次(11-12)—— 同一个加载法
_改spec = _ilu.spec_from_file_location("改进验证口径", os.path.join(os.path.dirname(os.path.abspath(__file__)), "improvement_flow.py"))
_改 = _ilu.module_from_spec(_改spec); _改spec.loader.exec_module(_改)
# 上线验收的结论 / 时间线动作只在 acceptance_flow.py 写一次(11-12,W41)—— 同一个加载法
_验spec = _ilu.spec_from_file_location("上线验收口径", os.path.join(os.path.dirname(os.path.abspath(__file__)), "acceptance_flow.py"))
_验 = _ilu.module_from_spec(_验spec); _验spec.loader.exec_module(_验)

from sqlalchemy import (Date, MetaData, Table, Column, Text, Integer, BigInteger, Boolean,
                        Numeric, TIMESTAMP, Index, UniqueConstraint,
                        ForeignKeyConstraint, PrimaryKeyConstraint,
                        CheckConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import UserDefinedType

metadata = MetaData()

class _向量(UserDefinedType):
    """pgvector 的 `vector(n)`。**故意不 import pgvector 那个包。**

    CI 的 `admin` job 只装 sqlalchemy(实测 0.24 秒跑完 93 条契约检查),
    契约层多一个依赖就会让它在 CI 里直接炸。
    而契约层的职责是**说清结构** —— 说清「这一列是 1536 维向量」
    不需要一个能算向量的库。

    ⚠️ 维度写在类型里是有意的:插错维度**当场报错**。
    无维度的 `vector` 列允许 3 维和 4 维躺在同一张表里(量过,一声不响),
    而混维度的索引算出来的距离没有意义 —— 那是不报错的那种坏。
    """

    cache_ok = True

    def __init__(self, 维度):
        if not isinstance(维度, int) or isinstance(维度, bool) or 维度 <= 0:
            raise ValueError(f"向量维度要是正整数,给的是 {维度!r} —— "
                             f"**不许缺省**:没有维度的 vector 列建不了索引,"
                             f"而且允许混维度")
        self.维度 = 维度

    def get_col_spec(self, **kw):
        return f"vector({self.维度})"


_映 = {
    "VECTOR(512)": lambda: _向量(512),
    "TEXT": lambda: Text(),
    "INTEGER": lambda: Integer(),
    "BIGINT": lambda: BigInteger(),
    "BOOLEAN": lambda: Boolean(),
    "JSONB": lambda: JSONB(),
    "NUMERIC(20,6)": lambda: Numeric(20, 6),
    "TIMESTAMPTZ": lambda: TIMESTAMP(timezone=True),
    # ⚠️ **DATE 不是 TIMESTAMPTZ。** 2026-09-28 为 `usage_ledger.world_date` 加的:
    # 那是演示世界里的**日历日**,不是某个时刻。用 timestamp 存会让它带上一个
    # 无意义的 00:00:00,而那个零点看起来像真的时刻 ——
    # **一个假装自己有精度的值,比一个粗一点的值危险。**
    "DATE": lambda: Date(),
}


def _列(字段, 范围内=False, 表=None):
    t = FT.类型(字段)                      # 认不出会抛 —— **不兜底**
    if t not in _映:
        raise ValueError(f"字段 {字段} 的类型 {t} 还没接到 SQLAlchemy —— "
                         f"**不猜一个近似的**:猜错的类型建表照样成功")
    # ⚠️ **`可空` 要带上表名。** 有些列只在某张表上必填
    # (`status` 在 `deployments` 上必填,在别的表上可以为空)——
    # 漏传 `表` 的表现是那几列**又变回可空**,而建表照样成功,
    # 只是 `alembic check` 会永久报漂移,而**一个永久报漂移的检查等于没有检查**。
    return Column(字段, _映[t](), nullable=FT.可空(字段, 范围内, 表=表))


# 规格 §18「索引建议」那一段,落成代码。
#
# ## ⚠️ 项目范围内的唯一约束**必须带上 project_id**
#
# 第一版这里写的是 `"prompt_versions": [("key", "content_hash")]` —— 没带 project_id。
# 而项目级表的主键是 `(project_id, id)`:**id 只在项目内唯一**。
# 于是那条约束悄悄变成了一条**跨项目**的约束:
# A 项目冻结了一条内容为 X 的 Prompt,B 项目再冻结一份一模一样的就撞唯一键 ——
# 报错里还带着另一个项目的那一行,**连「那份内容存在」都泄露了**。
#
# 这类漏是复合主键的连带后果,而且它**不报错**:同一个项目里跑测试永远撞不到。
# 规矩:**凡是拿 id / key 做唯一键的,都要先带 project_id**;
# 例外只有供应商给的全局 ID(`external_id`)—— 那个本来就是全局唯一的,
# 带上 project_id 反而会放过「两个项目登记同一个外部任务」。
# 判据落在 tools/spec_coverage.py 的「项目内的唯一约束都带了 project_id」那条,
# 豁免数量有写死的上限。
# ── 依赖 → 用哪个列建外键:**点名,因为推不出来** ────────────────────────
# 外键默认从依赖表名推列名(`model_connections` → `model_connection_id`)。
# 推不出来的两种情况:
#   ① **同一个列名指向两张不同的父表** —— `connection_id` 在
#      `tool_versions` 指 capability_connections、在 `connection_versions`
#      指 model_connections。靠列名永远分不开,只能点名。
#   ② 引用存在 JSONB 里(`definition_ref` / `release_ref` /
#      `member_manifest`)—— 那种加不了外键,靠冻结时的服务端校验,
#      理由写在 `tools/fk_dep_check.py` 的豁免表里。
#
# ⚠️ ① 这两处 2026-10-02 之前**一直没有外键**,而 entities 里依赖是声明着的。
# > 「我声明了依赖所以有外键」和「我声明了依赖但列名推不出来所以没外键」,
# > **在登记表上长得一模一样。**
_依赖列 = {
    ("tool_versions", "capability_connections"): "connection_id",
    ("connection_versions", "model_connections"): "connection_id",
    # ⚠️ ② 2026-10-03 加的两处。筛选策略版本上那两列是**一名多指**的反面:
    # 列名里没有被依赖表的名字(`router_evidence_ref` 不叫 `evaluation_id`),
    # 所以按表名推列名**推不出来** —— 而推不出来是**静默 continue**。
    # > 「我声明了依赖所以有外键」和「我声明了依赖但列名推不出来所以没外键」,
    # > 在登记表上长得一模一样。
    ("tool_selection_policy_versions", "evaluations"): "router_evidence_ref",
    ("tool_selection_policy_versions", "model_connections"):
        "router_connection_id",
    # 2026-10-27 版本标记:列叫 version_id(推出来的是 workflow_version_id)—— 短名,点名在这里
    ("workflow_version_marks", "workflow_versions"): "version_id",
    # 意见单(11-04):审核后升成的那条样本 —— 列名按用途叫 promoted_sample_id(推出来的是 sample_id)
    ("opinions", "samples"): "promoted_sample_id",
    # 改进验证记录(11-12):**一张父表三列** —— 复现 / 回归 / 保留三组各指一条评测。
    # 值写成元组 = 每一列各建一条复合外键(名字 fk_{表}_{列},因为同一对表有三条,fk_{表}_{父} 会撞名)
    ("issue_verifications", "evaluations"): ("repro_evaluation_id", "regression_evaluation_id", "holdout_evaluation_id"),
}

# ## 唯一约束叫什么名字 —— **这个名字必须和迁移里那个一个字不差**
#
# 默认是 `uq_{表}_{列}_{列}…`,而 PostgreSQL 的标识符上限是 **63 字符**。
# 2026-10-04 撞上了:
#     uq_execution_policy_versions_project_id_application_id_entry_kind_version_no
#     = 78 字符 → SQLAlchemy 直接抛 IdentifierError
#
# 超长时**不能随便截**,也**不能加随机后缀** —— 这个名字要能被手写进迁移,
# 所以缩短必须是**确定性**的:超过上限就按「去掉每个列名里的 `_` 之后的首字母缩写」
# 兜底,而那个结果对同一组列永远一样。
# > 一个每次算出不同名字的约束,和一个稳定的,**在它建成功那一次上长得一模一样** ——
# > 而下一次 `alembic check` 会说「删掉这个、建那个」。
#
# ⚠️ 兜底的名字也**登记在这儿的注释里**,因为写迁移的人要照抄它:
#     execution_policy_versions + (project_id, application_id, entry_kind,
#     version_no) → `uq_execution_policy_versions_pi_ai_ek_vn`
_上限 = 63


def _唯一名(表, 组):
    长 = f"uq_{表}_{'_'.join(组)}"
    if len(长) <= _上限:
        return 长
    # 确定性缩写:每个列名取各段首字母(project_id → pi)。
    短 = f"uq_{表}_" + "_".join(
        "".join(seg[0] for seg in c.split("_") if seg) for c in 组)
    if len(短) > _上限:
        # 连缩写都超长 —— **抛,不截**。截出来的名字会和另一组列撞上,
        # 而撞名字的两条约束里只有一条建得起来。
        raise ValueError(
            f"唯一约束名 {短!r} 还是超过 {_上限} 字符 —— "
            f"**不截断**(截出来可能和另一组列撞名,而撞名时只有一条建得起来)。"
            f"给 {表} 换个短表名,或者在这儿加一条显式映射")
    return 短


_额外唯一 = {
    # 任务幂等键 —— **防重复训练/重复计费的命根子**。项目内唯一就够:
    # 幂等键是客户端给的,两个项目用同一个字符串是正常的。
    "training_jobs": [("project_id", "idempotency_key"), ("external_id",)],
    "jobs": [("project_id", "idempotency_key")],
    # 聊天标注(11-21):一轮问答只能标一条 —— 两个人同时给同一轮点「标注」,接口里的 if 都会看到「还没有」,靠库钉住
    "chat_annotations": [("project_id", "trace_id")],
    # 员工定时任务(11-22):同一条任务的同一期只跑一次 —— 两个 worker 同时扫到,靠库钉住
    "chat_task_runs": [("project_id", "chat_task_id", "period_key")],
    # 费用事件唯一键:唯一用量事件防重复计费
    "usage_ledger": [("project_id", "event_key")],
    # 索引成员:**同一个片段在一个构建里只出现一次。**
    # ⚠️ 这不是防御性编程,是 **Outbox 语义的必要配套** ——
    # `worker.py` 开头就写着「Outbox 的设计**保证**会有重复投递」,
    # 而没有这条约束,重复投递会造出两条同 (build, chunk) 的成员行:
    # `index_plan.算待做()` 会把同一个片段算两次,「陈旧成员」体检也会误报。
    # 有了它,写入才能用 `on conflict do nothing`(PostgreSQL 要求冲突目标
    # **精确匹配**一个唯一约束)。
    "index_members": [("project_id", "index_build_id", "chunk_id")],
    # ── 下面两条是 2026-10-01 补登记的,**补的是两条真约束差点被删掉** ─────
    #
    # 09-29 我手写迁移时**在库里建了这两条唯一约束,而没在这儿登记** ——
    # 于是 `alembic check` 一直红,而 10-01 我拿 `alembic revision --autogenerate`
    # 去对齐时,它生成的迁移**要把这两条删掉**(因为模型里没有它们)。
    #
    # > **autogenerate 做的是「让库跟上模型」—— 模型漏声明的时候,
    # > 它会安静地删掉一条真约束。** 照着跑一遍,库是「对齐」了,
    # > 而幂等和「一个应用只有一份候选」这两件事没了,**一句话都不会报**。
    #
    # `deployments` 的幂等键:`POST /deployments` 先按它查「这次是不是重发」。
    # 没有这条约束,两条同幂等键的部署能同时存在 ——
    # 而那时「这次部署是哪一条」有两个答案,**而且两次都返回成功**。
    "deployments": [("project_id", "idempotency_key")],
    # 一个应用**只有一份候选** —— 这条就是 `entities.py` 里那句
    # 「两份的话『出发布』出的是哪一份?」的落点。
    # 它原来只写在约束说明里,**而说明不建约束**。
    "application_drafts": [("project_id", "application_id")],
    # 向量:同一段文本 + 同一个模型 **只存一份**。
    # 这条约束就是「已完成片段不重复 Embedding」(§19.3)在**跨构建**层面的地基:
    # 检索配置改了要新建构建,但那次新建的向量可以全部复用 —— 一次都不用重跑。
    # ⚠️ 不带 `dim`:维度由 `model_id` 决定,把它放进唯一键等于承认
    # 「同一个模型可以产两种维度」,那正是要防的事。
    "embeddings": [("project_id", "text_hash", "model_id")],
    # 版本内容哈希:同一份内容不该在**同一个项目里**出现两个版本行
    # ⚠️ **两条,不是一条。** content_hash 那条防「同一份内容出现两个版本行」;
    # version_no 这条防「同一个 key 出现两个 v1」—— 后者原来是**缺的**,
    # 于是一段写死 version_no=1 的演示数据安静地造出了两个 v1,
    # 而抓到它的是一条测别的事情的断言(它拿「版本条数」当「最大版本号」的替身)。
    # 「版本号唯一且密集」是一堆地方都在隐含依赖的不变量 —— 依赖它就该钉住它。
    "prompt_versions": [("project_id", "key", "content_hash"),
                        ("project_id", "key", "version_no")],
    "glossary_versions": [("project_id", "key", "content_hash"),
                          ("project_id", "key", "version_no")],
    "entity_dict_versions": [("project_id", "key", "content_hash"),
                            ("project_id", "key", "version_no")],
    "route_versions": [("project_id", "key", "content_hash"),
                       ("project_id", "key", "version_no")],
    "intent_versions": [("project_id", "key", "content_hash"),
                        ("project_id", "key", "version_no")],
    "document_versions": [("project_id", "document_id", "content_hash")],
    "dataset_versions": [("project_id", "dataset_id", "content_hash")],
    "release_manifests": [("project_id", "application_id", "content_hash")],
    # 一条工作流只对应一个应用(10-26)—— 两个的话「生产在跑哪一版」有两个答案。workflow_id 为空的(Prompt / RAG 应用)不受影响
    "applications": [("project_id", "workflow_id")],
    # 任务事件按 job 内 seq 单调:SSE 续传靠它,重号会让客户端丢事件或重放
    "job_events": [("project_id", "job_id", "seq")],

    # ── 执行上限与防循环域(2026-10-04)──────────────────────────────
    #
    # ⚠️ **这四条是补登记的,而我是照着上面那段注释的原样又踩了一遍。**
    # 我手工把约束写进迁移、没登记在这儿,于是 CI 的 `alembic check` 报
    # `remove_constraint` —— **它想删掉我刚建的那四条真约束**。
    # 而那段教训(09-29 / 10-01 那两条)就躺在上面,离这儿不到 60 行。
    # > autogenerate 做的是「让库跟上模型」—— 模型漏声明的时候,
    # > **它会安静地删掉一条真约束**。
    #
    # 版本号在 (应用, 入口) 内单调:两个 v3 会让「生产引用哪一版」失去意义。
    # ⚠️ 带 `entry_kind` —— 门店 V3 和后台编排是**不同执行入口**(规格 §2.2),
    # 它们各自的版本号序列不该互相挤号。
    "execution_policy_versions": [
        ("project_id", "application_id", "entry_kind", "version_no")],
    # **一个任务一本账,所有 Run 段共享**(规格 §5.1)。
    # 不唯一的话,「重启后又开了一本」和「本来就是两个任务」长得一样 ——
    # 而前者正是规格 §6.3 点名禁止的「恢复时重新初始化成零」。
    "task_budget_ledgers": [("project_id", "task_ref")],
    # 额度追加的幂等键(规格 C45):同一个追加请求发两次,
    # **额度不许累计两份**。和上面 `deployments` / `jobs` 同一个形状。
    "budget_topups": [("project_id", "idempotency_key")],

    # ── Workflow / Agent 编排域 ─────────────────────────────────────
    # 版本号在父对象内单调:两个 v3 会让「生产引用哪一版」这句话失去意义
    "workflow_versions": [("project_id", "workflow_id", "version_no")],
    "agent_versions": [("project_id", "agent_id", "version_no")],
    "tool_versions": [("project_id", "tool_definition_id", "version_no")],
    "skill_versions": [("project_id", "name", "version_no")],
    "policy_versions": [("project_id", "name", "version_no")],
    # **运行事件 seq 在 Run 内单调唯一** —— SSE 按 after_seq 补发靠它(§17.2);
    # 重号会让前端丢事件,而丢掉的恰好可能是那条 tool.approval_required
    "run_events": [("project_id", "execution_run_id", "seq")],
    "run_checkpoints": [("project_id", "execution_run_id", "seq")],
    # **唯一执行键**(§8):(Run, node_id, 循环路径, 列表项, 尝试次数)算出来的键。
    # 它是「同一个节点不被执行两次」在数据库层的落点 —— 不靠调度器记得。
    "run_steps": [("project_id", "execution_key")],
    # **逻辑动作键唯一**(§17.3):传输重试复用同一行,不是插第二行。
    # 这一条唯一约束就是「恢复后不重复写」的地基 —— 没有它,
    # 幂等只存在于代码的 if 里,而进程可以死在那个 if 之前。
    "tool_invocations": [("project_id", "logical_action_id"),
                         ("project_id", "idempotency_key")],
    "execution_runs": [("project_id", "idempotency_key")],
    "bridge_calls": [("project_id", "idempotency_key")],
    # 账号绑定一对一(2026-10-24):两个方向各一条 —— 少了哪条都会退化成多对一,
    # 而多对一的绑定在列表上照样每行一个名字,看不出有人被绑了两次
    "staff_bindings": [("project_id", "user_id"), ("project_id", "lanxiu_staff_code")],
    # 一条工作流只有一份定时 —— 两份会让同一期按两套规则各发起一次
    "workflow_schedules": [("project_id", "workflow_id")],
    # 一个版本一行标记 —— 两行的话「它叫什么、删没删」各说各的
    "workflow_version_marks": [("project_id", "version_id")],
    # 聊天助手一个角色一行 —— 两行的话聊天站(第 2 步)不知道该读哪一行
    "chat_assistants": [("project_id", "role_key")],
    "chat_assistant_versions": [("project_id", "chat_assistant_id", "version_no")],
    # 密钥按哈希认 —— 两行同一个哈希的话,一把密钥会被认成两把(谁的上限、绑哪个应用都说不清)
    "access_keys": [("project_id", "lookup_hash")],
    # 意见单:一个人对一轮只一条 —— 两条的话「他到底觉得有没有帮助」各说各的,有帮助比例的分母也被撑大
    # (独立建议 chat_trace_ref 为空,PG 把 NULL 当互不相同 —— 它的防重要靠提交幂等键,做独立建议入口时一起加)
    "chat_handoffs": [("project_id", "chat_trace_ref")],
    "opinions": [("project_id", "chat_trace_ref", "asker_staff_code"), ("project_id", "asker_staff_code", "submit_ref")],
    # 执行故障上报(2026-10-25):一轮只一张单 —— 聊天站同一轮会推不止一次
    "trace_incidents": [("project_id", "trace_id")],
    # 能力档案(11-12):同项目里名字不重复 —— 两份同名档案,问题单挂哪一份、看板按哪一份数都说不清
    "capability_profiles": [("project_id", "name")],
    # 上线验收(11-12,W41):同项目里一个场景编号一行 —— 两行 S3 的话「S3 签了没有」有两个答案;
    # 试点设置一个项目一行 —— 两行的话「从哪天算两周」有两个答案。种子写入靠这两条做 on conflict do nothing
    "acceptance_items": [("project_id", "scenario_code")],
    "acceptance_pilots": [("project_id",)],
    # **一个 revision 只能有一个决定**(§12.2):两个审批者同时点批准,
    # 第二个撞唯一键 → 返回冲突和最新状态,而不是两条都记下来。
    # 「要求补充」之后 revision 前进,于是下一轮还能再批 —— 这正是想要的。
    "human_decisions": [("project_id", "human_request_id", "request_revision")],
    # 一个对象一份草稿。PostgreSQL 把多个 NULL 当互不相同,所以
    # (project_id, workflow_id) 唯一**不会**妨碍一堆 workflow_id 为空的 agent 草稿。
    "graph_drafts": [("project_id", "workflow_id"), ("project_id", "agent_id")],
    # 产出监督(2026-10-10):同一份产出的同一版只记一行 —— 重复上报不许变成两条,
    # 否则打回会挂在其中一条上,而另一条在列表里看起来「正常」
    "artifacts": [("project_id", "external_ref", "version_no")],
    # 评测派发(11-05):同一次评测里,一道题 × 一边 × 一轮只派一次 —— 重派会让「两轮」变成三轮,波动算错
    "evaluation_runs": [("project_id", "evaluation_id", "sample_id", "variant_code", "round_no")],
}


# ── 值域约束:**能用约束表达的,不要用判据表达**(2026-10-08 加这个机制)──
#
# 这个文件原来没有 CHECK 的入口,于是「rating 只能是 1-5」只能写在接口里 ——
# 而这个仓库最反复的一条教训正是:
# > **规矩写在代码的 if 里 ≠ 结构上拦住。**
# 接口是一个写入方,下一个写入方(脚本、补数据的 SQL、将来 chat 那条链)
# 不会经过那个 if,**而写进去的 7 分在列表上和 4 分长得一模一样**。
#
# ⚠️ 这里只放**值域**(枚举、区间)。跨行、跨表的性质不要放进来:
# CHECK 看不到别的行,写得出来也拦不住。
_额外检查 = {
    # 访问密钥(11-03):绑工作流 / 绑聊天助手**二选一** —— 两个都填,一把密钥能调两样;都空,它什么都调不了却照样能发
    # 意见单(11-04,口径照意见收集 PRD §3.2 / §5.1):枚举只收这几个 —— 拼错的值会自成一档,受理台按状态筛时它哪一档都不算
    # 告警(11-04):枚举只收这几个;次数 / 分钟有上下限 —— 一条「连续 0 次就报」的规则等于每轮都报
    "alert_rules": [
        ("ck_alert_rules_metric", "metric_code in ('终态成功率', '写入办成率', '失败次数', '端到端P95秒', '每个办成任务成本', '算不出金额笔数', '门店月费用', '意见超时条数', '日志用量占比')"),
        ("ck_alert_rules_direction", "direction_code in ('低于', '高于')"),
        ("ck_alert_rules_window", "window_minutes between 5 and 10080"),
        ("ck_alert_rules_min_sample", "min_sample_count >= 1"),
        ("ck_alert_rules_counts", "trigger_count between 1 and 20 and recover_count between 1 and 20"),
        ("ck_alert_rules_dedupe", "dedupe_minutes between 5 and 10080"),
    ],
    # 第二个正式项目的门(11-05)
    "projects": [
        ("ck_projects_kind", "kind_code in ('正式', '演示', '测试')"),
    ],
    # 评测派发(11-05):老评测 / 老逐题回填「外部登记」,两列从此不许空(并行会话提醒:可空的话「老数据」和「漏写」是同一个 NULL)
    "evaluations": [
        ("ck_evaluations_executor", "executor_code in ('外部登记', '后台派发')"),
        ("ck_evaluations_dispatch", "executor_code <> '后台派发' or (timeout_minutes between 1 and 1440 and cost_cap_amount > 0 and rounds_count between 1 and 5)"),
    ],
    "evaluation_items": [
        ("ck_evaluation_items_variant", "variant_code in ('外部登记', '候选', '基线')"),
        ("ck_evaluation_items_round", "round_no between 1 and 5"),
    ],
    "evaluation_runs": [
        ("ck_evaluation_runs_variant", "variant_code in ('候选', '基线')"),
        ("ck_evaluation_runs_round", "round_no between 1 and 5"),
    ],
    "alert_incidents": [
        ("ck_alert_incidents_status", "status in ('触发中', '已恢复', '已处理')"),
        ("ck_alert_incidents_handled", "status <> '已处理' or (handled_at is not null and note is not null)"),
    ],
    "opinion_events": [
        # 「重新归并」(11-12,问题单做出来之后):已关联问题 → 核实中,要写为什么(不在下一条的免写名单里)
        ("ck_opinion_events_action", "action_code in ('开始核实', '请求补充', '关联问题', '答复', '不采纳', '重开', '提的人补充', '提为样本', '店长通过', '店长退回', '重新归并')"),
        # 不采纳 / 重开 / 请求补充 / 答复 一定要写为什么(给提的人看的那句话也在这里)
        ("ck_opinion_events_note", "action_code in ('开始核实', '关联问题', '提的人补充', '店长通过') or note is not null"),
    ],
    # 知识修订申请(11-17,W28):状态枚举和「到了这个状态就必须有」—— 接口里拦 422,库这一层再钉一次
    "knowledge_revisions": [
        ("ck_knowledge_revisions_status", "status in ('待审', '已采纳', '已驳回', '已合并')"),
        ("ck_knowledge_revisions_reviewed", "status = '待审' or (reviewed_by is not null and reviewed_at is not null)"),
        ("ck_knowledge_revisions_rejected_note", "status <> '已驳回' or review_note is not null"),
        ("ck_knowledge_revisions_merged", "status <> '已合并' or merged_at is not null"),
    ],
    # 问题单(11-12,PRD §4.2 / §5.2):枚举从 issue_flow.py 拼;三条「到了这个状态就必须有」的字段 ——
    # 接口里也拦(422),库这一层再钉一次:下一个写入方(补数据的 SQL、脚本)不会经过接口那个 if
    "issues": [
        ("ck_issues_status", "status in " + _问.sql_枚举(_问.状态们)),
        ("ck_issues_root_cause_type", "root_cause_type is null or root_cause_type in " + _问.sql_枚举(_问.根因类别们)),
        ("ck_issues_root_cause_status", "root_cause_status in " + _问.sql_枚举(_问.核实状态们)),
        # 没分类就说「原因已证实」—— 证实的是什么?
        ("ck_issues_proven_has_type", "root_cause_status <> '原因已证实' or root_cause_type is not null"),
        # 搁置不计已解决,而且要说为什么、什么时候再看(PRD「记录理由、责任人及重新评估日期」)
        ("ck_issues_shelved", "status <> '已搁置' or (shelve_reason is not null and reevaluate_date is not null)"),
        # 重复 ⇔ 指向主问题;不能指自己
        ("ck_issues_duplicate", "(status = '已重复') = (duplicate_of_issue_id is not null)"),
        ("ck_issues_not_self_duplicate", "duplicate_of_issue_id is null or duplicate_of_issue_id <> id"),
        # 关闭要处理说明 + 完成证据(文字)。11-12 起「这一轮的验证记录通过 + 发布记录已生效」由接口在「关闭」那一步查
        # (跨表,CHECK 看不到别的行);记录 id 记进那一行时间线的变化里
        ("ck_issues_closed", "status <> '已验证关闭' or (resolution_note is not null and completion_evidence_note is not null)"),
        ("ck_issues_reopen_count", "reopen_count >= 0"),
    ],
    "issue_events": [
        ("ck_issue_events_action", "action_code in " + _问.sql_枚举(_问.全部事件动作)),
        ("ck_issue_events_note", "action_code not in " + _问.sql_枚举(_问.要说明的动作) + " or note is not null"),
    ],
    # 上线验收(11-12,W41):结论 / 动作从 acceptance_flow.py 拼。接口里也拦(422 / 409),
    # 库这一层再钉一次:下一个写入方(补数据的 SQL、脚本)不经过接口那个 if,而一条没签字人的「已签」在页面上和真签了的长得一样
    "acceptance_items": [
        ("ck_acceptance_items_verdict", "verdict in " + _验.sql_枚举(_验.结论们)),
        # 下了结论要说清谁在哪天验的
        ("ck_acceptance_items_tested", "verdict = '待验' or (tested_by is not null and tested_date is not null)"),
        # 签字人和签字时间成对
        ("ck_acceptance_items_signed_pair", "(signed_by is null) = (signed_at is null)"),
        # 只签「通过」的
        ("ck_acceptance_items_signed_passed", "signed_by is null or verdict = '通过'"),
    ],
    "acceptance_events": [
        ("ck_acceptance_events_action", "action_code in " + _验.sql_枚举(_验.事件动作们)),
        ("ck_acceptance_events_note", "action_code not in " + _验.sql_枚举(_验.要说明的动作) + " or note is not null"),
        # 只有「设试点起算日」「就绪豁免」不挂场景;其余每一步都得说清是哪一条
        ("ck_acceptance_events_item", "(action_code in " + _验.sql_枚举(_验.不挂场景的动作) + ") = (acceptance_item_id is null)"),
    ],
    # 能力档案(11-12,PRD §4.4):枚举从 capability_flow.py 拼。依赖清单要是数组(空清单 [] 也行,不许塞个对象 / 裸串)
    "capability_profiles": [
        ("ck_capability_profiles_status", "status in " + _能.sql_枚举(_能.状态们)),
        # 试点中 / 已启用 必须说得出验过什么 —— 只钉「写了」,写得够不够是 PRD §10 的验证门槛(没拍)
        ("ck_capability_profiles_scope", "status not in ('试点中', '已启用') or verified_scope_note is not null"),
        ("ck_capability_profiles_deps", "jsonb_typeof(dependencies) = 'array'"),
    ],
    "capability_profile_events": [
        ("ck_capability_profile_events_action", "action_code in " + _能.sql_枚举(_能.全部事件动作)),
        ("ck_capability_profile_events_note", "action_code not in " + _能.sql_枚举(_能.要说明的动作) + " or note is not null"),
    ],
    # 改进验证记录(11-12,PRD §4.3):状态从 improvement_flow.py 拼;「通过」必须三组都在、记了审批人和时刻;三组不许是同一条评测
    "issue_verifications": [
        ("ck_issue_verifications_status", "status in " + _改.sql_枚举(_改.验证记录状态们)),
        ("ck_issue_verifications_passed", "status <> '通过' or (repro_evaluation_id is not null and regression_evaluation_id is not null"
                                          " and holdout_evaluation_id is not null and approver_ref is not null and concluded_at is not null)"),
        ("ck_issue_verifications_distinct", "(repro_evaluation_id is distinct from regression_evaluation_id or repro_evaluation_id is null)"
                                            " and (repro_evaluation_id is distinct from holdout_evaluation_id or repro_evaluation_id is null)"
                                            " and (regression_evaluation_id is distinct from holdout_evaluation_id or regression_evaluation_id is null)"),
    ],
    # 改进发布记录(11-12):种类 / 状态从 improvement_flow.py 拼;关联对象和种类对得上;发布那一行 PRD 列的几样必须写;
    # 已生效必须带实际采用回执;回滚那一行指着被回滚的那条、写了触发原因、一建就是「已回滚」
    "issue_releases": [
        ("ck_issue_releases_event", "event_code in " + _改.sql_枚举(_改.发布事件们)),
        ("ck_issue_releases_target_type", "target_type in " + _改.sql_枚举(_改.发布对象种类们)),
        ("ck_issue_releases_status", "status in " + _改.sql_枚举(_改.发布记录状态们)),
        ("ck_issue_releases_target", "(target_type = '应用发布清单') = (release_manifest_id is not null)"
                                     " and (target_type = '聊天助手版本') = (chat_assistant_id is not null and chat_assistant_version_no is not null)"),
        ("ck_issue_releases_publish", "event_code <> '发布' or (" + " and ".join(f"{列} is not null" for _, 列 in _改.发布必填) + ")"),
        ("ck_issue_releases_effective", "status <> '已生效' or (adoption_snapshot is not null and effective_at is not null)"),
        ("ck_issue_releases_rollback", "(event_code = '回滚') = (rollback_of_id is not null)"
                                       " and (event_code = '回滚') = (status = '已回滚')"
                                       " and (event_code <> '回滚' or rollback_trigger_note is not null)"),
    ],
    "chat_handoffs": [
        ("ck_chat_handoffs_status", "status in ('待处理', '已处理')"),
        ("ck_chat_handoffs_handled", "(status = '已处理') = (handled_at is not null)"),
    ],
    "opinions": [
        ("ck_opinions_source", "source in ('问答', '执行失败', '独立建议')"),
        # 独立建议不挂任何一轮;挂了一轮的就不是独立建议 —— 不编造关联(PRD §6「无 trace 的独立建议允许受理,不编造关联」)
        ("ck_opinions_trace", "(source = '独立建议') = (chat_trace_ref is null)"),
        ("ck_opinions_verdict", "verdict in ('有帮助', '有问题', '建议')"),
        # 独立建议 = 评价记成「建议」,而且**必须带提交键**(它没有那一轮可以拿来防重)
        ("ck_opinions_suggest", "(source = '独立建议') = (verdict = '建议')"),
        ("ck_opinions_submit_ref", "source <> '独立建议' or submit_ref is not null"),
        ("ck_opinions_failed", "source <> '执行失败' or verdict = '有问题'"),
        # 「有问题」「建议」必须分类、必须写一句;「有帮助」不许带类 —— 否则按类筛会漏掉没分类的那些
        ("ck_opinions_problem", "(verdict <> '有帮助') = (problem_type is not null)"),
        ("ck_opinions_problem_note", "verdict = '有帮助' or note is not null"),
        ("ck_opinions_problem_type", "problem_type is null or problem_type in "
                                     "('答错', '没答全', '证据不支持', '查错对象', '太慢或失败', '不好操作', '新增能力', '其他')"),
        ("ck_opinions_impact", "impact_type is null or impact_type in ('仅影响本次', '反复出现', '影响业务办理')"),
        ("ck_opinions_status", "status in ('待受理', '待补充', '核实中', '已关联问题', '已答复', '不采纳', '已撤回')"),
        # 11-12:「已关联问题」⇔ 指着一张问题单 —— 一条已关联却说不出关联到哪张的意见,在清单上和真关联了的长得一样
        ("ck_opinions_issue", "(status = '已关联问题') = (issue_id is not null)"),
    ],
    "access_keys": [
        ("ck_access_keys_target", "(application_id is null) <> (chat_assistant_id is null)"),
        ("ck_access_keys_cap", "daily_cap_amount > 0"),
        # 有效期最长 1 年(用户 11-04 拍)—— 轮换只会把它缩短,不会拉长
        ("ck_access_keys_expiry", "expires_at > created_at and expires_at <= created_at + interval '366 days'"),
    ],
    # 产出监督(2026-10-10):类型 / 状态只收这几个值 —— 一个拼错的值会自成一档,
    # 而列表筛选时它既不算「待执行」也不算「已执行」,看起来就是没有
    "artifacts": [
        ("ck_artifacts_kind", "kind in ('报告', '建议')"),
        ("ck_artifacts_generation_type", "generation_type is null or generation_type in ('模型', '规则', '对话')"),
        ("ck_artifacts_version_no", "version_no >= 1"),
    ],
    "trace_incidents": [
        # 只有这两种是「换模型也没用」的(agentsite/model_route.py 该上报吗);别的问题走升级,不上报
        ("ck_trace_incidents_kind", "kind in ('环境故障', '撞花费上限')"),
        ("ck_trace_incidents_status", "status in ('待处理', '已处理')"),
    ],
    # 定时(2026-10-26):周期只有这几种,口径在 runtime/定时.py —— 库里多一种它就算不出该跑哪一期(11-16 加「时」)
    "workflow_schedules": [
        ("ck_workflow_schedules_cadence", "cadence in ('日', '周', '月', '时')"),
    ],
    # 测试样例(2026-10-26):来路只有两种 —— 另起一种说法(「导入」之类)要先在这里登记,不许悄悄写进去
    "workflow_test_samples": [
        ("ck_workflow_test_samples_source", "source in ('手填', '来自运行')"),
    ],
    "bridge_calls": [
        ("ck_bridge_calls_status", "status in ('待执行', '已执行', '执行失败')"),
        # 名单只在 runtime/桥工具.py 一处 —— 名单外的单在库这一层就记不进去
        ("ck_bridge_calls_tool_name", "tool_name in (" + ", ".join(f"'{n}'" for n in _桥.全部) + ")"),
    ],
    "artifact_decisions": [
        ("ck_artifact_decisions_action", "action in ('打回')"),
        ("ck_artifact_decisions_status", "status in ('待执行', '已执行', '执行失败')"),
        ("ck_artifact_decisions_result",
         "result is null or result in ('已重写', '已标记', '执行失败')"),
    ],
    "retrieval_runs": [
        # 5 档评价。**NULL 允许**(还没人评)—— 而 NULL 不是 0 分:
        # 「还没人评」和「评了最低档」在一个 0 上长得一模一样。
        ("ck_retrieval_runs_rating_1_5", "rating is null or (rating between 1 and 5)"),
        # 来源写成枚举是有意的:接一个新来源的那天要改这一行 + 出一个迁移,而那正好是「它真的接上了」的一个落点。
        # 11-20 加「工作流」(迁移 a3c7e1b2d4f6):知识检索节点做通,每次检索照召回测试存一条 —— 第一次真跑就撞上这条约束,记录没存上,正好是这个落点
        ("ck_retrieval_runs_source", "source in ('检索实验室', 'chat', '工作流')"),
        # 答案四档。后两档都让答案是空的,**而一个是选择、一个是故障**。
        ("ck_retrieval_runs_answer_status",
         "answer_status in ('答了', '证据不够', '这次没要', '跑不成')"),
    ],
}


def _建一张(e):
    名 = e["名"]
    字段 = list(dict.fromkeys(EN.该有的通用字段(e) + e["关键字段"]))
    范围内 = e["范围"] in (EN.项目级, EN.子对象)
    列 = [_列(f, 范围内, 表=名) for f in 字段]
    约束 = []

    # ── 主键:项目范围内的表用 (project_id, id) 复合主键 ────────────
    # 这样外键也能带上项目范围,**跨项目引用在数据库层就不成立**。
    #
    # ⚠️ 判据是 **范围**,不是「字段里有没有 project_id」。第一版按字段判,
    # 于是 memberships 也被拖进了复合主键 —— 而它是组织级的,按设计
    # **允许 project_id 为空**(一个人可以是组织级成员)。主键列不能为空,
    # 于是契约说「可空」、库里却是 NOT NULL,`alembic check` 每次都报漂移。
    # 这是「判据恰好长这样,而不是按含义」的一个实例。
    if e["范围"] in (EN.项目级, EN.子对象):
        约束.append(PrimaryKeyConstraint("project_id", "id", name=f"pk_{名}"))
    else:
        约束.append(PrimaryKeyConstraint("id", name=f"pk_{名}"))
        if 名 == "memberships":
            # 组织级成员:project_id 可空。唯一性按 (组织, 项目, 人) ——
            # PostgreSQL 的唯一约束把多个 NULL 当成互不相同,所以这里
            # **拦不住「同一个人两条组织级成员记录」** —— 那条要靠部分唯一索引,
            # 留给实现权限那一步(§17.4 第 3 步),现在先把话写在这儿。
            约束.append(UniqueConstraint("organization_id", "project_id", "user_id",
                                         name="uq_memberships_org_proj_user"))

    # ── 每张带 project_id 的表,自动挂一条指向 projects 的复合外键 ──
    # ⚠️ **这条不能靠登记表里的「依赖」**。第一版只从 依赖 建外键,结果是:
    # 大多数项目级表根本没有指向 projects 的外键 —— 攻击测试里
    # 「编一个不存在的 project_id」**直接写进去了**。
    # 于是「跨项目引用在数据库层不成立」这句话对大部分表根本不成立,
    # 而表建得好好的,什么都看不出来。
    # 现在改成**结构性的**:带 project_id 就必须能证明这个项目存在、且属于那个组织。
    if 名 not in ("organizations", "projects") and "project_id" in 字段:
        约束.append(ForeignKeyConstraint(
            ["organization_id", "project_id"], ["projects.organization_id", "projects.id"],
            name=f"fk_{名}_projects", ondelete="RESTRICT"))
    elif 名 == "projects":
        # 子表要按 (organization_id, id) 引用它,所以这一对必须唯一
        约束.append(UniqueConstraint("organization_id", "id", name="uq_projects_org_id"))

    # ── 外键:能带项目范围的就带 ───────────────────────────────────
    for 父 in e["依赖"]:
        try: 父e = EN.找(父)
        except KeyError: continue
        if 父 == 名: continue                      # 自引用(如清单指向上一版)先不加约束
        # projects 已经被上面那条**自动规则**覆盖了 —— 再从依赖表建一次会撞名字
        # (memberships 同时把 projects 列成依赖,于是生成了两个 fk_memberships_projects)
        if 父 in ("projects", "organizations"): continue
        父字段 = f"{父.rstrip('s')}_id" if not 父.endswith("ies") else 父[:-3] + "y_id"
        # ⚠️ **先查显式映射** —— 见文件末尾 `_依赖列` 那段。
        # 按表名推列名推不出「同一个列名指向两张不同父表」的情况
        # (`connection_id` 在 `tool_versions` 指 capability_connections、
        #  在 `connection_versions` 指 model_connections),
        # 而推不出来的表现是下面那句 `continue` —— **静默不建外键**。
        # 2026-10-02 查出来这两处因此**一直没有外键**(库里实测:
        # 46 行有效引用、0 行坏引用,所以补外键是安全的收紧)。
        # 盯这件事的判据是 `tools/fk_dep_check.py`:
        # 每一处「声明了依赖却没建成外键」都要在那里点名 + 写理由。
        显式 = _依赖列.get((名, 父))
        if isinstance(显式, tuple):
            # 一张父表多列(见 `_依赖列` 里 issue_verifications 那条):每列一条,名字带列名免得撞
            for 本列 in 显式:
                if 本列 not in 字段:
                    raise ValueError(f"{名} 的 `_依赖列` 点了 {本列},而它不在字段里 —— **不静默跳过**")
                约束.append(ForeignKeyConstraint(
                    ["project_id", 本列], [f"{父}.project_id", f"{父}.id"],
                    name=f"fk_{名}_{本列}", ondelete="RESTRICT"))
            continue
        候选 = ([显式] if 显式 and 显式 in 字段
              else [c for c in (父字段, f"{父[:-1]}_id") if c in 字段])
        if not 候选: continue
        本列 = 候选[0]
        父有项目 = "project_id" in EN.该有的通用字段(父e)
        if 父有项目 and "project_id" in 字段:
            约束.append(ForeignKeyConstraint(
                ["project_id", 本列], [f"{父}.project_id", f"{父}.id"],
                name=f"fk_{名}_{父}", ondelete="RESTRICT"))
        else:
            约束.append(ForeignKeyConstraint(
                [本列], [f"{父}.id"], name=f"fk_{名}_{父}", ondelete="RESTRICT"))

    for 组 in _额外唯一.get(名, []):
        if all(c in 字段 for c in 组):
            约束.append(UniqueConstraint(*组, name=_唯一名(名, 组)))

    for 名字, 表达式 in _额外检查.get(名, []):
        约束.append(CheckConstraint(表达式, name=名字))

    t = Table(名, metadata, *列, *约束)

    # ── 索引(规格 §18「索引建议」)──────────────────────────────────
    if "project_id" in 字段 and "updated_at" in 字段:
        Index(f"ix_{名}_proj_updated", t.c.project_id, t.c.updated_at.desc())
    if "project_id" in 字段 and "status" in 字段:
        Index(f"ix_{名}_proj_status", t.c.project_id, t.c.status)
    if 名 == "traces":
        # Trace 时间 + 应用:排查问题总是「这个应用最近出了什么事」
        Index("ix_traces_started_app", t.c.started_at.desc(), t.c.application_id)
    if "content_hash" in 字段:
        Index(f"ix_{名}_hash", t.c.content_hash)
    if 名 == "index_builds":
        # 「这份输入有没有构建过」—— 续做判定(§19.3)的主查询走它。
        # ⚠️ 这条**必须和迁移里那条同名同列**:少声明它,`alembic check` 会说
        # 「检测到新的 remove_index」—— 那是好的红,它逼着契约和迁移对齐。
        # (2026-09-27 就是这么红的一次:我在迁移里建了索引,契约里忘了声明。)
        Index("ix_index_builds_proj_kb_input", t.c.project_id,
              t.c.knowledge_base_id, t.c.input_hash)
    # ⚠️ 下面两条同样是**补登记的**(2026-10-04),原因和 `_额外唯一` 末尾那段一样:
    # 我在迁移里建了索引、这儿忘了声明,`alembic check` 就报 `remove_index`。
    # 这个文件里**同一个坑记了两次**(09-27 索引、10-01 约束),而我是第三次。
    if 名 == "policy_instance_receipts":
        # 「这个实例最近报的是哪一版」—— 策略解析每次都要查它,
        # 而它还要按 `loaded_at` 算回执年龄(规格 §10.2 的「过期回执标陈旧」)。
        Index("ix_receipt_by_instance", t.c.project_id, t.c.instance_ref,
              t.c.loaded_at)
    if 名 == "traces":
        # 「这个任务的所有 Run 段」—— 预算账本按任务共享,
        # 查「这一本账被哪几段用过」走它。
        Index("ix_traces_task", t.c.project_id, t.c.task_ref)
        # 11-21(复审 P2-08):调用链列表按「项目 + 入口 + 开始时间倒序」翻页,原来走 ix_traces_task 的位图扫再排序
        Index("ix_traces_proj_kind_started", t.c.project_id, t.c.entry_kind, t.c.started_at.desc())
    if 名 == "human_requests":
        # 11-21 门店分开:列表按 (project_id, store_id) 筛 —— 迁移 b7d2e9f1a3c5 建的那条索引,这里登记一份,alembic check 才对得上
        Index("ix_human_requests_proj_store", t.c.project_id, t.c.store_id)
    if 名 in ("spans", "usage_ledger"):
        # 11-21(复审 P2-08):调用链列表每一行都要数 spans / 汇总 usage_ledger,原来 spans 没有 (project_id, trace_id) 索引 → 每行全表扫,
        # 50 行就 1.2 秒(空闲时实测);加了之后走索引
        Index(f"ix_{名}_proj_trace", t.c.project_id, t.c.trace_id)
    if 名 == "workflows":
        # 同一个项目里**同一个技能同时只能被一条工作流接管**(2026-10-24 聊天接管开关)。
        # 用库的部分唯一索引钉住,不只靠接口里的 if:两个人同时拨开两条,两个 if 都会看到「还没有」
        from sqlalchemy import text as _t
        Index("uq_workflows_one_takeover", t.c.project_id, t.c.takeover_skill_name,
              unique=True, postgresql_where=_t("chat_takeover_enabled"))
    if 名 == "artifact_decisions":
        # 同一份产出**同时只能有一条待执行的打回**(2026-10-10)。用库里的部分唯一索引钉住,
        # 不只靠接口里那个 if:两个人同时点打回,两个 if 都会看到「还没有」——
        # 而两条待执行的打回会让澜绣那边重写两次,第二次覆盖第一次,看起来都正常
        from sqlalchemy import text as _t
        Index("uq_artifact_decisions_one_pending", t.c.project_id, t.c.artifact_id,
              unique=True, postgresql_where=_t("status = '待执行'"))
    return t


# 建表顺序按依赖拓扑 —— 外键要求父表先存在
def _排序():
    剩, 出, 已 = list(EN.实体表), [], set()
    while 剩:
        动 = False
        for e in list(剩):
            if all(d in 已 or d == e["名"] for d in e["依赖"]):
                出.append(e); 已.add(e["名"]); 剩.remove(e); 动 = True
        if not 动:
            # **环要当场报出来**,不许静默按原顺序建 —— 那样只会在建表时炸一个
            # 看不懂的外键错误,而真正的问题是依赖成环
            raise ValueError(f"实体依赖成环,建不出来:{[e['名'] for e in 剩]}")
    return 出


表们 = {e["名"]: _建一张(e) for e in _排序()}


def 概况():
    return dict(表数=len(表们),
                列数=sum(len(t.columns) for t in 表们.values()),
                外键数=sum(len(t.foreign_key_constraints) for t in 表们.values()),
                唯一约束数=sum(1 for t in 表们.values() for c in t.constraints
                              if c.__class__.__name__ == "UniqueConstraint"),
                索引数=len(metadata.info.get("_", [])) or sum(len(t.indexes) for t in 表们.values()))
