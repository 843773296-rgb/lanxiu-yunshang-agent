#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 运行时 —— **模型提出行动,程序校验、执行、记录和限制**
(规格 §10、§9.5、§9.6、附录 A-4)。

## 这个文件在守的那条线

规格 §2 最后两段说得最清楚:

> 模型输出「调用工具」是**请求**;**真正执行接口、写文件或创建记录的是服务端运行时**。
> 模型输出「完成」是**候选结论**,程序还需核验格式、文件或业务结果。

所以这个循环里有两个地方**绝不能省**:

① 模型说要调工具 → 交给 **`tool_gateway.执行()`**,不自己发请求。
   网关是唯一的门(§16.1),绕过它就等于「这个 Agent 能做什么」没有任何地方说得清。

② 模型说做完了 → 过 **`_核验完成()`**,不直接返回。
   §10.2 那五条区分在这儿落地,其中最贵的一条是:
   「模型输出『我已保存报告』,**必须核对合法 artifact_ref、对象存储记录与文件访问**;
   **缺证据不能标成功**」。

> **一个把「模型说完成了」当成完成的系统,它的成功率数字没有任何含义。**

## 计数为什么要含修复请求

§9.6:「最大模型回合数:**一次模型请求算一回合,包括修复与 fallback 请求**」。
只数「正常」请求的话,一个反复修 JSON 格式的 Agent 可以无限跑 ——
而账单上那些调用是真的。

## 为什么「拒绝」是正常结果

网关拒绝之后,结果**回传给模型**,让它在剩余合法范围内改方案(§12.2)。
但有一条硬规矩:**默认禁止它对同一个被拒绝的副作用不断换说法重复申请**(§12.2)。
这里落成:同一个 (工具名, 参数摘要) 被拒之后再申请一次就停,并写明依据。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "contract"))
import dsl as DS  # noqa: E402
import tool_gateway as G  # noqa: E402
import 桥工具  # noqa: E402
import capabilities as CAP  # noqa: E402

# 模型响应的动作类型。**按提供商的正式动作类型解析,不解析自由文本**(附录 A-4)。
# §10.1:「模型给出普通文字计划,只能显示为计划;
# 没有合法工具请求时**不能自作主张执行文案中的命令**。」
要调工具 = "tool_use"
要问人 = "clarify"
说完成了 = "finish"
只是说话 = "text"


def _动作(响应):
    """认出模型这次要干什么。**认不出的当「只是说话」** ——
    而「只是说话」不会触发任何执行,所以这个兜底方向是安全的。

    ⚠️ 反过来(认不出就猜成工具调用)会让一段恰好长得像命令的文字被执行。
    """
    if not isinstance(响应, dict):
        return 只是说话
    if 响应.get("tool_calls"):
        return 要调工具
    if 响应.get("clarification"):
        return 要问人
    if 响应.get("finish"):
        return 说完成了
    return 只是说话


def _核验完成(候选, 输出Schema, 必要证据, *, 产物在吗, 账本, 必须做的动作=()):
    """模型说完成了 —— **程序来核**。返回 (行不行, [问题])。

    §10.2 那五条区分在这里落地。顺序是从便宜到贵:先查结构,再查证据,最后查外部。
    """
    坏 = []
    # ① 结构:符合 Schema ≠ 事实正确,但**不符合 Schema 连候选都不算**
    错 = G.校验Schema(候选, 输出Schema or {})
    if 错:
        坏.append(f"输出不符合契约:{'; '.join(错[:3])}")
    # ② 必要字段里的证据引用不能空 —— 一个 evidence_refs=[] 的报告
    #    在 Schema 上完全合法
    for 键 in 必要证据 or []:
        v = (候选 or {}).get(键)
        if not v:
            坏.append(f"{键} 是空的 —— **「有出处」不能只是一句话**"
                      f"(§9.4:默认返回带来源的检索结果)")
    # ③ **模型说它保存了文件 → 去看文件在不在**(§10.2 最贵的那一条)
    for ref in (候选 or {}).get("artifacts") or []:
        if not 产物在吗(ref):
            坏.append(f"声明的产物 {ref!r} **实际不存在或读不到** —— "
                      f"「我已保存报告」不算证据(§10.2)")
    # ④ **必须做的动作真的做了吗** —— 判据落在账本上,不听模型说
    for 动作 in 必须做的动作 or []:
        做过 = any(e["工具"] == 动作 and e["状态"] == "succeeded"
                  for e in (账本.条目.values() if 账本 else []))
        if not 做过:
            坏.append(f"任务要求必须执行 {动作},而账本里没有一条成功记录 —— "
                      f"**判据在账本上,不在模型的话里**")
    return (not 坏), 坏


def 跑一个agent(配置, 输入, *, 适配器, 工具目录, 有效范围, 账本=None,
              记事=None, 产物在吗=None, 批准查询=None, run_id="run",
              系统=None, 执行策略=None, 恢复=None, 要人批=None):
    """跑一个 Agent 到终止。返回规格 §10.2 点名要保留的那一套。

    `配置` = agent_versions 上那份(task_template / tools / limits / output_schema /
             completion_criteria / incomplete_strategy)。
    `适配器` = {"model": fn(消息们, 工具定义们) -> 响应, <工具适配器名>: fn(参数) -> 结果}
    `产物在吗(ref) -> bool` 由调用方给 —— **运行时不自己判文件在不在**
             (它拿不到对象存储的权限上下文)。
    `恢复` = 上次挂起时返回的 {"检查点": …} 加上 {"结果": 桥回执}(11-06 断点续跑)。
             给了就从断点接着跑:挂起的那个工具调用**直接拿回执当结果,不再过网关**
             (闸在挂起前已经全过了;写工具的账本停在「已提交」,再过网关会被当成「结果不明」拒掉 ——
             那条拦截本来就是防重复写的)。
    工具适配器抛 `tool_gateway.要等` → 返回 execution_status="waiting_external" + 检查点 + 等待载荷,
    调用方存起来、挂起运行;回执来了带着 `恢复` 再调一次。
    `要人批(调, 摘, 契) -> bool` = 这个写工具走**当场审批**吗(用户 11-06 拍:Agent 每次写都当场审批、店长批、只能批或退回)。
             它说走审批 → **过网关之前**就挂起等人批(execution_status="waiting_approval",
             等待种类 human,载荷里是这一次的工具 / 参数 / 参数摘要);续跑时 `恢复["结果"]` 是 {决定, 处理人, 理由}:
             批了 → 带着**绑定这一次参数摘要**的批准再过一次网关;退回 → 照实回传「被退回」和理由,让模型换办法。
             过期(24 小时没人处理)由 worker 的 扫过期核对 收成 expired,不回到这里。
    `执行策略` = 这次运行采用的那一版(`兜底上限.兜底()` 或已采用的那一版)。
             给了就按 `有效上限.定()` 和 Agent 自己的 `limits` **取更严的那个**;
             不给就还是只看 Agent 自己的 —— **而那种情况会记一笔**,见下面。
    """
    记事 = 记事 or (lambda 种类, 载荷: None)
    产物在吗 = 产物在吗 or (lambda ref: False)   # **默认「不在」** —— 未知不等于有
    账本 = 账本 if 账本 is not None else G.内存账本()
    # ── 这一次真正生效的上限,以及**每个数从哪来** ─────────────────
    #
    # 组织级执行策略和 Agent 自己的 `limits` 都在说同一件事,
    # 判定在 `有效上限.定()`:**两边都有时取更严的那个**。
    # ⚠️ 这儿一条判据都没有 —— 内联的 if 没法单独测,而
    # > 一段只能靠跑整条链路才验得到的判定,和一段有自测的,
    # > **在它跑对的那一次上长得一模一样。**
    限 = dict(配置.get("limits") or {})
    if 执行策略:
        import 有效上限 as _上
        try:
            有效 = _上.定(策略=执行策略, agent配置=限)
        except _上.定不了 as e:
            # ⚠️ **算不出上限不等于没有上限。** 规格 §4.3:
            # 配置服务不可用不等于额度可以清零 —— 所以当场抛,不退回默认值。
            raise ValueError(f"算不出这次的有效上限:{e}")
        最大回合 = 有效["max_model_turns"]["值"]
        最大工具 = 有效["max_tool_attempts"]["值"]
        记事("agent.limits_resolved",
            {"上限": {k: v["值"] for k, v in 有效.items()},
             "每个数从哪来": {k: v["来源"] for k, v in 有效.items()},
             "策略从哪来": (执行策略 or {}).get("来源"),
             "口径": (执行策略 or {}).get("counter_schema_version"),
             "说明": _上.说清(有效)})
    else:
        # ⚠️ **没传策略时要记一笔,否则这件事看不见。**
        # > 一个「传了策略」的运行,和一个「调用方忘了传」的,
        # > **在那两个数上长得一模一样**(都是 8 和 12)——
        # > 而后者没有任何组织级护栏在工作。
        # 那两个内联默认值 8 / 12 和 `兜底上限.py` 从规格 §5.3 抄来的是同一对,
        # 所以**接上策略之后行为不变** —— 变的只是「这个数从哪来」说得出来了。
        最大回合 = 限.get("max_model_turns", 8)
        最大工具 = 限.get("max_tool_attempts", 12)
        记事("agent.limits_inline",
            {"上限": {"max_model_turns": 最大回合, "max_tool_attempts": 最大工具},
             "⚠️": "**没有传执行策略** —— 用的是 Agent 自己的 limits,"
                   "缺项落到代码里的内联默认值(8 / 12)。"
                   "组织级护栏这一次没有参与,而这件事只有这条记录看得见"})

    # ── 两套键:配置引用**确切版本**,模型看到的是**名字** ──────────────
    #
    # 规格 §16.3 要求 Agent 版本引用工具的**确切版本**,所以 `配置["tools"]` 里是
    # 版本 ID;而模型按 `name` 发工具请求,所以网关的目录必须按名字建键。
    # **这两套键必须在一个地方显式换算** —— 分散在调用方各自换,
    # 就会出现「worker 按名字建目录、配置按版本引用」这种对不上(栽过一次:
    # 表现是 Agent 一个工具都不用,而人会去改提示词、换模型、调温度)。
    #
    # 约定:`工具目录` 的键和 `配置["tools"]` 里的元素**是同一套**
    # (测试里都是名字,Worker 里都是版本 ID)。这里只负责把它翻成名字键。
    工具定义们, 网关目录 = [], {}
    撞名 = []
    for 引用 in 配置.get("tools") or []:
        键 = 引用.get("tool_version_id") if isinstance(引用, dict) else 引用
        契 = (工具目录 or {}).get(键)
        if 契 is None:
            # **配置里点了一个目录里没有的工具** —— 这在冻结版本时本该被拦住。
            # 能走到这里说明有东西绕过了校验:**报出来,不静默少给一个工具**。
            # 静默少给的表现是「Agent 不会用那个工具」,而人会去改提示词。
            # ⚠️ 上面那个键换算的 bug 正是被这条事件抓到的。
            记事("agent.tool_missing", {"引用": 键,
                                      "目录里有的": sorted(工具目录 or {})[:8]})
            continue
        名 = 契.get("name") or 键
        if 名 in 网关目录:
            撞名.append(名)
        网关目录[名] = 契
        # ⚠️ **这一段的拼法只有一处**(`capabilities.模型看到的工具`)——
        # 规格 §8.2 的「预览模型所见内容」走的是同一个函数。
        # 原来这里是就地拼一个 dict,而预览要是另写一遍,两份会漂,
        # 漂开的表现是「后台显示的」和「模型收到的」分家 ——
        # **而分家那天没有任何东西会红**。
        # 顺带:§8.2 那三个字段(别名 / 适用不适用 / 任务示例)也是在那个函数里
        # 拼进 `description` 的 —— 不进去的话,那个页签就是
        # 一个**看起来在配模型、而模型一个字也收不到**的界面。
        工具定义们.append({**CAP.模型看到的工具(契), "name": 名})
    if 撞名:
        # 模型按名字调工具 —— 两个版本同名,**它调到哪个取决于字典顺序**。
        记事("agent.tool_name_clash", {"撞了": sorted(set(撞名))})
        return dict(execution_status="failed", completion_reason="tool_unavailable",
                    output=None, artifacts=[], evidence_refs=[],
                    validation_results=[f"授权的工具里有同名的:{sorted(set(撞名))} —— "
                                        f"模型按名字调,调到哪个取决于字典顺序"],
                    usage={"模型回合": 0, "工具尝试": 0}, unknown_items=[],
                    quality_evaluation_status="未评", 账本条目=[])

    消息们 = [{"role": "system", "content": 配置.get("instructions") or ""},
             {"role": "user", "content": {"任务": 配置.get("task_template"),
                                          "输入": 输入}}]
    回合 = 0
    工具尝试 = 0
    被拒过 = set()          # (工具名, 参数摘要) —— 换说法重复申请的判据
    结果 = None
    执行状态, 完成原因, 问题们 = "incomplete", "max_turns", []
    待续 = None             # 断点续跑:(挂起那次的响应, 已回传, 挂起在第几个调用, 回执, 动作id)
    if 恢复:
        点 = 恢复["检查点"]
        消息们, 回合, 工具尝试 = 点["消息们"], 点["回合"], 点["工具尝试"]
        被拒过 = {tuple(x) for x in 点.get("被拒过") or []}
        问题们 = list(点.get("问题们") or [])
        待续 = (点["响应"], list(点.get("已回传") or []), 点["第几个"], 恢复.get("结果"), 点.get("动作id"), 点.get("等批"))
        记事("agent.resumed", {"回合": 回合, "工具尝试": 工具尝试, "接着处理第几个调用": 点["第几个"] + 1})

    def 检查点(响应, 回传, 第几个, 动作id, 等批=None):
        return {"消息们": 消息们, "回合": 回合, "工具尝试": 工具尝试,
                "被拒过": [list(x) for x in 被拒过], "问题们": 问题们,
                "响应": 响应, "已回传": 回传, "第几个": 第几个, "动作id": 动作id, "等批": 等批}

    def 等待核实(调, 码):
        nonlocal 执行状态, 完成原因
        执行状态, 完成原因 = "reconciling", "needs_verification"
        问题们.append(桥工具.核实提示)
        记事("agent.stopped", {"工具": 调.get("name"), "错误码": 码,
                               "停止原因": 完成原因, "为什么": 桥工具.核实提示})
        return "停", None

    def 写入结果不明(调, 码):
        契 = 网关目录.get(调.get("name")) or {}
        return 码 in 桥工具.待核实错误 and 契.get("side_effect_type") != DS.只读

    def 处理工具调用(响应, 回传, 从):
        """逐个处理这次回复里的工具调用,从第 `从` 个起。→ ("完", 回传) / ("停", None) / ("等", (检查点, 载荷))。"""
        nonlocal 工具尝试, 执行状态, 完成原因
        调们 = 响应["tool_calls"]
        for 序 in range(从, len(调们)):
            调 = 调们[序]
            if 工具尝试 >= 最大工具:
                执行状态, 完成原因 = "incomplete", "max_tool_attempts"
                记事("agent.stopped", {"为什么": "工具调用上限"})
                return "停", None
            工具尝试 += 1
            # ⚠️ **摘要走网关那个唯一出口**(`G.执行参数摘要`)。
            # 自己 `G.参数摘要(调["arguments"])` 算一遍的话,算出来的是
            # 「模型给的那份」,而网关比的是「实参」(含服务端绑定参数)——
            # 于是合法批准永远匹配不上。栽过一次。
            契 = 网关目录.get(调.get("name")) or {}
            摘 = G.执行参数摘要(契, 调.get("arguments") or {})
            键 = (调.get("name"), 摘)
            if 键 in 被拒过:
                # **默认禁止对同一个被拒绝的副作用换说法重复申请**(§12.2)
                执行状态, 完成原因 = "incomplete", "no_progress"
                记事("agent.stopped", {
                    "为什么": "同一个被拒绝的动作又申请了一次",
                    "依据": f"工具 {调.get('name')} 参数摘要 {摘[:19]}… "
                           f"已经被拒过 —— **这是有依据的停止,"
                           f"不是「调用了两次」一刀切**(§10.3)"})
                return "停", None
            if 要人批 and 要人批(调, 摘, 契):
                # 当场审批(用户 11-06 拍):**过网关之前**就停下来等店长批这一次 —— 批准绑定这一次的参数摘要,内容变了要重批。
                # ⚠️ 不能等网关拒「要确认」再挂(11-06 测试第一次就撞到):写入级(非不可逆)的工具网关本来就不要求确认,
                # 会直接执行、交给桥,而桥闸查不到人工批准 → 整次运行 WRITE_NEEDS_REVIEW 失败
                记事("agent.waiting_approval", {"工具": 调.get("name"), "参数摘要": 摘, "第几个调用": 序 + 1})
                等批 = {"工具": 调.get("name"), "参数": 调.get("arguments") or {}, "参数摘要": 摘}
                return "批", (检查点(响应, 回传, 序, None, 等批), 等批)
            try:
                r = G.执行(调, 工具目录=网关目录, 有效范围=有效范围,
                         批准=(批准查询(调, 摘) if 批准查询 else None),
                         账本=账本, 适配器=适配器, 记事=记事,
                         逻辑动作id=f"{run_id}:{调.get('name')}:{摘[:16]}",
                         幂等键=f"{run_id}:{工具尝试}")
                回传.append({"tool_call_id": 调.get("id"),
                            "name": 调.get("name"),
                            "result": r["结果"], "复用了吗": r["复用了吗"]})
            except G.要等 as w:
                # 交给澜绣桥 —— 存断点,运行挂起;回执来了从这一个接着(它已经算过一次工具尝试)
                记事("agent.waiting_external", {"工具": 调.get("name"), "第几个调用": 序 + 1})
                return "等", (检查点(响应, 回传, 序, (w.载荷 or {}).get("动作id")), w.载荷)
            except G.拒绝 as e:
                if 写入结果不明(调, e.code):
                    return 等待核实(调, e.code)
                被拒过.add(键)
                # **拒绝也回传,而且是安全的拒绝原因,不伪造成功**(§10.3)
                回传.append({"tool_call_id": 调.get("id"),
                            "name": 调.get("name"),
                            "rejected": {"code": e.code,
                                         "reason": e.给模型看的}})
        return "完", 回传

    def 挂起(检, 载, 种类="external"):
        return dict(execution_status="waiting_approval" if 种类 == "human" else "waiting_external",
                    completion_reason=None, output=None,
                    artifacts=[], evidence_refs=[], validation_results=问题们,
                    usage={"模型回合": 回合, "工具尝试": 工具尝试}, unknown_items=[],
                    quality_evaluation_status="未评",
                    账本条目=[dict(账本.条目[k], logical_action_id=k) for k in 账本.顺序],
                    检查点=检, 等待={"种类": 种类, "node_id": "agent", "载荷": 载})

    已停 = False
    if 待续:
        响应, 回传, 第几个, 回执, 动作id, 等批 = 待续
        调 = 响应["tool_calls"][第几个]
        果 = 物 = None
        if 等批:
            # 等的是人批(当场审批):批了 → 带着绑定这一次参数摘要的批准再过一次网关;退回 → 照实告诉模型
            决 = (回执 or {}).get("决定")
            if 决 == "approve" and (回执 or {}).get("处理人"):
                try:
                    r = G.执行(调, 工具目录=网关目录, 有效范围=有效范围,
                             批准={"参数摘要": 等批["参数摘要"], "批准人": 回执["处理人"], "过期了吗": False},
                             账本=账本, 适配器=适配器, 记事=记事,
                             逻辑动作id=f"{run_id}:{调.get('name')}:{等批['参数摘要'][:16]}",
                             幂等键=f"{run_id}:{工具尝试}")
                    回传.append({"tool_call_id": 调.get("id"), "name": 调.get("name"),
                                "result": r["结果"], "复用了吗": r["复用了吗"]})
                    记事("agent.approved", {"工具": 调.get("name"), "批准人": 回执["处理人"]})
                except G.要等 as w:
                    # 批了、交给桥 —— 挂起等澜绣回执(这一个调用接着用同一个序号;回执来了按普通外部等待接上)
                    记事("agent.approved", {"工具": 调.get("name"), "批准人": 回执["处理人"], "交给桥": True})
                    return 挂起(检查点(响应, 回传, 第几个, (w.载荷 or {}).get("动作id")),
                              dict(w.载荷 or {}, 批准人=回执["处理人"], 参数摘要=等批["参数摘要"]))
                except G.拒绝 as e:
                    if 写入结果不明(调, e.code):
                        果, 物 = 等待核实(调, e.code)
                    else:
                        回传.append({"tool_call_id": 调.get("id"), "name": 调.get("name"),
                                    "rejected": {"code": e.code, "reason": e.给模型看的}})
            else:
                被拒过.add((调.get("name"), 等批["参数摘要"]))
                理由 = str((回执 or {}).get("理由") or "")[:300]
                记事("agent.approval_rejected", {"工具": 调.get("name"), "处理人": (回执 or {}).get("处理人"), "理由": 理由})
                回传.append({"tool_call_id": 调.get("id"), "name": 调.get("name"),
                            "rejected": {"code": "HUMAN_REJECTED",
                                         "reason": f"店长退回了这一步{('：' + 理由) if 理由 else ''}。"
                                                   "换一个办法,或者在结果里说明需要人来处理"}})
        elif isinstance(回执, dict) and "失败" in 回执:
            失败项 = 回执["失败"]
            码 = 桥工具.失败码(失败项)
            # 网关仅为有副作用的调用生成动作 id。未知写入不能交给模型猜测、重试或宣布成功。
            if 动作id and 码 in 桥工具.待核实错误:
                账本.登记结果(动作id, 状态="needs_verification", 错误码=码)
                记事("tool.needs_verification", {"name": 调.get("name"), "logical_action_id": 动作id, "code": 码})
                果, 物 = 等待核实(调, 码)
            else:
                if 动作id:
                    账本.登记结果(动作id, 状态="failed", 错误码="BRIDGE_FAILED")
                回传.append({"tool_call_id": 调.get("id"), "name": 调.get("name"),
                            "rejected": {"code": "BRIDGE_FAILED",
                                         "reason": f"澜绣那边执行失败:{str(失败项)[:200]}"}})
        else:
            if 动作id:
                账本.登记结果(动作id, 状态="succeeded", 结果=回执)
            回传.append({"tool_call_id": 调.get("id"), "name": 调.get("name"),
                        "result": 回执, "复用了吗": False})
        if not 等批 and 果 != "停":
            记事("tool.receipt_applied", {"name": 调.get("name"), "logical_action_id": 动作id,
                                        "桥那边失败了吗": isinstance(回执, dict) and "失败" in 回执})
        if 果 != "停":
            果, 物 = 处理工具调用(响应, 回传, 第几个 + 1)
        if 果 == "批":
            return 挂起(*物, 种类="human")
        if 果 == "等":
            return 挂起(*物)
        if 果 == "停":
            已停 = True
        if 果 == "完":
            消息们.append({"role": "assistant", "content": 响应})
            消息们.append({"role": "tool", "content": 物})

    while not 已停:
        if 回合 >= 最大回合:
            # ⚠️ **回合用完不许盖掉真实的停止原因。**
            # 一个 finish 反复过不了核验的 Agent,原来报的是 max_turns ——
            # 而人拿到 max_turns 会去**调大上限**,那改不了任何事。
            # 真实原因是「输出核验没过」,它就在 问题们 里。
            执行状态 = "incomplete"
            完成原因 = "missing_evidence" if 问题们 else "max_turns"
            记事("agent.stopped", {
                "为什么": "回合上限",
                "停止原因": 完成原因,
                "核验没过的问题": 问题们[:3],
                "注意": "**达到上限停止 ≠ 完成任务**(§10.2);"
                       "而且**回合用完不等于「原因是回合用完」** —— "
                       "如果核验一直没过,那才是真原因"})
            break
        回合 += 1
        记事("agent.turn", {"回合": 回合, "上限": 最大回合,
                          # 修复/fallback 请求也算一回合(§9.6)
                          "口径": "一次模型请求算一回合,含修复与 fallback"})
        响应 = 适配器["model"](消息们, 工具定义们)
        动 = _动作(响应)
        记事("model.response", {"回合": 回合, "动作类型": 动,
                             "用量": (响应 or {}).get("usage")})

        if 动 == 只是说话:
            # §10.1:「模型给出普通文字计划,**只能显示为计划**」
            记事("model.plan_only", {
                "文字": str((响应 or {}).get("text"))[:200],
                "为什么没执行": "没有合法的工具请求 —— "
                              "**不自作主张执行文案里的命令**(§10.1)"})
            消息们.append({"role": "assistant", "content": 响应.get("text")})
            消息们.append({"role": "user", "content":
                          "这只是一段文字,没有被执行。要动手请发出正式的工具请求。"})
            continue

        if 动 == 要问人:
            执行状态, 完成原因 = "incomplete", "missing_evidence"
            记事("agent.clarification_requested",
                 {"问": 响应["clarification"],
                  "注意": "**人工等待要持久化检查点并释放 Worker**(§10.1)—— "
                         "这一版还没有检查点,所以直接停在这儿"})
            问题们.append("Agent 请求人工澄清,而人工等待还没实现(检查点缺)")
            break

        if 动 == 要调工具:
            # §10.3:「首版**每次串行**处理请求;模型一次提出多个请求时**保存顺序**,
            # 确认风险和依赖后逐项执行。」逐个处理在 处理工具调用(断点续跑要从中间接着)
            果, 物 = 处理工具调用(响应, [], 0)
            if 果 == "等":
                return 挂起(*物)
            if 果 == "批":
                return 挂起(*物, 种类="human")
            if 果 == "停":
                break
            消息们.append({"role": "assistant", "content": 响应})
            消息们.append({"role": "tool", "content": 物})
            continue

        # 动 == 说完成了
        候选 = 响应["finish"]
        行, 坏 = _核验完成(候选, 配置.get("output_schema"),
                        (配置.get("completion_criteria") or {}).get("必要证据"),
                        产物在吗=产物在吗, 账本=账本,
                        必须做的动作=(配置.get("completion_criteria") or {})
                                    .get("必须做的动作"))
        记事("agent.finish_claimed", {"通过核验吗": 行, "问题": 坏[:3],
                                   "注意": "模型说完成只是**候选结论**(§2)"})
        if 行:
            结果, 执行状态, 完成原因 = 候选, "succeeded", None
            break
        问题们 = 坏
        # **有限修复**:把问题回传,让它改一次。修复请求照样算回合、照样花钱(§6.2)
        剩 = 最大回合 - 回合
        if 剩 <= 0:
            执行状态, 完成原因 = "incomplete", "missing_evidence"
            break
        消息们.append({"role": "assistant", "content": 候选})
        消息们.append({"role": "user",
                      "content": {"没通过核验": 坏,
                                  "说明": "这些是程序核过的**可观察条件**,不是口味问题"}})

    return dict(
        execution_status=执行状态,
        completion_reason=完成原因,
        output=结果,
        artifacts=[r for r in ((结果 or {}).get("artifacts") or [])],
        evidence_refs=(结果 or {}).get("evidence_refs") or [],
        validation_results=问题们,
        usage={"模型回合": 回合, "工具尝试": 工具尝试},
        unknown_items=(结果 or {}).get("unknown_items") or [],
        # **另存一栏**:程序核过的只是可观察条件(§10.2 结尾)
        quality_evaluation_status="未评",
        账本条目=[dict(账本.条目[k], logical_action_id=k) for k in 账本.顺序],
    )
