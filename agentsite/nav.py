#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导航 —— **一份清单,所有页面共用。**

## 为什么要有这个文件

2026-09-25 用户报:「运维平台为什么有两个,而且两个的头部 tab 也不一致,很多功能还缺入口,
chat 进入平台后就回不来了」。查下来比他看到的更乱:

    · 17 个页面里**只有 7 个**带统一顶栏
    · 导航第一项写着「值班台」,点进去是 **station.html(智能助手对话页)**;
      而真正的值班台 duty.html **压根不在导航里** —— 名字和目标不是一回事
    · 面板 / 任务 / 着装人 / AI 调控中心 / 调试后台 / 实验对比,都有页面,导航上没有

根因是**导航是手写在 _shell.txt 里的一段 HTML**:加页面的人不会想起来去改它,
而漏改**不会报错** —— 只会让那个页面从此没人点得到。

所以改成登记制:**这份清单是唯一来源**,顶栏由它现渲染,
并且有一条检查断言「PAGES 里每一条都在这份清单里」——
新增页面不登记就红,而新增的那个人正是最需要被拦住的。

## 分组(2026-09-27 用户重新定的分工)

    工作台(这个站)  **只面向非开发工作人员,完成业务任务** ——
                    对话 / 值班 / 研判 / 面料学堂 / 方案 / 着装人 / 后台运营
    管理后台/       **所有 AI 调控** —— Prompt 版本、知识、旋钮、试跑、验收、评测、发布

⚠️ 原来的分组是「顶栏 = AI 那一层」,把试跑 / 验收 / 健康 / 调控中心都挂在员工顶栏上。
用户 2026-09-27:「工作台改为只面向非开发工作人员,完成业务任务,不涉及 ai 调控」。
六页已移交,见下面 `已移交管理后台`。**那张表不空,就说明搬家还没做完。**
给人看的那份在仓库根目录:`澜绣云裳agent-两个台的功能交割.md`。

⚠️ **「不挂顶栏」必须写理由。** 手机端、平板端、登录页是**另一批人**用的入口,
挂到员工的顶栏上只会让人点进去一脸茫然。**这些都是决定,不是遗漏** —— 写下来才分得开。
(调试后台和实验对比原来也在这张表里,理由是「从 /ai 进」。/ai 搬走之后那条理由
**过期了** —— 它们已挪进 `已移交管理后台`。**理由过期的登记比没有登记更误导。**)
"""

# (路径, 顶栏上的名字, 一句话它是什么)
顶栏 = [
    ("/",            "对话",       "智能助手主对话页(station)—— 五个角色都从这儿进"),
    ("/duty",        "值班台",     "今天该看什么:积压、超时、等你复核的"),
    ("/queue",       "研判队列",   "智能体交草稿、你签字;改判经总部运营审核后进评测集"),
    ("/fabric",      "面料学堂",   "面料学习 / 速记卡 / 现场练习 —— 从原来那个「面板」里拆出来的"),
    ("/scheme",      "方案配置",   "客户的定制方案(一个客户可以多条同时锁定)"),
    ("/store",       "到店经营",   "业务跟踪、预约顾客与同行人、今日监控、经营诊断、转化漏斗、陈列复盘和执行追踪"),
    ("/wearers",     "着装人",     "身体的生命周期(和会员生命周期不是一回事)"),
    ("/ops",         "后台运营",   "业务后台(客户 / 商品 / 交易 / 售后 / 系统…),自带左侧 10 大类"),
    # 用户 10-10:「日报 / 周报 / 月报在工作台里没有入口」—— 原来登记成「不挂顶栏、只从 chat 给的链接直达」,
    # 而只能从链接进的页面,没存过报告的人永远找不到它
    ("/report",      "经营报告",   "日报 / 周报 / 月报:生成、存档、确认、下载 PDF"),
]

# ── 交割做完了(2026-09-28):这六页**已经删掉**,见下面 `删掉的` ──────────
#
# 这张表在 09-27~09-28 之间装着「已经在管理后台有替代品、但工作台还没拆」的页面。
# 两边都做完之后它清空了 —— **而「清空」这个信号本身出过问题,值得留着这段话:**
#
# 原来写的完成判据是「这张表清空 = 搬家做完」。走完才发现它把两件事压成了一件:
#     管理后台造替代品(并行会话这一半)  ·  澜绣删掉旧页面(这一半)
# 于是「表还留着」在 09-28 上午的含义已经从「还没接」变成了「**接完了但还没拆**」——
# **同一个信号,两个完全不同的下一步。**
#
# > **一个信号承载两个含义时,它就不再是判据了。**
#
# 并行会话当时试过直接删这张表的登记来表达「接完了」,`nav_check` 当场红了,而且它是对的:
# 那条判据要求 `PAGES` 里每一页都有归宿,删登记只会让六页变成**无人认领**,
# 而页面文件和路由都还在。**「接完了」不能靠删登记表达,要删的是页面本身。**
已移交管理后台 = {}

# ── 删掉的页面(2026-09-25,用户:「后台合并后,废弃的页面帮我删干净」)──────
# `/chat`(工艺顾问单页)**已删**。判定依据 —— 逐条查过才删的:
#   · 它只支持 `kb` 一个角色,而 station 支持全部五个 —— **功能上是真子集**
#   · 它唯一独有的是一个评分条(读 `/api/chat-eval` 显示工艺问答的分数),
#     而 `/ai/evals` 现在把**所有**评测都列了,严格更强
#   · 没有任何检查依赖它;唯一还链着它的是 duty.html 那张卡,已改指主对话
# ⚠️ **留这条注释是为了防止有人又建一个。** 删掉的东西不写下来,
# 下一个人看不到「这条路走过、走不通」,只会重新走一遍。
删掉的 = {
    "/chat": "工艺顾问单页 —— station 支持全部五个角色,它只有一个;评分条由 /ai/evals 取代",
    # 用户 2026-09-25 看截图发现的:**面板和顶栏叠了两条导航**,而且比样式问题更深 ——
    # 面板里那条 nav 不是跳页面,是**页内切五个视图**:值班台 / 研判队列 / 面料学堂 /
    # 着装人 / 智能体健康。其中四个**已经有独立页了,取的还是同一批接口** ——
    # 同一件事两个入口、两个实现,而两边会各自演化。
    # 独立页那一版做得更全(研判队列有采纳/改判/升级整套、值班台能批量研判),
    # 所以删面板、把它独有的「面料学堂」拆成 /fabric。**一件事一个入口。**
    "/panels": "五合一的旧看板 —— 四个视图都有独立页了(同一批接口),独有的面料学堂已拆成 /fabric",
    # ── 2026-09-28 移交管理后台之后删掉的六页 ──────────────────────────
    # 用户 2026-09-27 定的分工:「工作台改为**只面向非开发工作人员**,完成业务任务,
    # **不涉及 ai 调控**」。六页在管理后台都有替代品(并行会话逐条点过)之后才删的。
    # ⚠️ 旧地址**没有直接 404**:`app.py` 的 `已搬走` 留了一层提示页(410 Gone),
    # 说清「搬到哪了」。用户拍的,理由是 **404 不区分「搬走了」和「站坏了」**。
    # 那层提示是临时的,两三周后连同 `已搬走` 一起删。
    "/workbench":   "单条试跑 —— 管理后台 `#/tryout`(`POST /prompt-runs` 早就有,只差界面)",
    "/acceptance":  "回归验收 —— 管理后台 `#/evals`。**「有分数」不等于「能当结论」**:"
                    "候选 + 基线 + 冻结的数据版本 + 判据版本,四个要同时在场",
    "/health":      "智能体健康 —— 管理后台 `#/health`。**数据靠 A3 上报**(`POST /feedback`):"
                    "采纳/改判发生在应用层,而管理后台**绝不反过来查澜绣的库**",
    "/ai":          "AI 调控中心 —— 拆了:trace/span → `#/traces`,判分器/评测 → `#/evals`。"
                    "它的「导出微调训练数据」后来补了去处:管理后台 `GET /datasets/{id}/export`"
                    "(2026-09-29 这边的 `/ai/export-finetune` 删了)",
    "/debug":       "调试后台 —— 管理后台 `#/traces`。**重建不是搬**:读的是管理后台自己的 traces/spans",
    "/experiments": "实验对比 —— 管理后台 `#/compare`。**先判可比,再给数**:"
                    "换了题或换了判据的两轮不给分数对比 —— 并排两个不可比的数,"
                    "读的人会算出一个差值,而那个差值可能全来自题目或评分方式",
}

# 路径 → 为什么不挂顶栏。**每一条都是决定,不是遗漏。**
不挂 = {
    "/login":       "登录页 —— 没登录的时候才看得见它,挂在顶栏上是循环",
    "/m":           "**客户**手机端自助预约(唯一不用登录的入口)—— 不是给员工的",
    "/pad":         "顾问在平板上看单子的那一版 —— 换设备用,不换页面",
    "/tasks":       "任务列表 —— 从对话页顶栏和值班台进,不再占一格顶栏",
    "/contract":    "订单确认书 —— 一张单一份,从确认下单给的链接直达;不是一个要逛的页面",
    "/triage-board": "研判质量看板(10-19)—— 总部和店长隔一阵看一次,不是天天用的;从研判队列页顶上的「质量看板」进",
    "/triage-settings": "研判设置(10-19)—— 只有总部运营改、一年改不了几次;从研判队列页顶上的「研判设置」进,不占一格顶栏",
}


# 导航的样式也在这儿 —— **结构和样式同一个来源**。
# 2026-09-25 之前它有 5 份拷贝(_shell.txt + chat/scheme/workbench/acceptance 各一份),
# 而拷贝之间已经漂了:四个页面的导航都还是 7 项的旧版,第一项还指着错页面。
# 那几个变量(--paper/--ink-2/…)由各页自己的配色定义提供 —— ⚠️ **而 5 个挂导航的页面里 4 个没定义 --paper**
# (面料学堂用的是 --surface),于是导航**没有底色、是透明的**,一滚动底下的内容就从导航里透出来(用户 10-14 截图)。
# 所以每个变量都带兜底:先找这一页自己的同类变量,再落到固定色。
样式 = """.sitenav{display:flex;align-items:center;gap:4px;flex-wrap:wrap;padding:0 26px;height:52px;
 background:var(--paper,var(--surface,#fff));border-bottom:1px solid var(--line,#e5e2dc);position:sticky;top:0;z-index:50;
 font-family:var(--sans,inherit);font-size:13.5px}
.sitenav a{color:var(--ink-2,var(--muted,#555));text-decoration:none;padding:6px 12px;border-radius:4px}
.sitenav a:hover{background:var(--paper-2,var(--surface2,#f3f1ed));color:var(--dye,var(--accent,#8a2b3b))}
.sitenav a[aria-current]{background:var(--dye-soft,var(--accent-soft,#f6e9ec));color:var(--dye,var(--accent,#8a2b3b));font-weight:600}
.sitenav .brand{font-weight:600;color:var(--ink,inherit);margin-right:10px;padding-left:0}
.sitenav .brand{display:inline-flex;align-items:center;gap:8px}
.sitenav .brand-mk{width:22px;height:22px;border-radius:5px;object-fit:cover;display:block}
/* 占位符没被替换时(比如这份页面被旧端口直接吐出来),整条自己藏起来。
   CSS 的 :empty 不把注释算成内容,所以 `<nav><!--占位--></nav>` 正好是空的。 */
.sitenav:empty{display:none}
.sitenav a.ops{margin-left:8px;border:1px solid var(--line,#e5e2dc);color:var(--dye,var(--accent,#8a2b3b))}
.sitenav a.ops:hover{background:var(--dye-soft,var(--accent-soft,#f6e9ec))}
.sitenav .core{margin-left:auto;color:var(--ink-3,var(--faint,#888));font-size:11.5px;font-family:var(--mono,inherit)}
.sitenav a.ops{margin-left:8px;border:1px solid var(--line,#e5e2dc);color:var(--dye,var(--accent,#8a2b3b))}
.sitenav a.ops:hover{background:var(--dye-soft,var(--accent-soft,#f6e9ec))}
.sitenav{height:auto;min-height:52px;padding-block:6px}
@media(max-width:1320px){.sitenav .core{display:none}}
@media(max-width:800px){.sitenav{position:relative;padding:8px;gap:3px}.sitenav a{padding:5px 8px}.sitenav .brand{width:100%}.sitenav a.ops{margin:0}}"""


# 品牌标志(用户 2026-11-18 给的 logo,原图 docs/品牌/澜绣云裳-logo-512.png;这里是 96px 的内嵌版,约 4.5KB)。
# 内嵌而不是走图片路由:运营平台没有通用静态目录,为一张小图开路由反而多一处要守的口。
# app.py 用同一个常量注入标签页图标 —— 两处只认这一份。
LOGO = "data:image/jpeg;base64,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"


def 顶栏html(当前=None, 带样式=True):
    """现渲染顶栏。**不生成文件** —— 生成物会漂,而漂了不报错。"""
    def esc(s): return (s or "").replace("&", "&amp;").replace("<", "&lt;")
    出 = [f'<a class="brand" href="/"><img class="brand-mk" src="{LOGO}" alt="">澜绣云裳 · 智能运维平台</a>']
    for 路, 名, 说 in 顶栏:
        cur = ' aria-current="page"' if 路 == 当前 else ""
        外 = ' class="ops"' if 路 == "/ops" else ""
        出.append(f'<a href="{路}" data-p="{路}" title="{esc(说)}"{cur}{外}>{esc(名)}</a>')
    出.append('<span class="core">内核 Claude Agent SDK · 工具经 MCP 挂载</span>')
    头 = f"<style>{样式}</style>\n  " if 带样式 else ""
    return 头 + "\n  ".join(出)


def 全部登记的():
    # ⚠️ `已移交管理后台` 也算**登记过** —— 否则「每个页面要么挂顶栏、
    # 要么写明为什么不挂」那条检查会把这六页报成「没入口」,
    # 而它们不是没入口,是**换了地方**。
    return {路 for 路, _, _ in 顶栏} | set(不挂) | set(已移交管理后台)


if __name__ == "__main__":
    print(f"顶栏 {len(顶栏)} 项(**全是业务,不含 AI 调控**):",
          "、".join(名 for _, 名, _ in 顶栏))
    print(f"明确不挂 {len(不挂)} 项:")
    for 路, 为什么 in 不挂.items():
        print(f"   {路:14s} {为什么}")
    print(f"已移交管理后台 {len(已移交管理后台)} 项(**这张表不空 = 搬家还没做完**):")
    for 路, 为什么 in 已移交管理后台.items():
        print(f"   {路:14s} {为什么}")
