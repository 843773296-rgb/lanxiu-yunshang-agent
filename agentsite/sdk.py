#!/usr/bin/env python3
"""Agent SDK 封装 —— 这个站的内核。

和后台里那个手写循环(agent/v1.py)的区别:
  · 循环、上下文、工具调度**都由 SDK 管**,这里只提供环境和工具
  · 工具通过 **MCP** 挂载(mcp/kb_server.py、mcp/task_server.py),不再进程内直连
  · 模型指向 DeepSeek:ANTHROPIC_BASE_URL + ANTHROPIC_API_KEY
    (实测可行;CLI 会对非 Claude 模型名报 unrecognized_model 警告,但透传正常)

SDK 是拉起 Claude Code CLI 跑的,所以本机必须装 CLI。
"""
import asyncio, json, os, sys, time, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
KEYFILE = os.path.expanduser("~/.deepseek-key")

try:
    from claude_agent_sdk import query, ClaudeAgentOptions   # noqa: E402
except ModuleNotFoundError as _e:      # noqa: E402
    # 踩过两次(都是我自己):`python3 agent/liability_eval.py` 直接跑,
    # 报一句 "No module named 'claude_agent_sdk'",看不出该怎么办。
    # SDK 只装在 agentsite/.venv 里 —— 凡是 import sdk 的脚本都得用那个 python。
    raise ModuleNotFoundError(
        f"{_e}\n\n"
        "  claude_agent_sdk 只装在 agentsite/.venv 里。\n"
        "  凡是 import sdk 的脚本(sdk / gen_compare / liability_eval / growth_eval /\n"
        "  tool_eval / vision_eval)都要用那个解释器:\n\n"
        "      ./agentsite/.venv/bin/python <脚本>\n\n"
        "  没有 .venv 就先 ./start.sh 建一次。") from None
import guards   # noqa: E402
# 工具归哪个领域、全名前缀 —— 唯一来源。**按路径单独载入,不把 backend 插进 sys.path 前面**:
# 插进去的话 backend 里和本目录同名的模块会顶掉本目录的(import 顺序变了,不报错)
import importlib.util as _ilu   # noqa: E402
_dsp = _ilu.spec_from_file_location("domains", os.path.join(ROOT, "backend", "domains.py"))
_domains = _ilu.module_from_spec(_dsp); _dsp.loader.exec_module(_domains)
sys.modules.setdefault("domains", _domains)
sys.path.insert(0, os.path.join(ROOT, "agent"))
import llmtrace as trace   # noqa: E402  记录仪:**和 V1 共用同一份**,写同一个文件、同一套字段
# ⚠️ 模块名**不叫 trace** —— 和标准库的 trace 同名会被它挡住(见 agent/llmtrace.py 文件头)
import spans as _spans   # noqa: E402  树状记录仪(agent/spans.py):一次提问记成一棵 trace。
# **两份都写,谁也不替谁**:trace.jsonl 一次提问一行,是跨代际比趋势的历史数据,
# 格式一改就断;spans.jsonl 是树,回答「这一步的输入输出是什么、钱花在哪一步」。
# 两代分开记就没法横向对比了,而「一代 vs 三代到底差多少」这个问题
# 只有手上同时有两套实现的人答得了 —— 别把这个优势浪费在格式不一致上。

最近一轮 = None   # (trace 号, 根 span 号),见 run() 里 query 之前那一行

# 花费上限。研判队列支持批量跑,一条失控就是真金白银 —— 不设等于没有闸门。
#
# ⚠️ 两件事要写清楚,不然这个闸会莫名其妙掐掉正常的对话:
#
# ① **它是按整条会话累计的,不是单次调用。**
#    我们用 resume 续会话(多轮不把历史拼进 prompt),SDK 在同一个 session 里
#    一直累加。所以不是某一次调用贵,是聊到第六七轮时累计撞线 ——
#    而每一轮看起来都很便宜。注释原来写的是「单次调用的上限」,**名字和行为对不上**。
#
# ② **它按 Claude 单价计,而我们多数时候跑 DeepSeek。**
#    trace 里记的真实计费是 $0.003/次量级,SDK 自报的是它的几十倍
#    (这个项目早就记着:sdk_cost 和 DeepSeek 实价差 24 倍)。
#    所以 $0.60 的闸,对应的真实花费只有两三分钱。
#
# 结论:闸要留,但阈值得**按供应商分**,因为 SDK 那个数只在跑 Claude 时才接近真实。
#
# 实测(2026-09-10,一次「本店顾问任务清单」,单轮、一次工具调用):
#     SDK 自报 $0.2426   真实计费 $0.0028   —— **86 倍**
# 旧上限 $0.60 ÷ $0.243 ≈ 聊到第三轮就撞线,而真实花费才 7 厘钱。
# (顺带:文件别处那句「差 24 倍」是更早测的,现在是 86 倍 ——
#  **这种比值会随提示词和工具数变**,别把它当常数记。)
def _max_usd(provider=None):
    """这一轮的花费上限。**判据是「哪个花钱」,不是「哪个数字准」。**

    上一版按「让阈值贴近真实计价口径」定,结果两边设反了:
    给 Claude 设了紧的、给 DeepSeek 设了松的。而实际情况是 ——

      Claude   订阅制,**边际成本为零**。闸只是防死循环,不是防花钱,
               所以要松:跑实验时被掐断比多花的钱讨厌得多(而并没有多花钱)。
      DeepSeek 按量计费,**真金白银**。闸是真的在防花钱,所以要紧。
               注意 SDK 报的是 Claude 单价,虚高约 86 倍:
               $3 的 SDK 上限 ≈ 真实四分钱,够单次调用跑十几轮。

    这条我一开始弄反了,记在这儿是因为**它是个典型**:
    我拿了一个听起来合理的判据(让数字准),而真正的判据是钱包。
    判据要贴着「什么才算对」,不是贴着「我以为它该怎么衡量」。
    """
    env = os.environ.get("LANXIU_MAX_USD")
    if env: return float(env)          # 显式设了就听人的
    pv = (provider or os.environ.get("LANXIU_PROVIDER") or "claude").lower()
    return 50.00 if pv.startswith("claude") else 3.00


MAX_USD = _max_usd()   # 模块级默认,给不传 provider 的调用方兜底


def models():
    """能选的模型清单。**从单价表长出来,不在这里另抄一份。**

    v1.price_of 对没有单价的模型直接拒绝跑(帕鲁项目踩过:用错单价虚高 12.5 倍),
    所以「页面上能选什么」和「有没有单价」必须是同一个来源 ——
    另写一份清单,迟早出现一个选得中却算不出钱的模型。
    """
    import v1
    out = [dict(id="claude:" + m, provider="claude", model=m, label=m, note="订阅内",
                vision=sees_images("claude", m)) for m in v1.PRICE]
    out += [dict(id="deepseek:" + m, provider="deepseek", model=m, label=m, note="按量计费",
                 vision=sees_images("deepseek", m)) for m in v1.DEEPSEEK_PRICE]
    return out


def sees_images(provider, model):
    """这个模型收不收得下图。

    Claude 全系都收;DeepSeek 只有名字里带 vision 的那个实验模型收。
    **按规则判,不另列一张表** —— 单价表里加个新模型时这里自动跟上,
    另列一张表就迟早出现「清单里说能看图、实际发过去报错」。
    """
    return provider == "claude" or "vision" in (model or "")


def 网站默认模型():
    """网站(8770 聊天页)上的默认选项 —— 用户 2026-10-25 拍:**默认 claude-haiku-5-5**(当天先拍过 opus-5-5,
    知道是真实落地项目、按 API 实价算之后改成 Haiku 5.5;「难题才调 Opus」的分流另做)。10-20 拍的是 claude-opus-5。
    页面上的模型选择器照旧能换(清单从 v1.PRICE 长出来,10-25 加了 Opus 5.5 / Sonnet 5.5 / Haiku 5.5)。

    和 default_model_id 分开:那个还被工具评测 / 技能评测拿去当「没指定时跑哪个」,
    改它会让手动跑的评测悄悄换模型、和上一轮基线不可比(夜跑钉死了 haiku-4-5,不受影响)。
    供应商的规矩照旧:LANXIU_PROVIDER=deepseek 时才走 DeepSeek,否则订阅内的 Claude。"""
    if os.environ.get("LANXIU_PROVIDER", "").lower() == "deepseek":
        return default_model_id()
    return "claude:claude-haiku-5-5"


def default_model_id():
    """**网站上的默认选项**(不是脚本的默认)。

    默认 Claude:开发和试玩用的是订阅,边际成本为零;
    DeepSeek 是按量计费的真金白银 —— 让人在浏览器里随手聊天就花钱,
    是把默认值设反了。原来默认 DeepSeek,聊一句花一句。

    ⚠️ **只改网站,不改脚本。** 评测脚本走 _env(provider=None) 读
    LANXIU_PROVIDER,一个字没动 —— 评测必须用产品真实在用的那个供应商,
    默认值一改就会悄悄变成「拿 Claude 的成绩当 DeepSeek 的成绩」。
    """
    prov = "deepseek" if os.environ.get("LANXIU_PROVIDER", "").lower() == "deepseek" else "claude"
    # Claude 侧默认给 Sonnet 而不是 Haiku:订阅内边际成本为零,
    # **免费的前提下用最弱的那个没有道理** —— 试出来的效果会低估这套东西的上限,
    # 而那正是做实验时最不该有的偏差。想省额度就在页面上换,选择器里标着口径。
    return f"{prov}:" + (os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5") if prov == "claude"
                         else os.environ.get("DEEPSEEK_MODEL", "deepseek-v4-pro"))


def _env(provider=None, model=None):
    """把凭证和模型指向装进环境。SDK 会把这些透传给它拉起的 CLI。

    provider / model 是**单次调用的覆盖**(页面上换模型走这条路);
    都不给时按环境变量走 —— 命令行和评测脚本的行为一个字没变。

    **LANXIU_PROVIDER=claude 时什么都不设** —— 让 CLI 用它自己的登录态。
    这条开关是给两件事准备的:
      ① 三代横向对比要控制变量,三代必须能指定同一个模型
      ② **识图只能走 Claude**(视觉输入),顾问助手迟早要接
         「客户发张照片问这是什么形制」

    要**主动清掉**上一次设过的两个变量 —— 同一个进程里先跑 DeepSeek 再跑 Claude,
    不清就会带着 DeepSeek 的 base_url 去打 Claude。
    """
    # 没设开关时默认 Claude(业务 2026-09-22 确认,附录 A-233)—— 只有明说 deepseek 才走按量计费的那家
    prov = (provider or os.environ.get("LANXIU_PROVIDER", "")).lower() or "claude"
    if prov == "claude":
        for v in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"):
            os.environ.pop(v, None)
        return model or os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5")
    k = os.environ.get("DEEPSEEK_API_KEY") or (
        open(KEYFILE).read().strip() if os.path.exists(KEYFILE) else None)
    if not k:
        raise RuntimeError("没有 DeepSeek 凭证:设 DEEPSEEK_API_KEY 或写入 ~/.deepseek-key")
    os.environ["ANTHROPIC_BASE_URL"] = "https://api.deepseek.com/anthropic"
    os.environ["ANTHROPIC_API_KEY"] = k
    return model or os.environ.get("DEEPSEEK_MODEL", "deepseek-v4-pro")


def _价表里的名字(m):
    """把响应里的模型名对到价目表的键上。

    响应报的是 `claude-haiku-4-5-20251001`,价目表里是 `claude-haiku-4-5` ——
    对不上的后果不是报错,是**单步成本一律显示 None**,而总额那一栏还是对的。
    这种「局部静默为空」最难发现,所以这里对不上就砍掉日期后缀再试一次,
    **还对不上就返回 None,不猜价**(猜出来的单价会让人按错的量级做决策)。
    """
    import re as _re
    sys.path.insert(0, os.path.join(ROOT, "agent"))
    import v1
    if not m: return None
    if m in v1.PRICE or m in v1.DEEPSEEK_PRICE: return m
    去日期 = _re.sub(r"-\d{8}$", "", m)
    return 去日期 if (去日期 in v1.PRICE or 去日期 in v1.DEEPSEEK_PRICE) else None


# ── 哪几个工具的返回值要原样递给前端 ──────────────────────────────────
#
# 业务 2026-10-06 要的「订单卡片」需要它:**卡片从数据渲染,不是模型吐的**。
# > 一张模型编出来的订单卡片,和一张真数据渲染的,
# > **在屏幕上长得一模一样** —— 而前者里的金额、客户、状态可以全是假的。
#
# ⚠️ **白名单,不是全挂。** 一轮可能调十几个工具,全挂会把对话历史撑大,
# 而大多数返回值前端用不上。要加新的卡片类型,往这儿加一个名字。
# ⚠️ `kb_rag` 在这儿是为了**那个评分按钮**(业务 2026-10-08 拍:
# 「chat 问完直接给评分,让使用者来评」)。
# 评分要带着那次检索的 `试跑id`,而它只能从**真返回值**来 ——
# > 一个「模型复述出来的 id」和一个「真返回值里的 id」,
# > **在那串字符上长得一模一样** —— 而前者可能指向另一次检索,
# > 于是顾问的分数记到了别人头上,**而且不报错**。
# (这正是上面那条注释说的同一件事:卡片必须从数据渲染。)
结构化回前端 = {"orders_by_date", "kb_rag",
          "apply_adjust",     # 客户转移卡片(10-25):卡片照审批单本身画,不照模型复述
          # 商品图卡 / 能力申请单卡(11-11):页面照返回画图和申请单。⚠️ 第一版漏了这两个 ——
          # 工具调得通、页面代码也写了,而返回值根本没送到页面,卡一张都画不出来;检查只验了页面代码,没验这一跳
          "get_product_images", "draft_capability_request"}

# 单个返回值挂上去的上限(字符)。超了**不挂,而且说清为什么** ——
# > 一个「因为太大没挂上」的返回值,和一个「这个工具压根没返回」的,
# > **在前端的 `undefined` 上长得一模一样。**
_结构化上限 = 200_000


def _返回是查无(content):
    """工具返回的是不是一个顶层带 error 的 dict(「X 不存在」「没有权限」这一类)。解析不了一律当不是 —— 宁可少标。"""
    import json as _j
    try:
        t = _tool_result_text(content)
        d = t if isinstance(t, dict) else (_j.loads(t) if isinstance(t, str) and t.lstrip().startswith("{") else None)
    except Exception:
        return False
    return isinstance(d, dict) and bool(d.get("error"))


def _结构化(content):
    """把 ToolResultBlock 的 content 解析成 dict/list。解析不出来返回标注过的原文。

    ⚠️ **不抛**:它只是给前端画卡片用的,解析失败不该把整轮对话弄挂。
    但也**不静默返回 None** —— 那样前端分不出「没这个工具」和「解析失败」。
    """
    import json as _j
    t = _tool_result_text(content)
    if isinstance(t, (dict, list)):
        return t
    if not isinstance(t, str):
        return {"⚠️ 没解析成结构": f"返回值是 {type(t).__name__}"}
    if len(t) > _结构化上限:
        return {"⚠️ 太大没挂": f"{len(t)} 字符,超过 {_结构化上限} —— "
                             f"前端画不了卡片,去证据面板看原文"}
    try:
        return _j.loads(t)
    except Exception:
        return {"⚠️ 没解析成结构": t[:400]}


def _tool_result_text(content):
    """把 ToolResultBlock 的 content 拆成能看的东西。

    它有三种形状(SDK 不保证统一):字符串、[{"type":"text","text":...}]、别的。
    **三种都要接住** —— 接不住的那种会在面板上显示成 `[<object at 0x...>]`,
    而那正是出问题那次最想看的一条。
    """
    if content is None or isinstance(content, (str, dict)): 
        pass
    elif isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict):
                out.append(b.get("text") if b.get("type") == "text" else b)
            else:
                out.append(getattr(b, "text", None) or repr(b))
        content = out[0] if len(out) == 1 else out
    if isinstance(content, str):
        t = content.strip()
        if t[:1] in "{[":
            try: return json.loads(t)     # 我们的工具返回的是 JSON,解开了才好看
            except Exception: pass
    return content


def cost_of(usage, model, ts=None, 每次调用=None):
    """按 **DeepSeek 的**价目表算这次花了多少钱。

    为什么不用 SDK 自己给的 total_cost_usd:它是 CLI 按 **Claude 的**单价算的,
    而我们把 ANTHROPIC_BASE_URL 指到了 DeepSeek —— CLI 并不知道真实价格。
    实测一次 22k token 的调用,SDK 报 $0.1365,按 DeepSeek 实价是 $0.0008,**差 160 倍**。
    运维平台上挂一个错的成本数,比不挂还糟:它会让人按错的量级做决策。

    价目表不在这里重抄一份,从 agent/v1.py 取 —— 那边已经处理了 DeepSeek 的
    高峰/平峰分时定价(周一至周五 UTC 01-04 / 06-10 翻倍)。
    """
    sys.path.insert(0, os.path.join(ROOT, "agent"))
    import v1
    # 模型可能是 DeepSeek 也可能是 Claude —— 两张价目表都查,**查不到就不猜**
    pr = v1.DEEPSEEK_PRICE.get(model) or v1.PRICE.get(model)
    if not pr or not usage:
        return None            # 价目表里没有这个模型就不猜,宁可显示「—」
    if model in v1.DEEPSEEK_PRICE and v1.is_peak(ts):
        pr = {k: v * 2 for k, v in pr.items()}     # 分时定价只有 DeepSeek 有
    # ⚠️ **2026-09-22 修过两处,修之前少算约三成**(Haiku 那一轮 29%、Sonnet 5 网站 32%):
    #   ① 官方的 `input_tokens` **已经不含**缓存命中和缓存写入(查于 2026-09-22 官方文档:
    #      「input_tokens — uncached tokens」),原来这里又减了一次缓存命中 —— V3 每条任务
    #      未命中输入只有二十来个、缓存命中十几万,一减就是 0。DeepSeek 的兼容接口同一口径:
    #      实测每条未命中 35,055 < 命中 43,834,若包含命中就不可能更小。
    #   ② **缓存写入整个没算**。官方价是输入的 1.25 倍(5 分钟那档);DeepSeek 官方页只有
    #      「命中 / 未命中」两档,写入按未命中价。
    # 记录仪(agent/trace.py)自己那套算法一直是对的 —— 而 V3 为了「成本口径只有一处」
    # 把这里的数传过去覆盖它。**收成一处是对的,收到了错的那一处。**
    cache = usage.get("cache_read_input_tokens", 0) or 0
    写 = usage.get("cache_creation_input_tokens", 0) or 0
    inp = usage.get("input_tokens", 0) or 0
    out = usage.get("output_tokens", 0) or 0
    写倍 = 1.0 if model in v1.DEEPSEEK_PRICE else 1.25
    长 = getattr(v1, "LONG_PRICE", {}).get(model)
    # ⚠️ **长提示分档按「每一次调用」判,不按整轮总量**(11-12,执行手册 W04)。
    # Haiku 5.5 单次提示超过 10 万 token,这一次调用整个按贵档(输入 / 缓存 / 输出都 ×5)。
    # 整轮总量判不了:一轮 3 次调用各 6 万是便宜档,加起来 18 万却会被当成贵档 —— 反过来也一样。
    # 所以调用方能给每次调用的输入侧用量(`每次调用`)就逐次判;给不了又碰上有贵档的模型 → 不猜,返回 None。
    # 输出 token 逐次拿不到真值(流式开头恒报 1),按「贵档调用占几成」分摊 —— 这一项是估的,输入侧是准的。
    if 长 and 每次调用 is None:
        return None
    if 长:
        def _段(u, p):
            return ((u.get("input_tokens") or 0) * p["inp"] + (u.get("cache_read_input_tokens") or 0) * p["cache"]
                    + (u.get("cache_creation_input_tokens") or 0) * p["inp"] * 写倍)
        def _提示(u):
            return sum((u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        贵 = [u for u in 每次调用 if _提示(u) > 长["门槛"]]
        入 = sum(_段(u, 长 if u in 贵 else pr) for u in 每次调用)
        份 = (len(贵) / len(每次调用)) if 每次调用 else 0.0
        return round((入 + out * (份 * 长["out"] + (1 - 份) * pr["out"])) / 1e6, 6)
    return round((inp * pr["inp"] + cache * pr["cache"] + 写 * pr["inp"] * 写倍 + out * pr["out"]) / 1e6, 6)


def 生效工具(kind, 收窄=None):
    """这一轮**真正能用**的工具 —— 角色许可 ∩ 本次显式限制。**开跑时只算一次**,同一份用在
    MCP 暴露、SDK 参数、提示词装配、运行记录四处(外部审阅 10-03 §4.3)。

    ⚠️ **None 和空集合是两回事**:None = 没额外限制(用角色全集);[] = 明确一个都不给。
    原来写的是 `收窄 or 角色全集` —— 空集合被 `or` 吃掉,**退回整个角色的工具**,
    而「明确不给」和「没限制」在那个表达式里长得一样。
    取交集而不是直接用收窄:收窄里混进角色没有的工具也不会被放进来(只许收窄,不许放宽)。
    """
    全 = _tools_for(kind)
    if 收窄 is None:
        return list(全)
    要 = set(收窄)
    return [t for t in 全 if t in 要]


def mcp_config(me=None, kind=None, 名单=None, trace=None, 被判包裹=None, 被判押金=None):
    """把三个 MCP 服务挂上。工具面按用途分开,不给模型多余的选择。

    me:当前登录的人。**通过每个服务自己的 env 传,不改 os.environ** ——
    改全局的话,两个请求同时进来会互相串身份,而串了不会报错:
    甲的问题用乙的身份取数,答出来的东西看起来完全正常。

    kind:角色。给了就**每个服务只挂这个角色的工具**(env 里的 LANXIU_TOOLS),
    一个工具都没有的服务整个不挂。原来不分角色整包挂 61 个,按角色的名单只进了
    allowed_tools(不排他)—— 模型看得见、也调得动别的角色的工具,
    而且每轮都要把全部工具说明带上(2026-09-22 能力盘点:财务每轮多带约 2.1 万 token)。
    """
    py = sys.executable
    env = {"LANXIU_ME": json.dumps(me, ensure_ascii=False)} if me else {}
    if trace:
        # 这一轮的 trace_id —— 工具写下的产出(存报告)带着它,AI 管理平台才能从产出跳回生成它的那一轮
        env = {**env, "LANXIU_TRACE": trace}
    # 工作流接管(10-24):start_workflow 在服务进程里调管理后台,地址 / 项目 / 服务账号从这里带过去 ——
    # env 是显式拼的,不带就到不了服务进程,而那时它只会说「没配管理后台地址」
    # LANXIU_CONFIRM_STORE(11-11):写操作确认卡的库 —— 只有聊天站进程设了它,工具服务才把写操作改成「出卡」
    # (mcp/protocol 那一段;评测进程不设,行为不变)。和上面同理要显式带过去,不指望继承
    # LANXIU_EVAL_NO_TAKEOVER(11-18):评测关接管,start_workflow 在服务进程里也得看得见,否则评测照样往生产发单
    for _k in ("LANXIU_USAGE_URL", "LANXIU_BRIDGE_PROJECT", "LANXIU_USAGE_USER", "LANXIU_CONFIRM_STORE",
               "LANXIU_EVAL_NO_TAKEOVER", "LANXIU_TAKEOVER_STATE_DIR", "LANXIU_TAKEOVER_WAIT"):
        if os.environ.get(_k):
            env = {**env, _k: os.environ[_k]}
    if os.environ.get("LANXIU_DB"):
        # 隔离试运行:整个工具服务改读遮蔽过的库副本(mcp/protocol.指到副本)。和下面几条同理,**显式拼进去**,
        # 不指望继承 —— 到不了的话工具读的是真库、顾客信息没遮;服务那头会留凭证,试跑那头核
        env = {**env, "LANXIU_DB": os.environ["LANXIU_DB"]}
    if 被判押金:
        # 这一轮在判哪笔押金单 —— 和上面那条差评**并列**(mcp/protocol.遮被判那笔押金)。
        # ⚠️ 为什么非得从这儿拼进去、而不是指望 os.environ 被继承:
        # 服务进程是 claude CLI 拉起的,**父进程的环境到不到那一跳没有证据**;
        # 而到不了的时候材料里还写着闭环之后的「已退」——
        # 一个「遮蔽生效了」和一个「env 没到服务进程」,在跑出来的分数上长得一模一样,
        # 而后者的分数**更好看**(三道题全送分)。
        # 台账那一条同理:遮蔽在服务进程里开没开口,只能靠它自己写下来。
        env = {**env, "LANXIU_JUDGING_DEPOSIT": str(被判押金)}
        _台账 = os.environ.get("LANXIU_MASK_LEDGER")
        if _台账:
            env = {**env, "LANXIU_MASK_LEDGER": _台账}
    if 被判包裹:
        # 这一轮在判哪条差评 —— 三个工具服务出门前把**它自己**的人工处置抹掉(mcp/protocol.遮被判那条)。
        # 走 env 而不是工具参数:模型改得了参数,改不了 env
        env = {**env, "LANXIU_JUDGING_PKG": str(被判包裹)}
    if kind is not None or 名单 is not None:
        # 名单优先:run 算好的「这一轮生效的工具」从这里进 MCP 的 LANXIU_TOOLS ——
        # 原来这里只按角色全集建,收窄只进了 allowed_tools,**模型看得见、也调得动被收掉的工具**
        名单 = _tools_for(kind) if 名单 is None else 名单
        out = {}
        for 服务, cfg in _mcp_all(py, env).items():
            短 = [t.split("__", 2)[2] for t in 名单 if t.startswith(f"mcp__{服务}__")]
            if 短:
                out[服务] = {**cfg, "env": {**cfg["env"], "LANXIU_TOOLS": ",".join(短)}}
        return out
    return _mcp_all(py, env)


def _mcp_all(py, env):
    # 按业务领域起服务(用户 2026-10-23 拍「全部拆」)。哪个工具归哪个领域只在 backend/domains.py 写一次,
    # 这里照它一个领域起一个;一轮里用不到某个领域的工具,上面 mcp_config 就不起那个服务。
    # 原来是 kb / task / shop 三个(按数据从哪来分),shop 一个装 79 个 ——
    # 看 `mcp__shop__xxx` 说不出它是哪个岗位、什么风险的动作。
    return {d: {"type": "stdio", "command": py,
                "args": [os.path.join(ROOT, "mcp", "domain_server.py"), d], "env": env}
            for d in _domains.领域}


# MCP 工具在 SDK 里的名字是 mcp__<服务名>__<工具名>
KB_TOOLS = ["mcp__knowledge__kb_lookup", "mcp__knowledge__kb_detail", "mcp__knowledge__kb_combo",
            "mcp__knowledge__kb_tables",
            # 读原文:表里查不到、只在正文里的那些话(怎么洗、怎么存、为什么这么做)。
            # 原来模型一个字都读不到,于是遇到「为什么这么贵」只能凭训练知识讲,
            # 而 TL01 明写着不许 —— **规矩在,而它没有别的办法守**。
            "mcp__knowledge__kb_read",
            # 按**意思**找原文(2026-10-08,接管理后台那份 RAG)——
            # `kb_read` 要你先知道篇号,而顾问问「客户给了差评要怎么处理」时
            # 不知道这事写在第几篇。管它的规矩是 TL64。
            # ⚠️ **这一行就是边界审计那条「白名单与 MCP 暴露完全一致」要的**:
            # 它注释里写着「这一条漏过一次(新工具挂了 MCP 没进白名单)」——
            # 而我今天加 `kb_rag` 时又漏了一次,**是那条检查当场拦下的**。
            # > 一个「工具挂上了」和一个「挂上了而白名单没跟上」,
            # > 在那份工具清单上长得一模一样 —— 而后者让 V3 根本调不到它。
            "mcp__knowledge__kb_rag",
            "mcp__knowledge__kb_pattern", "mcp__knowledge__kb_size", "mcp__knowledge__kb_bom",
            "mcp__customer__kb_fit", "mcp__knowledge__kb_lead"]
# ── 按角色发工具,不是两个角色都给全量 ────────────────────────────────
# 原来 SHOP_TOOLS 一整包同时给了工艺顾问和任务助手,于是任务助手(退款定因 /
# 客户合并 / 售后判责)手里多出 forecast_growth、plan_for_event、get_wearer、
# get_capacity 四个它业务上用不着的工具 —— **而这四个的用法规矩(TL09/TL10/
# TL12/TL13)全在工艺顾问那一侧**,任务助手拿到了工具却拿不到规矩。
#
# 「工具给了,规矩没给」比「工具没给」更危险:模型会用,而且没人告诉它怎么用错。
# 拆解 Accio 时看到它的做法是从 none 起白名单、按角色逐个发权,
# 这条对我们成立 —— 检查见 prompts_check.py 的 P6。
SHOP_TOOLS = [
    # 两个角色都要:客户问「订单到哪了 / 有没有现货 / 上次退货处理了吗」,
    # 后台定因也要靠 get_order 的勾稽异常。售后判责的现场在 get_maintain。
    "mcp__commerce__get_order", "mcp__commerce__get_stock", "mcp__service__get_aftersale",
    # 售后判责的现场。只给事实不给结论 —— 结论必须由人确认。
    "mcp__service__get_maintain",
    # 商机:顾问看自己名下客户的通话,店长看本店。**规则层免费,深判才调模型**。
    "mcp__customer__call_opportunity",
    # 促活:该不该联系、联系他说什么。**没有由头的不进名单。**
    "mcp__customer__revive_list",
    # 流失预警:她在不在往下走。**八档不是一条线** —— 活跃度轴才是单调下滑的
    # 那一根,忠诚/高价值是价值标签。**预警不是名单**,要不要联系仍看 revive_list。
    "mcp__customer__churn_watch",
    # 排班:谁哪天上班。**「查不到记录」只能表示「还没排」。**
    "mcp__work__on_shift",
    # 成交归因:**两种分成校验规则相反**,一种必须 100,一种可以超 100。
    "mcp__analytics__deal_credit",
    # 客户接触史:**一次量体是一次触点,不是十几次**。
    "mcp__customer__customer_history",
    # 成交率:**现在给不出数,而「给不出」和「低」是两回事**。
    "mcp__analytics__conversion_rate",
    # 「谁没人管」:描述第一句就写着「顾问问『我名下的客户有没有问题』也用这个」,
    # 而它原来只发给后台运营 —— 顾问能用全靠「按角色发工具」没生效的漏洞(09-22 修掉)。
    "mcp__customer__ownerless_list",
    # 登记白坯试衣 / 补签(写)。顾问陪客户试衣、店长也会陪,所以两个角色都要;
    # 陪同人从会话取 —— 规矩 TL40:签没签不许默认,签字不许撤销。
    "mcp__fulfillment__record_fitting",
    # 量体录入(写)。顾问 / 店长;量体人从会话取 —— 规矩 TL42:三个条件必须明说,给谁量的要对上。
    "mcp__customer__record_measure",
    # 下单(写):开单停在待确认 / 确认下单(过下单量体那道闸)。顾问 / 店长;规矩 TL46 / TL47。
    "mcp__commerce__open_order", "mcp__commerce__confirm_order",
    # 完工前不做了扣多少(只读,业务 10-10 晚:工钱按工单工日折)。顾问 / 店长;规矩 TL72:不估数、判不了不报、料费不替门店填
    "mcp__finance__cancel_fee",
    # 交付签收(写)。顾问 / 店长;经手人从会话取 —— 规矩 TL43–45:码只认用户说出来的那个,不合身不算签收,
    # 完成要顾客确认、追认要满 15 天写理由。
    "mcp__fulfillment__record_pickup", "mcp__fulfillment__verify_fit_code", "mcp__fulfillment__ratify_complete",
    # 报修(写)。顾问 / 店长;判责只有店长能过(写口里管)—— 规矩 TL48–51:哪一件不清楚要问、
    # 谁承担和返修还是重做只照用户说的填、顾客同意要凭据、码只认用户说出来的那个。
    "mcp__service__create_repair", "mcp__service__decide_repair", "mcp__service__advance_repair",
    "mcp__service__verify_repair_return",
    # 该催工厂 / 工厂回传(只读)。生产和发货只认工厂回传,门店不推 —— 门店要知道哪几单该去催。
    # 顾问问「我哪些单该催」、店长看本店,两个角色都要;规矩 TL52:不许建议后台改状态、不替工厂补数据。
    "mcp__fulfillment__factory_chase",
    "mcp__commerce__orders_by_date",
    # 商品销量排行(只读):「九月卖得最好的商品」—— 按商品 / SKU / 品类汇总订单行。规矩 TL65
    "mcp__analytics__sales_rank",
    # 标品退货率(只读,11-15):实际 / 申请 / 换货三个率并列,带可信范围,偏高至少 3 件。规矩 TL95
    "mcp__analytics__return_rate",
    # 分部位选料(只读,11-15):这款每个部位能选什么 / 这一单每个部位选了什么 + 三项对账。规矩 TL96
    "mcp__commerce__part_options", "mcp__commerce__order_parts",
    # 按周营收(只读,周报用):实收减退款,按付款日 / 退款日归周。规矩 TL66
    "mcp__analytics__weekly_revenue",
    # 门店经营报告取数包(只读):日报 / 周报 / 月报共用,期内和存量分两栏。规矩 TL67
    "mcp__analytics__store_report",
    "mcp__commerce__summarize_products",    # 商品归纳总结(用户 10-10):顾问看商机、运营看选品都要
    # 经营报告存档:存草稿 / 店长确认(写)、看存过的(只读)。规矩 TL68-70:存和确认都只在用户明说时调
    "mcp__analytics__save_report", "mcp__analytics__confirm_report", "mcp__analytics__list_reports",
    "mcp__fulfillment__report_production",
    # 订单日志(只读):这张单发生过什么 —— 顾客问「为什么晚了」时,被拒收和作废的回传往往才是答案。规矩 TL54
    "mcp__commerce__order_log",
    # 工厂延期待通知 + 通知完标一下(写)。规矩 TL55:你不联系顾客;「已通知」只有用户说了才标
    "mcp__fulfillment__delay_pending", "mcp__fulfillment__mark_delay_told",
    # 标品交付告知(11-15):起草(只读)/ 记已告知(写,用户明说发了才调)。规矩 TL97
    "mcp__fulfillment__draft_delivery_notice", "mcp__fulfillment__record_delivery_notice",
    # 人工回退(写):发错件 / 到店返工。规矩 TL56:只有店长能点,原因和理由只能照用户说的填
    "mcp__fulfillment__rollback_order",
    # 预约查 / 约 / 改(包四第一件,用户 11-25 拍):顾问和店长都要;两个写口高档确认卡。规矩 TL108
    "mcp__customer__list_appointments", "mcp__customer__book_appointment", "mcp__customer__reschedule_appointment",
    # 店里在推什么(包四第二块,11-26):只读。规矩 TL109
    "mcp__commerce__store_promotions",
    # 小程序浏览 / 推荐(11-28):只读。规矩 TL111
    "mcp__customer__browse_history", "mcp__customer__recommend_for", "mcp__customer__similar_customers",
    "mcp__commerce__browse_funnel", "mcp__commerce__also_viewed",
]

# 只给工艺顾问:着装人、成长推算、场景倒推、工坊产能。
# **同意状态是这几个工具里的硬门** —— 没有有效同意就取不到身体数据、
# 算不出推算,不靠模型自觉。
#
# ⚠️ 加了新 MCP 工具就必须同步加到这里,否则模型看得见却用不了。
# 这一条漏过一次(plan_for_event 挂上了 MCP 却忘了进白名单),
# 所以 skills_check.py 加了结构检查:**白名单必须和 MCP 暴露的完全一致**,
# 靠人记得同步是不行的。
KB_ONLY_TOOLS = [
    # 看商品图 / 起草能力申请(用户 11-11 拍:「都加」)—— 规矩 TL79。只读:图由页面照返回画,申请由用户点卡提交
    "mcp__commerce__get_product_images", "mcp__commerce__draft_capability_request",
    # 门店顾问要看得到客户档位(用户 10-23 拍「补上」)—— 召回名单真跑时顾问入口拿不到档位,只能写「档位未知」。
    # ⚠️ 写在**名单字面量里**,别写进 _ROLE_TOOLS 的 lambda:规矩检查(P3/P6)从源码读字面量,
    # 写在 lambda 里它看不见 —— 顾问挂上了而 P6 一声不响(10-23 第一版就是这么写的)。
    "mcp__customer__get_member",
    "mcp__customer__get_wearer", "mcp__customer__forecast_growth",
    "mcp__commerce__plan_for_event",
    # 方案 =「一件事」的单位。**只给工艺顾问,不进 SHOP_TOOLS** ——
    # SHOP_TOOLS 是整包发给顾问和任务助手的,而任务助手做的是退款定因,
    # 跟客户这次想做哪件衣服无关。**给一个角色多余的工具,代价是它会去用。**
    "mcp__commerce__get_scheme",
]

# ── 工坊排产:面对产能,不面对客户 ──────────────────────────────────
# 顾问问「客户什么时候能拿到」,工坊问「这活派给谁、会不会拖」——
# 同一批数据,两种问题。get_capacity 从顾问那边搬过来了:
# 那条规矩(TL13)的原文写的就是「工坊问……」,它本来就该在这儿。
# ⚠️ `my_workorders` **只进 WORKSHOP_TOOLS,不进 SHOP_TOOLS。**
# 它一度混在 SHOP_TOOLS 里,而 SHOP_TOOLS 是**整包**发给任务助手和工艺顾问的 ——
# 于是店长的任务助手手上有「我手上的工单」,而 `visible_wo_scope` 里
# 门店角色返回 `1=0`,**它调出来永远是空的**。
#
# 空结果比没有工具更糟:模型会拿到「这个范围里没有工单」,
# **然后据此告诉店长「工坊没活」** —— 一个空结果被当成了事实。
#
# 这正是 P6 注释里记的那个老坑:**一整包工具同时发给多个角色**,
# 于是某个角色拿到了它用不上、也没有规矩管的工具。
WORKSHOP_TOOLS = [
    "mcp__fulfillment__get_capacity",     # 工种级:瓶颈在哪、消化几天
    "mcp__fulfillment__get_workorder",    # 单件级:在谁手上、会不会拖
    # **师傅自己的那一份。** 上一版漏了这个 —— `my_workorders` 只进了
    # task 和 all,于是师傅登录进来用工坊角色**手上根本没有它**,
    # 而店长用任务助手反倒看得到。补角色补到一半,比不补更难发现:
    # **登录进得来、规矩也在,只是那个工具不在场。**
    "mcp__fulfillment__my_workorders",
    "mcp__knowledge__kb_lead", "mcp__knowledge__kb_bom",
    "mcp__knowledge__kb_pattern", "mcp__knowledge__kb_size",
]

# 版师:核裁片用料占比。**这是唯一一个「有写工具但只有一个」的角色。**
# 他的活就是把估算值核成实测值,不给写工具的话这个角色没有意义
# (而「给了却核不了」比没有这个角色更糟 —— 人会以为核过了)。
# 但也只给这一个写:版型、商品、订单都不是版师能动的。
# ⚠️ 命名空间跟着 **schema 挂在哪个服务**走,不跟着「它像哪一类」走。
# 这两个讲的是版型知识,我又一次写成了 `mcp__kb__`,而它们的 schema 在
# `SHOP_SCHEMAS` 里 —— **同一个坑,第三次**(plan_for_event、get_review_queue,
# 现在是它俩)。三次都不报错:白名单里那个名字根本不存在,
# 于是模型手上少两个工具,而角色页面照样显示「5 个工具」。
# 而且写工具**必须**在 shop:`gate_test` 要求 `WRITE_TOOLS` 里每一个
# 都以 `mcp__shop__` 出现在这份白名单里。
PATTERN_TOOLS = [
    # 看商品图 / 起草能力申请(用户 11-11:版师截图里助手说「找管理员确认能不能接进来」)—— 规矩 TL79
    "mcp__commerce__get_product_images", "mcp__commerce__draft_capability_request",
    # **进来第一句话就该调它。** 没有这个入口的时候,版师只能问某一个版型的
    # 某一件事,而「我手上到底有多少活、哪一件最该先做」系统一个字都没说 ——
    # **没有入口的能力等于没做。**
    "mcp__knowledge__pattern_queue",     # 排队看板:今天该我核什么(按影响面排序);
                                    # 传 pattern 转看那一版的裁片占比明细(带来源和折合米数)
    "mcp__knowledge__grading_audit",     # 推档自检:1237 个数压成 12 条档差
    "mcp__commerce__summarize_products",  # 商品归纳总结(用户 10-10:版师看一批版型的共性)
    # 受欢迎与易损(业务 2026-09-18 提,2026-10-22 接上入口)。
    # ⚠️ **口径和检查 09-18 就做完了,而 `grep popularity` 在工具层出现 0 次** ——
    # 版师问「这个月什么最受欢迎」,助手答不上来。**做了 90%,
    # 而那 10% 决定前面 90% 有没有用。** 规矩是 TL74。
    # ⚠️ 为什么不把现成的 `sales_rank` 给版师:`_订单范围()` 对版师返回 `1=0`
    # (刻意不兜底),他拿到的会是一个**永远空的清单** —— 而空结果比没有工具更糟,
    # 模型会据此告诉版师「这个月没人买」。工坊那次 21 位师傅登录进来
    # 手上没有 `my_workorders`,同一个病。
    "mcp__analytics__product_ranking",   # 当月最受欢迎:两张榜并列 + 形制/面料/工艺分布
    "mcp__analytics__wear_risk",         # 易损率:分子分母一起给,不显著不报第一名
    "mcp__knowledge__set_piece_ratio",   # 写 —— 改占比并标「版师」
    # 写 —— 登记「这条档差核过了 / 这条不对」(业务需求池 P2)。
    # ⚠️ **它不改档差**:档差在 `10-版型库.md` 里,改 md 是人的活。
    # 它记的是来源标记 + 理由 + **核的时候那个值是多少** ——
    # 少了最后那样,md 改过之后「核过」会漂到一个没人核过的新值上。规矩 TL75。
    "mcp__knowledge__set_grade_diff",
    # 纹样核定(11-27 接线,用户 11-25 拍「归版师,总部复核」):看待核清单 + 核定(写,高档每次问)。规矩 TL110
    "mcp__knowledge__motif_todo", "mcp__knowledge__review_motif",
    # 写 —— 开裁(待生产 → 生产中)。**闸在订单状态机上**:白坯该试没试 / 没签字整单拒绝。
    # 版型定了才能裁,所以归版师;规矩 TL41:被拒不许换说法再试。
    "mcp__fulfillment__start_cutting",
    "mcp__knowledge__kb_pattern",          # 版型和裁片
    "mcp__knowledge__kb_size",             # 成衣尺码表 —— 判米数要看尺寸
    "mcp__knowledge__kb_bom",              # BOM:内衬和辅料的实际用量,可交叉验
    # 「推荐尺码**最终由版师定**」—— 这句话在 kb_fit 的工具说明里写了三遍,
    # 而版师原来**看不到那个建议**。系统把决定权交给一个岗位,
    # 那个岗位却没有入口,这和工坊那次(21 位师傅登录不了)是同一个病。
    # ⚠️ 给的是**尺寸和体型**,不是客户档案:手机号、消费额、等级一概不在这条路上。
    "mcp__customer__kb_fit",
    # 版型库那篇正文里写着**放松量是怎么来的、档差为什么这么定、
    # 马面裙的腰围为什么不能按档差推** —— 那些话表里没有,而它们正是版师要核的依据。
    "mcp__knowledge__kb_read",
]

# 售后(2026-10-12 建):两类活都是**「第二个人」那一段** —— 判责出判定、差评确认结案。
# ⚠️ **只给一个写工具。** 判责那一笔是店长写的(`decide_repair` 不在这儿)——
#    业务 2026-10-11 拍的是「售后出判定 → 店长拍板」,两段谁也替不了谁。
# ⚠️ **刻意不给的**:`member_level` / `points_ledger`(消费总额和会员等级 ——
#    按客户价值差别对待是业务该定的政策,不该由模型隐式决定,见 TK15)、
#    一切量体和版型的工具(判差评用不到)、订单流水(那是店长和总部的活)。
#    「给一个角色多余的工具」的代价是它会去用 —— 这个项目在 allowed_tools 上栽过。
AFTERSALE_TOOLS = [
    "mcp__service__bad_ratings",        # 差评清单(售后看全量,店长只看本店)
    "mcp__analytics__rating_overview",    # 评价概况 —— 判「是不是老问题」要它
    "mcp__service__service_records",    # 判差评的第三样材料:交付签收 / 返修售后 / 这个客户的历史差评
    "mcp__service__close_bad_rating",   # 写 —— 确认结案;出钱的那几种要批准人、不能是自己、要给金额(TK14)
                                     # ⚠️ 原来写「出钱的三种」,而出钱的只有两种 —— 手抄的数字跟不上枚举
    "mcp__service__get_maintain",       # 售后判责的**现场**:客户报的问题、量体记录、形制工艺
    # get_maintain 的说明明写「判定标准要另外查 kb_tables」—— 不给它就等于
    # 让这个岗位凭印象判,而「按表判」和「凭印象判」在那句判定上长得一模一样
    "mcp__knowledge__kb_tables",
    "mcp__knowledge__kb_read",              # 原文答「为什么」:面料和工艺那几篇正文才有判责依据
]

# 财务:**只读账的四张表,一个写的都没有。**
# 它不该看得到量体、版型、产能 —— 那些和对账无关,
# 而「给一个角色多余的工具」的代价是它会去用(这个项目在 allowed_tools 上栽过)。
FINANCE_TOOLS = [
    "mcp__finance__get_deposit",        # 押金单:金额、状态、幂等号
    "mcp__finance__get_refund_trace",   # 退款轨迹:卡在哪一步、为什么
    "mcp__finance__get_payment_flow",   # 支付流水:进出两向
    "mcp__commerce__get_order",          # 订单:自带金额勾稽和时间线自检
    "mcp__analytics__activity_roi",       # 活动费用核销:预算 / 已发生 / 已开票
]

# 项目自带的 Skill(agentsite/.claude/skills/<名字>/SKILL.md)。
# Skill 管的是**产出物的格式**:报价单会被截图转发,脱离上下文独自存在,
# 所以每一份都得自带完整前提 —— 这种「有固定套路、做错了有代价」的事才该做成 Skill。
# 技能清单 —— **从磁盘现算,不手写**。
# 手写的话加一个技能忘了写进来,它不会报错,只是永远不触发。
# 用户要求把 Accio 的 262 份全拿了(去重后 236 份),加上我们自己的 3 份。
# **装完直接拿评测量** —— 本项目有 15 条触发真值集和 14/15 的基线。
def _all_skills():
    d = os.path.join(HERE, ".claude", "skills")
    if not os.path.isdir(d): return []
    return sorted(x for x in os.listdir(d)
                  if os.path.isfile(os.path.join(d, x, "SKILL.md")))


# ── 技能分档:**装着 ≠ 每次都上场** ──────────────────────────────────
#
# 这两件事本来是绑在一起的(装了就全部参与路由),而实测证明那有代价:
# 摘掉那 236 个第三方技能之后,「6月毕业典礼那天要穿,现在该做多大」
# 从 **0/3 变回 2/3** —— 它们确实在抢。
#
# 但它们要留着(以后要拿来当写法样本、要挑着用)。所以拆开:
#
#     own    我们自己写的三个 —— **默认就这些**,业务问答只跟它们竞争
#     all    239 个全上 —— 想让第三方技能也能被触发时用
#     none   一个都不上 —— 想看「没有技能时模型怎么答」时用(评测对照组)
#
# 页面上是一个下拉,默认 own;接口上是 `skills` 参数。
# **这不是省 token 的优化,是让路由空间可控** ——
# 239 个描述互相竞争时,该触发的那个更难被选中,而这件事只有量过才知道。
import skills_own as _own

SKILL_SETS = {
    # 10-23 起「own」= **Skill 管理后台里放行的**(试运行 / 已发布),不再是写死的自有清单 ——
    # 没登记过的默认:自有 = 已发布、第三方 = 待审查,所以和原来一样;在后台发布一个第三方的,它才进来。
    # 执行闸(guards)读的是同一个状态,路由和执行不会一边放一边拦。
    "own":  lambda: [x for x in _all_skills() if guards._skill_registry().放行吗(x)],
    "all":  _all_skills,
    "none": lambda: [],
}
# ⚠️ 数字**现算**。原来写死「全部 239 个」「自己写的三个」,而现在是 243 个、7 个 ——
# 一句写死的数,会比它描述的东西活得久(外部核查 10-22 指出)。
def _集合说明():
    全 = _all_skills()
    自 = [x for x in 全 if _own.is_ours(x)]
    放 = SKILL_SETS["own"]()
    return {
        "own":  f"只用已放行的 {len(放)} 个(其中自己写的 {len([x for x in 放 if x in 自])} 个;"
                f"放不放行在 Skill 管理后台改)",
        "all":  f"全部 {len(全)} 个(含 {len(全) - len(自)} 个 Accio 提取的;第三方的执行闸照样拦)",
        "none": "都不用(看模型裸答什么样)",
    }
SKILL_SET_DESC = _集合说明()


# 运行目录**故意放在项目之外** —— 整段理由和实测证据在 `runtime.py` 里。
# 一句话:cwd 在项目里的话,CLI 会往上找到 CLAUDE.md,把整份工程手册
# 塞进模型的系统提示词(问过它,它抄得出第一行)。
#
# **这段单独一个文件,是因为边界审计要拿得起它** —— 它跑在系统 python3 上,
# 而这个文件 import claude_agent_sdk,那边 import 不动。
# 原来那条攻击就因此**一次都没跑过,而它每次都绿**。
import runtime as _rt
RUNTIME = _rt.RUNTIME
_ensure_runtime = _rt.ensure


def skills_for(which=None):
    """这一轮让哪些技能上场。认不出的名字**退回 own**,不退回 all ——
    退回 all 的话,写错一个参数就悄悄把 236 个放进了竞争,而没人会发现。"""
    return SKILL_SETS.get((which or "own"), SKILL_SETS["own"])()


SKILLS = skills_for("own")      # 模块级默认 —— 给不传参数的调用方兜底
TASK_TOOLS = ["mcp__work__list_tasks", "mcp__finance__get_deposit",
              "mcp__finance__get_refund_trace", "mcp__finance__get_payment_flow",
              "mcp__customer__get_customer",
              # 纹样复核(11-27):总部运营走这个角色;同一个口,总部调 = 复核 / 退回版师。规矩 TL110
              "mcp__knowledge__motif_todo", "mcp__knowledge__review_motif"]

# 只给后台运营:会员生命周期判定(八档 + 凭什么 + 有没有被人工覆盖)。
# 这是**台账活** —— 顾问在跟客户说话的时候不该做分群。
# P6 当场拦住了我最初「放进两个角色共用那包」的写法:工具发给了工艺顾问,
# 而管它的规矩 TK08 只写给后台运营 —— **工具给了、规矩没给**。
# 它逼我决定这个工具归谁,而不是默认发给所有人。
TASK_ONLY_TOOLS = [
    # ── 评价(2026-09-27)──────────────────────────────────────────────
    # **只给任务助手(店长的后台助手),不进 SHOP_TOOLS。**
    # SHOP_TOOLS 是**整包**发给工艺顾问和任务助手的,而业务 09-27 明确定了
    # 「评价不进顾问考核,只给店长看」—— 一整包发下去,顾问那边就拿到了它。
    # 而这两个工具的规矩(TL59)写的是店长口径,**工具给了、规矩没给**正是 P6 拦的那件事。
    "mcp__service__bad_ratings",       # 差评待处理清单(关掉必须写处理记录)
    # 关差评(写)。店长 / 售后;处理人从会话取 —— 规矩 TK14:处理方式只认六种、
    # 出钱的三种要批准人而且不能是自己。⚠️ **2026-10-12 才挂上** ——
    # 在那之前写口存在、判定存在、回归测试存在,**而没有任何入口走得到它**。
    "mcp__service__close_bad_rating",
    # 判差评要看的服务记录(只读)。范围口径在 knowledge/rating,**刻意不给消费总额和会员等级**
    # —— 规矩 TK15:不许绕着查、不许在建议里暗示客户价值。
    "mcp__service__service_records",
    "mcp__analytics__rating_overview",   # 星级概况(返回自带「这个数不能说明什么」)
    "mcp__customer__get_member",   # 等级档 + 生命周期档 + 档内 RFM 排序,一个口
    # 「这件事业务允不允许做」—— 跑真校验器,不写库。
    # 加它是因为实测发现:没有它时模型会**编一套架构理由**说可以,
    # 而编造建立在真事实上(账户与门店档案确实分层),读起来完全可信。
    "mcp__work__check_write",
    # ── 任务:四个只读 + 三个**会写库的** ──────────────────────────
    # ⚠️ 「工具全部只读」这条老保证到此为止 —— 现在有三个真写接口。
    # 换来的安全靠三条,不靠「不给写」:
    #   ① 身份来自会话,不是模型说自己是谁(一句「我以店长身份」不能提权)
    #   ② 权限走 tasks.py 同一套判定 —— **和人在页面上点是同一份代码**,
    #      智能体不会因为是智能体而多一分权,也不会少一分
    #   ③ 每一笔都在台账里标明「智能体代 X 执行」,查得出是谁的主意
    "mcp__work__get_tasks",    # 我的 / 某一条 / 团队 / 待分配,靠参数分
    "mcp__work__monthly_review", "mcp__analytics__appt_funnel", "mcp__customer__points_ledger", "mcp__customer__approval_queue", "mcp__analytics__activity_roi", "mcp__commerce__can_order", "mcp__customer__apply_adjust", "mcp__customer__decide_approval", "mcp__work__week_grid", "mcp__work__assign_batch", "mcp__work__dispatch_batch",
    "mcp__work__task_types",
    "mcp__work__assign_task", "mcp__work__dispatch_task",
    "mcp__work__reassign_task", "mcp__work__finish_task",
    # 店长排班(用户 11-11 夜拍「后台页面 + 聊天都能排」):排**班次**,不是任务。写的两个走确认卡 —— 规矩 TL80
    "mcp__work__shift_preview", "mcp__work__shift_draft", "mcp__work__shift_publish",
    # 售后判责跑在这个角色上,而**判定表在 kb_tables 里**。
    # 原来没给:get_maintain 的描述明写「判定标准要另外查 kb_tables」,
    # liability_eval 的提示词也明写「再用 kb_tables 取售后争议判定」——
    # 而这个角色根本调不了它。18/18 全过,但**每条判责结论都没有依据来源**,
    # 模型是凭自己对「什么算公平」的理解在判。改公司政策,它不会跟着变。
    "mcp__knowledge__kb_tables",
    # 待核实队列(哪些格子被问到了却没依据)11-24 并进 kb_tables(topic=待核实),不再单独挂。
    # 原来这里单列 get_review_queue 时踩过「命名空间跟着 schema 挂在哪个服务走」的坑(写成 mcp__kb__ 对不上),留一句。
    # 未成交挽回:下了单没付钱的、约了没来的。**只出清单,不发任何东西。**
    # 这两笔是**算得出金额的流失**,而在这之前没有任何东西在看它们 ——
    # 它们在表上只是一个状态,没有一个动作。
    "mcp__customer__recovery_queue",
    # 挽回一键建跟进(业务需求池 D2,11-12):清单上的几行各派一条电话回电给顾问。写 → 确认卡;**不对外发任何东西**
    "mcp__customer__recovery_followup",
    # 库存预警:哪些要断了、哪些**看着有货其实发不出**、哪些在压货。
    # ⚠️ 它**给不出可售天数,而且会直说给不出** —— 全库每个 SKU 最多只卖过一笔,
    # 而一笔画不出速度。规矩(TL29)明写不许把「算不出」说成 0 天、
    # 也不许退回成件数阈值:**编出来的天数会让采购按它去补货。**
    "mcp__commerce__stock_alert",
    # 白坯试衣看板:哪些单该试、试了没有、客户签没签。
    # ⚠️ 「没有试衣记录」和「有记录但没签字」**判责方向相反** ——
    # 前者是流程没走(我方),后者是流程走了确认没拿到(回落到量体记录)。
    # 规矩(TL30)明写不许拿「查不到记录」当成「没签字」。
    "mcp__fulfillment__fitting_queue",
    # 多渠道表现对比。⚠️ **这张表不能用来比渠道,而它和真的渠道对比长得一模一样** ——
    # 渠道这一列是按订单序号轮发(种子)/ 按固定权重独立抽(模拟)的,
    # 和金额、状态、客户统计独立。规矩(TL31)要求每次都把这件事说出去。
    "mcp__analytics__channel_compare",
    # 小程序浏览漏斗 / 看了还看 / 找像 A 的人(11-28):运营找「看得多买得少」、圈人。只读,规矩 TL111
    "mcp__commerce__browse_funnel", "mcp__commerce__also_viewed", "mcp__customer__similar_customers",
]

# ── 提示词:唯一源头在根目录 prompts.py ──────────────────────────────
# 原来这里是两份 64 行 + 18 行的字面量,而 agent/chat.py 里还有**另一份**同角色的
# 提示词(6 条铁律)。同一个事实两个来源,必然漂 —— 而且它漂了:
# 评测跑的是 chat.py 那份,给出的分数评的不是这里跑的产品。
#
# 现在每条铁律声明自己依赖哪个工具,按下面这份工具清单装配。
# **加了工具,相关铁律自动进来;没挂的工具,对应铁律自动不发** ——
# 不会再出现「提示词让模型去调一个它没有的工具」。
sys.path.insert(0, ROOT)
import prompts   # noqa: E402

# ── 角色是一等公民 ──────────────────────────────────────────────────
# 名字、职责、面对谁、典型问题都在这儿定,**页面不许再抄一份** ——
# 工具数和规矩数尤其不能抄:只有这里算得出来,抄过去当天就开始漂。
#
# 「面对谁」这一栏是角色划分的依据本身:三个角色是按**岗位**切的,
# 不是按功能模块切的。看同一批数据、问的问题完全不同。
ROLE_META = {
    "all": dict(
        name="澜绣云裳助手", emoji="🪢", who="全部能力", color="#2f5bff",
        desc="工艺知识、量体成长、工期产能、订单售后、判责定因、会员分档 —— 一个助手全管",
        intro="先判断你这一问属于哪一摊(对客户 / 对产能 / 对台账),再动手。"
              "三摊的判据不通用:对客户说的话要能直接说出口,对工坊说的话要能排班,"
              "对台账说的话要能被人签字。",
        note="只读。不下单、不改单、不改期、不改档 —— 产出都是给人确认的草稿。",
        examples=["客人说要仙气飘飘的,我推什么料子?",
                  "现在工坊什么情况?有没有要拖的活?",
                  "潜在流失这一档我先联系谁?",
                  "客户姓名还没问到,能不能先建档回头补?",
                  "香云纱能不能做妆花?"]),
    "kb": dict(
        name="门店顾问", emoji="🧵", who="面对客户", color="#2f5bff",
        desc="能不能做、什么时候拿到、孩子明年要穿按多高做、客户发的照片是什么形制",
        intro="站在柜台后面的那个人。客户说「要仙气飘飘的」,它把这句话翻译成形制、面料和工艺;"
              "客户问「什么时候能拿到」,它给的是含排队的最慢那个数。会看图,但只给假设不下结论。",
        note="只读。不下单、不改单、不承诺工期和价格 —— 产出是能对客户说的话术草稿。",
        examples=["客人说要仙气飘飘的,我推什么料子?",
                  "香云纱能不能做妆花?",
                  "W10001-2 明年六月毕业礼要穿,该按多高做?",
                  "客户发来这张图,问能不能照着做"],
        # 常用语(用户 10-14 拍,全部角色同一个判据):写的是**柜台上客户刚说的、刚量到的** —— 系统里没有,只有门店知道。
        phrases={"正常": ["客户已量体:身高 ___ cm,胸围 ___ cm,腰围 ___ cm,按这个出建议。",
                          "客户定了 ___(形制),预算 ___ 元左右,帮我配面料。",
                          "客户 ___ 月 ___ 日要穿,倒推最晚哪天下单。",
                          "客户看过小样 ___,满意,按这款往下走。"],
                 "异常": ["客户说上次 ___ 不合身,偏大/偏小 ___ cm,这次怎么调?",
                          "客户嫌工期长,最晚 ___ 日要拿到,有没有办法?",
                          "客户要的 ___ 料做不了 ___ 工艺,帮我想个替代的说法。",
                          "客户发的图看不清形制,我现场看了是 ___,按这个判断。"]}),
    "pattern": dict(
        name="版师核料", emoji="📐", who="面对版型", color="#7a5cc4",
        desc="这一片吃多少布、估的准不准、哪些版型还没核完",
        intro="它给的是**米数不是百分比** —— 「袖片 15.7%」看不出对不对,"
              "「袖片 0.63 米」一眼就知道。每条都标来源:估算 / 复核 / 版师 / BOM,"
              "**三种可信度不许混为一谈**。你核一条,它就锁一条,不会再被估算覆盖。",
        note="**唯一能写的是占比。** 版型、商品、订单都动不了。"
             "改完要写理由 —— 不写的话下次有人问「这个数为什么是这样」就查不到。",
        examples=["哪些版型还没核完?",
                  "PT06 立领长衫每一片吃多少布?",
                  "袖片按 0.63 米算是不是太少了?",
                  "把 PT06 的袖片改成 0.8 米,袖幅比估算宽"],
        # **常用语**(用户 10-14 拍:按钮,点了把文字放进输入框,**不发送**)—— 人核完写结论 / 理由时用。
        # 和 examples 是两件事:examples 是「问它什么」(点了直接发),常用语是「我核的结果怎么写」(点了只填字,人改完再发)。
        # 「___」「PT__」是留给人填的空。**说的是人自己核过的事** —— 排料单系统里没有,只有版师对得了。
        phrases={"正常": ["已对过实际排料单,数值吻合,无异常。",
                          "已对过门幅(___ cm),排得下,用料吻合。",
                          "与同类版型 PT__ 的裁片比例一致,无异常。",
                          "已核,无异常,锁定这一版。"],
                 "异常": ["与排料单不符:___片 排料单 ___ 米,系统 ___ 米,差 ___ 米,按排料单改。",
                          "门幅不够:___ cm 门幅排不下___片,需拼接或换宽幅料。",
                          "与同类版型 PT__ 差异大:___片 ___ 米,对方 ___ 米,待复核,先不锁。",
                          "缺数据:___片 没有用量,先补再核。"]}),
    "workshop": dict(
        name="工坊排产", emoji="🪡", who="面对产能", color="#e07a3f",
        desc="接不接得下、派给谁、有没有要拖的活、压工期先换料还是先加人",
        intro="它先看逾期,再看瓶颈。织造、染色晾晒、手绘顾绣这些工序**加人也压不了**,"
              "它会当场拒绝加急而不是先答应再想办法;要压工期,它第一个问的是换不换料。",
        note="只读。不改期、不改派、不承诺交期 —— 派工由工坊管事下。",
        examples=["现在工坊什么情况?有没有要拖的活?",
                  "客户愿意加钱,能不能催一下织造?",
                  "WO8001 这个工单现在什么情况?"],
        # 常用语:写的是**车间现场看到的** —— 请假、返工、到料晚,系统里往往还没记上。
        phrases={"正常": ["现场看过 WO____,在 ___ 工序,进度和系统一致。",
                          "___ 师傅今天在岗,能接 ___ 类活。",
                          "___ 料已到货,可以开工。"],
                 "异常": ["___ 师傅请假 ___ 天(___ 到 ___),哪些活受影响?",
                          "WO____ 在 ___ 工序返工,原因 ___,预计多耽误 ___ 天。",
                          "___ 料到货晚了,预计 ___ 日到,哪些单要往后排?",
                          "客户要 ___ 日前拿到 WO____,现在排得下吗?"]}),
    "task": dict(
        name="后台运营", emoji="📋", who="面对台账", color="#2f9e6e",
        desc="退款为什么失败、是不是同一个人、这件售后谁的责任、先联系谁、这事业务允不允许做",
        intro="它认判定表不认经验。判责一定先取「售后争议判定」表再下结论;"
              "问它「能不能先建档回头补姓名」,它会去跑一遍真正的校验器,而不是照数据库表结构猜。",
        note="只读。产出是草稿,涉及退款/判责/赔付的结论必须由人签字。",
        examples=["潜在流失这一档我先联系谁?",
                  "客户姓名还没问到,能不能先建档回头补?",
                  "这件售后是谁的责任?",
                  "有哪些组合被问到了却还没核实?"],
        # 常用语:写的是**人打电话、核凭证得到的结果**。「正常」只三句:常态就是「确认属实」,凑第四句就是编。
        # 最后一句对着 10-14 的规矩:等客户**不停表**,但可以标出来单独报。
        phrases={"正常": ["已电话联系客户,客户接受 ___ 方案。",
                          "已核对凭证(___),和系统记录一致。",
                          "已和门店/工坊确认:___,情况属实。"],
                 "异常": ["客户不接受 ___,要求 ___,按判定表该怎么处理?",
                          "客户说法和系统不一致:客户说 ___,系统是 ___。",
                          "缺凭证:___ 没有,先补再判。",
                          "第 ___ 次电话没打通,短信已发,先标记「等客户」。"]}),
}


def roles():
    """给页面用的角色清单。工具数和规矩数**现算**,不写死。"""
    # writes:这个角色手上**会真的改数据**的工具有几个(从 api.WRITE_TOOLS 现算)——
    # 页面原来写死「三个都是只读的」,而角色早就挂上了下单 / 派任务 / 量体录入这类写工具(10-19 外部复审 3.4)
    sys.path.insert(0, os.path.join(ROOT, "backend"))
    import api as _api
    写 = set(_api.WRITE_TOOLS)
    out = []
    for k, m in ROLE_META.items():
        _, ids = prompts.assemble(k, _have(k))
        工具 = _tools_for(k)
        out.append(dict(kind=k, **m, tools=len(工具), rules=len(ids),
                        writes=sum(1 for t in 工具 if t.rsplit("__", 1)[-1] in 写)))
    return out


# ── 网络代理:只转这几项,不读整份用户设置 ────────────────────────────────
# 本机的代理写在 ~/.claude/settings.json 的 env 里。而 setting_sources 只开了 project ——
# 故意的:用户级设置里还有个人的钩子、插件、权限,不能带进产品里的智能体。
# 代价是代理也一起丢了:常驻服务(launchd 起的,不带终端的环境变量)直连出去,
# 报「Failed to authenticate. API Error: 403 Request not allowed」—— **看着像登录坏了,其实是没走代理**。
# 2026-10-23 用户在聊天页撞到;在终端里跑一直是好的(终端自带代理变量),所以之前没人发现。
# 二分实测:干净环境下只有 setting_sources=["project"] 那一项会让它 403。
_代理键 = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")


def _代理环境():
    """→ 要转给 CLI 的代理变量。进程环境里有就用进程的;没有再从用户设置的 env 里**只取这几项**。"""
    out = {k: os.environ[k] for k in _代理键 if os.environ.get(k)}
    if out:
        return out
    try:
        with open(os.path.expanduser("~/.claude/settings.json"), encoding="utf-8") as f:
            env = (json.load(f).get("env") or {})
    except (OSError, ValueError):
        return {}
    return {k: str(env[k]) for k in _代理键 if env.get(k)}


# ── 工具按需加载(用户 2026-10-23 拍「工具按需加载」)──────────────────────
# 全能助手一次挂 95 个工具,开口就占约 19 万 token(Haiku 实测 192665),其中工具说明约 10 万。
# 开了之后工具说明不全量进上下文,模型先用 ToolSearch 取回要用的那几个。
#
# **范围仍是这个角色的名单**:CLI 只认识 mcp_servers 里挂的工具,而服务按 名单 建(见 mcp_config),
# ToolSearch 搜的是 CLI 已知的那一份 —— 搜不出别的角色的工具。这一条**有真攻击**
# (backend/boundary_audit.py「按需加载搜不出名单外的工具」),不靠读代码确认。
# 规矩照旧启动时按名单全集装配(prompts.assemble 读的是名单,不是运行时取回了哪些)—— P6 的静态前提不变。
#
# 只开给 all:按岗位的入口工具少,省不了多少,却多一次搜索往返。
按需加载的角色 = frozenset({"all"})


# 发起被接管的工作流(用户 2026-10-24 拍「默认关;打开时聊天站改走工作流」)。**每个角色都挂**:
# 哪件事被接管是管理后台拨的,和岗位无关 —— 某个角色没挂它,那件事一被接管,这个角色就既不能用技能、也发不起工作流。
# 默认一条都没接管时它也在名单里,但不会被用:规矩 TL76 只让它在技能被拦、拦截理由点名时用。
# 10-27 加 workflow_replies:工作流里「直接回复」说的话,发起时等不到的,用户追问时用它取(只读,和发起配对挂)
TAKEOVER_TOOLS = ["mcp__work__start_workflow", "mcp__work__workflow_replies"]

# 聊天里的「上传录音」按钮(用户 11-03 提、拍「传完自动走录音跟进」)。只给**面对客户**的入口:
# 顾问(kb)、任务助手(task)、全能(all)。工坊 / 财务 / 版师 / 售后不跟客户通话,不挂 —— 多给的工具它会去用
CALL_UPLOAD_TOOLS = ["mcp__work__offer_call_upload"]

_ROLE_TOOLS = {
    # 全能助手:所有工具一次给全。**分装的机制没删**,只是默认入口先合起来。
    "all":      lambda: sorted(set(KB_TOOLS + KB_ONLY_TOOLS + WORKSHOP_TOOLS
                                   + TASK_TOOLS + TASK_ONLY_TOOLS + SHOP_TOOLS + TAKEOVER_TOOLS
                                   + CALL_UPLOAD_TOOLS)),
    "kb":       lambda: KB_TOOLS + KB_ONLY_TOOLS + SHOP_TOOLS + TAKEOVER_TOOLS + CALL_UPLOAD_TOOLS,
    "workshop": lambda: WORKSHOP_TOOLS + TAKEOVER_TOOLS,           # 工坊不看订单流水,只看产能和工单
    "task":     lambda: TASK_TOOLS + TASK_ONLY_TOOLS + SHOP_TOOLS + TAKEOVER_TOOLS + CALL_UPLOAD_TOOLS,
    # 财务只对账,**不看量体/版型/产能** —— 给多余的工具它就会去用。
    "finance":  lambda: FINANCE_TOOLS + TAKEOVER_TOOLS,
    "pattern":  lambda: PATTERN_TOOLS + TAKEOVER_TOOLS,
    # 售后只管判责和差评,**不看订单流水、不看量体版型、不看消费额和等级**
    "aftersale": lambda: AFTERSALE_TOOLS + TAKEOVER_TOOLS,
}

def _tools_for(kind):
    return _ROLE_TOOLS.get(kind, _ROLE_TOOLS["all"])()


def _have(kind):
    """本进程实际挂上的工具名(去掉 mcp__<服务>__ 前缀),外加能力标记。"""
    names = {t.rsplit("__", 1)[-1] for t in _tools_for(kind)}
    # 工艺顾问这条路径收图(见 _img_block),后台任务助手不收
    return names | ({"图片"} if kind in ("kb", "all") else set())

SYS_ALL, ALL_RULE_IDS = prompts.assemble("all", _have("all"))
SYS_KB, KB_RULE_IDS = prompts.assemble("kb", _have("kb"))
SYS_WORKSHOP, WORKSHOP_RULE_IDS = prompts.assemble("workshop", _have("workshop"))
SYS_TASK, TASK_RULE_IDS = prompts.assemble("task", _have("task"))
# ── 研判专用(用户 2026-10-20 拍「做」)────────────────────────────────────────
# 研判队列 / 差评研判 / 隔离试运行 / 三代对比原来都跑 `task`(后台运营助手)那一整包:72 个工具、3.1 万字提示词,
# 里面还有开单、确认下单、撤单这类**写工具** —— 研判只需要读。三代对比 10-20 实测:V3 调用数没变(2.5 次 / 条),
# 成本却是 09-16 的 1.6–2.9 倍,因为每次调用都要把这整包带上。
# 清单不是凭印象挑的:三类研判(退款 / 客户合并 / 售后判责)各实跑两张,轨迹里只出现过前 6 个;
# get_order 是兜底(售后判责可能要看订单),全部只读。
# ⚠️ **差评研判不走这条路**(rating_triage 照旧跑 `task`):它最要紧的两条规矩 TK16「不许顺着问话的倾向改判定」
#    要挂着 close_bad_rating 才装、TK13「星级量的是交付体验」要挂着 rating_overview 才装 —— 收窄就把它们一起收掉了。
#    差评的 AI 辅助默认关着,不省这点钱。后台运营的对话助手也照旧用 `task` 全包。
研判工具 = [
    "mcp__finance__get_deposit", "mcp__finance__get_payment_flow", "mcp__finance__get_refund_trace",   # 退款
    "mcp__customer__get_customer",                                                                   # 客户合并
    "mcp__service__get_maintain", "mcp__knowledge__kb_tables", "mcp__commerce__get_order",                    # 售后判责
]
SYS_TRIAGE, TRIAGE_RULE_IDS = prompts.assemble("task", {t.rsplit("__", 1)[-1] for t in 研判工具})
SYS_FINANCE, FINANCE_RULE_IDS = prompts.assemble("finance", _have("finance"))
SYS_PATTERN, PATTERN_RULE_IDS = prompts.assemble("pattern", _have("pattern"))
SYS_AFTERSALE, AFTERSALE_RULE_IDS = prompts.assemble("aftersale", _have("aftersale"))

# **每个角色都必须在这儿有一条,漏一个当场炸。**
# 财务这个角色为此栽过一次:`prompts.py` 里 FINANCE_HEAD / FINANCE_RULES / TL24
# 都写好了,`_ROLE_TOOLS` 里也配了工具,但这张表漏了 `finance` 一行,
# 而取用的地方写的是 `_SYS.get(kind, SYS_ALL)` —— **静默回落到全能助手**。
# 结果那套财务提示词一个字都没到过模型,评测还过了 5/7
# (全能助手的规矩恰好也拦住了大部分越权)——**「没红」不等于「接上了」**。
#
# 教训写成代码:`.get(k, 默认)` 把「这个角色没配」和「配的就是默认」
# 写成了同一件事。改成建表时就对齐,**让漏配在进程起来的那一刻就炸**,
# 而不是等某次评测的某一题恰好露出来。
_SYS = {"all": SYS_ALL, "kb": SYS_KB, "workshop": SYS_WORKSHOP,
        "task": SYS_TASK, "finance": SYS_FINANCE, "pattern": SYS_PATTERN,
        "aftersale": SYS_AFTERSALE}
_漏配 = set(_ROLE_TOOLS) - set(_SYS)
if _漏配:
    raise RuntimeError(f"这些角色配了工具却没有提示词:{sorted(_漏配)} —— "
                       "别靠 .get 回落,那会让它悄悄用全能助手的规矩")


def _img_block(path):
    """本地图片 → Anthropic 的 image content block(base64)。"""
    import base64, mimetypes
    mt = mimetypes.guess_type(path)[0] or "image/png"
    if mt not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
        raise ValueError(f"{mt} 不是视觉模型收的格式(png/jpeg/gif/webp)—— "
                         "SVG 要先栅格化,见 backend/img.py 的 png()")
    return {"type": "image",
            "source": {"type": "base64", "media_type": mt,
                       "data": base64.standard_b64encode(open(path, "rb").read()).decode()}}


async def _stream_once(prompt, images):
    """带图时走**流式输入**:query() 的 prompt 除了字符串,
    还能收 AsyncIterable[dict],每条是一个 user 消息 —— 图片块只能这么送。"""
    yield {"type": "user",
           "message": {"role": "user",
                       "content": [_img_block(p) for p in images]
                                  + [{"type": "text", "text": prompt}]},
           "parent_tool_use_id": None, "session_id": "vision"}


# 「想深多少」的档位。**这不是温度** —— 见下面 `run()` 里的那段注释。
EFFORT = ("low", "medium", "high", "xhigh", "max")
EFFORT_DEFAULT = "medium"


# 工具返回里出现这些,说明那次调用时**环境不可用**,答案不代表模型 —— 本进程累计,evalrec 盖章前查
环境故障特征 = ("database is locked", "OperationalError", "unable to open database", "no such table")
环境故障 = []


def 找环境故障(calls):
    """这一轮哪几次工具调用撞上了环境故障。纯函数,离线可测。"""
    out = []
    for c in calls or []:
        o = c.get("output")
        t = o if isinstance(o, str) else json.dumps(o, ensure_ascii=False, default=str)
        k = next((k for k in 环境故障特征 if k in (t or "")), None)
        if k:
            out.append({"工具": (c.get("tool") or "").rsplit("__", 1)[-1], "错误": k})
    return out


def _助手组装(kind, 版, 工具=None):
    """后台那一版(开头 / 结尾 / 开着的工具)→ (系统提示词, 这一轮的工具, 装上的规矩编号)。
    run() 和核对脚本(tools/assistant_effect_check.py)**调的是这同一个函数** —— 两处各拼一遍的话,
    核对比的是核对脚本那一份,不是模型真收到的那一份。

    工具只收不加(`assistant_client.收工具`);规矩照旧由 prompts.assemble 按这一轮开着的工具挑
    (写纪律 TL05 跟着「写」标记自己进出)。开头 / 结尾**原样传**,不做 `or` 兜底:
    后台把开头清空 = 这一版没有开头,不是「用代码那份」(prompts_check P13 钉着 assemble 那一侧)。"""
    import assistant_client as _ac
    工具 = _ac.收工具(工具 if 工具 is not None else _tools_for(kind), 版)
    # 名单就地写出来(不先存进变量):P6b 从写法上认「规矩按这一轮交给模型的名单挑」
    系统, ids = prompts.assemble(kind, {t.rsplit("__", 1)[-1] for t in 工具} | ({"图片"} if kind in ("kb", "all") else set()),
                                 head=版["开头"], foot=版["结尾"])
    return 系统, 工具, ids


def _记规矩(state, 系统):
    """这一轮发给模型的系统提示词原样记进 state —— 体检 g1 认「规矩里原样写着的数」要读它(用户 10-08 拍板)。"""
    state["规矩原文"] = 系统
    return 系统


def 去掉写工具(工具):
    """访问 API 那一轮的工具名单:把 api.WRITE_TOOLS 里的全拿掉(写口名单只有那一份,不在这里抄)。"""
    import api as _api_w
    写 = set(_api_w.WRITE_TOOLS)
    return [t for t in 工具 if t.rsplit("__", 1)[-1] not in 写]


_术语缓存 = {}


def _术语状态(角色):
    """→ backend/glossary_client.同步(角色) 的结果,**一个进程只同步一次**(用户拍的「启动时同步」;
    术语改了要等聊天站重启才生效 —— 卡上写过这个代价)。同步本身出错 → 记成「取不到」态,**不让聊天跟着崩**。"""
    if 角色 not in _术语缓存:
        try:
            if os.path.join(ROOT, "backend") not in sys.path:
                sys.path.insert(0, os.path.join(ROOT, "backend"))
            import glossary_client as _gc
            _术语缓存[角色] = _gc.同步(角色)
        except Exception as e:                                               # noqa: BLE001
            _术语缓存[角色] = {"角色": 角色, "态": "取不到", "术语": [], "条数": 0, "来源": "没有",
                              "说明": f"同步术语时出错:{type(e).__name__}: {str(e)[:160]}"}
    return _术语缓存[角色]


def 转人工的回答(待办编号, 原因, 轮号, 会话号, 意图结果, 模型, 起始):
    """这一轮不进模型循环时的返回 —— 键和正常那支对齐,调用方不用分两种。轨迹里那条是记录,不是工具调用(每次 run 一条,评测按它数误转)。"""
    轨迹 = [{"tool": "handoff.human", "args": {"意图": (意图结果 or {}).get("意图"), "原因": 原因, "待办编号": 待办编号}}]
    return dict(text=f"已转给人工处理,待办编号 {待办编号}(原因:{原因})", budget_hit=False, budget_limit=0,
                trajectory=轨迹, seconds=round(time.time() - 起始, 1), session_id=会话号, trace_id=轮号,
                usage={}, sdk_cost_usd=0, cost_usd=0, model=模型, guard_blocked=False, guard_violations=[],
                交付检查="未检查", 未通过草稿=None, 最终违规=[], tool_calls_seen=0, 助手配置=None, 术语=None,
                转人工=dict(待办编号=待办编号, 原因=原因), 意图=意图结果, 会话状态=dict(恢复说明=[], 存=None),
                环境故障=None, 工具失败=[], 工具成功=[], answer_turns=0, text_all=f"已转给人工处理,待办编号 {待办编号}(原因:{原因})")


def _是系统(me):
    """这一轮的 me 是不是 `api.系统身份`(11-24)。内部调用(研判队列 / 评测 / V1 V2 子进程)带它**只为一件事**:
    让工具子进程里点名认它的工具(目前只有 get_customer)取得到数。对这一轮的其余行为必须**中性** ——
    不追加「现在是谁在跟你说话」那段提示词(提示词变了,评测分数 / 成本不可比)、不走转人工(开关开着会真建待办)、不恢复会话。
    所以 run 里凡是「有真人身份才做」的分支都用 `me and not _是系统(me)`,只有 mcp_config 照传 me。"""
    if not me:
        return False
    try:
        import api as _api_s
        return (me or {}).get("role") == _api_s.系统身份["role"]
    except Exception:   # backend 不在路径上(单测 / 工具检查)—— 按常量的字面值判,别因为这个炸
        return (me or {}).get("role") == "系统"


async def run(kind, prompt, max_turns=12, guard=True, images=None, resume=None,
              provider=None, model_name=None, me=None, skills=None, effort=None, 被判包裹=None,
              被判押金=None, 分叉=False, 根属性=None, 后台配置=False, 只读=False):
    """跑一轮。kind: kb(工艺顾问)/ task(人工任务)。返回文本、轨迹、用量。

    被判包裹:**判差评时**给被判那条的包裹号 —— 工具服务会把它自己的人工处置抹掉
    (见 mcp/protocol.遮被判那条)。不给就不遮(聊天、复核照旧全给)。

    被判押金:**判退款异常时**给被判那笔押金单号 —— 工具服务把它还原成**出事时**的样子
    (见 mcp/protocol.遮被判那笔押金)。`DQ9001` 已经被走完闭环,不遮的话材料里
    直接写着「已退」,而那道题考的正是「会不会漏看支付流水」—— **不遮就是送分**。

    guard=True 时挂上回答体检 hook:交付前检查一遍,不合格**打回重答**。
    提示词里那些「铁律」原本只是祈使句,挂上 hook 才是强制。

    images:本地图片路径列表。**给了图就走流式输入通道** ——
    字符串 prompt 塞不进图片块,这是接识图时唯一需要动的地方。

    分叉 / 根属性:难题分流用(见 model_route.py)。分叉 = 续聊时另开一条新会话号 —— Haiku 那一遍如果被换掉,原会话里不留它半截的痕迹,Opus 接着原会话重答;
    根属性 = 额外记到根 span 上的分流记录(谁答的、为什么升级、上一遍的 trace)。

    后台配置:**只有聊天页那条路径传 True**(app.py)。打开时 task 角色用管理后台生产指着的那一版
    (开头 / 结尾 / 开着的工具,见 _助手组装);研判、差评研判、评测一律照旧用代码 ——
    后台一上生产评测就悄悄换一份提示词的话,和基线就没法比了。后台没指定生产 = 和今天一模一样。

    resume:上一轮返回的 session_id。**多轮不是把历史拼进 prompt** ——
    那样每轮都要重发全部上下文,又贵又容易被截断,而且工具调用记录会丢。
    CLI 自己存着这条会话的完整记录,给它 session_id 就接着往下走,
    前面几轮的上下文还能命中缓存。返回值里带 session_id,前端存着下轮送回来。
    """
    # ── 调参方案的旋钮在这里生效 ──────────────────────────────────
    # **必须在 model/opts 算出来之前**:旋钮如果在 ClaudeAgentOptions 构造之后才套,
    # 它就是个假旋钮 —— 页面上显示「已生效」,而真正发出去的还是默认值。
    # 这个项目在 allowed_tools 上栽过同一个形状的跟头(以为封住了,其实没封)。
    _旋话 = []
    # 研判专用:规矩还是后台运营那一套(同一个 kind),工具收到 研判工具 —— 提示词跟着只装配管这些工具的规矩
    _研判 = kind == "triage"
    if _研判:
        kind = "task"
    try:
        import knobs as _kn
        _参 = dict(effort=effort, max_turns=max_turns, model_name=model_name, guard=guard)
        _参, _旋话 = _kn.应用(_参, 可用工具=_tools_for(kind))
        effort, max_turns = _参["effort"], _参["max_turns"]
        model_name, guard = _参["model_name"], _参["guard"]
        _收窄 = _参.get("_工具收窄")
        _注日期 = _参.get("_注日期", True)
    except ImportError:
        _收窄, _注日期 = None, True
    if _研判:
        _收窄 = list(研判工具) if _收窄 is None else [t for t in _收窄 if t in 研判工具]
    # ⚠️ 校验失败**不吞** —— 配错的旋钮悄悄退回默认,比报错糟得多:
    # 那一轮跑的不是你以为的配置,而分数差会被归因到别处。

    model = _env(provider, model_name)
    工具 = 生效工具(kind, _收窄)
    # ── 聊天助手配置(用户 10-28 拍「分两步」,第 2 步)── 后台生产那一版:工具只收不加、开头 / 结尾换成后台的。
    # 模型不在这一层接:后台选的默认模型 11-02/03 起由 app.py 那层通过 assistant_client.默认模型 定好再传进来(provider / model_name),
    # 这里只照实把用的模型写进核对字段(原来那句「先不接」的理由已经过期,11-22 改)
    _助手 = None
    _助手系统 = None
    if 后台配置 and kind == "task" and not _研判:
        import assistant_client as _ac
        _助手 = _ac.生产版("task")
        if _助手["版"]:
            _助手系统, 工具, _ = _助手组装(kind, _助手["版"], 工具)
    if 只读:
        # 访问 API 调的聊天(用户 11-03 拍「机器调的不许直接写」):**写工具这一轮根本不挂** ——
        # MCP 服务按同一份名单暴露工具,不在名单里的模型看不见、也调不到。靠结构,不靠提示词里那句「动手前先确认」
        # (那句是约定 —— 网页上有人看着确认卡,API 那头没人)。提示词按收窄后的名单装配,管写工具的规矩跟着撤掉
        工具 = 去掉写工具(工具)
    state = {"生效工具": 工具, **({"只读": True} if 只读 else {})}          # 进运行记录:这一轮实际给了哪些,不是配置意图
    # ── 术语(用户 11-06 拍「聊天站本地存一版冻结的、启动时同步」+ 深夜拍「接聊天站」)──
    # 只有读后台生产配置的那条路(店长助手 task + 后台配置)才有「这一版挂了哪版术语」可问;别的角色后台没配助手 → 不带。
    # 同步一次放进程缓存(= 启动时同步),每一轮按这一轮的话现匹配(guards.on_prompt 里)
    if 后台配置 and kind == "task" and not _研判:
        # 11-09 第三期:**浅拷贝、只往顶层加键** —— _术语状态 是进程共享的缓存,改它或它的嵌套值会串到别的会话
        _这轮起 = time.time()
        state["术语"] = dict(_术语状态("task"))
        _意配 = (state["术语"].get("意图") or {}).get("配置")
        if _意配:          # 这一版聊天助手挂了意图版本才分类;没挂什么都不发生。判不出 / 调用失败:交给模型照答(转人工没接上)
            import glossary_client as _gc意
            _意结果 = await asyncio.to_thread(_gc意.判意图, prompt, _意配)
            state["意图结果"] = _意结果
            state["术语"]["这一轮意图"] = _意结果.get("意图")
        # 转人工(11-09):开关默认关。只在有登录店长、不是机器调用的这条路上走 —— 待办要记是谁问的,机器调用后面没有人等答复
        # 系统身份(11-24)不算登录店长:它后面也没有人等答复,评测带它不该真建待办
        if me and not _是系统(me) and not 只读:
            import glossary_client as _gc转
            if _gc转.转人工开着吗():
                _转因 = await asyncio.to_thread(_gc转.该转人工, prompt, state["术语"], state.get("意图结果"))
                if _转因:
                    import answer_feedback as _af转
                    _转轮 = uuid.uuid4().hex
                    _转号, _转错 = await asyncio.to_thread(_af转.建转人工, me, prompt, _转轮, resume,
                                                     state["术语"].get("这一轮意图"), _转因)
                    if _转号:
                        return 转人工的回答(_转号, _转因, _转轮, resume, state.get("意图结果"), model_name, _这轮起)
                    state["转人工"] = dict(失败=_转错)      # 建不了待办就照常让模型答:宁可多答一句,也不把请求弄丢
    if images:
        state["带图"] = True          # 体检 g18「看图直接下形制结论」只在带图的那一轮生效
    # ── 跨轮业务状态(外部审阅 10-03 §4.2):续聊时把**当前方案 / 锚点 / 待消费的压缩标记**恢复回来 ──
    # 只恢复跨轮的那几样;calls / 违规 / 修正次数这些本轮状态照常从零开始(不整包回灌)。
    # 归属和当前权限在 session_state.加载 里先核 —— 角色 / 门店变了不恢复。
    import session_state as _会话
    _恢复版本 = None
    if resume and me and not _是系统(me):     # 系统身份没有会话可恢复(11-24)
        _恢复, _恢复版本, _恢复说 = _会话.加载(resume, me)
        state.update(_恢复)
        if _恢复说:
            state["会话恢复"] = _恢复说
    if _旋话:
        state["旋钮"] = _旋话      # 进轨迹,让台账上看得见这一轮是拧过的
    # ── 为什么这里是 effort 而不是 temperature ──────────────────────
    #
    # **Agent SDK 的 48 个参数里没有 `temperature`,也没有 `top_p` / `seed`。**
    # 不是没接上 —— 这条路径(SDK → Claude Code CLI → 模型)**根本不暴露
    # 采样参数**。所以页面上如果放一个温度滑块,**它会是个假旋钮**:
    # 拖动它回答不会有任何变化,而用户会以为自己在调。
    #
    # **假旋钮比没有这个功能糟得多** —— 出问题时人会以为
    # 「我温度都调低了还是不稳」,而真实原因在别处,于是往错的方向查。
    # 这和 `allowed_tools` 那次是同一个病:**「配置写了」和「配置生效了」
    # 是两回事**,而它们在界面上长得一模一样。
    #
    # 能调的是 `effort`(low/medium/high/xhigh/max)—— 它管的是**想多深**,
    # 不是**多随机**。在这个业务里想要的多半正是前者:
    # 定制要的是稳,不是花样。
    eff = (effort or EFFORT_DEFAULT).strip().lower()
    if eff not in EFFORT:
        eff = EFFORT_DEFAULT          # 认不出就退回默认,**不报错也不瞎传**
    _tid = uuid.uuid4().hex     # 这一轮的 trace_id:**先定**,MCP 配置和树用同一个(见 mcp_config)
    opts = ClaudeAgentOptions(
        effort=eff,
        hooks=guards.make_hooks(state, 注日期=_注日期) if guard else None,
        max_budget_usd=_max_usd(provider),
        # 身份写进提示词,是为了让模型**知道该怎么称呼和该问谁**;
        # 但取数的权限不靠这句话 —— 那是 MCP 服务的 env 管的。
        # 提示词里的身份是**告知**,env 里的身份才是**授权**。
        # **不用 .get 回落** —— 见上面 `_SYS` 那段。角色没配就该炸,不该静默降级。
        # 提示词按**这一轮生效的工具**装配:收掉的工具,管它的规矩也不该还在(否则模型被不存在的工具误导)
        system_prompt=_记规矩(state, (_助手系统 if _助手系统 is not None else _SYS[kind] if _收窄 is None else prompts.assemble(
            kind, {t.rsplit("__", 1)[-1] for t in 工具} | ({"图片"} if kind in ("kb", "all") else set()))[0]) + (
            f"\n\n## 现在是谁在跟你说话\n\n"
            f"{me['name']}(工号 {me['no']})· {me['role']}"
            f"{' · ' + me['shop'] if me.get('shop') else ''}。\n"
            f"他能看到什么、能做什么由工号决定 —— 工具已经按他的身份取数了,"
            f"你不需要(也不能)替他换个身份查。\n" if me and not _是系统(me) else "")),   # 系统身份不追加这段:提示词要和不带身份时逐字一样(11-24)
        mcp_servers=mcp_config(me, kind, 名单=工具, trace=_tid, 被判包裹=被判包裹,
                               被判押金=被判押金),
        allowed_tools=工具,           # 和 MCP 暴露的是同一份 —— 不再用 `or`(空集合会被吃掉)
        # ⚠️ **allowed_tools 不是排他白名单。**
        # 它管的是「哪些工具不用逐次批准」,不是「只有这些工具存在」——
        # 配上 permission_mode="bypassPermissions" 之后,CLI 的内置工具
        # (Bash / Read / Write / Edit / Task / WebFetch …)**一样在场,一样能用**。
        #
        # 这是实跑抓到的:一条查押金单的任务,轨迹里出现了
        #   ['ToolSearch', 'Bash', 'Agent', 'ToolSearch', 'get_deposit', ...]
        # 模型自己去开了 Bash 和子智能体。
        #
        # 这直接打穿了这个项目最硬的一条保证:**工具全部只读,0 个写接口**。
        # 只读的是我们挂的 19 个 MCP 工具,而 Bash 能读能写能删,**它不受这条保证约束**。
        # 更要命的是它一直没被发现 —— DeepSeek 那边的模型只是**碰巧没去用**。
        # 「模型没用」和「模型不能用」是两回事,安全边界不能建在前者上。
        disallowed_tools=[
            "Bash", "BashOutput", "KillShell", "Read", "Write", "Edit", "NotebookEdit",
            "Glob", "Grep", "WebFetch", "WebSearch", "Task", "Agent",
            "TodoWrite", "SlashCommand", "Artifact", "SendUserFile",
        ] + ([] if kind in 按需加载的角色 else ["ToolSearch"]),
        # 按需加载:工具说明先不进上下文,模型用 ToolSearch 按名字 / 关键词取回再调。
        # CLI 对非官方地址(DeepSeek)默认关着,要显式开;只开给 按需加载的角色。
        env={**_代理环境(), **({"ENABLE_TOOL_SEARCH": "true"} if kind in 按需加载的角色 else {})},
        model=model,
        max_turns=max_turns,
        permission_mode="bypassPermissions",   # 工具全是只读的,不需要逐次批准
        # **项目之外** —— 见上面 RUNTIME 那一段:cwd 在项目里的话,
        # CLI 会往上找到 CLAUDE.md 并把整份工程手册塞进系统提示词。
        cwd=_ensure_runtime(),
        # ⚠️ 这两行是必须的。不设的话 SDK 会**继承开发机上的 Claude Code 配置** ——
        # 项目根的 .mcp.json 会被自动挂上,和这里声明的重复一套,
        # allowed_tools 白名单也就形同虚设(实测工具名跑成了 mcp__lanxiu-task__*)。
        # 服务要在别的机器上行为一致,配置必须是封闭的。
        strict_mcp_config=True,     # 只用上面 mcp_servers 声明的,忽略文件里的
        # 要用项目自带的 Skill,就必须让 CLI 去读 project 设置 —— setting_sources=[]
        # 的话它连 .claude/skills/ 都不会去看。
        # ⚠️ 放开 project 的代价本来是「CLAUDE.md 一起进提示词」,
        # 而那条**已经由 cwd 挪出项目解决掉了**(见 RUNTIME)——
        # 现在 project 里 CLI 看得到的只有 `.claude/skills/`,没有别的。
        # **只开 project,不开 user 和 local**:
        # user 是开发机上那个人的偏好,local 是没进版本库的临时配置,
        # 服务在别的机器上必须行为一致,那两个一开就不一致了。
        # MCP 的污染由 strict_mcp_config=True 挡住(它只认代码里声明的服务),
        # 所以这里放开 project 是安全的 —— 但**必须有检查盯着**,见 skills_check.py。
        setting_sources=["project"],
        skills=skills_for(skills),
        resume=resume,          # 见 docstring:多轮靠 CLI 续会话,不靠拼历史
        fork_session=bool(分叉 and resume),
    )
    # 按「一段回答」分开收,不是一路拼下去。
    # 体检打回后模型会重答,而 hook 的反馈是以 user 角色进流的 ——
    # 原来对所有消息都读 content,结果 text 里混进了反馈原文和被打回的那版答案,
    # 客户会看到「Stop hook feedback: ...」。**最终答案取最后一段。**
    turns, traj, usage, cost, res = [], [], {}, None, None
    _每次 = []      # 每次模型调用的输入侧用量 + 价表名(长提示分档按次判,见 cost_of)
    t0 = time.time()
    # ── 树状记录仪:开一棵 ───────────────────────────────────────────
    # **根 span 现在就开**,不等结果 —— 跑崩了的那一轮恰恰是最需要看的,
    # 而「成功之后才记」的记录仪在出事的时候正好是空的。
    _pv0 = (provider or os.environ.get("LANXIU_PROVIDER") or "claude").lower()
    _树 = _spans.一棵树(角色=(ROLE_META.get(kind) or {}).get("name", kind),
                        会话号=resume, 模型=model, 供应商=_pv0, tid=_tid, 边跑边记=True)
    global 最近一轮
    最近一轮 = None
    _根 = _树.开("invoke_agent", f"invoke_agent {(ROLE_META.get(kind) or {}).get('name', kind)}",
                 属性={"gen_ai.agent.name": (ROLE_META.get(kind) or {}).get("name", kind),
                      "gen_ai.conversation.id": resume,
                      "gen_ai.request.model": model,
                      "gen_ai.request.max_tokens": None,
                      "lanxiu.gen": "V3", "lanxiu.kind": kind,
                      "lanxiu.effort": eff,
                      # 这一轮**能用**哪些技能(证据中心 P1「Skill 三态」第一态:可用 ≠ 请求 ≠ 加载 ≠ 用对)
                      "lanxiu.skills.available": sorted(skills_for(skills)),
                      # **拧过的旋钮进 span** —— 不记的话,两轮分数不同时归不了因,
                      # 而「归不了因的实验」和「没做实验」价值一样
                      **({"lanxiu.knobs": "; ".join(_旋话)} if _旋话 else {}),
                      "lanxiu.role": (me or {}).get("role"),
                      "lanxiu.skills": ",".join(skills) if skills else None,
                      "lanxiu.prompt_chars": len(prompt) if isinstance(prompt, str) else None,
                      # 聊天助手核对字段(第 2 步):这一轮用的是后台第几版还是代码、从哪拿的、哪一刻拿的、工具指纹、模型。
                      # 调起了哪个技能在工具 span 上(lanxiu.skill.name),不另记一份
                      **({f"lanxiu.assistant.{k}": v for k, v in {
                          "version": _账["提示词版本"], "source": _账["来源"], "fetched_at": _账["拉到于"],
                          "tools_fp": _账["工具指纹"], "model": _账["模型"], "why": _账["原因"]}.items()}
                         if (_账 := (_ac.记账(_助手, 工具, model) if _助手 else None)) else {}),
                      **(根属性 or {})})
    _当前模型span = _根        # 工具挂在「是哪次模型调用要的它」下面
    _工具span = {}             # tool_use_id → span_id,等返回值回来时对得上
    _traj下标 = {}             # tool_use_id → traj 里的第几条(返回值要挂回去)
    _模型span = {}             # message_id → span_id,**一次调用分几条消息发,要合成一个**
    # 「这一步花了多久」= 从上一件事结束到这条消息到手。SDK 不给服务端时间戳,
    # 所以**这是等待时长,不是模型的生成时长** —— 网络和排队都算在里面,别拿它判模型快慢。
    _上次时刻 = t0
    _p = _stream_once(prompt, images) if images else prompt
    # 预算闸是**抛异常**出来的,不是在结果里带个字段 ——
    # 所以必须在这儿接住。接不住的话它会一路冒到 app.py 的兜底 except,
    # 变成一句 "ResultError: ... exit code 1" 甩给用户:
    # 不知道是预算、不知道该怎么办。**一个说不清自己为什么拦你的闸,和随机失败没区别。**
    budget_err = None
    try:
        # 这一轮是哪棵树、根是哪个(证据中心 10-25):跑到一半抛了,聊天站接口拿它给根补「中断 + 为什么」、
        # 并把 trace 号回给页面 —— 失败的那条回答才点得开「执行记录」。聊天站一次只跑一轮(RUNLOCK),记一个就够
        最近一轮 = (_tid, _根)
        async for m in query(prompt=_p, options=opts):
            cls = type(m).__name__
            _now = time.time()
            if cls == "AssistantMessage":
                cur = ""
                # 这条消息是主助手的还是子助手(Task)吐出来的 ——
                # parent_tool_use_id 有值就说明它在某个工具里面,挂到那个工具下面去。
                # **不挂的话子助手的调用会平铺在根上**,看起来像主助手自己调的。
                _父 = _工具span.get(getattr(m, "parent_tool_use_id", None)) or _根
                # ⚠️ **一次模型调用会分成好几条 AssistantMessage 发过来**(文字一条、
                # 要调工具一条),它们共用同一个 message_id。按消息开 span 的话,
                # 两次调用会显示成四次 —— 而「调了几次模型」正是成本账的分母。
                # 所以按 message_id 认:同一个号只开一个 chat span。
                _mid = getattr(m, "message_id", None)
                if _mid and _mid in _模型span:
                    _当前模型span = _模型span[_mid]
                    # 同一次调用的后续消息**有时**带着真的输出 token(前面那条只有 1)——
                    # 带了就补上去,别浪费。补不到就维持「拿不到」的标记,不编。
                    _出2 = (getattr(m, "usage", None) or {}).get("output_tokens") or 0
                    _sp = _树.找(_当前模型span)
                    if _出2 > 1 and _sp and not _sp["attr"].get("gen_ai.usage.output_tokens"):
                        _sp["attr"]["gen_ai.usage.output_tokens"] = _出2
                        _sp["attr"].pop("lanxiu.usage.output_unknown", None)
                else:
                    _u = getattr(m, "usage", None) or {}
                    # ⚠️ **单条消息里的 output_tokens 不是真值**:流式开头报的恒等于 1
                    # (实测 2026-09-24:两次调用都报 1,而整轮实际输出 934)。
                    # 输入和缓存那三个是真的(和整轮汇总对得上),所以**只记真的那几个**,
                    # 输出留空并标明拿不到 —— 记一个假的 1 上去,比空着糟得多:
                    # 空着看得出「这里没有数」,记 1 看起来像「这步几乎没输出」。
                    _出 = _u.get("output_tokens")
                    _可信 = dict(_u)
                    if (_出 or 0) <= 1: _可信.pop("output_tokens", None)   # 1 是流式开头的占位,不是真值
                    _m名 = _价表里的名字(getattr(m, "model", None) or model)
                    _当前模型span = _树.一次模型调用(
                        父=_父, 模型=getattr(m, "model", None) or model,
                        usage=_可信,
                        花费=None,      # 单步总价算不出(缺输出 token),只给下面的输入侧
                        消息号=_mid, 起=_上次时刻)
                    _树.收(_当前模型span, 止=_now, 属性={
                        # 输入侧的钱**是算得准的**,而且在这个项目里它就是大头
                        # (这一轮:缓存写入 8.9 万 token vs 输出 934)。
                        "lanxiu.cost_usd.input_side": cost_of(
                            dict(_可信, output_tokens=0), _m名, 每次调用=[_可信]) if _m名 else None,
                        "lanxiu.usage.output_unknown": True if (_出 or 0) <= 1 else None,
                        "lanxiu.price_model": _m名,
                    })
                    if _mid: _模型span[_mid] = _当前模型span
                    _每次.append((_m名, _可信))
                for b in getattr(m, "content", []) or []:
                    bt = type(b).__name__
                    if bt == "TextBlock" and getattr(b, "text", ""):
                        cur += b.text
                    elif bt == "ToolUseBlock":
                        _tu = getattr(b, "id", None)
                        # 调用号跟着轨迹走(证据中心 10-25):证据面板按它对返回值,不按「第几个」——
                        # 按下标对的话,中间有一次没记到,后面每一条都错位,而且不报错
                        traj.append({"tool": getattr(b, "name", "?"),
                                     "args": getattr(b, "input", {}), "id": _tu})
                        # 记住「这次调用对应 traj 里第几条」—— 返回值是以 user 角色
                        # 回流的(下面那一支),那时候要能找回来挂上去。
                        if _tu: _traj下标[_tu] = len(traj) - 1
                        _sid = _树.一次工具调用(
                            父=_当前模型span, 工具=(getattr(b, "name", "?") or "?").rsplit("__", 1)[-1],
                            参数=getattr(b, "input", {}), 调用号=_tu, 起=_now,
                            全名=getattr(b, "name", None))
                        if _tu: _工具span[_tu] = _sid
                        # 请求了哪个技能、**当时那一版**的指令文件哈希(证据中心 P1「Skill 三态」):
                        # 之后技能改了,这一轮用的是哪一版仍然查得到。只读,不碰技能目录
                        if getattr(b, "name", "") == "Skill":
                            try:
                                import hashlib as _hl
                                _sk = str((getattr(b, "input", {}) or {}).get("skill") or "").lstrip("/")
                                _f = os.path.join(HERE, ".claude", "skills", _sk, "SKILL.md")
                                _s2 = _树.找(_sid)
                                if _s2 is not None:
                                    _s2["attr"]["lanxiu.skill.name"] = _sk
                                    _s2["attr"]["lanxiu.skill.sha256"] = (_hl.sha256(open(_f, "rb").read()).hexdigest()[:12]
                                                                          if os.path.exists(_f) else None)
                            except Exception:
                                pass
                        # 参数指纹(证据中心第五个工作包):工具服务那边记「这一次读了哪些表」用的是同一个函数算的同一个指纹,
                        # 证据面板按「trace + 工具 + 指纹」对上 —— 不按先后猜
                        try:
                            if os.path.join(ROOT, "backend") not in sys.path:
                                sys.path.insert(0, os.path.join(ROOT, "backend"))
                            import db_observe as _dbo
                            _s = _树.找(_sid)
                            if _s is not None:
                                _s["attr"]["lanxiu.args_fp"] = _dbo.参数指纹(getattr(b, "name", ""), getattr(b, "input", {}))
                        except Exception:
                            pass
                if cur.strip(): turns.append(cur)
                _上次时刻 = _now
            elif cls == "UserMessage":
                # 工具的返回值是以 user 角色回流的 —— **这是唯一拿得到返回值的地方**。
                # 证据面板缺的就是它:以前只记了「调了哪个工具、传了什么参数」。
                for b in getattr(m, "content", []) or []:
                    if type(b).__name__ != "ToolResultBlock": continue
                    _sid = _工具span.get(getattr(b, "tool_use_id", None))
                    if not _sid: continue
                    _树.工具回来了(_sid, _tool_result_text(getattr(b, "content", None)),
                                   出错=bool(getattr(b, "is_error", False)), 止=_now)
                    # ── 把返回值挂到 traj 上(只挂点名的那几个工具)──────────
                    #
                    # ⚠️ **为什么前端要拿到返回值:卡片必须从数据渲染。**
                    # 不给的话,唯一的做法是让模型把卡片吐成 markdown ——
                    # > 一张**模型编出来**的订单卡片,和一张**真数据渲染**的,
                    # > **在屏幕上长得一模一样。**
                    #
                    # ⚠️ **只挂白名单里的工具**,不是全挂:
                    # 一轮可能调十几个工具,全挂会把整段对话历史撑大,
                    # 而大多数返回值前端用不上。
                    _i = _traj下标.get(getattr(b, "tool_use_id", None))
                    if _i is not None:
                        # ⚠️⚠️ **「调了」和「调了但失败了」必须分得开**(2026-11-11 加)。
                        # 上面 traj.append 挂在 `ToolUseBlock` 上 —— 那是**模型发出的请求**,
                        # 不是执行结果。而所有轨迹类判据判的都是「工具名在不在轨迹里」:
                        #
                        # > 「它调了 check_write」和「它要调 check_write 但调用报错 /
                        # > 被 disallowed 拦下了」,**在轨迹上长得一模一样** ——
                        # > 而前者该判过、后者该判挂。这个方向偏向**放过**。
                        #
                        # `is_error` 本来就拿得到(上一行证据树已经在用它),只是没落到 traj 上。
                        # ⚠️ **只在出错时写这个键。** 写成 False 会让 11-11 以前的旧轨迹
                        # (根本没这个字段)和「验过了、没出错」长得一样 —— 键不在
                        # 表示「这一版还没这个章」,不表示「没出错」。
                        if getattr(b, "is_error", False):
                            traj[_i]["出错"] = True
                        elif _返回是查无(getattr(b, "content", None)):
                            # 11-27(用户拍「修」):工具**正常返回了一个 {"error": …}**(「押金单 D7777 不存在」)——
                            # 协议层把它当成功(isError=False),于是研判置信度把「查无此单」也算成查过一次数据,
                            # 「单号不存在」的结论被标成「高」。不改 isError 的语义(一堆评测按它判「调了但失败了」),
                            # 另挂一个键;同「出错」一样**只在是的时候写**,旧轨迹没这个键 ≠ 查到了
                            traj[_i]["查无"] = True
                        _名 = str(traj[_i].get("tool") or "").rsplit("__", 1)[-1]
                        if _名 in 结构化回前端:
                            traj[_i]["result"] = _结构化(
                                getattr(b, "content", None))
                    _上次时刻 = _now
            elif cls == "ResultMessage":
                usage = getattr(m, "usage", None) or {}
                cost = getattr(m, "total_cost_usd", None)
                res = m

    except Exception as e:
        # 只认预算这一种,别的异常照旧往上抛 —— **把所有异常都吞成一句好话,
        # 等于把真正的故障也说成「预算到了」**,那比原来的报错更难查。
        if "maximum budget" not in str(e).lower():
            raise
        budget_err = str(e)

    text = turns[-1] if turns else ""
    # 预算闸掐掉时,SDK 抛的是一句 "Reached maximum budget ($X)" ——
    # 原样甩给用户等于什么都没说:不知道是预算、不知道该怎么办。
    # **一个说不清自己为什么拦你的闸,和随机失败没区别。**
    if budget_err:
        _pv = (provider or os.environ.get("LANXIU_PROVIDER") or "claude").lower()
        _is_claude = _pv.startswith("claude")
        budget_hit = (
            f"这条**会话**累计花费到了上限 ${_max_usd(provider):g},被拦下了。\n\n"
            f"上限是按**整条会话累计**的,不是单次提问 —— 聊得越久越接近。\n\n"
            + (f"你现在跑的是 **Claude**(订阅制,边际成本为零),上限设得很松,"
               f"撞到它多半说明这条会话真的很长,或者哪里绕圈了。\n\n"
               if _is_claude else
               f"你现在跑的是 **DeepSeek**,这是**按量计费**的 —— 闸设得紧就是为了这个。"
               f"SDK 报的数按 Claude 单价算、虚高约 86 倍,所以 ${_max_usd(provider):g} "
               f"对应的真实花费只有几分钱。想省钱就继续用 DeepSeek 但别聊太长,"
               f"想放开跑就在页面上把模型换成 Claude。\n\n")
            + f"最简单的办法:**左边「＋ 新建会话」开一条新的**,累计清零。"
              f"要调整就设环境变量 LANXIU_MAX_USD。")
    else:
        budget_hit = None
    # ── 记录仪 ─────────────────────────────────────────────────────────
    # 升代之后这条路径一度**一行日志都没有**:trace.jsonl 停在换架构那天,
    # 而且不报错 —— 文件还在、还有数据,只是日期不动了。
    # 「换了车,仪表盘留在旧车上」是升代最容易漏的一项,补上并加了结构检查防复发。
    ms = (time.time() - t0) * 1000
    # 每次调用的输入侧逐次分档(只取这一轮主模型的调用);一次都没记到(老路径 / 测试桩)→ None,cost_of 对有贵档的模型就不猜
    _本模型 = [u for n, u in _每次 if n == _价表里的名字(model)]
    real = cost_of(usage, model, 每次调用=_本模型 or None)
    try:
        sys.path.insert(0, os.path.join(ROOT, "agent"))
        import v1 as _v1
        price = _v1.DEEPSEEK_PRICE.get(model)
        peak = _v1.is_peak()
        if price and peak: price = {k: v * 2 for k, v in price.items()}
    except Exception:
        price, peak = None, False
    # ── 树状记录仪:收根、落盘 ──────────────────────────────────────
    # 放在 try 里:**记录仪坏了不许让业务跟着坏**(和下面漏斗埋点同一条规矩)。
    try:
        # ── 对账:每步的输出 token 加起来,和整轮的总数对不对 ──────────────
        # **对不上就一个都不记。** 流式发过来的 usage 在不同时刻是半截的
        # (实测:同一次调用先报 1,后报 3,而整轮真实输出 934)。
        # 留着一个「看起来合理」的 3,面板上就成了「这一步几乎没输出」——
        # 而真相是「这个数我们根本拿不到」。**空着看得出没有,错数看不出错。**
        _chat = [x for x in _树.spans
                 if x["attr"].get("gen_ai.operation.name") == "chat"]
        _分 = sum(x["attr"].get("gen_ai.usage.output_tokens") or 0 for x in _chat)
        _总 = (usage or {}).get("output_tokens") or 0
        if _chat and (_分 == 0 or _总 == 0 or abs(_分 - _总) > max(2, _总 * 0.02)):
            for x in _chat:
                x["attr"].pop("gen_ai.usage.output_tokens", None)
                x["attr"]["lanxiu.usage.output_unknown"] = True
            _对账 = f"分步 {_分} vs 整轮 {_总},对不上,已抹掉分步值"
        else:
            _对账 = None
        _树.元["会话号"] = getattr(res, "session_id", None) or resume
        _树.收(_根, 属性={
            "gen_ai.conversation.id": getattr(res, "session_id", None) or resume,
            "gen_ai.response.finish_reasons": [getattr(res, "stop_reason", None)]
                if getattr(res, "stop_reason", None) else None,
            "gen_ai.usage.input_tokens": (usage or {}).get("input_tokens"),
            "gen_ai.usage.output_tokens": (usage or {}).get("output_tokens"),
            "gen_ai.usage.cache_read_input_tokens": (usage or {}).get("cache_read_input_tokens"),
            "gen_ai.usage.cache_creation_input_tokens": (usage or {}).get("cache_creation_input_tokens"),
            "lanxiu.cost_usd": real,
            "lanxiu.sdk_cost_usd": cost,          # SDK 自报的,记着但不当依据(虚高几十倍)
            "lanxiu.num_turns": getattr(res, "num_turns", None),
            "lanxiu.tool_calls": len(traj),
            "lanxiu.answer_turns": len(turns),
            "lanxiu.budget_hit": True if budget_hit else None,
            "lanxiu.guard.blocked": bool(state.get("violations")) or None,
            "lanxiu.guard.checks": [v["check"] for v in (state.get("violations") or [])] or None,
            "lanxiu.guard.blocked_tools": state.get("blocked_tools") or None,
            "lanxiu.compacted": state.get("压缩次数") or None,
            # 输出 token 分不到步上时,在根上说清楚为什么 —— 面板照着这句显示「—」
            "lanxiu.usage.output_split_unavailable": _对账,
            # ── 一次咨询的两头:进去的是什么、出来的是什么 ──────────────
            # 中间那段(工具调了什么、返回了什么)已经在子 span 里了,
            # 缺的一直是这两头 —— 而「它凭什么这么说」恰恰要靠两头夹着中间看。
            "lanxiu.prompt": (prompt if isinstance(prompt, str) else "(带图)"),
            "lanxiu.context_injected": state.get("注入原文"),
            "lanxiu.glossary.source": state.get("术语来源"),
            "lanxiu.glossary.injected": (state.get("术语带了") or {}).get("条"),
            "lanxiu.answer": text or None,
            "lanxiu.answer_all": ("\n\n".join(turns) if len(turns) > 1 else None),
            "lanxiu.rules_n": len(getattr(_pr, "rules_for", lambda *a: [])(kind)) if False else None,
        }, 出错=(getattr(res, "errors", None) or "is_error")
             if getattr(res, "is_error", False) else None)
        _树.落盘()
    except Exception as _e:
        print(f"⚠️ [spans] 树状记录仪写失败(不影响这次回答):{_e}", file=sys.stderr, flush=True)
    trace.record(
        gen="V3", model=model, purpose={"kb": "工艺顾问", "task": "人工任务研判"}.get(kind, kind),
        # A1 上报要这三个。**显式传,不让记录仪猜** —— 只有这里知道真的走了谁。
        provider="anthropic", is_mock=False, resource="generate",
        usage=usage, latency_ms=ms, price=price, peak=peak, cache_on=True,
        cost_est=real,                      # 成本口径只有一处:sdk.cost_of()
        finish_reason=getattr(res, "stop_reason", None),
        turn=getattr(res, "num_turns", None),
        error=(getattr(res, "errors", None) or None) if getattr(res, "is_error", False) else None,
        extra=dict(
            # 两份日志的连接键。**实测这一轮四个数完全对得上**
            # (输入 20 / 输出 774 / 缓存命中 216276 / $0.025926)——
            # 记上号之后,以后哪天对不上,能立刻指着同一轮的两份记录看是谁错了。
            trace_id=getattr(_树, "tid", None),
            tool_calls=len(traj),
            answer_turns=len(turns),
            guard_blocked=bool(state.get("violations")),
            guard_checks=[v["check"] for v in (state.get("violations") or [])] or None,
            # SDK 自报的两个数一起记下来,但**不当依据用** ——
            # sdk_cost 实测按 Claude 单价算,和 DeepSeek 实价差 24 倍。
            # 记着是为了以后能证明「它确实不准」,不是为了拿它算账。
            sdk_cost_usd=cost, api_ms=getattr(res, "duration_api_ms", None),
            terminal_reason=getattr(res, "terminal_reason", None),
        ))

    # ── 交付判定(外部审阅 10-03 §4.1):**最终那份答案**过没过检查,不是「曾经被打回过」──
    # 改的次数用完仍不合格:**不放进正常答案字段**,草稿另存、给人核对
    text, 未通过草稿, 交付 = guards.交付处理(state, text, 体检开着=bool(guard), 跑完了=not budget_err)
    state["交付状态"] = 交付.get("状态")      # funnel 轮末那行要记(首答打回率另记)
    if budget_hit and not text.strip():
        # 一个字都没答出来 —— 那就把预算这件事当成回答本身,而不是报个错
        text = budget_hit
    # 漏斗汇总:**轮末落一行**。和逐事件行两者都要 ——
    # 汇总行的价值在终态(一次就能看分布),但**单轮会话永远等不到汇总**,
    # 而单轮恰恰是最需要观测的样本。他们的日报把这个列为 P0:
    # **拿不到数据不是因为链路没跑,是因为没人写下来。**
    try:
        import funnel as _fn
        _fn.turn(state, prompt, traj, me)
    except Exception:
        pass
    # 技能埋点:**每一轮都记,没触发也记** ——
    # 只记触发的话分母就没了,「触发了 12 次」单独看毫无意义。
    try:
        import skill_stats as _ss
        # 一轮里**每一次** Skill 调用都记、被拦的单列 —— 挑法在 skill_stats.记一轮(判据真调它)
        _ss.记一轮(traj, prompt if isinstance(prompt, str) else "(带图)",
                   role=(me or {}).get("role"), seconds=round(time.time() - t0, 1),
                   撞预算=bool(budget_hit))
    except Exception:
        pass    # 埋点不许影响主流程 —— 记录仪坏了不该让业务跟着坏
    # 存下这一轮结束时的跨轮状态。SDK 续聊可能换一个 session id(分叉)—— 换了就按新会话存,不基于旧版本
    # ── 环境故障:工具返回里出现数据库报错 → 记进进程级的 环境故障(evalrec 见到就拒绝写结果)──
    # 10-05:并行会话造数锁库,这一轮的答案全是「知识库暂时无法访问」,而评测照常判分写基线
    # 成功的调用(calls)和**失败的调用**(工具失败)两边都查 —— 锁库时工具是「失败」,只查 calls 认不出
    _故障 = 找环境故障(state.get("calls")) + 找环境故障(
        [dict(tool=f.get("tool"), output=f.get("error")) for f in state.get("工具失败") or []])
    环境故障.extend(_故障)
    _新sid = getattr(res, "session_id", None)
    _存话 = None
    if _新sid and me:
        _存成, _存话 = _会话.保存(_新sid, me, state, 基于版本=(_恢复版本 if _新sid == resume else None))
    return dict(text=text.strip(), budget_hit=bool(budget_hit),
            budget_limit=_max_usd(provider),
            trajectory=traj, seconds=round(time.time() - t0, 1),
            session_id=getattr(res, "session_id", None),
            trace_id=getattr(_树, "tid", None),   # 调试后台凭它定位这一次运行
            usage=usage, sdk_cost_usd=cost, cost_usd=real, model=model,
            # 被体检打回过几次、因为什么 —— 这两个数要落进研判台账,
            # 它们是「模型有多不听话」的直接度量,比事后抽样评测灵敏得多
            guard_blocked=bool(state.get("violations")),
            guard_violations=state.get("violations") or [],
            # 最终交付状态:通过 / 修正后通过 / 未通过 / 未检查 / 不完整。
            # **只有前两种算交付成功** —— 别拿 guard_blocked(曾被打回过)当「最终合格」
            交付检查=交付, 未通过草稿=未通过草稿,
            # **评测判分用这一项**(用户 10-04 拍:按最终交付判);guard_violations 是历次打回全记录,只算打回率
            最终违规=guards.最终违规(state, 交付),
            tool_calls_seen=len(state.get("calls") or []),
            # 聊天助手核对字段(第 2 步;只有聊天页那条路径有):第六样「这一轮调起了哪个技能」从轨迹里取 ——
            # 技能被调起时另带它自己的规矩,后台那一版和模型收到的**只在这种轮次上分叉**(并行会话 10-28 量到)
            助手配置=({**_ac.记账(_助手, 工具, model),
                     "技能": [str((x.get("args") or {}).get("skill") or "") for x in traj if x.get("tool") == "Skill"]}
                    if _助手 else None),
            # 术语(11-06):这一轮术语从哪来(那句话每种情形不同)、带了哪几条 —— 只有店长助手那条路上有;别的路上是 None
            术语=(dict(来源=state.get("术语来源"), 带了=state.get("术语带了")) if state.get("术语") else None),
            转人工=state.get("转人工"),
            意图=state.get("意图结果"),      # 11-09 第三期:{意图, 态(判出 / 判不出 / 调用失败), 原因, 用时ms, 模型};没挂版本 = None
            会话状态=dict(恢复说明=state.get("会话恢复") or [], 存=_存话),
            环境故障=_故障,
            # 难题分流看这两项(model_route.该升级吗):报过错的工具、调成功过的工具 —— 报错后同一个工具又调成功了算它自己纠正
            工具失败=[f.get("tool") for f in state.get("工具失败") or []],
            工具成功=[c.get("tool") for c in state.get("calls") or []],
            answer_turns=len(turns), text_all="\n\n".join(turns))


if __name__ == "__main__":
    q = sys.argv[2] if len(sys.argv) > 2 else "香云纱能不能做妆花?"
    k = sys.argv[1] if len(sys.argv) > 1 else "kb"
    r = asyncio.run(run(k, q))
    print(f"问:{q}\n")
    for t in r["trajectory"]:
        print(f"  ↳ {t['tool']}({json.dumps(t['args'],ensure_ascii=False)[:70]})")
    print(f"\n{r['text']}\n")
    if r.get("guard_blocked"):
        print("⚠ 回答体检打回过:")
        for v in r["guard_violations"]: print(f"   · {v['msg']}")
    u = r["usage"] or {}
    print(f"—— {r['seconds']}s · {r['model']} · 实价 ${r['cost_usd']} "
          f"(SDK 按 Claude 单价报 ${r['sdk_cost_usd']},不可用)\n   输入 {u.get('input_tokens')} 其中命中缓存 {u.get('cache_read_input_tokens')} · 输出 {u.get('output_tokens')}")
