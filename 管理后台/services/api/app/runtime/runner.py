#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Workflow 执行器 —— **调度预设路径,不猜**(规格 §8、§16.1)。

## 三条在这个文件里必须成立的规矩

① **不从前端坐标推断先后**(§8)。下一步走哪儿,只看「这一步从哪个端口出去」
   和编译好的后继表。画布上谁在左边谁在右边,和执行顺序无关。

② **`skipped` 不是 `succeeded`**(§8)。条件分支没选中的那一路,它上面的节点
   状态是 `skipped`。这两个状态合并之后,「这次跑过了 8 个节点」这句话就没有意义了 ——
   而人正是拿这句话判断流程有没有按预期走。

③ **每个节点执行有唯一执行键**(§8):`(Run, node_id, 循环路径, 列表项, 尝试次数)`。
   **传输重试不改变逻辑副作用键** —— 网络重发一次不该变成第二次写入。

## 为什么执行器不碰数据库

它收两样东西:`适配器`(怎么调模型/检索/工具)和 `记事`(怎么记一条事件)。
两样都是函数。于是:

  · 夹具测试可以给一套**脚本化的 mock 响应**,不需要数据库也不需要模型;
  · Worker 把它们接到真表和真适配器上。

规格 §C.3 对脚本化模型响应的要求是「固定响应序列与 call_id……
**每轮清空响应游标**」—— 这个形状让那件事做得到。

## 「返回成功」和「任务达标」是两件事

`跑一张图()` 返回的 `执行状态` 只说流程按定义跑完了、确定性输出检查过了。
里面的事实对不对(总结是不是真的总结了那篇文章)**这里判不了**,
所以另有 `quality_evaluation_status`,默认是「未评」。§16.4 明写这两件事要分开存。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "contract"))
import dsl as DS  # noqa: E402
import compiler as CP  # noqa: E402
import 列表操作 as LO  # noqa: E402
import 文档提取 as DE  # noqa: E402
import 列表迭代 as FE  # noqa: E402
import 并行 as PL  # noqa: E402

超时决定 = "__timeout__"   # 人工介入到期走「超时」出口时注入的决定(worker 扫过期核对 / 恢复 用同一个字面;11-21)

待执行, 执行中, 成功, 失败, 跳过 = "pending", "running", "succeeded", "failed", "skipped"


class 需要等待(Exception):
    """这一步要等外面的事(人工核对 / 澜绣那边执行完回执),**整张图在这里挂起**。

    挂起不是失败,也不是成功:执行器把已完成节点的输出、用量、停在哪一步
    装进 `检查点` 交给调用方存库,然后**返回**(不占着 Worker 干等 —— §12.4)。
    等的那件事办完,调用方带着 `恢复=` 再调一次 `跑一张图`,从这一步接着走。

    > 一个挂在那里等人批的后台线程,等的是小时级 —— 那不是等待,那是泄漏。
    """

    def __init__(self, 种类, 载荷):
        self.种类, self.载荷 = 种类, 载荷
        super().__init__(f"等待 {种类}")


# 挂起时这一步和整次运行分别记成什么(和 contract/states.py 对齐)
等待态 = {"human": ("waiting_human", "waiting_approval"),
          "external": ("waiting_external", "waiting_external")}


def _限时(fn, cfg, 实参, 秒):
    """在 `秒` 内调完适配器,否则抛 节点失败(TIMEOUT)。没配超时就直接调。

    ⚠️ 用线程等,**不是**取消:Python 里没法从外面掐死一个正在等网络的调用。超时后那个线程在后台
    可能还在跑 —— 对只读的步骤(模型、取数、读文档)没有后果;对写类工具这里**不负责**:桥工具在
    适配器里抛 需要等待 挂起、不在进程里等,写的幂等靠桥那边的「先登记再调外部」。
    代价写清楚:超时那一刻起 worker 的这条连接可能被后台线程再用一下 —— 适配器真调外部前先把库里的
    事读完(现在的三个适配器都是这样),所以实际碰不到。
    """
    if not 秒:
        return fn(cfg, 实参)
    try:
        秒 = float(秒)
    except (TypeError, ValueError):
        return fn(cfg, 实参)
    import threading
    盒 = {}

    def 跑():
        try:
            盒["r"] = fn(cfg, 实参)
        except BaseException as e:                                           # noqa: BLE001
            盒["e"] = e
    th = threading.Thread(target=跑, daemon=True)
    th.start()
    th.join(秒)
    if th.is_alive():
        raise 节点失败("TIMEOUT", f"这一步超过 {秒:g} 秒没有回应",
                     "外部服务慢或没应。要让它自己再试,在右侧「高级」里把 TIMEOUT 加进「允许重试的错误」并设重试次数")
    if "e" in 盒:
        raise 盒["e"]
    return 盒["r"]


class 节点失败(Exception):
    def __init__(self, code, 消息, 建议):
        self.code, self.消息, self.建议 = code, 消息, 建议
        self.出 = None          # 失败时这一步交出的东西(比如模型原文);有就和成功输出一样落库
        super().__init__(f"{code}: {消息}")


# ── 取值:结构化引用 → 真实值 ─────────────────────────────────────
def 取指针(obj, pointer):
    """JSON Pointer 的极简实现。**找不到返回 `DS.缺失`,不返回 None** ——
    「这个字段不存在」和「它的值是 null」在条件判断里处置相反(§3.3)。"""
    if not pointer or pointer == "/":
        return obj
    当前 = obj
    for 段 in pointer.lstrip("/").split("/"):
        段 = 段.replace("~1", "/").replace("~0", "~")
        if isinstance(当前, dict):
            if 段 not in 当前:
                return DS.缺失
            当前 = 当前[段]
        elif isinstance(当前, list):
            try:
                当前 = 当前[int(段)]
            except (ValueError, IndexError):
                return DS.缺失
        else:
            return DS.缺失
    return 当前


def 取值(引用, 状态):
    """按 `变量来源表` 取一个值。

    `状态` = dict(input=..., 节点={node_id: 输出}, system=..., scope=...)
    **密钥来源在这里直接拒绝** —— 执行器拿不到密钥,它只在连接层用。
    校验器已经拦过一次「把密钥绑进模型节点」,这里是第二道:
    一道靠校验、一道靠执行,两道都在,才不怕有人绕过校验直接提交定义。
    """
    src = 引用.get("source")
    来源 = DS.找来源(src)                      # 认不出当场抛
    if src == "constant":
        return 引用.get("value")
    if src == "input":
        return 取指针(状态.get("input"), 引用.get("pointer"))
    if src == "node":
        出 = 状态.get("节点", {})
        n = 引用.get("node_id")
        if n not in 出:
            # 到这儿说明那个节点没跑(被跳过了)。校验器本该拦住这种引用 ——
            # 能走到这里,要么定义是绕过校验提交的,要么校验器有漏。
            # **不返回 None**:返回 None 会让下游把它当成「值是空的」。
            return DS.缺失
        return 取指针(出[n], 引用.get("pointer"))
    if src == "scope":
        return 取指针(状态.get("scope"), 引用.get("pointer") or
                    ("/" + 引用["field"] if 引用.get("field") else None))
    if src == "system":
        return 取指针(状态.get("system"), 引用.get("pointer") or
                    ("/" + 引用["field"] if 引用.get("field") else None))
    if src == "secret":
        # 密钥只能在连接层用;执行器拿不到密钥 —— 这是第二道闸,校验器那道在前面
        raise 节点失败("SECRET_IN_FLOW",
                     "这一步「用到的数据」里选了密钥,流程里不能直接用密钥",
                     "在右侧「用到的数据」里换一个来源。接外部服务要用的密钥,请平台管理员配在「模型与连接」里")
    raise 节点失败("BIND_UNSUPPORTED", f"「{来源['中文']}」这种数据来源暂时还不能用",
                 "在右侧「用到的数据」里换一个来源")


def 解绑定(绑定, 状态, *, 允许缺失=()):
    """把一组绑定解成 {字段: 值}。**缺失的字段不填成 None,直接不出现** ——
    下游要靠「键在不在」区分「没有这个字段」和「值是 null」。"""
    出, 缺 = {}, []
    for 字段, 引用 in (绑定 or {}).items():
        v = 取值(引用, 状态)
        if v is DS.缺失:
            if 字段 not in 允许缺失:
                缺.append(字段)
            continue
        出[字段] = v
    return 出, 缺


# ── 白名单转换 ─────────────────────────────────────────────────────
def _转换一步(op, 入, 状态):
    名 = op["op"]
    if 名 == "pick":
        src = 取值(op["from"], 状态)
        if not isinstance(src, dict):
            raise 节点失败("TRANSFORM_TYPE", f"pick 要一个对象,拿到 {type(src).__name__}",
                         "先确认上游输出是对象")
        return {k: src[k] for k in op["fields"] if k in src}
    if 名 == "concat":
        块 = [取值(x, 状态) for x in op["parts"]]
        坏 = [b for b in 块 if not isinstance(b, str)]
        if 坏:
            raise 节点失败("TRANSFORM_TYPE",
                         f"concat 只拼字符串,里面有 {type(坏[0]).__name__}",
                         "**不做隐式类型转换** —— 数字要先过 to_string")
        return {op["into"]: "".join(块)}
    if 名 == "to_number":
        v = 取值(op["from"], 状态)
        try:
            n = float(v) if isinstance(v, str) and ("." in v or "e" in v.lower()) else int(v)
        except (TypeError, ValueError):
            raise 节点失败("TRANSFORM_NOT_NUMBER", f"{v!r} 转不成数字",
                         "**这是节点失败,不是静默给 0** —— "
                         "一个悄悄变成 0 的金额会一路算到账上")
        return {op["into"]: n}
    if 名 == "to_string":
        return {op["into"]: str(取值(op["from"], 状态))}
    if 名 == "join":
        v = 取值(op["from"], 状态)
        if not isinstance(v, list):
            raise 节点失败("TRANSFORM_TYPE", "join 要一个列表", "确认上游输出类型")
        return {op["into"]: op.get("sep", ",").join(str(x) for x in v)}
    if 名 == "length":
        v = 取值(op["from"], 状态)
        if not isinstance(v, (list, str, dict)):
            raise 节点失败("TRANSFORM_TYPE", "length 要列表/字符串/对象", "确认类型")
        return {op["into"]: len(v)}
    if 名 == "default":
        v = 取值(op["from"], 状态)
        return {op["into"]: op["value"] if v is DS.缺失 else v}
    if 名 == "merge_objects":
        出 = {}
        for x in op["parts"]:
            o = 取值(x, 状态)
            if not isinstance(o, dict):
                raise 节点失败("TRANSFORM_TYPE", "merge_objects 只合对象", "确认类型")
            撞 = set(出) & set(o)
            if 撞:
                raise 节点失败("TRANSFORM_KEY_CLASH", f"键冲突:{sorted(撞)}",
                             "**不静默后盖前** —— 被盖掉的那份数据不会有任何地方提到它")
            出.update(o)
        return 出
    raise 节点失败("TRANSFORM_UNKNOWN_OP", f"认不出的转换 {名!r}",
                 f"白名单:{sorted(CP.转换操作)}")


# ── 主循环 ─────────────────────────────────────────────────────────
def 跑一张图(计划, 输入, *, 适配器, 记事=None, run_id="run", 系统=None,
            上限=None, 恢复=None, 样例=None, 要暂停吗=None, 回放决定=None):
    """按计划跑一遍。返回 dict(执行状态, 完成原因, 输出, 步骤, 用量)。

    `适配器` = {"llm": fn(节点配置, 编译后的输入) -> dict, "retrieve": ..., "tool": ...}
    `记事(种类, 载荷)` 每一步都会被调 —— Worker 拿它写 run_events。

    **挂起与恢复**:某一步抛 `需要等待`(人工节点总是;工具适配器在要等澜绣回执时),
    返回的 执行状态 是 waiting_approval / waiting_external,另带 `检查点`。
    `恢复` = 上次返回的检查点 + `结果`(等的那件事的结果)。恢复时:
      · 已完成节点的输出原样装回,**不重跑**(重跑会重复发消息 / 重复写入);
      · 停着的那一步直接拿 `结果` 当输出;`结果` 里带 `失败` 就按这一步失败处理;
      · 返回的 `步骤` 只含这一次新走的(停着的那一步会以成功再出现一次,同一个执行键)。
    """
    记事 = 记事 or (lambda 种类, 载荷: None)
    系统 = 系统 or {}
    上限 = dict(上限 or {})
    状态 = {"input": 输入, "节点": {}, "system": 系统, "scope": {}}
    步骤, 用量 = [], {"模型调用": 0, "工具调用": 0}
    节点 = 计划["节点"]
    # 选填的输入(10-24 经营报告:「那一期里的任意一天」不填 = 上一个完整的那一期):下游绑定它而它没给时
    # **不传这个参数**,不算缺失 —— 必填的照样在开始节点那道拦。从图里的开始节点现算,不靠走过开始节点:
    # 挂起再恢复时开始节点不重跑,靠它记的话恢复之后就丢了
    for _n in 节点.values() if isinstance(节点, dict) else 节点:
        _c = (_n.get("config") or {}) if isinstance(_n, dict) else {}
        if isinstance(_n, dict) and _n.get("type") == "start":
            _sch = _c.get("input_schema") or {}
            状态["选填输入"] = sorted(set(_sch.get("properties") or {}) - set(_sch.get("required") or []))
    后继 = 计划["后继"]

    # 先把所有节点标成「待执行」。**跑完之后没被执行到的就是 skipped** ——
    # 这个初值让「哪些节点没跑」变成可以读出来的事实,而不是靠倒推。
    状态表 = {i: 待执行 for i in 节点}
    注入 = {}
    # 正在跑的循环(10-27):[{循环, 第几轮, 状态}]。**进检查点、恢复不清零**(§6.3)—— 停在循环里等人核对,
    # 回来接着是同一轮;清零的计数等于没有上限。现在只支持一层(嵌套循环校验器拦)
    帧们 = []

    def 路径():
        return "".join(f"/{f['循环']}[{f['第几轮']}]" for f in 帧们) or "/"

    def 循环回(i):
        """i 是循环体里的一步、而且它后面没有下一步 → 这一轮做完,回到循环本身判下一轮;否则 None(整条流程到头)。"""
        c = 节点[i].get("container") if i in 节点 else None
        if c and 帧们 and 帧们[-1]["循环"] == c:
            if 帧们[-1].get("种类") == "parallel":
                帧们[-1]["回自"] = i      # 并行:这条支路走到头的那一步,它的输出就是这条支路交出的结果
            return c
        return None
    if 恢复:
        if 恢复.get("逻辑哈希") and 恢复["逻辑哈希"] != 计划["逻辑哈希"]:
            # **检查点是对着哪一版图存的,就只能拿那一版接着跑** —— 换了图,
            # 「已完成节点的输出」可能对不上新图里的任何一个节点
            raise ValueError("检查点的逻辑哈希和这份计划对不上 —— 恢复要用挂起时那一版定义")
        if 恢复["从"] not in 节点:
            raise ValueError(f"检查点停在 {恢复['从']},这份计划里没有这个节点")
        状态["节点"] = dict(恢复.get("节点输出") or {})
        用量 = dict(恢复.get("用量") or 用量)
        for i, st in (恢复.get("已完成") or {}).items():
            if i in 状态表:
                状态表[i] = st
        # 暂停检查点(11-18):停在「下一步还没跑」,没有外部结果可注入 —— 注入 {} 会让那一步被当成已完成跳过
        if ((恢复.get("等待") or {}).get("种类")) != "pause":
            注入[恢复["从"]] = 恢复.get("结果") or {}
        帧们[:] = [dict(f) for f in (恢复.get("循环帧") or [])]
        if 帧们:
            状态["scope"] = 帧们[-1]["状态"]

    def 记一步(i, st, *, 入=None, 出=None, attempt=1, **kw):
        步 = dict(node_id=i, kind=节点[i]["type"], status=st,
                  # **唯一执行键**(§8)。路径段来自循环帧;attempt 从 11-15 起是真的
                  # (重试过几次就记几,原来恒为 1)—— **传输重试不改变逻辑副作用键**,改变的只是这个执行键
                  execution_key=f"{run_id}:{i}:{路径()}:{attempt}", attempt=attempt, **kw)
        # 这一步实际收到的 / 交出的(用户 10-26 拍「记录每一步的输入输出」,方案 §8.3「节点记录」那一层)。
        # ⚠️ **只放进步骤,不放进事件载荷** —— 运行详情把事件原样返回、不按授权打码,
        # 放进去等于让没有「查看敏感输入」授权的人也读到客户原文。None = 这一步没有这一侧,不是「值为空」
        if 入 is not None:
            步["input"] = 入
        if 出 is not None:
            步["output"] = 出
        步骤.append(步)
        状态表[i] = st
        记事(f"node.{st}", {k: v for k, v in 步.items() if k not in ("input", "output")})
        return 步

    当前 = 恢复["从"] if 恢复 else 计划["入口"]
    完成原因, 执行状态, 输出 = None, "succeeded", {}
    检查点 = None

    def _调外部(fn, cfg, 实参, 节点id):
        """按这一步配的「单次超时 / 允许重试的错误 / 最大重试次数」真调适配器 → (结果, 第几次成的)。

        11-15(工作流一期第一件):这三个字段 DSL 收、校验器查、**执行器一处不读**(11-12 体检查实)——
        面板上能填、填了不算,「配了重试三次可它没重试」看着像重试逻辑坏了。规矩:
          · 超时 → 这一次算失败,code=TIMEOUT(那次调用在后台可能还在跑,**不等它**;见 _限时 的说明)
          · 只有 code 在 `retryable_errors` 白名单里的失败才重试,**认不出的错误不重试**(DSL 原话);
            适配器抛的别种异常统一算 ADAPTER_ERROR —— 要重试它就得在白名单里写明
          · 最多重试 `max_retries` 次(0 = 不重试);每次重试记一条 node.retry 事件,**失败 / 成功那一步的 attempt 记真实次数**
          · 挂起(需要等待)原样透传,不算失败:桥工具 / 人工核对走自己的恢复路径,写类动作的幂等在那边
        """
        白 = set(cfg.get("retryable_errors") or [])
        try:
            最多 = max(0, int(cfg.get("max_retries") or 0))
        except (TypeError, ValueError):
            最多 = 0
        秒 = cfg.get("timeout_seconds")
        尝试 = 0
        while True:
            尝试 += 1
            try:
                return _限时(fn, cfg, 实参, 秒), 尝试
            except 需要等待:
                raise
            except 节点失败 as e:
                err = e
            except Exception as e:                                           # noqa: BLE001
                err = 节点失败("ADAPTER_ERROR", f"{type(e).__name__}: {str(e)[:200]}",
                             "外部服务没应或适配器出错;看这一步的详情")
            if err.code not in 白 or 尝试 > 最多:
                err.尝试 = 尝试
                raise err
            记事("node.retry", {"node_id": 节点id, "attempt": 尝试, "code": err.code,
                                "max_retries": 最多, "消息": err.消息})

    def _拿注入(i):
        """恢复时停着的那一步:结果带 `失败` 就当这一步失败,否则它就是这一步的输出。"""
        r = 注入.pop(i)
        if r.get("失败"):
            f = r["失败"]
            raise 节点失败(f.get("code") or "EXTERNAL_FAILED", f.get("消息") or "外部那一步没办成",
                         f.get("建议") or "看这一步的详情")
        return r

    while 当前:
        # ── 暂停检查点(11-18 用户拍「暂停 / 取消接执行侧」)──
        # `要暂停吗` 由 worker 给:每到一个节点边界问一次(它顺手续租、读取消令牌 —— 取消在它里面抛)。
        # 原来 runctl 把运行写成 pause_requested 之后**执行侧一个字都不读**,正在跑的照跑到底。
        # 停在「下一步还没跑」:检查点里 当前 就是接着要跑的那一步,状态表里它仍是待执行,恢复时不注入结果。
        if 要暂停吗 is not None and 要暂停吗():
            检查点 = {"从": 当前, "逻辑哈希": 计划["逻辑哈希"], "节点输出": 状态["节点"], "循环帧": 帧们,
                      "用量": 用量, "已完成": {i: st for i, st in 状态表.items() if st != 待执行},
                      "等待": {"种类": "pause", "node_id": 当前, "载荷": {}}}
            执行状态 = "paused"
            记事("run.pause_checkpoint", {"node_id": 当前, "说明": "按暂停请求在这一步之前停下"})
            当前 = None
            break
        n = 节点[当前]
        t = n["type"]
        cfg = n.get("config") or {}
        本步入 = None          # 这一步解出来的入参 —— 挂起 / 失败时也要记得它收到了什么
        本步尝试 = 1           # 这一步第几次才成(重试过就 >1);不调外部的步骤恒 1
        记事("node.started", {"node_id": 当前, "kind": t})
        try:
            if t == "start":
                # **输入校验在这儿,在任何模型调用之前**(附录 C.2「输入缺失」那一行:
                # 「调用前拦截,**不消耗模型**」,判定方式是模型调用计数)。
                # 放到 LLM 节点里再查的话,第一次调用已经发出去了 ——
                # 而那次调用是要花钱的,还会在 Trace 上留下一条看起来正常的记录。
                need = set((cfg.get("input_schema") or {}).get("required") or [])
                缺入 = sorted(need - set((输入 or {})))
                if 缺入:
                    raise 节点失败("INPUT_MISSING", f"还有必填的内容没填:{'、'.join(缺入)}",
                                 "把这几项填上再跑。这次一个模型都没调用,不花钱")
                状态["节点"][当前] = dict(输入)
                记一步(当前, 成功, 入=dict(输入 or {}), 出=dict(输入))
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if 样例 is not None and t in ("llm", "retrieve", "tool", "agent", "human"):
                # 样例预览(10-26,方案 §8.1;用户拍「照你的建议走」):**模型、检索、业务动作、人工核对都不真做**,
                # 直接拿这一步上次成功的输出 —— 不花钱、不写入、不用等人。条件 / 转换 / 汇合照常跑:
                # 预览要验的正是「刚改了结构,流程还接得通不通」。没有样例就停在这一步说清,不编一个结果
                if 当前 not in 样例:
                    raise 节点失败("NO_SAMPLE_OUTPUT", "这一步还没有样例:它从来没有成功跑过",
                                 "先用「正常」或「连接测试」把这条流程跑通一次,再用样例预览")
                状态["节点"][当前] = dict(样例[当前])
                记一步(当前, 成功, 出=状态["节点"][当前])
                记事("node.sample_used", {"node_id": 当前, "说明": "样例预览:用的是这一步上次成功的输出,没有真调"})
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue
            if t == "human":
                if 回放决定 is not None and 当前 not in 注入:
                    # 场景回放(12-04,用户 12-03 拍「照源运行当时的决定自动走」):不停下等人,拿源运行这一步当时的结果往下走。
                    # 源运行没走到这一步(流程改过 / 当时走了别的分支)→ 这一步失败,不替人编一个决定
                    队 = 回放决定.get(当前) or []
                    if not 队:
                        raise 节点失败("REPLAY_NO_DECISION", "源运行里没有这一步的人工决定(流程改过,或当时没走到这一步)",
                                     "这一条没法比 —— 换一条走过这一步的历史运行")
                    注入[当前] = dict(队.pop(0))
                    记事("node.replay_decision", {"node_id": 当前, "说明": "场景回放:照源运行当时的人工决定走,没有人看过这一次的内容"})
                if 当前 in 注入:
                    状态["节点"][当前] = _拿注入(当前)
                    if "顾客回电许可" in (cfg.get("allowed_fields") or []):
                        import workflow_customer
                        状态["节点"][当前] = workflow_customer.normalize_request(
                            cfg["allowed_fields"], 状态["节点"][当前])
                    决定 = 状态["节点"][当前].get("决定")
                    if 决定 == 超时决定:
                        # 到期没人处理(11-21 用户拍,照 Dify 的超时出口):只走「超时」口;没接线就在这一步失败 ——
                        # worker 的 扫过期核对 只在有这条线时才排恢复,所以走到这儿而没线是「图在挂起后被改了」这种罕见情况,照旧失败不猜
                        下 = 后继[当前].get((DS.超时, None), [])
                        if not 下:
                            raise 节点失败("HUMAN_REVIEW_EXPIRED", "人工核对过了截止时间没人处理,这一步没接「超时」出口",
                                         "要到期自动往下走:在编排页把这一步的「超时」出口接上;不接就是到期这次运行结束")
                        记一步(当前, 成功, branch_key=超时决定, 出=状态["节点"][当前])
                        当前 = 下[0]
                        continue
                    记一步(当前, 成功, branch_key=决定, 出=状态["节点"][当前])
                    # 配了按钮(四期 4-1):每个按钮一个「分支」出口,按人点的那个走;没接那一路 / 没配按钮 → 照旧走「成功」口
                    下 = 后继[当前].get((DS.分支, 决定)) or 后继[当前].get((DS.成功, None), [])
                    当前 = 下[0] if 下 else 循环回(当前)
                    continue
                载荷, 缺 = 解绑定(cfg.get("payload_binding"), 状态)
                本步入 = 载荷
                if 缺:
                    raise 节点失败("BIND_MISSING_AT_RUNTIME", f"要给核对人看的材料取不到:{'、'.join(缺)}",
                                 "前面产出这些材料的那一步这次没跑到;在右侧「用到的数据」里核对一下来源")
                # 表单化(四期 4-1,11-20 照 Dify):说明里的 {{材料键}} 在这儿渲染好;表单字段名并进 allowed_fields(核对人填的值走 edits 回来);
                # 按钮和字段原样带给待办详情页 —— 画什么控件由页面决定,这里只管把配置交出去
                字段们 = [f for f in (cfg.get("form_fields") or []) if isinstance(f, dict) and f.get("name")]
                表单 = None
                if cfg.get("form_markdown") or 字段们 or (cfg.get("actions") or []):
                    import re as _re
                    说明 = _re.sub(r"\{\{\s*([^{}\s]+)\s*\}\}", lambda m: "" if 载荷.get(m.group(1)) is None else str(载荷.get(m.group(1))),
                                 str(cfg.get("form_markdown") or ""))
                    表单 = {"说明": 说明, "字段": 字段们, "按钮": [a for a in (cfg.get("actions") or []) if isinstance(a, dict) and a.get("id")]}
                raise 需要等待("human", {
                    "node_id": 当前, "request_kind": cfg.get("request_kind"),
                    "candidate_roles": cfg.get("candidate_roles") or [],
                    "allowed_fields": list(dict.fromkeys(list(cfg.get("allowed_fields") or []) + [f["name"] for f in 字段们])),
                    "expires_at_policy": cfg.get("expires_at_policy"), "材料": 载荷,
                    "表单": 表单, "通知连接": cfg.get("notify_connection_id"), "步骤名": n.get("name")})

            if t in ("llm", "retrieve", "tool", "agent", "http_request", "subworkflow", "markdown_export"):   # 走适配器的类型;漏登一个就 NODE_NOT_RUNNABLE(11-21 Markdown 导出第一次 e2e 栽在这)
                # Agent 步骤恢复时**不能**把回执直接当这一步的输出(11-06):回执只是它中途一次工具调用的结果,
                # 它拿到之后还要接着想 —— 交回 Agent 适配器(带着它自己的检查点)接着跑,见下面 t == "agent" 那一支
                if 当前 in 注入 and t != "agent":
                    r = _拿注入(当前)
                    if t == "tool":
                        用量["工具调用"] += 1
                    状态["节点"][当前] = r
                    记一步(当前, 成功, execution_mode=r.get("execution_mode"), 出=r)
                    下 = 后继[当前].get((DS.成功, None), [])
                    当前 = 下[0] if 下 else 循环回(当前)
                    continue
                if t == "llm" and 上限.get("max_model_turns") is not None and \
                        用量["模型调用"] >= 上限["max_model_turns"]:
                    执行状态, 完成原因 = "incomplete", "max_turns"
                    记一步(当前, 失败, error_code="MAX_TURNS")
                    break
                选填 = set(状态.get("选填输入") or ())
                _绑 = cfg.get("input_mapping") if t in ("agent", "subworkflow") else cfg.get("bindings")
                实参, 缺 = 解绑定(_绑, 状态, 允许缺失=[
                    字段 for 字段, 引 in (_绑 or {}).items()
                    if isinstance(引, dict) and 引.get("source") == "input"
                    and str(引.get("pointer") or "").lstrip("/") in 选填])
                本步入 = 实参
                if 缺:
                    # 通常是上游那一步这一路没跑 —— 校验器本该拦住(BIND_MAYBE_MISSING);走到这里说明校验器漏了
                    raise 节点失败("BIND_MISSING_AT_RUNTIME",
                                 f"这一步要用的数据取不到:{'、'.join(缺)}",
                                 "产出这些数据的那一步这次没跑到(多半是走了另一条分支)。"
                                 "在分支之后加一个「分支汇合」再取;检查配置没提示这个问题的话,请告诉技术管理员")
                if t == "tool" and "call_id" in 输入 and "customer_id" in 输入:
                    import workflow_customer
                    try:
                        workflow_customer.check_write(输入, 状态["节点"], 实参)
                        workflow_customer.verify_callback(节点, _绑, 状态["节点"], 实参)
                    except ValueError as err:
                        raise 节点失败("CUSTOMER_SOURCE", str(err), "请人工核对录音归属和联系意愿后重新发起")
                fn = 适配器.get(t)
                if fn is None:
                    # 缺适配器要报出来,不能当成这一步不需要做
                    raise 节点失败("ADAPTER_MISSING", "这类步骤在当前环境还跑不了",
                                 "请联系技术管理员 —— 这一步没有执行,不是执行成功")
                if t == "agent":
                    # 交给 Agent 适配器的一包:输入、任务(task_binding 是引用就现取,是字面量就原样)、
                    # 父流程还剩多少回合(子额度不许超过父额度,§13.2)、续跑用的东西(恢复时才有)
                    _任 = cfg.get("task_binding")
                    _任 = 取值(_任, 状态) if isinstance(_任, dict) else _任
                    _剩 = (上限.get("max_model_turns") - 用量["模型调用"]) if 上限.get("max_model_turns") is not None else None
                    _续 = None
                    if 当前 in 注入:
                        _续 = {"检查点": (((恢复 or {}).get("等待") or {}).get("载荷") or {}).get("agent检查点"),
                               "结果": 注入.pop(当前)}
                    r = fn(cfg, {"输入": 实参, "任务": None if _任 is DS.缺失 else _任, "父流程剩余回合": _剩,
                                 "续": _续, "node_id": 当前})
                    # Agent 这一段真用掉的(续跑时只算这一段,不重算挂起前那几回合)计入父流程(§6.1:子任务消耗计入父任务额度)
                    用量["模型调用"] += int((r.get("本段用量") or {}).get("模型回合") or 0)
                    用量["工具调用"] += int((r.get("本段用量") or {}).get("工具尝试") or 0)
                elif t == "subworkflow":
                    # 子工作流(11-16 三期 3-3 一期):交给适配器一包 —— 输入、父流程还剩多少额度(§13.2 预算随父,适配器取更严的)、
                    # 现在第几层(动态深度上限)。适配器同步跑完子流程,交回「输出 + 这一段用掉的 + 步骤摘要」;
                    # 子流程里要停下等人 / 等外部,适配器拦成这一步失败,不冒充成功
                    _剩 = {}
                    for 键, 名 in (("max_model_turns", "模型调用"), ("max_tool_calls", "工具调用")):
                        if 上限.get(键) is not None:
                            _剩[键] = max(0, int(上限[键]) - int(用量[名]))
                    r = fn(cfg, {"输入": 实参, "父流程剩余": _剩, "深度": int((系统 or {}).get("子流程深度") or 0) + 1, "node_id": 当前})
                    用量["模型调用"] += int((r.get("本段用量") or {}).get("模型调用") or 0)
                    用量["工具调用"] += int((r.get("本段用量") or {}).get("工具调用") or 0)
                    r = dict(r.get("输出") or {}, **{k: r[k] for k in ("子流程步骤", "子流程步数", "还有几步没列", "execution_mode") if k in r})
                elif t == "markdown_export":
                    # 导出要把自己是哪一步记在文档上(排查「这份文件是哪一步存的」);绑定里不会有这个键,用 __ 前缀和用户字段分开
                    r, 尝试 = _调外部(fn, cfg, {**实参, "__node_id": 当前}, 当前)
                    本步尝试 = 尝试
                else:
                    r, 尝试 = _调外部(fn, cfg, 实参, 当前)
                    本步尝试 = 尝试
                if t == "llm":
                    用量["模型调用"] += 本步尝试   # 重试过的每一次都真调了模型,都算账
                    # ⚠️ **普通 LLM 节点不执行它提出的工具调用**(§6.1、附录 C.2
                    # 「普通 LLM 请求工具」那一行:「不擅自执行,**明确类型处理**」)。
                    # 这是 Workflow 和 Agent 的分界线本身:
                    # 模型返回「我想调工具」在这里只是**一条记录**。
                    # 「明确类型处理」= 记一条事件让人看见,不是静默丢掉 ——
                    # 静默丢掉的话,「模型想调工具但没人理它」这件事没有任何地方说过,
                    # 而人会以为是模型不会用工具。
                    if r.get("tool_calls"):
                        记事("llm.tool_request_ignored", {
                            "node_id": 当前,
                            "请求了": [c.get("name") for c in r["tool_calls"]],
                            "为什么没执行":
                                "普通 LLM 节点不自动执行工具请求(§6.1)—— "
                                "要让模型真的用工具,换成 Agent 节点或显式的工具节点"})
                if t in ("tool", "http_request"):
                    用量["工具调用"] += 1
                状态["节点"][当前] = r
                记一步(当前, 成功, execution_mode=r.get("execution_mode"), 入=实参, 出=r, attempt=本步尝试)
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "classifier":
                # 问题分类器(10-27,照 Dify):借 LLM 那条适配器问一次「属于哪一类」,按答案走同名出口。
                # 类别名同时是出口名、也是交给模型的可选值 —— 三处一个名字,不会「模型答 A、线连在 B」
                类们 = [c for c in (cfg.get("classes") or []) if isinstance(c, dict) and c.get("key")]
                if 上限.get("max_model_turns") is not None and 用量["模型调用"] >= 上限["max_model_turns"]:
                    执行状态, 完成原因 = "incomplete", "max_turns"
                    记一步(当前, 失败, error_code="MAX_TURNS")
                    break
                实参, 缺 = 解绑定(cfg.get("bindings"), 状态)
                本步入 = 实参
                if 缺:
                    raise 节点失败("BIND_MISSING_AT_RUNTIME", f"要分类的内容取不到:{'、'.join(缺)}",
                                 "产出这些内容的那一步这次没跑到;在右侧「用到的数据」里核对来源")
                if len(类们) < 2:
                    raise 节点失败("CLASSIFY_TOO_FEW", "类别不到两个,没什么可分的", "在右侧「基本」里至少写两个类别")
                fn = 适配器.get("llm")
                if fn is None:
                    raise 节点失败("ADAPTER_MISSING", "这类步骤在当前环境还跑不了",
                                 "请联系技术管理员 —— 这一步没有执行,不是执行成功")
                名们 = [c["key"] for c in 类们]
                问模型 = {**实参, "可选的类别(只能从这里挑一个,原样写名字)": "\n".join(
                    f"- {c['key']}" + (f":{c['说明']}" if c.get("说明") else "") for c in 类们)}
                if (cfg.get("instruction") or "").strip():
                    问模型["分类时还要注意"] = cfg["instruction"].strip()
                r = fn({"connection_version_id": cfg.get("connection_version_id"),
                        "sampling_params": cfg.get("sampling_params"),
                        "max_output_tokens": cfg.get("max_output_tokens") or 300,
                        "output_schema": {"type": "object", "required": ["类别"], "properties": {
                            "类别": {"type": "string", "enum": 名们}, "理由": {"type": "string"}}}}, 问模型)
                用量["模型调用"] += 1
                类 = str(r.get("类别") or "").strip()
                if 类 not in 名们:
                    raise 节点失败("CLASSIFY_OUT_OF_SET", f"模型答的类别「{类[:40]}」不在设好的类别里({'、'.join(名们)})",
                                 "把每个类别的说明写清楚;要兜底就从「失败」出口接一个人工核对")
                状态["节点"][当前] = {"类别": 类, "理由": r.get("理由") or "", "branch": 类}
                记一步(当前, 成功, branch_key=类, execution_mode=r.get("execution_mode"), 入=问模型, 出=状态["节点"][当前])
                下 = 后继[当前].get((DS.分支, 类), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "condition":
                选中 = None
                本步入 = []    # 每一路拿什么跟什么比 —— 「为什么走了这一路」要看得见
                for b in cfg["branches"]:
                    # 一路可以有几条条件,用「且 / 或」连(10-27 照 Dify;用户拍把一串「填了 X 吗」合成一个节点)。
                    # 老定义只有一条 `when` —— 当成只有一条的列表,意思不变
                    条们, 连 = DS.分支条件(b)
                    if not 条们:
                        # 一条条件都没有:按「且」算会**永远满足**(没有哪条不满足)—— 不许,校验器那道在前面
                        raise 节点失败("COND_EMPTY", f"「{b.get('key')}」这一路一条条件都没有",
                                     "在右侧「基本」里给这一路至少加一条条件,用不上就删掉这一路")
                    满足 = 连 == "and"
                    for 序, w in enumerate(条们, 1):
                        左 = 取值(w["left"], 状态)
                        右 = 取值(w["right"], 状态) if "right" in w else None
                        本步入.append({"这一路": b["key"], **({"第几条": 序, "连接": "且" if 连 == "and" else "或"} if len(条们) > 1 else {}),
                                     "比较": w.get("op"), "左边": None if 左 is DS.缺失 else 左,
                                     **({"右边": None if 右 is DS.缺失 else 右} if "right" in w else {})})
                        try:
                            真 = DS.判(w["op"], 左, *([右] if "right" in w else []))
                        except DS.变量缺失 as e:
                            # **缺变量按声明的缺失策略处理,不默默当 false**(§6.3);每条自己声明,老写法挂在这一路上
                            if (w.get("on_missing") or b.get("on_missing") or "fail") == "false":
                                真 = False
                            else:
                                # 默认当「不满足」会把配置错误藏起来,所以缺值就停
                                raise 节点失败("COND_VAR_MISSING", f"「{b.get('key')}」这一路的条件要用的数据没有值",
                                             "检查这一路条件里比较的数据从哪来;那一项本来就可能没有的话,告诉技术管理员把它设成「缺值按不满足算」")
                        except DS.类型不匹配 as e:
                            raise 节点失败("COND_TYPE", f"「{b.get('key')}」这一路的条件比较的两边类型对不上(比如拿文字跟数字比)",
                                         "在条件前面加一个「字段转换」把类型转成一样的")
                        # 短路(和 Dify 一样):「且」碰到一条不满足就定了,「或」碰到一条满足就定了 —— 后面的不再取值
                        if 连 == "and" and not 真:
                            满足 = False
                            break
                        if 连 == "or" and 真:
                            满足 = True
                            break
                    if 满足:
                        选中 = b["key"]
                        break
                键 = (DS.分支, 选中 if 选中 else "else")
                下 = 后继[当前].get(键, [])
                if not 下 and not 选中:
                    策 = cfg.get("else_policy")
                    if 策 in ("fail", "end"):
                        记一步(当前, 成功, branch_key="else", 入=本步入, 出={"branch": "else"})
                        执行状态 = "succeeded" if 策 == "end" else "incomplete"
                        完成原因 = None if 策 == "end" else "missing_evidence"
                        当前 = None
                        continue
                状态["节点"][当前] = {"branch": 选中 or "else"}
                记一步(当前, 成功, branch_key=选中 or "else", 入=本步入, 出=状态["节点"][当前])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "merge":
                # **只取实际激活的那一路**(§6.1)。候选里那些被跳过的节点
                # 在 状态["节点"] 里根本没有键 —— 这正是「不填 None」的收益:
                # 「没跑」和「跑了但输出是 null」在这里必须分得开。
                值 = DS.缺失
                for c in cfg["candidates"]:
                    v = 取值(c, 状态)
                    if v is not DS.缺失:
                        值 = v
                        break
                if 值 is DS.缺失:
                    # 这不是「值为空」,是一路都没跑成
                    raise 节点失败("MERGE_NO_CANDIDATE",
                                 "要汇合的几路一个都没有结果",
                                 "检查每条分支是不是都产出了要汇合的那一项")
                状态["节点"][当前] = {cfg["output_field"]: 值}
                记一步(当前, 成功, 出=状态["节点"][当前])
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "transform":
                出 = {}
                for op in cfg["operations"]:
                    出.update(_转换一步(op, 出, 状态))
                状态["节点"][当前] = 出
                记一步(当前, 成功, 出=出)
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "code":
                # 代码执行最小版(三期 3-4,11-20):变量按 input_mapping 取好交进沙箱,返回按 output_schema 核;规则全在 runtime/代码执行.py
                import 代码执行 as _CODE
                实参, 缺 = 解绑定(cfg.get("input_mapping") or {}, 状态)
                本步入 = 实参
                if 缺:
                    raise 节点失败("BIND_MISSING_AT_RUNTIME", f"这一步要用的变量取不到:{'、'.join(缺)}",
                                 "产出这些变量的那一步这次没跑到;在右侧「输入变量」里核对来源")
                try:
                    出 = _CODE.跑(cfg, 实参, 记事=记事)
                except _CODE.代码失败 as e:
                    err = 节点失败(e.code, e.消息, e.建议)
                    err.出 = e.出
                    raise err
                状态["节点"][当前] = 出
                记一步(当前, 成功, 出=出)
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "list_operator":
                # 列表操作(11-12,照 Dify):过滤 → 排序 → 取前几个;规则在 runtime/列表操作.py(校验器同一份)
                值, 缺 = 解绑定(cfg.get("bindings"), 状态)
                本步入 = 值
                if "列表" in 缺 or "列表" not in 值:
                    raise 节点失败("LIST_VALUE_MISSING", "要处理的列表取不到",
                                 "来源那一步这次没跑到,或者它的结果里没有这一项;在右侧「用到的数据」里核对「列表」的来源")
                try:
                    出 = LO.执行(值["列表"], cfg)
                except LO.做不了 as e:
                    raise 节点失败(e.code, e.消息, e.建议)
                状态["节点"][当前] = 出
                记一步(当前, 成功, 入={"列表": 值["列表"], "规则": {k: cfg[k] for k in ("filter", "sort", "limit") if k in cfg}}, 出=出)
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "doc_extractor":
                # 文档提取器(11-12,照 Dify):从已上传文件里取文字。读库读存储的是 Worker 给的 document 适配器(只查本项目);
                # 规则(引用认不认得 / 状态 / 格式 / 解码 / 空)在 runtime/文档提取.py
                值, 缺 = 解绑定(cfg.get("bindings"), 状态)
                本步入 = 值
                if "文件" in 缺 or "文件" not in 值:
                    raise 节点失败("DOC_VALUE_MISSING", "要取文字的文件取不到",
                                 "来源那一步这次没跑到,或者使用者没给文件;在右侧「用到的数据」里核对「文件」的来源")
                取 = 适配器.get("document")
                if 取 is None:
                    raise 节点失败("NO_ADAPTER", "这里读不了上传的文件(没接文件读取)",
                                 "这是运行环境的问题,不是流程配错了 —— 请报给技术管理员")
                try:
                    编号们, 是一组 = DE.引用们(值["文件"])
                    本步入 = {"文件": 编号们}
                    文们, 名们 = [], []
                    for 号 in 编号们:
                        记录 = 取(号)
                        if not 记录:
                            # 别的项目的编号也走这里 —— 不说「它在别处存在」
                            raise DE.做不了("DOC_NOT_FOUND", f"找不到文件「{号}」(可能被删了,或者不是这个项目里传的)",
                                          "回上传那里确认文件还在;重新上传后把新的文件编号给进来")
                        文们.append(DE.提取(记录))
                        名们.append(记录.get("file_name"))
                except DE.做不了 as e:
                    raise 节点失败(e.code, e.消息, e.建议)
                出 = {"文本": 文们, "文件名": 名们} if 是一组 else {"文本": 文们[0], "文件名": 名们[0]}
                状态["节点"][当前] = 出
                记一步(当前, 成功, 入=本步入, 出=出)
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "assigner":
                # 变量赋值(10-27):直接改当前循环的状态(状态["scope"] 就是那一帧的状态,同一个 dict)—— 进检查点、恢复不丢
                if not 帧们 or n.get("container") != 帧们[-1]["循环"] or 帧们[-1].get("种类") in ("foreach", "parallel"):
                    # 迭代给的「当前项 / 下标」不是循环状态,不许改(校验器拦一道,这里是第二道)
                    raise 节点失败("ASSIGN_NOT_IN_LOOP", "这一步不在正在跑的循环里,没有可改的循环状态",
                                 "把它放进循环里(右侧「放在哪个循环里」);会话变量等对话流那一期")
                域 = 状态["scope"]
                改了, 本步入 = {}, []
                for a in cfg.get("assignments") or []:
                    k, 法 = a.get("variable"), a.get("op")
                    if k not in 域:
                        raise 节点失败("ASSIGN_UNKNOWN_VAR", f"循环状态里没有「{k}」", "在循环的设置里先加上这一项,再来改它")
                    旧 = 域[k]
                    if 法 in ("set", "append"):
                        v = 取值(a.get("value") or {}, 状态)
                        if v is DS.缺失:
                            raise 节点失败("ASSIGN_VALUE_MISSING", f"要写进「{k}」的值取不到",
                                         "来源那一步这一轮没跑到;在右侧核对来源,或者加「分支汇合」")
                    if 法 == "set":
                        新 = v
                    elif 法 == "add":
                        增 = a.get("value", {}).get("value") if isinstance(a.get("value"), dict) else a.get("value")
                        if not DS.类型对吗(旧 if 旧 is not None else 0, "number") or not DS.类型对吗(增, "number"):
                            raise 节点失败("ASSIGN_NOT_NUMBER", f"「{k}」现在是「{str(旧)[:30]}」,不是数字,没法加",
                                         "把这一项的初值设成数字(比如 0)")
                        新 = (旧 or 0) + 增
                    elif 法 == "append":
                        if 旧 is not None and not isinstance(旧, list):
                            raise 节点失败("ASSIGN_NOT_LIST", f"「{k}」现在不是列表,没法往后追加", "把这一项的初值设成 []")
                        新 = list(旧 or []) + [v]
                    elif 法 == "clear":
                        新 = [] if isinstance(旧, list) else "" if isinstance(旧, str) else None
                    else:
                        raise 节点失败("ASSIGN_BAD_OP", f"不认识的改法「{法}」", "在右侧重新选改法")
                    本步入.append({"改": k, "怎么改": DS.赋值改法.get(法, 法), "原来": 旧})
                    域[k] = 改了[k] = 新
                状态["节点"][当前] = dict(改了)
                记一步(当前, 成功, 入=本步入, 出=dict(改了))
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "extractor":
                # 参数提取器(10-27,照 Dify):借 LLM 那条适配器,结果形状按这一步列的参数现拼
                参们 = [p for p in (cfg.get("parameters") or []) if isinstance(p, dict) and p.get("name")]
                if 上限.get("max_model_turns") is not None and 用量["模型调用"] >= 上限["max_model_turns"]:
                    执行状态, 完成原因 = "incomplete", "max_turns"
                    记一步(当前, 失败, error_code="MAX_TURNS")
                    break
                实参, 缺 = 解绑定(cfg.get("bindings"), 状态)
                本步入 = 实参
                if 缺:
                    raise 节点失败("BIND_MISSING_AT_RUNTIME", f"要从里面提取的内容取不到:{'、'.join(缺)}",
                                 "产出这些内容的那一步这次没跑到;在右侧「用到的数据」里核对来源")
                if not 参们:
                    raise 节点失败("EXTRACT_NO_PARAMS", "没写要提取哪几项", "在右侧「基本」里至少加一项参数")
                fn = 适配器.get("llm")
                if fn is None:
                    raise 节点失败("ADAPTER_MISSING", "这类步骤在当前环境还跑不了",
                                 "请联系技术管理员 —— 这一步没有执行,不是执行成功")
                问模型 = {**实参, "要提取的参数": "\n".join(
                    f"- {p['name']}({DS.参数类型中文.get(p.get('type') or 'string', p.get('type'))}"
                    f"{'，必填' if p.get('required') else ''})" + (f":{p['description']}" if p.get("description") else "")
                    for p in 参们),
                    "规矩": "只从上面的内容里抽;原文没提到的那一项写 null,不要猜、不要写「没提到」"}
                if (cfg.get("instruction") or "").strip():
                    问模型["提取时还要注意"] = cfg["instruction"].strip()
                r = fn({"connection_version_id": cfg.get("connection_version_id"),
                        "sampling_params": cfg.get("sampling_params"),
                        "max_output_tokens": cfg.get("max_output_tokens") or 1000,
                        "output_schema": {"type": "object", "properties": {
                            p["name"]: {"type": p.get("type") or "string"} for p in 参们}}}, 问模型)
                用量["模型调用"] += 1
                出 = {}
                for p in 参们:
                    v = r.get(p["name"])
                    if isinstance(v, str) and v.strip() in ("", "没提到", "null", "无", "未提及"):
                        v = None              # 通用适配器会提示「没提到的写『没提到』」—— 在这里归成空,别当成一个真值
                    if v is not None and not DS.类型对吗(v, p.get("type") or "string"):
                        raise 节点失败("EXTRACT_TYPE", f"「{p['name']}」要的是{DS.参数类型中文.get(p.get('type'), p.get('type'))},模型给的是「{str(v)[:40]}」",
                                     "在这一项的说明里写清格式(比如「只写数字,单位元」);还不行就从「失败」出口接人工")
                    出[p["name"]] = v
                没抽到 = [p["name"] for p in 参们 if p.get("required") and 出[p["name"]] is None]
                if 没抽到:
                    raise 节点失败("EXTRACT_REQUIRED_MISSING", f"必填的没抽到:{'、'.join(没抽到)}",
                                 "原文里可能真没说 —— 从「失败」出口接人工补;或者把它改成选填")
                状态["节点"][当前] = 出
                记一步(当前, 成功, execution_mode=r.get("execution_mode"), 入=问模型, 出=出)
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "template":
                # 模板转换(10-27):和直接回复同一套填法,只是结果交给后面的步骤、不回给聊天里的人
                模板 = cfg.get("template") or ""
                值, 缺 = 解绑定(cfg.get("bindings"), 状态)
                本步入 = 值
                缺 = sorted(set(缺) | (set(DS.回复占位名(模板)) - set(值) - set(缺)))
                if 缺:
                    raise 节点失败("TEMPLATE_VALUE_MISSING", f"模板里要填的内容取不到:{'、'.join(缺)}",
                                 "在右侧「用到的数据」里给这几项选来源;来源那一步这次没跑到的话,加「分支汇合」")
                if not 模板.strip():
                    raise 节点失败("TEMPLATE_EMPTY", "这一步没写模板", "在右侧「基本」里写模板")
                状态["节点"][当前] = {"文本": DS.填回复(模板, 值)}
                记一步(当前, 成功, 入=值, 出=状态["节点"][当前])
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "answer":
                # 直接回复(10-27):模板里每个名字取「用到的数据」里同名那一项。**缺一项就失败,不回半句** ——
                # 「您的订单{{单号}}已…」带着花括号发给顾客,比这一步失败糟得多
                模板 = cfg.get("template") or ""
                值, 缺 = 解绑定(cfg.get("bindings"), 状态)
                本步入 = 值
                缺 = sorted(set(缺) | (set(DS.回复占位名(模板)) - set(值) - set(缺)))
                if 缺:
                    raise 节点失败("ANSWER_VALUE_MISSING", f"回复里要填的内容取不到:{'、'.join(缺)}",
                                 "在右侧「用到的数据」里给这几项选来源;来源那一步这次没跑到的话,加「分支汇合」")
                if not 模板.strip():
                    raise 节点失败("ANSWER_EMPTY", "这一步没写要回复什么", "在右侧「基本」里写回复内容")
                状态["节点"][当前] = {"回复": DS.填回复(模板, 值)}
                记一步(当前, 成功, 入=值, 出=状态["节点"][当前])
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue

            if t == "loop":
                # 有界循环(10-27;用户拍经营报告「核对不过最多重写 3 次」)。**先判断后执行**:每一轮开始前
                # 拿循环状态判条件,不满足就从「循环出」出去;满足就进循环体。循环体里走到头(或连回循环本身)= 这一轮做完,
                # 按 loop_state 的 update 从这一轮的结果更新状态,再回到这里判下一轮
                上 = int(cfg.get("max_iterations") or 0)
                if not 帧们 or 帧们[-1]["循环"] != 当前:
                    # 初值可以是固定值,也可以引用循环前面某一步的结果(经营报告:循环前先取一次数,第一轮拿它写)
                    def _初(v):
                        x = v.get("initial") if isinstance(v, dict) else None
                        if isinstance(x, dict) and "source" in x:
                            x = 取值(x, 状态)
                            return None if x is DS.缺失 else x
                        return x
                    初 = {k: _初(v) for k, v in (cfg.get("loop_state") or {}).items()}
                    帧们.append({"循环": 当前, "第几轮": 0, "状态": 初})
                else:
                    帧 = 帧们[-1]
                    for k, v in (cfg.get("loop_state") or {}).items():
                        u = v.get("update") if isinstance(v, dict) else None
                        if u:
                            新 = 取值(u, 状态)
                            if 新 is not DS.缺失:          # 这一轮没走到那一步 → 状态不变,不填成 None
                                帧["状态"][k] = 新
                帧 = 帧们[-1]
                状态["scope"] = 帧["状态"]
                条们, 连 = DS.分支条件(cfg["condition"] if "conditions" in (cfg.get("condition") or {})
                                       else {"when": cfg.get("condition")})
                判们 = []
                for w in 条们:
                    try:
                        判们.append(bool(DS.判(w["op"], 取值(w["left"], 状态),
                                               *([取值(w["right"], 状态)] if "right" in w else []))))
                    except DS.变量缺失:
                        判们.append(False)        # 循环状态还没有那一项 = 不满足,不进下一轮(不会因为缺值多跑一轮)
                继续 = (all(判们) if 连 == "and" else any(判们)) if 判们 else False
                if 继续 and 帧["第几轮"] >= 上:
                    # 到上限还没达标:**受限停止**,不是成功(§6.1)—— 和模型轮数到上限同一种说法
                    记一步(当前, 失败, error_code="MAX_ITERATIONS", 出={"轮数": 帧["第几轮"], "状态": 帧["状态"]},
                           error_detail={"消息": f"循环跑满 {上} 轮还没做完", "建议": "看最后一轮停在哪;要再试就重新发起"})
                    执行状态, 完成原因 = "incomplete", "max_iterations"
                    帧们.pop()
                    状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                    break
                if not 继续:
                    帧们.pop()
                    状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                    状态["节点"][当前] = {"轮数": 帧["第几轮"], **帧["状态"]}
                    记一步(当前, 成功, 出=状态["节点"][当前])
                    下 = 后继[当前].get((DS.循环出, None), [])
                    当前 = 下[0] if 下 else 循环回(当前)
                    continue
                帧["第几轮"] += 1
                # 新的一轮:循环体里上一轮的结果清掉 —— 这一轮引用的必须是这一轮跑出来的(没跑到就是取不到,不拿上一轮的冒充)
                for i2, n2 in 节点.items():
                    if n2.get("container") == 当前:
                        状态["节点"].pop(i2, None)
                记事("loop.iteration", {"node_id": 当前, "第几轮": 帧["第几轮"]})
                下 = 后继[当前].get((DS.循环体, None), [])
                if not 下:
                    raise 节点失败("SCOPE_NO_ENTRY", "循环里面的步骤没有连上", "从循环连一条线到循环里的第一步")
                当前 = 下[0]
                continue

            if t == "foreach":
                # 列表迭代(11-12,照 Dify「迭代」;规则在 runtime/列表迭代.py)。和有界循环同一套帧:
                # 每一项是一「轮」(执行键 /迭代[第几项]),里面走到头 = 这一项做完,回到这里收它的结果、开下一项。
                # **一次一项**;帧里存着列表和已收的结果 —— 进检查点,停在里面等人核对,回来接着是同一项
                帧 = 帧们[-1] if 帧们 and 帧们[-1]["循环"] == 当前 else None
                if 帧 is None:
                    值, 缺 = 解绑定(cfg.get("bindings"), 状态)
                    本步入 = 值
                    if "列表" in 缺 or "列表" not in 值:
                        raise 节点失败("FOREACH_VALUE_MISSING", "要逐项处理的列表取不到",
                                     "来源那一步这次没跑到,或者它的结果里没有这一项;在右侧「用到的数据」里核对「列表」的来源")
                    try:
                        FE.检查列表(值["列表"], cfg)
                    except FE.做不了 as e:
                        raise 节点失败(e.code, e.消息, e.建议)
                    帧 = {"循环": 当前, "种类": "foreach", "第几轮": 0, "状态": {},
                          "列表": list(值["列表"]), "结果": [], "失败项": []}
                    帧们.append(帧)
                else:
                    # 上一项做完回到这里:收它交出的结果(那一项失败而策略是「接着做」时,那一位留空位)
                    k = 帧["第几轮"] - 1
                    坏 = 帧.pop("本项失败", None)
                    if 坏 is None:
                        v = 取值(cfg.get("item_output") or {}, 状态)
                        if v is DS.缺失:
                            坏 = {"下标": k, "步骤": (cfg.get("item_output") or {}).get("node_id"), "code": "FOREACH_ITEM_NO_OUTPUT",
                                  "消息": "这一项没交出结果:「每一项交出什么」选的那一步这一项没跑到(多半是走了另一条分支)"}
                    if 坏 is None:
                        帧["结果"].append(v)
                    elif cfg.get("item_failure_policy") == "continue":
                        帧["结果"].append(None)
                        帧["失败项"].append(坏)
                    else:
                        帧们.pop()
                        状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                        本步入 = {"列表": 帧["列表"]}
                        e = 节点失败("FOREACH_ITEM_FAILED", f"第 {k + 1} 项(下标 {k})失败:{坏['消息']}",
                                   "在运行记录里看这一项停在哪一步;要让失败的那一项不拖垮整步,把「某一项失败时」改成「留空位接着做」")
                        e.出 = {"做完的项": len(帧["结果"]), "失败的那一项": 坏, **FE.逐项记录(帧["列表"], 帧["结果"], [])}
                        raise e
                if 帧["第几轮"] >= len(帧["列表"]):
                    # 全部做完(空列表是零项,直接到这里:结果是空列表,不是取不到 —— 规格 §6.1「数组为空有明确结果」)
                    帧们.pop()
                    状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                    出 = {"结果": 帧["结果"], "个数": len(帧["结果"]), "失败项": 帧["失败项"]}
                    状态["节点"][当前] = 出
                    记一步(当前, 成功, 入={"列表": 帧["列表"][:FE.记录里列几项], "项数": len(帧["列表"])},
                          出={"个数": 出["个数"], "失败项": 出["失败项"], **FE.逐项记录(帧["列表"], 帧["结果"], 帧["失败项"])})
                    下 = 后继[当前].get((DS.循环出, None), [])
                    当前 = 下[0] if 下 else 循环回(当前)
                    continue
                帧["第几轮"] += 1
                k = 帧["第几轮"] - 1
                帧["状态"] = {"当前项": 帧["列表"][k], "下标": k}
                状态["scope"] = 帧["状态"]
                # 新的一项:里面上一项的结果清掉 —— 这一项引用的必须是这一项跑出来的(没跑到就是取不到,不拿上一项的冒充)
                for i2, n2 in 节点.items():
                    if n2.get("container") == 当前:
                        状态["节点"].pop(i2, None)
                记事("foreach.item", {"node_id": 当前, "第几项": 帧["第几轮"], "下标": k})
                下 = 后继[当前].get((DS.循环体, None), [])
                if not 下:
                    帧们.pop()
                    状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                    raise 节点失败("SCOPE_NO_ENTRY", "迭代里面的步骤没有连上", "从迭代的「每一项做」出口连一条线到里面的第一步")
                当前 = 下[0]
                continue

            if t == "parallel":
                # 并行与汇总(11-16 一期;规则在 runtime/并行.py)。**串行实现、并发语义**:几条支路一条接一条跑,
                # 每条支路从它自己的出口(支路端口 + 键)进去,走到头回到这里收它最后一步的输出(循环回 记下「回自」);
                # 全部支路走完才汇总 —— 不得完成一个就宣告整组成功。帧进检查点:支路里停下等人核对,恢复后接着同一条支路
                帧 = 帧们[-1] if 帧们 and 帧们[-1]["循环"] == 当前 else None
                if 帧 is None:
                    键们 = PL.支路键们(cfg)
                    本步入 = {"支路": 键们}
                    帧 = {"循环": 当前, "种类": "parallel", "第几轮": 0, "状态": {}, "支路": 键们, "结果": {}, "支路状态": {}, "失败支路": []}
                    帧们.append(帧)
                else:
                    # 上一条支路走完回到这里:收结果(失败的那条按等待策略处理)
                    键 = 帧["支路"][帧["第几轮"] - 1]
                    坏 = 帧.pop("本路失败", None)
                    尾 = 帧.pop("回自", None)
                    if 坏 is None:
                        帧["结果"][键] = 状态["节点"].get(尾) if 尾 else None
                        帧["支路状态"][键] = "succeeded"
                    else:
                        帧["结果"][键] = None
                        帧["支路状态"][键] = "failed"
                        帧["失败支路"].append(坏)
                        if PL.必需吗(cfg, 键) and (cfg.get("wait_policy") or "all_required") == "all_required":
                            帧们.pop()
                            状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                            本步入 = {"支路": 帧["支路"]}
                            e = 节点失败("PARALLEL_BRANCH_FAILED", f"必需支路「{键}」失败:{坏['消息']}",
                                       "在运行记录里看这条支路停在哪一步;要让一条支路失败不拖垮整步,把等待策略改成「允许部分结果」或把它改成非必需")
                            e.出 = PL.汇总(帧)
                            raise e
                if 帧["第几轮"] >= len(帧["支路"]):
                    # 全部支路结束 → 汇总(可选支路失败只记状态,不拦)
                    帧们.pop()
                    状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                    出 = PL.汇总(帧)
                    状态["节点"][当前] = 出
                    记一步(当前, 成功, 入={"支路": 帧["支路"]}, 出=出)
                    下 = 后继[当前].get((DS.成功, None), [])
                    当前 = 下[0] if 下 else 循环回(当前)
                    continue
                帧["第几轮"] += 1
                键 = 帧["支路"][帧["第几轮"] - 1]
                帧["状态"] = {"支路": 键}
                状态["scope"] = 帧["状态"]
                记事("parallel.branch", {"node_id": 当前, "支路": 键, "第几条": 帧["第几轮"]})
                下 = 后继[当前].get((DS.支路, 键), [])
                if not 下:
                    帧们.pop()
                    状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                    raise 节点失败("PARALLEL_BRANCH_NO_ENTRY", f"支路「{键}」没有连到里面的第一步",
                                 f"从并行这一步「{键}」那个出口连一条线到这条支路的第一步")
                当前 = 下[0]
                continue

            if t == "end":
                必需 = set((计划["输出Schema"].get("required") or []))
                输出, 缺 = 解绑定(cfg.get("bindings"), 状态)
                真缺 = sorted(必需 & set(缺))
                if 真缺:
                    # 「跑完了」和「输出完整」是两件事
                    raise 节点失败("END_OUTPUT_MISSING",
                                 f"最后要返回的内容缺了:{'、'.join(真缺)}",
                                 "在「结束」的「用到的数据」里核对这几项从哪来;来源那一步这次没跑到的话,加「分支汇合」")
                记一步(当前, 成功, 出=输出)
                当前 = None
                continue

            # 未实现的节点不会被静默跳过
            raise 节点失败("NODE_NOT_RUNNABLE", "这类步骤还不能运行",
                         "换成能用的步骤搭出同样的流程")

        except 需要等待 as w:
            # Agent 步骤挂起时,它这一段已经用掉的回合 / 工具也计入父流程(不然挂起一次就漏一段账)
            if t == "agent":
                用量["模型调用"] += int(((w.载荷 or {}).get("本段用量") or {}).get("模型回合") or 0)
                用量["工具调用"] += int(((w.载荷 or {}).get("本段用量") or {}).get("工具尝试") or 0)
            步态, 执行状态 = 等待态[w.种类]
            记一步(当前, 步态, waiting_for=w.种类, 入=本步入)
            检查点 = {"从": 当前, "逻辑哈希": 计划["逻辑哈希"], "节点输出": 状态["节点"], "循环帧": 帧们,
                      "用量": 用量, "已完成": {i: st for i, st in 状态表.items()
                                               if st not in (待执行, 步态)},
                      "等待": {"种类": w.种类, "node_id": 当前, "载荷": w.载荷}}
            当前 = None
            break

        except 节点失败 as e:
            # 失败也可以带输出(比如模型原文):走和成功输出同一条存储 —— 「看这一步的原文」才真看得到(11-02)
            记一步(当前, 失败, error_code=e.code, error_detail={"消息": e.消息,
                                                            "建议": e.建议}, 入=本步入,
                  出=getattr(e, "出", None), attempt=getattr(e, "尝试", 1))
            策 = (cfg.get("failure_policy") or "fail_run")
            错边 = 后继[当前].get((DS.失败, None), [])
            if 策 == "branch" and 错边:
                当前 = 错边[0]
                continue
            默 = cfg.get("default_output")
            if 策 == "default" and t in DS.默认值可用的类型 and isinstance(默, dict) and 默:
                # 按默认值继续(工作流一期第二件,11-15;照 Dify「异常处理 · 默认值」):
                # 这一步的输出换成人填好的默认值 + 真实的 error_type / error_message,运行照常走「成功」那条线。
                # **步骤仍记失败**(上面那条 failed 不改,只补 handled=default)—— 把失败洗成成功,
                # 运行记录里就看不出「这次的结果有一段是默认值顶上的」。
                # 写数据的业务动作不许走到这里:校验器按读写登记挡(用户 11-15 拍),Agent / 人工 / 子流程不在可用类型里
                出 = {**默, "error_type": e.code, "error_message": e.消息}
                状态["节点"][当前] = 出
                步骤[-1]["handled"] = "default"
                步骤[-1]["default_output"] = 出
                # 落库那一行只有 error_detail 这一格能带上它(不为这个加列):运行详情 / 上次运行页签照这两项标
                # 「出错 · 按默认值继续」并显示顶上的是什么
                步骤[-1]["error_detail"] = {**(步骤[-1].get("error_detail") or {}), "处理": "按默认值继续", "默认值": 出}
                记事("node.default_used", {"node_id": 当前, "error_code": e.code})
                下 = 后继[当前].get((DS.成功, None), [])
                当前 = 下[0] if 下 else 循环回(当前)
                continue
            if 帧们 and 帧们[-1].get("种类") == "parallel" and n.get("container") == 帧们[-1]["循环"]:
                # 并行里某条支路的某一步失败了(11-16),而这一步自己没接「失败时」:记下来回到并行,按等待策略处理
                帧 = 帧们[-1]
                帧["本路失败"] = {"支路": 帧["支路"][帧["第几轮"] - 1], "步骤": 当前, "code": e.code, "消息": e.消息}
                当前 = 帧["循环"]
                continue
            if 帧们 and 帧们[-1].get("种类") == "foreach" and n.get("container") == 帧们[-1]["循环"]:
                # 列表迭代里某一项的某一步失败了(11-12),而这一步自己没接「失败时」:交给迭代按「某一项失败时」处理
                帧, 容 = 帧们[-1], 帧们[-1]["循环"]
                k = 帧["第几轮"] - 1
                坏 = {"下标": k, "步骤": 当前, "code": e.code, "消息": e.消息}
                if (节点[容].get("config") or {}).get("item_failure_policy") == "continue":
                    帧["本项失败"] = 坏          # 回到迭代:这一位留空位、原因记进失败项,接着做下一项
                    当前 = 容
                    continue
                # 整步失败:**以迭代这一步的名义**失败,走迭代自己的「失败时」出口(没接就整次运行失败)
                帧们.pop()
                状态["scope"] = 帧们[-1]["状态"] if 帧们 else {}
                记一步(容, 失败, error_code="FOREACH_ITEM_FAILED",
                      error_detail={"消息": f"第 {k + 1} 项(下标 {k})在「{节点[当前].get('name') or 当前}」这一步失败:{e.消息}",
                                    "建议": "在运行记录里看这一项那一步的详情;要让失败的那一项不拖垮整步,把「某一项失败时」改成「留空位接着做」"},
                      入={"列表": 帧["列表"][:FE.记录里列几项], "项数": len(帧["列表"])},
                      出={"做完的项": len(帧["结果"]), "失败的那一项": 坏, **FE.逐项记录(帧["列表"], 帧["结果"], [])})
                容错边 = 后继[容].get((DS.失败, None), [])
                if (节点[容].get("config") or {}).get("failure_policy") == "branch" and 容错边:
                    当前 = 容错边[0]
                    continue
                执行状态, 完成原因, 当前 = "failed", "FOREACH_ITEM_FAILED", None
                continue
            执行状态 = "failed"
            完成原因 = e.code
            当前 = None

    if 检查点:
        # **挂起时不算跳过** —— 后面的节点还没轮到,不是「这条路径没被激活」
        return dict(执行状态=执行状态, 完成原因=None, 输出={}, 步骤=步骤, 用量=用量,
                    逻辑哈希=计划["逻辑哈希"], quality_evaluation_status="未评",
                    走过的路径=[s["node_id"] for s in 步骤 if s["status"] == 成功],
                    跳过的节点=[], 检查点=检查点)

    # 没被执行到的节点 = **跳过**,不是成功也不是失败(§8)
    for i, st in 状态表.items():
        if st == 待执行:
            步骤.append(dict(node_id=i, kind=节点[i]["type"], status=跳过,
                            execution_key=f"{run_id}:{i}:/:1", attempt=1,
                            skipped_reason="这条路径没被激活"))
    if 执行状态 == "succeeded" and 完成原因 is None and not 输出 and \
            (计划["输出Schema"].get("required") or []):
        执行状态, 完成原因 = "incomplete", "missing_evidence"

    return dict(
        执行状态=执行状态, 完成原因=完成原因, 输出=输出, 步骤=步骤, 用量=用量,
        逻辑哈希=计划["逻辑哈希"],
        # **另存一栏**:流程跑完了不代表里面的事实对(§16.4)
        quality_evaluation_status="未评",
        走过的路径=[s["node_id"] for s in 步骤 if s["status"] == 成功],
        跳过的节点=[s["node_id"] for s in 步骤 if s["status"] == 跳过],
    )
