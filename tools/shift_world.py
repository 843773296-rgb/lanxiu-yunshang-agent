#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把演示世界整体平移到某一天 —— 业务 2026-09-24 定:**世界跟着真实日期走。**

## 为什么

以前这套数据钉在 2026-08-31(seed.py 写死),而机器今天是别的日子。于是:

    问「下一周的订单」→ 按 08-31 算是 09-01~09-07,有 4 单要发货
                      → 按真实今天算是 09-25~10-01,**一条都没有**
    而「一条都没有」和「这家店下周真的没活」在页面上长得一模一样。

用户当场撞到并拍板:**改成跟着真实日期走,每天把世界往前挪一天。**
(我摆过代价:评测基线跨天不可比、历史记录的绝对日期每天在变。他仍然选这个,
 理由是数据要能用 —— 这是他的决定,记在这儿免得以后有人以为是顺手改的。)

## 为什么是「平移」不是「重建」

平移保持**一切相对关系不变**:两单相隔几天、签收满没满 15 天、量体过没过期,
挪多少天都一样。所以:

  · 夹具不会坏(订单号是流水号,不含日期;间隔全都保持)
  · 几秒钟就跑完,而全量重建要几分钟 —— **每天一次的活,得便宜**
  · 数据分布、单量、异常样本一个不少

代价照实说:**历史记录的绝对日期每天在变** —— 今天记着「6 月 1 日那笔退款失败」,
明天它是 6 月 2 日。所以评测基线要记「数据日期」,不同数据日期的两次不许直接比。

## 哪些日期动、哪些不动(**这里有判断,所以是登记制**)

  ① **整列都是日期的** —— 机械识别,全部平移。115 列,判据是「这一列的值 100% 是日期」。
     不用手工登记:新表新列会自动跟上,而**漏掉一列的表现是「这张表停在过去」**,
     不会报错。机械识别在这件事上比手工名单可靠。
  ② **文字里埋着日期的** —— 要人判断,必须登记。判据是:
     **这句话是不是在复述某个结构化日期**。是 → 跟着挪(不挪就和同一行的字段自相矛盾);
     不是 → 不动。
  ③ **来路日期一律不动** —— 「业务 2026-09-20 定」记的是**人哪天拍的板**,
     不是世界里发生的事。世界挪了,人拍板的日子没挪。

⚠️ 没登记又混着日期的列 → **红**。不猜。

## 可以反复跑

meta 里记着世界现在停在哪一天,每次只挪「目标 − 现在」那么多天。
跑两次不会挪两次 —— 第二次的差是 0。
"""
import os, re, sqlite3, sys
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
import sys as _sys_db; _sys_db.path.insert(0, os.path.join(ROOT, "backend"))
from dbpath import 路径 as _库路径   # 11-28 库路径单源第 22 批
DB = _库路径()
# ⚠️⚠️ **`DB` 是「真库」的定义,命令行的 `--db` 不许重绑它。**
# `tools/oplog_unshift.py` 里 `--db` 是模块级重绑 `DB` 的(那个脚本里没问题),
# 照抄到这里会把下面那道守卫**反过来**:平移末尾 `if 天 and 是真库(db)` 才去跑
# 「按星期重算」,而那几个重算脚本只认死真库、没有 `--db`。
# `DB` 一被重绑成副本路径,判断就成立了 —— **在副本上平移,却去改了真库**,
# 而那是本脚本最不该干的一件事。所以 `--db` 只进 `main`,从参数一路传下去。
# 这套数据当初照哪一天写的 —— 库里还没有 meta 时按它算
基准 = "2026-08-31"


def 是真库(db):
    """`--db` 指的是不是真库本身 —— **按路径指向判,不按字符串相等判**。

    `--db backend/lanxiu.db` 指的就是真库,而它和 `DB`(绝对路径)**字符串不等**。
    用 `db == DB` 的话,这种写法会让「平移后重算」被**静默跳过** ——
    排班还照旧的星期边界排着,而**那种数据看起来完全正常**
    (实测过一次同形的:挪 24 天,周一变周四,8 个人周当场破「每周至少休 1 天」,
     而每一行单看都对)。
    """
    try:
        return os.path.realpath(db) == os.path.realpath(DB)
    except OSError:
        return False


def 标记路径(db):
    """互斥标记跟着**被平移的那个库**走,不跟着 `DB` 走。

    原来写的是 `os.path.dirname(DB)` —— 开了 `--db` 之后那就错了:
    在副本上平移会去占真库的标记,于此同时**真库的每日平移会被一个
    根本没在动真库的进程挡住**,而报错长得和「真有人在平移真库」一模一样。
    副本在别的目录 → 标记落在副本目录,互不相干;
    副本要是放在 `backend/` 里(和真库同目录),两者**本来就该互斥** ——
    同一个目录下同时跑两次平移,`.shifting` 挡住是对的。
    """
    return os.path.join(os.path.dirname(os.path.abspath(db)), ".shifting")

# 整列日期的判据。**要容得下 `2026-02-16 9:16` 这种单位数小时** ——
# 第一版写的是 `\d{2}:\d{2}`,于是 edit_log.ts(542 条)被判成「文字列」漏掉了,
# 而它是一个不折不扣的时间戳列。**格式写严一点点,就会把一整张表留在过去。**
整列日期 = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{1,2}:\d{2}(:\d{2})?)?$")
任一日期 = re.compile(r"\d{4}-\d{2}-\d{2}")

# ── 登记:**整列日期、但不许跟着挪**的列 ──────────────────────────────
#
# 2026-10-09 加的。平移器**从格式上分不出**两种日期:
#   · 「世界里发生的事」(订单创建、预约开始)→ 该跟着挪
#   · 「真实世界里什么时候操作的」(运维台账)→ **不该挪**
# 它们都是 `YYYY-MM-DD HH:MM`,在表上长得一模一样。
#
# **而挪它的后果比「日期偏了」更隐蔽**:平移在把这一列 +1 的同时也把
# `world_today` +1,所以「机器时钟 − 世界日期」这个差值**被永久冻住、永不衰减**。
# 实测 `op_log`(4384 行):
#     583 行 @ +31 天  ← 重建刚把世界设回基准(2026-08-31)那会儿写的
#     230 行 @ +1 天   ← 当天平移之前写的
#    3571 行 @ 0 天    ← 平移之后写的
# 于是运维台账里有 813 行**永远停在世界的未来**,而它记的本该是「谁什么时候点了这一下」。
#
# > 一列「故意用真实时钟」的时间,和一列「该跟着世界挪」的日期,
# > **在格式上长得一模一样** —— 平移器认不出区别,
# > 于是把一次性的时钟差变成了**永久偏移**。
#
# ⚠️ `backend/oplog.py` 用机器时钟是**故意的**(注释:台账记运维痕迹,
#    不是演示世界里的事)。两个决定各自都对,**撞在一起才出问题**。
# ⚠️ 这里登记的列**不进 `纯`**,所以不会被 update 碰到;
#    而 `查()` 的自洽判定只对 `max(ordr.created)` vs `world_today`,**不看这些列**,
#    所以排除它们不会让自洽判定红(核过)。
整列日期不挪 = {
    # 顾客一次性链接(11-14,台账第四十四条):**真实时钟** —— 链接是真实世界里的凭证,「7 天过期」按真实的 7 天算。
    # 跟着世界挪的话,每天平移把 expires_at 往后推一天,链接**永远不过期**,而且没有任何报错(同 plan_on_shelf 那个病)
    "customer_link.created_at": "顾客链接发出时间 —— 真实时钟,运维痕迹(同 op_log.ts)",
    "customer_link.expires_at": "顾客链接过期时间 —— 真实时钟;挪了链接就永远不过期",
    "customer_link.used_at": "顾客用链接的时间 —— 真实时钟",
    "customer_link.void_at": "重发时旧链接作废的时间 —— 真实时钟",
    "product.plan_on_shelf":
        "**计划**上新日(新品上市日历读它;用户 2026-10-10 要的)。跟着挪的话,"
        "平移每天把世界和计划**一起**往后推一天,`计划 − 今天` 恒定不变 —— "
        "**那一天永远不会到来**,「每周放 2 件」永远不会发生,**而且没有任何报错**。"
        "(活证明:整库挪 200 天,19 条逾期任务一条不增不减,因为 end_ts 和 world_today 一起挪。)"
        "不挪之后,放出规则是**纯日期驱动**的(`待上架 AND plan_on_shelf <= 世界今天`),"
        "脚本不用记「放到第几件」那种状态,**数据本身就是排期表**。"
        "⚠️ 它也**绝不能**进 backend/worldclock.py 的 `已发生的时间列` —— "
        "那份清单是平移前置闸的判据,计划日期按定义在未来,登记进去的后果是"
        "**每日 05:10 的平移天天失败**,而报错会说「已经发生的事落在未来」",
    # 库结构迁移(11-14,清单第四条):记「这个库什么时候被改了结构」—— 机器时钟,运维痕迹。
    # 挪了的话版本表会显示迁移做在世界的未来,和 op_log.ts 同一个病
    "schema_version.applied_at": "迁移做到这个库上的时刻 —— 真实时钟(backend/migrate.py 的 DDL 注释)",
    "op_log.ts": "操作台账记的是「真实世界里谁什么时候点了这一下」—— 运维痕迹,"
                 "不是演示世界里发生的事(见 backend/oplog.py 的注释:它用机器时钟是故意的)。"
                 "跟着挪会把一次性的时钟差冻成永久偏移",
    # 研判运行记录(2026-10-18 做,10-19 补登记):心跳和运行阶段用**机器时钟**,量的是 8770 那个进程活没活着。
    # 跟着挪的话,每天平移把心跳往后推一天 → 心跳落在「未来」→ `执行线程在吗` 算出负的间隔,
    # **执行线程死了也显示活着**,跑到一半的永远标不成中断。和 op_log.ts 同一个病
    "triage_worker.beat": "执行线程的心跳 —— 机器时钟,量进程死活(backend/triage_run.py 顶部注释)",
    "triage_run.created": "研判运行记录的提交时刻 —— 机器时钟,同 triage_worker.beat",
    "triage_run.started": "同上:执行线程领到这一条的时刻",
    "triage_run.finished": "同上:这一条跑完 / 失败 / 中断的时刻",
    "triage_run.stage_at": "同上:最近一次换阶段的时刻",
    "triage_trial.ran_at": "隔离试运行跑的时刻 —— 机器时钟,运维动作不是演示世界里的事(backend/triage_trial.py)",
    # 闸四影子台账(2026-10-20 建表时一起登记)。这三列全是**真实时钟** ——
    # 影子跑、回填、判定都是运维动作,不是演示世界里发生的事。
    # ⚠️ 而这张表的轨别**正是靠「影子跑那一刻人工档是不是空的」算出来的**,
    # 刻意不比时间戳,理由就是这个:库里的 `handled_at` 是演示世界的钟、
    # `ran_at` 是真实时钟,**相减是在比两个钟,而那个差值看起来完全像个正常的数**。
    # 这三列要是跟着挪,一次性的时钟差会被冻成永久偏移(同 op_log.ts 那个病)。
    "rating_shadow.ran_at": "影子跑那一条的时刻 —— 机器时钟(agent/triage_shadow.py)",
    "rating_shadow.human_filled_at": "人工那一侧回填进台账的时刻 —— 同上",
    "rating_shadow.judged_at": "判定算出来的时刻 —— 同上",
}

# ── 登记:文字里埋着日期的列,挪还是不挪 ────────────────────────────
文字里也挪 = {
    # 2026-11-29 补:建表(11-28)时是空表扫不出来,05:10 第一次扫浏览意向写进 24 行,当天推前门禁才显形 —— 正是上面那句
    "browse_intent_recall.basis": "浏览意向回捞的凭据 JSON,「窗口」写着那 7 天(2026-11-23–2026-11-29),"
                                  "复述的是同一行 created 和 mp_event.ts —— 浏览明细跟着世界挪,窗口不挪就对不上它算的那几次浏览",
    # 2026-12-11 补:交付回访 / 同户家人 / 去年同期三种新来源当天上线,依据里写着「定制单在 2026-11-20 完成」「去年 2025-12-27 来做过」。
    # 本机门禁是绿的(真库里还没有这几行),CI 从零建库、造数真跑过每日上新才红 —— 和上面 browse_intent_recall 那次一模一样。
    # 三列都是同一句依据的三份:商机的下一步、提醒的明细、回捞凭据。复述的是订单的完成日 / 下单日,订单跟着世界挪,依据不挪就对不上那一单。
    "opportunity.next_step": "机器开的待确认商机的下一步 = 依据原话(「定制单 … 在 2026-11-20 完成,到现在 21 天」),"
                             "复述的是 ordr.finished_at / created —— 订单跟着世界挪,这句不挪就对不上;「到现在 N 天」两头一起挪,天数不变",
    "opportunity_task.detail": "提醒明细 JSON(完成日 / 去年下单日 / 单号),同 opportunity.next_step,复述的是同一单的日期",
    "infer_recall.basis": "交付回访 / 同户家人 / 去年同期的凭据 JSON(完成日 / 去年下单日),同 browse_intent_recall.basis",
    "schedule.note": "任务说明里复述的是世界里的日子(11-13 公海知会写着「最后一次接触是 2024-08-02」、"
                     "待改派写着那天的单)—— 接触日跟着世界挪,说明不挪就和客户档案对不上;"
                     "「已过 N 天」两头一起挪,天数不变",
    # 2026-10-15 补的。这张表**之前一条数据都没有**,所以这两列从来没被扫到过 ——
    # 补了 56 份确认书(用户拍:10-10 之后已确认的单要有书面约定)之后它们才显形。
    # > 一个「这一列不含日期」和一个「这张表是空的所以扫不出来」,
    # > **在扫列的结果上长得一模一样。**
    "order_contract.body": "订单确认书正文里写着「确认日期 2026-10-10」,"
                           "复述的就是同一行的 created_at 和这张单的 paid_at —— "
                           "不挪的话,顾客手里那份确认书上的日期和订单确认日期**自相矛盾**;"
                           "和 order_mix_batch.payload(订单快照 JSON)、"
                           "store_report_doc.body(报告正文)同一个道理",
    "factory_msg.reason": "「工厂接单,承诺 2026-09-24 完工」复述的就是同一行的 promise_date —— "
                          "不挪的话,同一条记录里结构化字段和它自己的说明**互相矛盾**",
    "op_log.reason": "派工记录里写着上门时间(「2026-10-04 14:00 → 16:00」),"
                     "它复述的是 task 上的时间",
    "order_mix_batch.payload": "订单快照的 JSON,里面是那一单当时的各个时间点",
    "daily_fresh_batch.原值": "每日上新改一行之前的原值快照(JSON),里面是那一行当时的各个时间点 —— "
                              "和 order_mix_batch.payload 同一个道理:要拿它写回去,"
                              "它就得和那一行现在的日期在同一套世界里",
    "store_report_doc.body": "经营报告正文(店长存的日报 / 周报 / 月报)里写着报告期和各种日期 ——"
                             "同一行的 period_start / period_end 跟着挪,正文不挪就自相矛盾(「上周 9/28—10/4」对不上已经挪过的报告期)",
    "store_report_doc.pack": "保存时冻结的取数包(JSON),里面是那一期的区间、截至日、环比上一期 —— 同上,要和报告期同一套世界",
    # ── 研判草稿里的日期(2026-10-11 登记)──────────────────────────
    # 这五列是**模型写的草稿正文**,里面的日期**全是在复述业务事实**:
    # 「微信支付渠道在 2026-07-12 14:xx 返回…」复述 payment_flow.ts、
    # 「押金于 2026-07-20 10:xx 创建」复述 deposit、
    # 「C21006 建档时间更早(2025-04-11)」复述 customer.created ——
    # 而这几列**都会跟着平移**。草稿不挪的话,**研判结论会引用一个已经不存在的时间**,
    # 而那条结论本身看起来完全正常(四段齐、证据条条有)。
    # > 一条「证据对得上」的研判,和一条「证据指向挪走之前那个世界」的,
    # > **在那四段文字上长得一模一样** —— 只有拿它去对库才看得出来。
    "task.summary": "工单处理记录。10-16 之前 `ops.save_triage()` 把研判根因前 60 字写进这一列"
                    "(之后不再写),现存的仍和 triage.ai_root_cause 是同一句话的两份,还原之前那一列挪这一列就得一起挪",
    "triage.ai_root_cause": "研判根因,复述的是押金 / 支付流水 / 退款轨迹上的时间",
    "triage.ai_action": "建议动作,里面引用具体单据和时间点(「同步最终完成时间戳为 …」)",
    "triage.ai_evidence": "证据清单 —— 逐条列着业务记录的时间,是这五列里日期最密的一列",
    "triage.ai_text": "草稿全文(上面三段的来源),同一个道理",
    "triage_trial.ai_text": "隔离试运行的草稿全文(2026-10-20 起)—— 和 triage.ai_text 同一个道理:复述的是单据上的时间",
    # 闸四影子台账的草稿全文(2026-10-20 登记)。和 triage_trial.ai_text 同一个道理:
    # 里面的日期**全是在复述业务事实**(「签收于 2025-12-30,当场试穿核码合身」
    # 复述的就是 pickup 上的时间),而那些列都跟着挪。
    # 📌 **这一条是个判断,不是照抄,所以把反面也写下来**:
    # 另一种读法是「台账是评测产物,内容本身不该跟着数据动」(truth.expected_evidence 就登记在不挪那边)。
    # 选「也挪」的理由是两种失真里哪种更毒:
    #   · 挪了 → 原文的日期不再是模型当时写的字,但它和当前库自洽;
    #            而 `ran_at` 不挪,**真实时刻还在**,要还原推得回去。
    #   · 不挪 → 原文引用的日期在库里找不到了,**读的人会以为模型胡编了一个日期** ——
    #            把一个好答案读成幻觉,而那正是这张台账要量的东西。
    # 后一种更毒,所以跟着挪。
    "rating_shadow.ai_text": "影子跑的草稿全文 —— 复述的是签收 / 返修 / 评价上的时间,"
                             "同 triage_trial.ai_text;反面理由见上面那段注释",
    "triage_trial.ai_root_cause": "试跑草稿里切出来的根因,同上",
    "call_audio.consent_basis": "「客户 2025-04-03 接受了服务条款 v2.3」复述的是 terms_accept.accepted_at —— "
                                "那一列跟着挪,这句不挪就自相矛盾(业务拍板日期故意不写进这句,见 recording_terms.默认同意依据)",
    # ── 2026-10-14:造数把「取行集指纹」和「行数」写进 world_meta 之后 ──────
    #
    # `world_meta.v` **以前整列都是日期**(world_today / shifted_at / 基准 /
    # rating_built_on),所以它不在任何登记表里 —— 按「整列日期」默认挪。
    # 往里写了 `rating_rowset_fp`(16 位 hex)和 `rating_rowset_n`(行数)之后,
    # 这一列**就变成「混着日期」了**,于是平移按设计拒绝往下走(不猜)——
    # 而那会让每天 05:10 的定时任务直接失败。
    #
    # 登记在「也挪」这一边,**行为和以前一模一样**:
    # 日期值照旧跟着挪(它们记的就是这个演示世界的日期),
    # 而指纹和行数里一个连字符都没有,`^\d{4}-\d{2}-\d{2}` 匹配不到它们。
    #
    # ⚠️ 这条红**本机门禁结构上抓不到**:本机库的 world_meta 里压根没有这两个键,
    # 因为在共享库上跑造数**等于换考卷**(题集真值就是那批档位),所以从来只在
    # 库副本上跑 —— CI 从零建库才会真写进去。
    # > **本地自证 ≠ 独立复现** —— 本机跑的是同一个旧库。
    # 补法在 `backend/rating_rebuild_check.py`:它在**副本上跑完造数**之后
    # 核一遍这一列的登记状态,这样本机也抓得到。
    "world_meta.v": "这个演示世界的元信息。日期值(world_today / shifted_at / 基准 / "
                    "rating_built_on)记的**就是世界里的日期**,要跟着挪;"
                    "而 rating_rowset_fp / rating_rowset_n 是造数输入的指纹和行数,"
                    "里面没有日期,挪不到它们。"
                    "⚠️ 往这一列再写别的键之前想一句:那个值里有日期吗?"
                    "有、而且不该跟着挪的话,这一条就要重新判",
}
文字里不挪 = {
    # ── Skill 管理后台的两张表(2026-10-23 建表当天就登记)─────────────────
    #
    # 这几列**全是人当时写下的原话**(谁负责、什么时候该触发、边界在哪、
    # 失败了怎么办、为什么归这一类、改动前后长什么样、为什么改)——
    # 里面的日期是**那句话的内容**,不是「世界里发生的事」。挪了就是改写历史记录:
    # 一条写着「10-15 前只给店长」的边界说明,明天变成「10-16 前」,
    # **而没有任何人改过它**。同 craft.src_name(出处名里带核对日期)。
    # ⚠️ 只有 `skill_cfg.updated` / `skill_cfg_log.at` 是整列日期(世界时间),
    #    它们**该跟着挪**,所以不在这张表里 —— 整列日期默认就是挪的。
    #
    # ⚠️⚠️ **为什么建表当天就登记,而不是等它红**:`shift_world` 的「必须登记」
    # 靠 `扫列()` 现扫库里的值认出来,而**空表扫不出任何东西**。
    # 不登记现在照样绿;等哪天真有人填了一条带日期的说明,
    # **那天凌晨 05:10 平移直接拒跑**,而那时没人会想到是几周前建的表。
    # > **「这一列不含日期」和「这张表是空的所以扫不出来」,
    # > 在扫列的结果上长得一模一样。**
    # 这个仓库踩过一次:`order_contract` 那两列之前一条数据都没有,
    # 补了 56 份确认书之后才显形(理由记在 `文字里也挪` 那段开头)。
    "skill_cfg.owner": "谁负责这个 Skill —— 人填的原话,同下面几列",
    "skill_cfg.roles": "给哪些角色用 —— 人填的原话",
    "skill_cfg.trigger_when": "什么时候该触发 —— 人填的原话,里面的日期是那句话的内容",
    "skill_cfg.trigger_not": "什么时候不该触发 —— 同上",
    "skill_cfg.output_contract": "输出要长什么样 —— 同上",
    "skill_cfg.boundary": "边界(不许做什么)—— 同上。"
                          "一条写着「10-15 前只给店长」的边界,挪了就变成另一条规矩",
    "skill_cfg.on_failure": "失败了怎么办 —— 同上",
    "skill_cfg.category_why": "为什么归这一类 —— 同上",
    "skill_cfg.release_notes": "这一版改了什么 —— **发布说明是写给人看的历史**,挪了就是改历史",
    "skill_cfg_log.before": "改之前长什么样(快照原文)—— **原话就该是原话**",
    "skill_cfg_log.after": "改之后长什么样(快照原文)—— 同上",
    "skill_cfg_log.why": "为什么这么改 —— 人当时写下的理由",
    # ── MCP 服务与工具管理那两张表(2026-10-23 建表当天就登记,同上)──────
    # ⚠️ `before` / `after` 是 **JSON 文本**,而这**更要登记**:
    # `_挪文字` 不认 JSON,它只认「像日期的串」—— JSON 里的日期字段照样被挪走。
    # 而这两列是「改动前 / 后长什么样」的**快照**:挪了它就不是快照了,
    # 而**一份被挪过的快照和一份真快照,在那段 JSON 上长得一模一样**。
    "mcp_tool_cfg_log.before": "改之前那个工具的配置长什么样(JSON 快照原文)——"
                               "**原话就该是原话**;同 skill_cfg_log.before",
    "mcp_tool_cfg_log.after": "改之后长什么样(JSON 快照原文)—— 同上",
    "mcp_tool_cfg_log.why": "为什么停用 / 改超时 / 改限流 —— 人当时写下的理由",
    # ── 版师核档差的理由(2026-10-23 建表当天就登记,同上)──────────────
    # 「按 GB/T 1335-2026 量过三件成衣」这种句子里的日期,是**那句话的内容**,
    # 不是世界里发生的事 —— 挪了就等于改写版师当初写下的依据。
    # 同 craft.src_name(出处名里带核对日期)。
    "grade_diff_check.why": "版师核这条档差凭什么 —— 人当时写下的原话,挪了就是改依据",
    # ── 知识问题处理入口的三张表(2026-10-23,复审第 4 节 E;并行会话建)────
    # 同上:都是**人当时写下的原话**,里面的日期是那句话的内容,不是世界里发生的事。
    "kb_rag_record.question": "员工当时原样问的那句话 —— 挪了就是改他问过什么",
    "kb_rag_record.issue_note": "这条检索有什么问题 —— 维护人当时写的",
    "kb_rag_record.revised_note": "怎么改的 —— 同上",
    # ⚠️ `revised_version` 要特别说一句:**结构上只护得住带后缀的版本号。**
    # 长成 `2026-10-23.1` 的话,`_挪文字` 里那条「日期后紧跟 `.数字` = 版本号」会护住它;
    # 可长成光秃秃的 `2026-10-23`,**它和一个日期一模一样,谁也分不出来** ——
    # 所以这一列登记成「不挪」是第一道,**第二道得在写口上钉**(别让整串就是一个日期),
    # 那一半归并行会话。两道网各守一半。
    "kb_rag_record.revised_version": "改到哪一版 —— 是来路不是世界里发生的事",
    "kb_rag_record_log.before": "改之前长什么样(快照原文)—— 原话就该是原话",
    "kb_rag_record_log.after": "改之后长什么样(快照原文)—— 同上",
    "kb_rag_record_log.why": "为什么这么改 —— 人当时写下的理由",
    # ── 报告受控模板(2026-10-23,复审第 4 节 C;并行会话建)──────────────
    "report_template_ver.name": "这一版模板叫什么 —— 人起的名字",
    "report_template_ver.why": "为什么出这一版 —— 人当时写下的理由",
    # ⚠️ 下面这六列**今天还不存在**(并行会话正要建),而这是**有意的顺序**:
    # **先登记、后建列。** 机制上不对称 ——
    #   列还没建时登记:最坏一行「登记过却没扫到」的提示,无害;
    #   列建好了才登记:只要有人填了一条带日期的 why,**凌晨 05:10 平移当场拒跑**,
    #   而那时候没人会把它和几天前建的那张表联系起来。
    # 同上面 skill_cfg 那几列(建表当天就登记)的理由。
    "report_template_ver.trial_why": "为什么让它试行 —— 人当时写下的原话,同 .why",
    "report_template_ver.publish_why": "为什么正式发布 —— 同上",
    "report_template_ver.withdraw_why": "为什么撤回这一版 —— 同上。"
                                        "一条写着「10-20 那批报告有误」的撤回理由,"
                                        "挪了就变成在说另一批报告",
    "report_template_ver.trial_by": "谁让它试行的 —— 人名/工号,不含日期也登记:"
                                    "**登记一列的成本是一行,不登记的成本是一次凌晨拒跑**",
    "report_template_ver.publish_by": "谁发布的 —— 同上",
    "report_template_ver.withdraw_by": "谁撤回的 —— 同上",
    # ── 操作台账的「从什么改成什么」和上下文(2026-10-23,报告期对齐要写痕迹)──
    #
    # ⚠️ **这三列今天扫不出来,不代表它们不含日期** —— 只是现有的 `ctx` 里
    # 碰巧没有日期。报告期对齐那条痕迹一写进去(`旧起`/`旧止`/`新起`/`新止`),
    # 它当场变成「混着日期」,**而没登记的混着日期列会让凌晨 05:10 平移直接拒跑**。
    # > **「这一列不含日期」和「这一列碰巧还没有日期」,在扫列的结果上长得一模一样。**
    #
    # ⚠️⚠️ **同一张表的 `reason` 登记在「文字里也挪」,而这三列在「不挪」——
    # 这不是前后矛盾,而且这条区分必须写在这里**,否则下一个人看到
    # `reason` 在「也挪」里,会顺手把 `ctx` 一起搬过去。
    # 分开它们的唯一依据是 **那个日期在说谁**:
    #   · `reason` 复述的是**被操作的那件事**(「上门时间 2026-10-04 14:00 → 16:00」)
    #     —— 那是演示世界里发生的事,世界挪了它就该挪;
    #   · `frm` / `too` / `ctx` 记的是**这次操作本身**(把报告期从 A 改成 B)
    #     —— 和 `op_log.ts` 同一类:运维痕迹,挪了就是改写「当初改成了什么」。
    # 一份被挪过的痕迹和一份真痕迹,在那段 JSON 上长得一模一样。
    "op_log.frm": "这次操作**之前**是什么值 —— 运维痕迹,同 op_log.ts;"
                  "挪了就是改写「当初是从什么改的」",
    "op_log.too": "这次操作**之后**是什么值 —— 同上",
    "op_log.ctx": "这次操作的上下文(JSON)—— 运维痕迹。"
                  "⚠️ `_挪文字` 不认 JSON,它只认「像日期的串」,"
                  "所以 JSON 里的日期字段照样会被挪走;"
                  "而这一列正是报告期对齐要写 `旧起/旧止/新起/新止` 的地方。"
                  "⚠️ 别照着同表的 `reason`(登记在「也挪」)推 —— 判据是"
                  "**那个日期在说谁**:reason 说被操作的业务对象,ctx 说这次操作本身",
    "order_contract.terms_ver": "条款版本号 `2026-10-10.2` 记的是**业务哪天拍的板**(来路),"
                                "不是世界里发生的事 —— 世界挪了,人拍板那天没挪。"
                                "跟着挪的话,同一份条款会每天换一个版本号,"
                                "而「版本变了」正是用来判断条款改没改的那个信号;"
                                "同 color_family.note / craft.src_name",
    "daily_fresh_batch.batch": "批次号 `daily_fresh/<日期>` 记的是**哪一次跑的**(那一天的世界日期)——"
                               "是来路,不是世界里发生的事。跟着挪的话,昨天那一批会被今天的"
                               "`批次(今天)` 认成自己那一批、当场回滚掉 —— "
                               "**而「昨天造的数据被撤掉」和「今天什么都没造」在行数上长得一模一样**",
    # ── 闸四影子台账里的两列「来路」(2026-10-20 建表时一起登记)──────────
    "rating_shadow.batch": "批次号 `shadow/<真实时刻>` 记的是**哪一次跑的**(真实时钟)——"
                           "是来路,不是世界里发生的事;同 daily_fresh_batch.batch。"
                           "跟着挪的话,一次影子跑的批次号会每天变一个样,"
                           "**而批次号正是用来把一轮的结果找回来的那个键**",
    "rating_shadow.prompt_ver": "这一轮用的提示词版本 + 「调了 / 没调 service_records」那一句,"
                                "里面的日期是**来路**(哪一版提示词)——"
                                "记的是代码哪天定的,不是世界里发生的事;同 order_contract.terms_ver",
    "color_family.note": "「(业务 2026-09-20 定)」是**来路** —— 记的是人哪天拍的板,"
                         "不是世界里发生的事。世界挪了,人拍板那天没挪",
    "craft.src_name": "出处名里的「用户 2026-10-11 在国家标准全文公开系统核对」是**来路** —— 记的是谁哪天核过出处,"
                      "不是世界里发生的事(同 craft.detail)。2026-10-11 补 GB/T 26380 出处时带进来的;"
                      "没登记的话 shift_world 见到「混着日期却没登记的列」会整个拒绝平移,每日定时任务和 CI 重建都停在这一步",
    "craft.detail": "工艺 / 面料的说明从知识库生成,里面的「(`业务 2026-10-09 统一口径`)」是**来路** ——"
                    "记的是哪天拍的板,不是世界里发生的事(同 color_family.note)。"
                    "10-09 香云纱改口径时带进来的,本地库没重建所以没看见,CI 从零建当场停住",
    "triage.guard_violations": "交付前检查扣下答案时的原话,里面的日期是**来路** ——"
                               "实测唯一一处是「业务 2026-09-24 定:不让价」,"
                               "记的是人哪天拍的板,不是世界里发生的事(同 color_family.note)。"
                               "⚠️ 它和同一张表的 ai_* 五列**分在两边**,不是漏登记:"
                               "那五列是模型复述业务事实,这一列是闸复述业务规矩的出处",
    "truth.expected_evidence": "同上,标注答案里写着依据是哪天定的;"
                               "而且这是标注答案表,内容本身就不该跟着数据动",
    # ── 2026-10-12 清理研判队列里那批「已超时几千小时」时带进来的两列 ──────
    # 处理记录写的是「演示数据清理(用户 2026-10-12 指示),非真实复核」,
    # 那个日期是**来路** —— 记的是用户哪天给的指示,不是世界里发生的事。
    # ⚠️ 这一条逼出一个值得写下来的区分:
    # > **库里的日期有两种 —— 演示世界的日期(要跟着每天平移)和
    # > 真实世界的日期(一个字都不许动)。而它们在一列文本里长得一模一样。**
    # 挪它等于**改写来路**:明天那句会变成「用户 2026-10-13 指示」,
    # 而用户并没有在 13 号说过什么。
    "rating.handle_note": "差评处理记录。里面的日期只出现在「演示数据清理(用户 2026-10-12 指示)」"
                          "那一批上(2026-10-12 清页面时带进来的),是**来路** —— "
                          "记的是用户哪天给的指示,不是世界里发生的事(同 color_family.note)。"
                          "⚠️ 人工写的那些处理记录本来不带日期;"
                          "哪天有人往里写了世界日期(比如「约了 10-15 回店」),"
                          "这一条就要重新判 —— **那时候挪和不挪都错一半**",
    "escalation.reason": "研判升级时发起人写的原因(2026-10-17 起)。和 triage.human_note 同一类:"
                         "人写的一句话,里面要是出现日期,复述的是「哪天拍的 / 哪天说的」,是**来路**",
    "triage_prompt.verified_note": "开发把一版研判提示词标成「已验证」时写的说明(2026-10-19 起)—— 里面的日期是"
                                   "**人哪天验证的**(来路日期),不是世界里发生的事",
    "triage_config.note": "总部运营存研判设置草稿时写的「为什么改」—— 同上,人写的说明,日期是来路",
    "escalation.return_note": "接收人退回升级时写的理由,同 escalation.reason",
    "triage.human_note": "研判销账时人工写的那一句。日期同样只出现在那批演示清理上,是**来路**。"
                         "⚠️ 它和同一张表的 `guard_violations` 分在同一边,理由也一样:"
                         "都是复述「人哪天拍的 / 哪天给的指示」,不是世界里发生的事",
}

# ── 平移之后必须**重算**的东西 ───────────────────────────────────
# 平移保住的是「相隔几天」,保不住「星期几」—— 挪 24 天,周一变成周四。
# 凡是按**星期**编排的数据,平移之后都不再成立,必须重跑一遍。
# 2026-09-24 实测:排班表当场红了 8 个人周(「每人每周至少休 1 天」)——
# 不是数据坏了,是周的边界挪了,而原来那张表是照旧的边界排的。
#
# ⚠️ 新增任何「按星期/按月/按季度」编排的数据,都要加进这张表。
# 漏了的表现是:**平移之后那条业务规则静默地不成立了**,而数据看起来完好。
#
# ⚠️ **第一格是 argv 列表,不是字符串 —— 这是 CI 逮出来的。**
# 原来写的是 `"tools/realign_report_periods.py --写"`,而执行处是
# `os.path.join(ROOT, 脚本)` —— **整个带参字符串被当成了一个文件名**,
# 于是 `can't open file '.../realign_report_periods.py --写'`。
# 本地门禁一直绿:`--selftest` / `--check` 都不走这条路(它只在
# 「天 != 0 且是真库」时才跑),**而真跑一次平移的只有 CI 的「从零重建」**。
# > 一条「写错了参数传法」的表项,和一条写对了的,在本地那 241 条绿勾上长得一模一样。
# 统一成列表就不会再有「有时带参、有时不带」的混搭 —— 而混搭正是那次写错的土壤。
# 另外下面 `--selftest` 里加了一条「每个脚本文件真的存在」,这条路本地也验得到了。
平移后重算 = [
    (["tools/backfill_roster.py"], "排班按星期编排(每周至少休一天、周末排满),星期一变就不成立"),
    (["tools/clamp_future_done.py"], "旅程按「第 N 天」排事件,排到最后几张会越过今天 —— "
                                   "于是出现 status=完成、完工日在下周的单"),
    # ⚠️ 上面那一步挪了订单和量体的日期,而「这一单挂的是哪次接待」是按**同一天**认的 ——
    # 必须重挂一遍,再重算影响力。2026-09-24 漏了这两步,6 张单的接待挂到了远程量体上。
    (["tools/backfill_link.py"], "接待按「同一天 + 同一个人」认,日期一动就得重挂"),
    (["tools/backfill_wattr.py"], "W 型影响力按挂上的接待算,重挂之后要跟着重算"),
    # ⚠️ 2026-10-23(用户拍「按整周挪」):报告期是**按日历对齐的** ——
    # 业务周 = 周一到周日(`knowledge/weekly.py` 第一行),月报 = 自然月。
    # 平移一天一天挪,就把一份合法周报挪成了「周五到周四」:**长度对、对齐错**,
    # 而它不属于任何一个业务周。10-23 真逮到一份(RPT000001)。
    # > 一份对齐正确的周报和一份被挪歪了的,在那张报告列表上长得一模一样
    # > (都是「周报,跨 7 天」)—— 分开它们的只有 period_start 是不是周一。
    # 为什么是「挪完再掰回来」而不是「这张表按整周挪」:**一张表里装着三种报告**,
    # 日报挪几天都行、周报要 7 的倍数、**月报要自然月(而自然月不是固定天数)** ——
    # 没有一个挪法能同时满足三种。
    (["tools/realign_report_periods.py", "--写"],
     "报告期按日历对齐(周报周一→周日、月报 1 号→月末),一天一天挪会挪歪"),
]

咬合 = [
    # 11-15 夜改:这条原来写的预期红是「每一列混着日期的都登记过了」—— 补可重放规格时实测,
    # 改严之后红的是「单位数小时的时间戳算整列日期」那条(登记那条照样绿)。散文记录记错了一半,规格才看得出来。
    ("把整列日期的判据改严(不认 `9:16` 这种单位数小时)", "单位数小时的时间戳算「整列日期」"),
    ("平移之后世界的最后一天对不上目标日期", "世界的最后一天 = 目标日期"),
    ("同一个目标跑两次,被挪了两次", "跑第二次不会再挪"),
    ("把一列没登记的文字日期列加进来", "每一列混着日期的都登记过了"),
    # 2026-10-18:「自不自洽」和「能不能挪」拆成两个问题之后,**死锁会不会回来**
    # 全靠下面这一条守着 —— 少了它,把那个条件去掉就又是「越旧越不肯挪」。
    ("把「太旧」那条的「只问能不能挪」条件去掉(两个问题又混回一个 —— 死锁回来)",
     "问「能不能挪」→ **要说能挪**"),
    ("把「不认识的参数就拒跑」那道守卫删掉(拼错一个字母就跳过自检直接挪)",
     "参数拼错了要拒跑"),
    # 12-04 落地(用户拍「挂上新单就落地」):三条都有可重放规格
    # 预期红是「订单」那条不是「客户」那条:客户被挪走之后会被「落回挂上那天」拉回来(两道防线),订单没有落回、照实红
    ("落地不生效(被新行挂上的种子行照旧挪)", "落地:被新行指着的种子订单不挪,它的客户也跟着不挪"),
    ("落地不往上传(订单落地、客户还挪)", "落地:被新行指着的种子订单不挪,它的客户也跟着不挪"),
    ("已经多挪过的不落回", "落地:建档日已经越过名下新单的,落回那张单的日期"),
    # 12-08 放出过的款落地(用户拍「只停住放出过的款」)
    ("放出过的款不落地(上架日每天跟着挪,永远是今天)", "放出过的款:上架日停在放出那天,整行不再挪"),
]


# ── world_meta 里**逐键**登记「不挪」的(2026-11-03)────────────────────────────
# world_meta.v 整列是「也挪」(上面登记表),但有的键记的是**数据的属性**,不是世界里的日期:
#   · rating_window:评价那批数据**按哪三个月**造的趋势。它跟着挪的话,`rating_check` 的守卫
#     「数据的窗口 == 今天该看的窗口」就永远为真 —— 11-03 的事故正是这个形状:原来那条守卫比的是
#     rating_built_on == 世界今天,而 rating_built_on 跟着平移一起挪,守卫从此永远绿,
#     数据还是十月造的(7/8/9 月上升),检查已经改看 8/9/10 月,④ 评价趋势红了两天才查到。
# > 一个「声明了不挪所以不挪」的键,和一个「碰巧正则匹配不上所以没挪」的键,**在平移后的值上长得一模一样**
# > —— 所以这里显式登记,不靠值的写法躲过 `^\d{4}-\d{2}-\d{2}`。
world_meta里不挪的键 = {
    "rating_window": "评价数据按哪三个月造的趋势(数据的属性,跨月时由 daily_shift 自动重造评价来更新)",
    "rating_built_world": "评价数据造的那一刻世界的今天(11-23 加;rating_check 用「今天 − 它」算造完之后平移了几天,挪了就永远是 0)",
    "seed_rowid": "水位线(12-01):每张表定水位那一刻的最大 rowid,JSON —— 是行号不是日期",
}


# ── 水位线(用户 2026-12-01 拍「两种都修(改平移机制)」,台账第一百零四条)───────────────
# 平移保持一切相对关系不变 —— 对**种子数据**是优点(数据永远新鲜),对**之后新长出来的行**是
# 「永远停在今天」:推断提醒到不了期、页面上建的单签收永远不满 15 天、电话回捞的冷却过不完(B-131)。
# 改成:**只挪水位线以下的行**。水位线 = 定水位那一刻每张表的最大 rowid,记在 world_meta.seed_rowid。
#   · 重建流程收尾(rebuild.sh 盖章之后)定一次 —— 重建出来的全是种子
#   · 共享库第一次切过来时手动定一次(`--定水位`);那之前已经冻住的行**仍是种子**,继续跟着挪
#   · 定水位之后才建的表:整张都是新长的,不挪
#   · 没有水位线的库(老库、夹具)照旧全挪 —— 不改老行为
# ⚠️ 代价(选型卡上说过):种子行之间相对关系照旧不变,**种子和新行之间每晚差出一天**
#   (例:一张种子订单永远「3 天前」下的,而昨天给它派的跟进会一天天变老)。这正是想要的语义:
#   背景永远新鲜,新发生的事按真实时间走。
# ⚠️ 用「先删再插」更新种子行的写法(INSERT OR REPLACE)会让那一行换成新 rowid、从此不再挪 ——
#   等于把它当成「被现场改过的行」,按真实时间走。world_meta 自己就是这么写的,所以单列出来照旧整表挪。
水位键 = "seed_rowid"
水位不管的表 = {
    "world_meta": "世界自己的键值;INSERT OR REPLACE 每次换 rowid,按水位会让 world_today 等键停住 —— 照旧整表挪(逐键不挪另有登记)",
}


def 定水位(c):
    """记下每张表此刻的最大 rowid → world_meta.seed_rowid。返回 {表: rowid}。调用方负责 commit。"""
    import json as _json
    表们 = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    水 = {t: (c.execute(f'SELECT MAX(rowid) FROM "{t}"').fetchone()[0] or 0) for t in 表们 if t not in 水位不管的表}
    c.execute("CREATE TABLE IF NOT EXISTS world_meta(k TEXT PRIMARY KEY, v TEXT)")
    c.execute("INSERT OR REPLACE INTO world_meta(k,v) VALUES(?,?)", (水位键, _json.dumps(水, ensure_ascii=False)))
    return 水


# ── 落地(用户 2026-12-04 拍「挂上新单就落地」,台账第一百一十条)─────────────────────────
# 水位线的副作用:种子客户每天 +1 天、它名下新长的单不挪 → 建档日迟早越过那张单(12-04 数据规范 C3 红,
# 三个客户)。改成:**水位线以下的行,只要被水位线以上的行经外键指着,就落地 —— 整行不再挪**;
# 落地行自己指着的父行也一起落地(订单落地 → 它的客户也落地,否则客户还会越过这张订单)。
# 每次平移现算,不另存名单:那条新行还在,它就一直落地;新行被回滚删掉了,它重新跟着挪(又是纯种子了)。
# 外键关系只有一份:backend/spec_check.py 的 REF(C3 用的那张),这里按源码读出来,不手抄第二份。
def _外键表():
    import ast
    源 = open(os.path.join(ROOT, "backend", "spec_check.py"), encoding="utf-8").read()
    for 结 in ast.parse(源).body:
        if isinstance(结, ast.Assign) and getattr(结.targets[0], "id", "") == "REF":
            return ast.literal_eval(结.value)
    raise RuntimeError("backend/spec_check.py 里找不到 REF —— 落地要靠它认外键,改名了要同步这里")


# 每晚**重算重插**的派生表:它的行号永远在水位线以上,但它不是「新长的业务记录」—— 不能拿它当「挂上了」的证据。
# 12-05 栽过:deal_credit(成交归因)由平移后的 backfill_link / backfill_wattr 删了重插,7757 行里 7575 行在水位线以上,
# 指着**全部** 3430 张定制老订单 → 落地第一晚这些订单和 2886 个客户整批没挪,而它们名下的量体 / 签收 / 接待照挪,
# 错开一天(门禁红三条:签收早于完成、量体超期、接待人占比)。真正被新单据挂上的只有约 65 张。
# 判据:这张表是不是「从别的表算出来、可以整张重建」。加表要写理由。
落地不认的派生表 = {
    "deal_credit": "成交归因 —— 平移后的重算(backfill_link / backfill_wattr)整批删了重插,created 取订单日期",
}


# ── 整户一起落地(用户 2026-12-05 拍)──────────────────────────────────────────────────────
# 只往上传(订单 → 客户)不够:落地行名下水位线以下的子行(签收、量体、跟进…)照旧每天挪,和不挪的父行越错越开
# (12-05 副本模拟:往后 1 天红 1 条检查、3 天出现签收早于完成、7 天 5 单倒挂 + 反例夹具被破坏)。
# 改成:**一个客户被新记录挂上,他本人和名下所有种子行一起落地** —— 沿「户内」外键上下都传,直到不再长。
# 户内 = 指向这几张表的外键;商品 / SKU / 版型 / 工匠是大家共用的,不往下传(传了全世界都停)。
# 日程 / 任务 / 押金单不算进来:它们会把不相干的客户串成一户(12-05 试过带上:136 个挂上的客户传成 975 个)——
# 它们自己挂着 customer_id,作为子行跟着落地就够了。
户内的表 = ("customer", "account", "wearer", "ordr")
# **评测 / 检查用的样本客户永远不落地**(用户同一张卡):它们是按「距今 N 天」「两份档案只差某一项」摆的,
# 落地一个、另一个照挪,样本就坏了(12-05:TMERGE-04 两份档案生日差出一天)。名单现扫 order_mix.受保护客户,不手抄。


样本客户至少 = 14      # 和 daily_fresh / lifecycle_refresh 同一个下限:扫出来少于这个数就是扫挂了
单晚落地上限 = 300     # 拍脑袋:12-05 模拟每晚新落地 10–30 户;出事那晚是 2886 户


def _受保护的客户(c):
    """→ set(客户号);这个库没有 truth 这些表(自测夹具)→ 空集。"""
    try:
        _t = os.path.join(ROOT, "tools")
        if _t not in sys.path:
            sys.path.insert(0, _t)
        import order_mix as _OM
        return set(_OM.受保护客户(c))
    except sqlite3.OperationalError:
        return set()


# ── 放出过的款落地(用户 2026-12-08 拍「只停住放出过的款」)──────────────────────────────────
# 待上架的新款是种子行(水位线以下),`arrival_card.上新` 放出时把 status 改成上架、on_shelf_at 写成**那天的世界今天** ——
# 这是一件真发生过的事,而行还在水位线以下,第二天起整行照旧 +1 天:**上架日永远等于今天**。
# 12-08 查到时,11 月以来放出的 11 款上架日全是 12-08,新品日历把 11 月放出的算成 12 月上新(只有被新订单指着而落地的那一款停在 12-06)。
# 另一个选项「on_shelf_at 整列不挪」(同 plan_on_shelf)没选:292 款演示老款的上架日也在这一列,整列冻住后它们一天天变旧,
# 报告 / 热度里的「新品」几周后只剩系统新放出的。
# 认法:**商品行、已上架、而且有计划上新日** —— 只有走「待上架 → 放出」这条路的款才有 plan_on_shelf(12-08 量:上架且有计划日 12 款,
# 就是放出过的那 12 款;292 款老款都没有)。没有 plan_on_shelf 列的库(老库、夹具)→ 没有这回事。
def 放出过的款(c, 水):
    """→ set(rowid):product 里水位线以下、已上架、有计划上新日的行。"""
    if not 水 or "product" not in 水:
        return set()
    列 = [x[1] for x in c.execute('PRAGMA table_info("product")')]
    if not {"status", "plan_on_shelf"} <= set(列):
        return set()
    return {r[0] for r in c.execute("select rowid from product where status='上架' and plan_on_shelf is not null and rowid <= ?",
                                    (int(水["product"]),))}


def _共用往上传(c, 落, 水):
    """落地行指着的共用父行(商品 / SKU / 版型…)也落地,只往上、直到不再长。就地改 `落`。"""
    REF = _外键表()
    表们 = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    列 = {t: [x[1] for x in c.execute(f'PRAGMA table_info("{t}")')] for t in 表们}
    共用边 = [(t, fk, ref) for t in 表们 for fk, ref in REF.items()
              if fk in 列[t] and ref in 列 and ref != t and ref in 水 and ref not in 户内的表 and ref not in 水位不管的表
              and t in 水 and t not in 水位不管的表 and t not in 落地不认的派生表]
    栈 = [t for t, v in 落.items() if v]
    while 栈:
        t = 栈.pop()
        for t2, fk, ref in 共用边:
            if t2 != t or not 落.get(t):
                continue
            c.execute("create temp table if not exists _落号(i integer primary key)")
            c.execute("delete from _落号")
            c.executemany("insert into _落号(i) values(?)", [(i,) for i in 落[t]])
            ids = {r[0] for r in c.execute(
                f'select p.rowid from "{t}" x join "{ref}" p on p."{列[ref][0]}" = x."{fk}" '
                f'where x.rowid in (select i from _落号) and p.rowid <= ?', (int(水[ref]),))}
            新 = ids - 落.setdefault(ref, set())
            if 新:
                落[ref] |= 新; 栈.append(ref)


def 落地的行(c, 水, 护=None):
    """→ {表: set(rowid)}。= 被新行挂上的(共用表照旧、户内整户)+ 放出过的款。"""
    落 = _挂上而落地的行(c, 水, 护=护)
    款 = 放出过的款(c, 水)
    if 款:
        落 = dict(落); 落["product"] = set(落.get("product", set())) | 款
        _共用往上传(c, 落, 水)       # 这些款指着的版型等父行也停住,否则父行的建档日迟早越过它(同 12-05 那个病)
    return {t: v for t, v in 落.items() if v}


def _挂上而落地的行(c, 水, 护=None):
    """→ {表: set(rowid)}。共用表(商品 / SKU / 版型):被新行指着的照旧落地;户内的表:**整户**落地,样本客户不落地。"""
    挂 = _挂上的行(c, 水)
    if not 挂:
        return {}
    if 护 is None:
        护 = _受保护的客户(c)
    REF = _外键表()
    表们 = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    列 = {t: [x[1] for x in c.execute(f'PRAGMA table_info("{t}")')] for t in 表们}
    户表 = [t for t in 户内的表 if t in 列 and t in 水]
    主键 = {t: 列[t][0] for t in 户表}
    # 起点:挂上的客户(样本除外)。挂上的订单 / 账户 / 着装人已经在 _挂上的行 里往上传到客户了
    号到行 = {t: {r[1]: r[0] for r in c.execute(f'select rowid, "{主键[t]}" from "{t}" where rowid <= ?', (int(水[t]),))} for t in 户表}
    护行 = {号到行["customer"][i] for i in 护 if i in 号到行.get("customer", {})} if "customer" in 号到行 else set()
    落 = {"customer": set(挂.get("customer", set())) - 护行}
    if not 落["customer"]:
        return {t: v for t, v in 挂.items() if t not in 户内的表 and v}
    行到号 = {t: {v: k for k, v in 号到行[t].items()} for t in 户表}
    # 户内的边:(子表, 外键列, 父表);子表只看水位线以下的种子行(新行本来就不挪;整张是新表的也不用管)
    边 = [(t, fk, ref) for t in 表们 for fk, ref in REF.items()
          if fk in 列[t] and ref in 户表 and ref != t and t in 水 and t not in 水位不管的表 and t not in 落地不认的派生表]
    边行 = {(t, fk, ref): c.execute(f'select rowid, "{fk}" from "{t}" where "{fk}" is not null and rowid <= ?', (int(水[t]),)).fetchall()
            for t, fk, ref in 边}
    变 = True
    while 变:
        变 = False
        for (t, fk, ref), 行们 in 边行.items():
            父号 = {行到号[ref][i] for i in 落.get(ref, ()) if i in 行到号[ref]}
            本 = 落.setdefault(t, set())
            # 往下:指着落地父行的种子子行落地
            新下 = {rid for rid, v in 行们 if v in 父号} - 本
            if t == "customer":
                新下 -= 护行
            if 新下:
                本 |= 新下; 变 = True
            # 往上:落地子行指着的户内父行落地(同一个账户下的另一份档案也算这一户)
            父 = 落.setdefault(ref, set())
            新上 = {号到行[ref][v] for rid, v in 行们 if rid in 本 and v in 号到行[ref]} - 父
            if ref == "customer":
                新上 -= 护行
            if 新上:
                父 |= 新上; 变 = True
    for t, v in 挂.items():            # 共用表照旧
        if t not in 户内的表:
            落.setdefault(t, set()).update(v)
    # 落地行指着的**共用父行**(商品 / SKU / 版型…)也落地 —— 只往上、不往下。不这样的话,落地户里一条指着新品的种子记录停住了,
    # 而那个商品的建档日还在往后挪,迟早越过它(12-05 第二版模拟第 4 天:buy_pref_recall 早于 product.created)。
    _共用往上传(c, 落, 水)
    return {t: v for t, v in 落.items() if v}


def _挂上的行(c, 水):
    """→ {表: set(rowid)}:水位线以下、却被水位线以上的行(直接或隔着落地行)指着的行。没有水位线 → {}。"""
    if not 水:
        return {}
    REF = _外键表()
    表们 = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    列 = {t: [x[1] for x in c.execute(f'PRAGMA table_info("{t}")')] for t in 表们}
    边 = [(t, fk, ref) for t in 表们 for fk, ref in REF.items()
          if fk in 列[t] and ref in 列 and ref != t and ref in 水 and ref not in 水位不管的表
          and t not in 落地不认的派生表]
    落 = {}
    # 第一轮:水位线以上的子行(整张都是新表的也算)指着的种子父行
    待 = []
    for t, fk, ref in 边:
        上 = f"x.rowid > {int(水[t])}" if t in 水 else "1"
        ids = {r[0] for r in c.execute(
            f'select p.rowid from "{t}" x join "{ref}" p on p."{列[ref][0]}" = x."{fk}" '
            f'where {上} and p.rowid <= ?', (int(水[ref]),))}
        新 = ids - 落.setdefault(ref, set())
        if 新:
            落[ref] |= 新; 待.append(ref)
    # 往上传:落地行自己指着的父行也落地,直到不再长
    while 待:
        t = 待.pop()
        for t2, fk, ref in 边:
            if t2 != t or not 落.get(t):
                continue
            号 = ",".join(str(i) for i in 落[t])
            ids = {r[0] for r in c.execute(
                f'select p.rowid from "{t}" x join "{ref}" p on p."{列[ref][0]}" = x."{fk}" '
                f'where x.rowid in ({号}) and p.rowid <= ?', (int(水[ref]),))}
            新 = ids - 落.setdefault(ref, set())
            if 新:
                落[ref] |= 新; 待.append(ref)
    return {t: v for t, v in 落.items() if v}


def 落回挂上那天(c, 水, 落):
    """落地 = 停在被挂上那天。机制上线之前已经多挪了几天的(12-04 三个客户:建档日越过了名下的新记录),
    把父行的 created 落回「指着它的新行里最早的那个时间」的日期。只动落地行的 created、只往早改;没越过的不碰。
    时间列认法跟数据规范 C3 同一份(spec_check.TIME_HINT,ast 读);→ 改了几行。"""
    if not 落:
        return 0
    import ast
    REF = _外键表()
    源 = open(os.path.join(ROOT, "backend", "spec_check.py"), encoding="utf-8").read()
    提示 = next(ast.literal_eval(结.value) for 结 in ast.parse(源).body
                if isinstance(结, ast.Assign) and getattr(结.targets[0], "id", "") == "TIME_HINT")
    表们 = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    列 = {t: [x[1] for x in c.execute(f'PRAGMA table_info("{t}")')] for t in 表们}
    改 = 0
    for ref, 行们 in 落.items():
        if "created" not in 列.get(ref, []):
            continue
        号 = ",".join(str(i) for i in 行们)
        for t in 表们:
            for fk, r2 in REF.items():
                if r2 != ref or fk not in 列[t] or t == ref:
                    continue
                上 = f"x.rowid > {int(水[t])}" if t in 水 else "1"
                for tc in [x for x in 列[t] if any(h in x for h in 提示)]:
                    改 += c.execute(
                        f'update "{ref}" set created = (select min(substr(x."{tc}",1,10)) from "{t}" x '
                        f'where x."{fk}" = "{ref}"."{列[ref][0]}" and {上} and x."{tc}" glob \'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*\') '
                        f'where rowid in ({号}) and exists (select 1 from "{t}" x where x."{fk}" = "{ref}"."{列[ref][0]}" and {上} '
                        f'and x."{tc}" glob \'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*\' and substr(x."{tc}",1,10) < substr("{ref}".created,1,10))'
                    ).rowcount
    return 改


def 补挪行(db, 行集, 天, 真做=False, 说=print):
    """一次性修复用:把点名的行(`行集` = {表: {rowid}})的日期补挪 `天` 天。**只动点名的行,不自己算范围** ——
    自己算的话跑两遍就挪两遍。挪法就是 `平移` 里那一份(`扫列` 认出的纯日期列 + 登记过的文字列),不另写;
    点名的客户闲置天数减回 `天`(落地那晚被多加过);不动 world_today。默认只数不写。→ {表: 行数, 改: 值数} 或 {错}。

    用过两次(都在 2026-12-05,用户拍「修机制并补挪一天」):
      ① 落地第一晚(12-05 05:10)只被成交归因指着而被误停住的行:account 2758 / customer 2764 / wearer 3656 / ordr 3415,共 47635 个值;
      ② 改成整户落地之前,把那晚「只往上传」停住的户内行(客户 / 账户 / 着装人 / 订单)也补齐,让每一户内部先对齐。"""
    c = sqlite3.connect(db)
    纯, 混 = 扫列(c)
    漏 = [x for x in 混 if x not in 文字里也挪 and x not in 文字里不挪]
    if 漏:
        c.close(); return dict(错=f"有 {len(漏)} 列混着日期却没登记过,不猜:{漏}")
    该挪文字 = [x for x in 混 if x in 文字里也挪]
    行集 = {t: set(v) for t, v in (行集 or {}).items() if v}
    说("  点名的行:" + ("、".join(f"{t} {len(v)} 行" for t, v in sorted(行集.items())) or "没有"))
    改 = 0
    with c:
        for 名 in 纯 + 该挪文字:
            t, col = 名.split(".", 1)
            if not 行集.get(t) or t in 水位不管的表:
                continue
            号 = ",".join(str(int(i)) for i in 行集[t])
            rows = c.execute(f'select rowid, "{col}" from "{t}" where "{col}" is not null and rowid in ({号})').fetchall()
            挪 = _挪一个 if 名 in 纯 else _挪文字
            写 = [(nv, rid) for nv, rid in ((挪(v, 天), rid) for rid, v in rows if isinstance(v, str)) if nv is not None]
            if 真做:
                c.executemany(f'update "{t}" set "{col}"=? where rowid=?', 写)
            改 += len(写)
        if 真做 and 行集.get("customer") and "idle_days" in [x[1] for x in c.execute("PRAGMA table_info(customer)")]:
            c.executemany("update customer set idle_days = max(0, idle_days - ?) where rowid=? and idle_days is not null and idle_days < 9999",
                          [(天, i) for i in 行集["customer"]])
    c.close()
    说(f"  {'补挪了' if 真做 else '会补挪'} {改} 个值(每个 +{天} 天)" + ("" if 真做 else " —— 只数没写,真写加 --做"))
    return dict({t: len(v) for t, v in 行集.items()}, 改=改)


def 读水位(c):
    """→ {表: rowid} 或 None(没定过水位 —— 照旧全挪)。"""
    import json as _json
    try:
        r = c.execute("SELECT v FROM world_meta WHERE k=?", (水位键,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return _json.loads(r[0]) if r and r[0] else None


def _挪一个(s, 天):
    """保持原样式地挪:`2026-08-31` → `2026-09-24`,`2026-02-16 9:16` 的单位数小时也留着。"""
    m = 整列日期.match(s.strip())
    if not m: return s
    头 = s.strip()[:10]
    try: d = date.fromisoformat(头) + timedelta(days=天)
    except ValueError: return s
    return d.isoformat() + s.strip()[10:]


# ⚠️⚠️ **版本号长得像日期。** 2026-10-22 发现的一类真问题:
#
#     order_contract.body   「**条款版本** 2026-10-10.2」→ 每天被挪一天,
#                           10-23 已经变成 2026-10-18.2 —— **这个版本从来没发布过**,
#                           而它印在**顾客手里那份确认书**上。
#                           同一行的 `terms_ver` 列因为登记在「文字里不挪」所以是对的,
#                           所以**查库的人看到的是对的,拿着文件的人看到的是假的**。
#     store_report_doc.pack  「取数口径: 2026-10-21.1」→ 同一个病(并行会话 10-22 报的)
#
# 为什么不能按列豁免:**同一列里既有该挪的、也有不该挪的** ——
# 确认书正文里的「确认日期」必须跟着挪(不挪就和订单的确认日期自相矛盾,
# 这正是它当初登记进「文字里也挪」的理由),而条款版本不该挪。
# 为什么不按「版本」这个词找:中文写法无穷(版本 / 口径版本 / ver / 第几版),
# **枚举必输**,这个项目为这句话栽过九次。
#
# 所以查**结构**:**日期后面紧跟着 `.数字` 的,不是一个日期,是一个版本号。**
# 2026-10-23 扫过全库 25 个「混着日期」的文本列:这个形状的串**一共只有三处,
# 全是版本号,没有一个是合法日期**。
#
# ⚠️ **结构上救不了的那一种**:版本号就叫 `2026-10-10`、后面什么都不带 ——
# 那它和一个日期**真的一模一样**,谁也分不出来。所以版本号的写法本身
# 也该离日期远一点(并行会话 10-22 把报告口径版本改成了点分隔 `2026.10.21.1`)。
# **两道网:一道靠结构(这里),一道靠约定(版本号别长得像日期)。**
版本号形状 = re.compile(r"\.\d")


def _挪文字(s, 天):
    def f(m):
        # 后面紧跟 `.数字` → 这是版本号,不是日期,**原样留下**
        if 版本号形状.match(s, m.end()):
            return m.group(0)
        try: return (date.fromisoformat(m.group(0)) + timedelta(days=天)).isoformat()
        except ValueError: return m.group(0)
    return 任一日期.sub(f, s)


def 扫列(c):
    """返回 (整列日期的, 混着日期的)。只看 TEXT 里的值,不猜列名。

    **按列名猜(`*_at`、`*_date`)会同时犯两种错**:漏掉 `roster.d` 这种,
    又把 `content.published`(有可能是布尔)当成日期。看值不看名。
    """
    纯, 混 = [], []
    for (t,) in c.execute("select name from sqlite_master where type='table'").fetchall():
        try: cols = [d[1] for d in c.execute(f'pragma table_info("{t}")')]
        except sqlite3.Error: continue
        for col in cols:
            try:
                vs = [r[0] for r in c.execute(
                    f'select "{col}" from "{t}" where "{col}" is not null limit 400')]
            except sqlite3.Error: continue
            vs = [v for v in vs if isinstance(v, str) and v.strip()]
            if not vs: continue
            if all(整列日期.match(v.strip()) for v in vs): 纯.append(f"{t}.{col}")
            elif any(任一日期.search(v) for v in vs): 混.append(f"{t}.{col}")
    return 纯, 混


def 现在停在哪天(c):
    try:
        r = c.execute("select v from world_meta where k='world_today'").fetchone()
        if r: return r[0]
    except sqlite3.Error:
        pass
    return 基准


def 平移(db=DB, 到=None, 说=print):
    到 = 到 or date.today().isoformat()   # 真实时钟:这个脚本的活就是「把世界挪到今天」,要挪到哪天只能问时钟;想钉住就传 --到 或设 LANXIU_SEED_TODAY
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE IF NOT EXISTS world_meta(k TEXT PRIMARY KEY, v TEXT)")
    现 = 现在停在哪天(c)
    天 = (date.fromisoformat(到) - date.fromisoformat(现)).days
    纯, 混 = 扫列(c)
    漏 = [x for x in 混 if x not in 文字里也挪 and x not in 文字里不挪]
    if 漏:
        return dict(错=f"有 {len(漏)} 列混着日期却没登记过,**不猜**:{漏}")
    说(f"  世界现在停在 {现},要挪到 {到} —— 差 {天} 天")
    if 天 == 0:
        说("  已经在这一天了,不动。")
        c.execute("INSERT OR REPLACE INTO world_meta(k,v) VALUES('shifted_at',?)",
                  (datetime.now().isoformat(timespec="seconds"),))   # 真实时钟:记的是「什么时候跑的这次平移」,本来就该是真时间
        c.commit(); c.close()
        return dict(到=到, 天=0, 列=len(纯) + len(文字里也挪), 改=0)
    # **只挪这次真的扫到的那几列。** 登记表里写着、库里却没有的(列改过名、
    # 或者这是个还没建全的库),不许照着名字去 update —— 那会当场炸,
    # 而且炸在事务中间。登记表里多出来的另报,见下面那句 warn。
    # ── 动手之前:已经在未来的记录,**不许被继续往后推** ──────────────
    # 2026-09-26 踩到:一条按机器时钟写的 schedule.assigned_at 落在世界的未来,
    # 平移把它**又往后挪了一天** —— 这个 bug **不会自愈**:平移每跑一次就多推一天。
    # 而第二天的红看起来和今天一样,于是真正的原因(某个写口用了机器时钟)
    # 会被当成「数据又漂了」。
    #
    # ⚠️ 判据**调 worldclock.未来记录()**,不去解析 spec_check 的输出。
    # 第一版就是解析文本的,而它挂在 `❌  C4`(两个空格)上 ——
    # 实际输出是一个空格,**闸整个没生效,还让并行会话去追了一个不存在的 bug**。
    # 判据贴着别人的排版,就是贴着一件随时会变的事。
    _sys_path_added = False
    try:
        _b = os.path.join(ROOT, "backend")
        if _b not in sys.path: sys.path.insert(0, _b); _sys_path_added = True
        import worldclock as _WC
        _分 = _WC.分类(c, 基准=现)
        # ⚠️ **这道闸只拦一件事:真的有「已经发生的事」落在未来。**
        # 「表/列查不了」**不在这道闸的职责里** —— 那是「清单和库对不上」,
        # 归 spec_check 的 C4(它在真库上会红,而且必须红:被吞掉的异常和
        # 「查过了没问题」在输出上完全一样)。
        #
        # 第一版把两件事混成一条,结果这个脚本的**自测被自己的闸拦住了**:
        # 合成夹具只有 4 张表、列也不全,于是「查不了」一大片 ——
        # 而那只说明夹具小,不说明有未来记录。
        # **一道闸兼办两件事,它就会在其中一件上判错。**
        未来 = _分["未来行"]
        没查到 = len(_分["缺表"]) + len(_分["查不了"])
        if 没查到:
            说(f"  ℹ 有 {没查到} 列这次没查到(表或列不在 —— 夹具、还没建全的库,"
              f"或者清单和库对不上)。**这不代表那几列没问题** ——"
              f"清单对不对由 spec_check 的 C4 管")
    except Exception as _e:
        # 查不了**不静默放行** —— 说清楚是「没查」,不是「没问题」
        说(f"  ⚠ 平移前的「未来记录」检查没跑起来({type(_e).__name__}: {_e})—— "
          f"**这不代表没有未来记录,只代表没查**")
        未来 = []
    if 未来:
        c.close()
        return dict(错=("平移前发现 %d 条「已经发生的事」落在世界的未来:%s。"
                       "平移会把它们**再往后推 %d 天**,而这个 bug 不会自愈。"
                       "先修写它的那个口 —— 判据是:那一列会不会被平移;"
                       "会的话必须用 backend/worldclock.py 的世界时钟写。"
                       % (len(未来), 未来[:3], 天)))

    该挪文字 = [x for x in 混 if x in 文字里也挪]
    丢 = [x for x in 文字里也挪 if x not in 混]
    if 丢: 说(f"  ⚠ 登记过却没扫到的文字列:{丢} —— 列改名了?还是这批数据里恰好没有日期?")
    # ⚠️ **登记为「不挪」的整列日期,从这次要挪的清单里剔掉,而且明写出来。**
    # 静默剔掉的话,这份名单会慢慢变成一个没人记得的洞 ——
    # 而「它被剔掉了」和「它从来没被扫到」在输出上长得一模一样。
    不挪了 = [x for x in 纯 if x in 整列日期不挪]
    纯 = [x for x in 纯 if x not in 整列日期不挪]
    说(f"  · world_meta 里逐键不挪(登记过):{sorted(world_meta里不挪的键)}")
    if 不挪了:
        说(f"  · 不挪(登记过):{不挪了}")
        for x in 不挪了:
            说(f"      {x} —— {整列日期不挪[x][:60]}")
    # 登记过却没扫到的也要报:列改名 / 这张表还没建 / 它已经不是纯日期列了
    没扫到 = [x for x in 整列日期不挪 if x not in 不挪了]
    if 没扫到:
        说(f"  ⚠ 登记为「不挪」却没扫到的:{没扫到} —— 列改名了?表还没建?"
           f"**别当成「已经不用管了」** —— 它可能又变成会被挪的样子了")
    改 = 0
    水 = 读水位(c)
    新表, 新行 = set(), 0
    护 = _受保护的客户(c) if 水 else set()
    if 水 and 是真库(db) and len(护) < 样本客户至少:
        c.close()
        return dict(错=f"样本客户只扫出 {len(护)} 个(至少该有 {样本客户至少} 个)—— 扫挂了,不是「没有样本」。"
                       f"照这个名单平移会让样本客户跟着落地,**不挪**")
    落 = 落地的行(c, 水, 护=护)
    # 一晚落地的户数暴增 = 多半又有一张每晚重算重插的表被当成了「新长的记录」(12-05:成交归因让 2886 户一晚全停)。
    # 拒绝平移,比挪坏了再补便宜。上次的户数记在 world_meta.landed_customers(是个数,不是日期)。
    if 水:
        _上次 = c.execute("select v from world_meta where k='landed_customers'").fetchone()
        _上次 = int(_上次[0]) if _上次 and str(_上次[0]).isdigit() else 0
        _这次 = len(落.get("customer", ()))
        if _这次 - _上次 > 单晚落地上限 * max(1, abs(天)):
            c.close()
            return dict(错=f"落地的客户从 {_上次} 户一下到了 {_这次} 户(一晚最多该多 {单晚落地上限} 户)—— "
                           f"多半有一张每晚重算重插的派生表被当成了新记录,查 `落地不认的派生表`。**不挪**")
    with c:
        if 水:
            c.execute("INSERT OR REPLACE INTO world_meta(k,v) VALUES('landed_customers',?)", (str(len(落.get("customer", ()))),))
        for 名 in 纯 + 该挪文字:
            t, col = 名.split(".", 1)
            跳 = ""
            if 水 is not None and t not in 水位不管的表:
                if t not in 水:              # 定水位之后才建的表:整张都是新长的
                    新表.add(t); continue
                新行 += c.execute(f'select count(*) from "{t}" where "{col}" is not null and rowid > ?', (int(水[t]),)).fetchone()[0]
                跳 = f" and rowid <= {int(水[t])}"
            if 名 == "world_meta.v" and world_meta里不挪的键:
                # 逐键登记「不挪」(见 world_meta里不挪的键)—— 不靠值的格式碰巧躲过日期正则
                跳 = " and k not in (%s)" % ",".join("'%s'" % k for k in world_meta里不挪的键)
            rows = c.execute(f'select rowid, "{col}" from "{t}" where "{col}" is not null{跳}').fetchall()
            if 落.get(t):
                rows = [r for r in rows if r[0] not in 落[t]]      # 落地的行整行不挪
            挪 = _挪一个 if 名 in 纯 else _挪文字
            批 = [(挪(v, 天), rid) for rid, v in rows if isinstance(v, str)]
            批 = [(nv, rid) for nv, rid in 批 if nv is not None]
            c.executemany(f'update "{t}" set "{col}"=? where rowid=?', 批)
            改 += len(批)
        # 落地的客户不挪,世界却往前走了 `天` 天 —— 它的「闲置天数」要跟着长(idle_days 是「基准日 − 最近互动」的快照,
        # 基准日每次平移都前移;不加的话库里同时存着「最近互动 12-03」和「闲置 1 天」而基准日已是两周后,数据规范 C5 会红)
        if 落.get("customer") and "idle_days" in [x[1] for x in c.execute("PRAGMA table_info(customer)")]:
            c.executemany("update customer set idle_days = idle_days + ? where rowid=? and idle_days is not null",
                          [(天, i) for i in 落["customer"]])
        落回 = 落回挂上那天(c, 水, 落)
        c.execute("INSERT OR REPLACE INTO world_meta(k,v) VALUES('world_today',?)", (到,))
        c.execute("INSERT OR REPLACE INTO world_meta(k,v) VALUES('shifted_at',?)",
                  (datetime.now().isoformat(timespec="seconds"),))   # 真实时钟:同上,这是运维痕迹不是世界里的事
        c.execute("INSERT OR REPLACE INTO world_meta(k,v) VALUES('基准',?)", (基准,))
    说(f"  挪了 {改} 个值,{len(纯)} 个日期列 + {len(该挪文字)} 个文字列")
    if 水 is not None:
        说(f"  · 水位线以上没挪(新长的,按真实时间走):{新行} 个值" + (f";定水位之后才建的表 {sorted(新表)}" if 新表 else ""))
        if 落回:
            说(f"  · 落回挂上那天:{落回} 行的 created 往早改了(之前多挪过的)")
        if 落:
            说("  · 落地没挪(被新长的行指着的种子行):" + "、".join(f"{t} {len(v)} 行" for t, v in sorted(落.items())))
    else:
        说("  · 这个库没定水位线 —— 全挪(老行为)")
    c.close()
    # 按星期编排的数据要重算 —— 见上面「平移后重算」那张表
    # ⚠️ 副本上**故意不重算**:那几个脚本只认死真库(没有 `--db`),
    # 在副本上跑它们等于「平移副本却改了真库」。但跳过不许静默 ——
    # 一个「排班重算过的库」和一个「排班还是旧星期边界的库」,
    # **在行数和每一行上都长得一模一样**,只在那条业务规则上不成立。
    if 天 and not 是真库(db):
        说(f"  ⏭ 副本({db})—— **跳过「按星期重算」**:"
          f"{[x[0] for x, _ in 平移后重算]} 只认死真库,在副本上跑等于去改真库。"
          f"代价是这个副本里按**星期**编排的数据(排班、按第 N 天排的旅程)"
          f"还是旧的边界 —— 拿副本验那类判据会红,**那是副本的局限,不是数据坏了**")
    if 天 and 是真库(db):
        import subprocess
        for 脚本, 为什么 in 平移后重算:
            名 = " ".join(脚本)       # 列表直接插进 f-string 会印成 ['a', '--写']
            说(f"  ↻ 重算 {名}({为什么})")
            r = subprocess.run([sys.executable, os.path.join(ROOT, 脚本[0]), *脚本[1:]],
                               capture_output=True, text=True, cwd=ROOT, timeout=300)
            if r.returncode:
                说(f"  ❌ {名} 没跑成:{(r.stderr or r.stdout)[-300:]}")
                return dict(错=f"{名} 重算失败 —— 平移已经落库,但按星期编排的数据还是旧的")
    return dict(到=到, 天=天, 列=len(纯) + len(该挪文字), 改=改)


def 世界今天(db=DB):
    """**运行时的「今天」要从库里读,不是从时钟读。**

    如果今天没重建/没平移,库还停在前天 —— 这时候按时钟说「今天」,
    就又回到了当初那个错位:说的日子和数据里的日子不是一天。
    """
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        r = c.execute("select v from world_meta where k='world_today'").fetchone()
        c.close()
        if r: return r[0]
    except sqlite3.Error:
        pass
    return None


# ── 自洽检查(check.sh 里跑) ──────────────────────────────────────
def 查(db=DB, 说=print, 只问能不能挪=False):
    """四件事:**每一列含日期的都登记过**、库说自己停在哪天、数据实际停在哪天、离真实今天差几天。

    **前两件对不上就是红的** —— 那说明有一列日期没跟着挪(或者有人手改了库),
    而它的表现是「某张表停在过去」,不会报错。
    第三件是**提醒不是错**:几天没平移不是代码坏了,是该跑一下了;
    差太久(> 14 天)**在「自不自洽」这个问题下**当红的算 ——
    那时候「下周没有单」这种假空又会回来。

    ⚠️⚠️ **而「太旧」在「能不能挪」这个问题下不算错**(`只问能不能挪=True`)。
    2026-10-18 用户拍的 B 案:这两个问题原来混成了一个,造出一个**死锁** ——
    `tools/daily_shift.sh` 的第 ⑤ 条是「开跑前先自检,不自洽就不挪」
    (意图:往一个半平移的库上再挪一次,只会得到一个更说不清的库),
    而「太旧」算进了不自洽,于是机器关两周之后:
    落后 > 14 天 → 自检红 → **拒绝平移** → 继续落后 → **永远红**,
    日志里每天写一行「开跑前就不自洽,这次不挪」,只有人手跑一次才解得开。

    > 一个「这个库坏了,不能挪」和一个「这个库好着,只是太旧了」,
    > **在那个非零退出码上长得一模一样。**

    根源是分类错误:「有日期没跟着挪 / 有人手改过库」是**库坏了**(该拒绝再挪),
    而「数据停在 46 天前」是**库好着只是旧了** —— **那恰恰是该挪的理由**。
    所以这不是闸太严,是把该挪的理由放进了「不能挪」的清单。

    两个问题分开之后:`--check` 仍然把「太旧」报成错(人看,提醒一条不丢),
    `--can-shift` 只验库坏没坏(自动平移看)。

    ⚠️⚠️ **第一件是 2026-10-09 加的,因为它的代价要到第二天凌晨才看得见。**
    `平移()` 遇到没登记的混着日期的列会**当场拒绝往下走**(「不猜」)——
    那是对的。但在那之前**没有任何东西会提醒你**:
    那天我加了一张 `daily_fresh_batch`(两列含日期:批次号和原值 JSON),
    本地门禁 241 条全绿、CI 也全绿 —— 而**第二天早上 05:10 的定时任务会直接失败**。
    > 一张「我加的表」和一张「会把每日平移卡死的表」,
    > **在门禁的绿勾上长得一模一样** —— 因为那时候没有任何判据去跑一次平移。
    现在这一条在门禁里红,当天就看得见。
    (并行会话 2026-10-09 提的:「这条最好也落进检查,别只写在交接里」——
     而这个项目反复栽在「教训记下来了而没落到判据上」。)
    """
    坏 = []
    if not os.path.exists(db):
        说("  ⚠ 还没有库(没重建过)—— 跳过"); return []
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    # ── ⓪ 每一列含日期的都登记过(见文档字符串) ─────────────────────
    纯列, 混列 = 扫列(c)
    漏列 = [x for x in 混列 if x not in 文字里也挪 and x not in 文字里不挪]
    if 漏列:
        坏.append(f"有 {len(漏列)} 列混着日期却**没登记过**:{漏列} —— "
                  f"`平移()` 会当场拒绝往下走,也就是**第二天 05:10 的定时任务直接失败**。"
                  f"往 `文字里也挪` 或 `文字里不挪` 里加一条(带理由)")
    else:
        说(f"  ✅ 每一列含日期的都登记过(纯日期列 {len(纯列)} · 文字里带日期 {len(混列)})")
    # 登记过却没扫到的只**提醒**,不算红:那张表可能还没建,或者这批数据里恰好没有日期
    没了 = ([x for x in 文字里也挪 if x not in 混列]
            + [x for x in 文字里不挪 if x not in 混列]
            + [x for x in 整列日期不挪 if x not in 纯列])
    if 没了:
        说(f"  ⚠ 登记过却没扫到的:{没了} —— 列改名了?表还没建?"
           f"**别当成「不用管了」**(它可能又变成会被挪的样子了)")
    # ── ⓪b 整列日期列里的值,**SQLite 的 `date()` 必须解析得出来** ──────────
    # 2026-10-10 栽到:`max(ordr.created)` 是 `2026-10-10 20:68`(68 分钟),
    # `date()` 解析不了就返回 **NULL**,于是 `link_check` 的
    # `hired_at >= date(max(ordr.created),'-180 day')` **永不为真** ——
    # 报「半年内入职的顾问 0 人」,而库里明明有(工号 60000015,世界今天前 60 天)。
    #
    # > 一句「这个库没有新人样本」和一句「最后一张订单的时间戳非法」,
    # > **在那条检查的输出上长得一模一样** —— 而它说的是第一句。
    #
    # **而且它是间歇的**:`max(created)` 随每日上新变,最大那行哪天恰好非法就红,
    # 所以同一份代码 8416e14 绿、4609198 红,中间没人碰过入职日期。
    # 两个源头都修了(`daily_fresh` 的分钟十位、`seed.py` 的小时没补零),
    # 存量 330 行由 `tools/fix_bad_timestamps.py` 修过 —— 这一条是**不许再回来**。
    #
    # ⚠️ 判据用的是 **SQLite 自己的 `date()`**,不是我们写的正则:
    # 会咬人的那个解析器就是 SQLite 的那个,拿别的正则去判等于判了另一件事
    # (`2026-02-16 9:16` 我们的正则认、`date()` 不认 —— 正是那 296 行)。
    坏值 = []
    for 名 in 纯列:
        t, col = 名.split(".", 1)
        try:
            n = c.execute(f'SELECT COUNT(*) FROM "{t}" WHERE "{col}" IS NOT NULL '
                          f'AND date("{col}") IS NULL').fetchone()[0]
        except sqlite3.Error:
            continue
        if n:
            坏值.append(f"{名}({n} 行)")
    if 坏值:
        坏.append(f"有 {len(坏值)} 列的值 **SQLite 的 date() 解析不出来**:{坏值[:6]} —— "
                  f"这种值会让任何 `date(列)` 的比较**静默变成 NULL**,"
                  f"而拿它当门槛的检查会报 0 而不是报错。"
                  f"跑 `python3 tools/fix_bad_timestamps.py --做`;"
                  f"**同时要去修写它的那个口**,不然明天又回来")
    else:
        说(f"  ✅ {len(纯列)} 个整列日期列的值,SQLite 的 date() 都解析得出来")
    说自己 = 现在停在哪天(c)
    有meta = bool(c.execute("select name from sqlite_master where type='table' and name='world_meta'").fetchone())
    if not 有meta:
        坏.append("库里没有 world_meta —— 这个库是平移上线之前建的,跑一次 tools/shift_world.py")
        c.close(); [说(f"  ❌ {x}") for x in 坏]; return 坏
    try:
        实际 = (c.execute("select max(created) from ordr").fetchone() or [None])[0]
    except sqlite3.Error:
        实际 = None
    c.close()
    说(f"  库说自己停在 {说自己};订单里最后一条是 {实际}")
    if 实际 and 实际[:10] != 说自己:
        坏.append(f"世界的最后一天({实际[:10]})和库里记的 world_today({说自己})对不上 —— "
                  f"**有日期没跟着挪**,或者有人手改过库")
    差 = (date.today() - date.fromisoformat(说自己)).days   # 真实时钟:这条检查问的就是「数据离今天差几天」,不问时钟没法答
    if 差 > 14 and not 只问能不能挪:
        坏.append(f"数据停在 {说自己},离今天 {差} 天 —— 太久了,"
                  f"「下周一条单都没有」这种假空会回来。跑:python3 tools/shift_world.py")
    elif 差 > 14:
        # 问的是「能不能挪」:旧**不是**不能挪的理由,挪正是要修它的那个动作
        说(f"  ⚠ 数据比今天早 {差} 天(> 14)—— 在「能不能挪」这个问题下**不算错**,"
          f"这一挪就是来修它的")
    elif 差 > 0:
        说(f"  ⚠ 数据比今天早 {差} 天 —— 该跑一次 `python3 tools/shift_world.py` 了(不算错)")
    else:
        说(f"  ✅ 世界和真实日期同一天")
    for x in 坏: 说(f"  ❌ {x}")
    return 坏


# ── 自测 ─────────────────────────────────────────────────────────
def _自测():
    import tempfile
    过, 挂 = [], []
    def ck(名, 真, 补=""):
        (过 if 真 else 挂).append(名)
        print(f"  {'✅' if 真 else '❌'} {名}{('  ' + str(补)[:130]) if 补 else ''}")

    p = os.path.join(tempfile.mkdtemp(), "t.db")
    c = sqlite3.connect(p)
    c.executescript("""
      create table ordr(id text, created text, note text);
      create table edit_log(ts text);
      create table factory_msg(at text, reason text);
      create table color_family(note text);
    """)
    c.execute("insert into ordr(id,created,note) values('D1','2026-08-31 19:58','没有日期的说明')")
    c.execute("insert into ordr(id,created,note) values('D2','2026-08-01 09:00','也没有')")
    c.execute("insert into edit_log(ts) values('2026-02-16 9:16')")      # 单位数小时
    c.execute("insert into factory_msg(at,reason) values('2026-08-20','工厂接单,承诺 2026-09-05 完工')")
    c.execute("insert into color_family(note) values('黛是青黑色(业务 2026-09-20 定)')")
    c.commit()

    ck("单位数小时的时间戳算「整列日期」(不算文字)",
       "edit_log.ts" in 扫列(c)[0], 扫列(c))
    c.close()

    r = 平移(p, "2026-09-24", 说=lambda *a: None)
    c = sqlite3.connect(p)
    ck("世界的最后一天 = 目标日期",
       c.execute("select max(created) from ordr").fetchone()[0][:10] == "2026-09-24",
       c.execute("select max(created) from ordr").fetchone()[0])
    ck("时刻留着(不是只挪日期)",
       c.execute("select max(created) from ordr").fetchone()[0].endswith("19:58"))
    ck("单位数小时的格式没被改写",
       c.execute("select ts from edit_log").fetchone()[0].endswith(" 9:16"),
       c.execute("select ts from edit_log").fetchone()[0])
    ck("间隔不变(两单原来差 30 天,现在还是 30 天)",
       (date.fromisoformat(c.execute("select max(created) from ordr").fetchone()[0][:10])
        - date.fromisoformat(c.execute("select min(created) from ordr").fetchone()[0][:10])).days == 30)
    ck("文字里复述的日期跟着挪了",
       "2026-09-29" in c.execute("select reason from factory_msg").fetchone()[0],
       c.execute("select reason from factory_msg").fetchone()[0])
    ck("来路日期**没有**被挪(业务哪天拍的板)",
       "2026-09-20" in c.execute("select note from color_family").fetchone()[0],
       c.execute("select note from color_family").fetchone()[0])
    c.close()

    r2 = 平移(p, "2026-09-24", 说=lambda *a: None)
    ck("跑第二次不会再挪", r2["天"] == 0, r2)
    c = sqlite3.connect(p)
    ck("跑两次之后最后一天还是目标日期",
       c.execute("select max(created) from ordr").fetchone()[0][:10] == "2026-09-24")

    # 没登记的文字日期列 → 拒绝动手
    c.execute("create table 新表(说明 text)")
    c.execute("insert into 新表(说明) values('这条里有 2026-05-05 但没人登记过')")
    c.commit(); c.close()
    r3 = 平移(p, "2026-09-25", 说=lambda *a: None)
    ck("每一列混着日期的都登记过了(没登记就拒绝动手)",
       "没登记过" in (r3.get("错") or ""), r3.get("错"))
    c = sqlite3.connect(p)
    ck("拒绝动手时一个值都没改",
       c.execute("select max(created) from ordr").fetchone()[0][:10] == "2026-09-24")
    c.close()

    # ── `--db`:在副本上动手,不许碰到真库 ──────────────────────────
    # 这三条守的是同一件事的两个方向,**两个方向错的代价都不可见**:
    #   往「没认出真库」偏 → 真库上的「按星期重算」被静默跳过(排班悄悄不成立)
    #   往「把副本认成真库」偏 → 在副本上平移,却去改了真库
    ck("--db 写成相对路径也认得出是真库(不然真库上的「按星期重算」会被静默跳过)",
       是真库(os.path.join(ROOT, "backend", "..", "backend", "lanxiu.db")) is True)
    ck("--db 指向别的库就不算真库", 是真库(p) is False)
    ck("互斥标记跟着被平移的那个库走,不跟着真库走",
       标记路径(p) == os.path.join(os.path.dirname(p), ".shifting")
       and 标记路径(p) != 标记路径(DB))

    # 副本上平移:**明说跳过了重算**。静默跳过的话,
    # 「重算过的库」和「排班还是旧星期边界的库」在每一行上都长得一样。
    p2 = os.path.join(tempfile.mkdtemp(), "t2.db")
    c = sqlite3.connect(p2)
    # 具名列 —— 门禁的「位置参数只许少不许多」那条棘轮当场咬住了第一版
    c.executescript("create table ordr(id text, created text);"
                    "insert into ordr(id, created) values('A','2026-08-31 10:00');")
    c.commit(); c.close()
    话 = []
    r4 = 平移(p2, "2026-09-20", 说=话.append)
    ck("副本上平移会明说「跳过按星期重算」(不静默)",
       not r4.get("错") and any("跳过" in x for x in 话), r4)

    # ── 「自不自洽」和「能不能挪」必须是两个问题(2026-10-18 用户拍的 B 案)──
    # 这三条合起来才算验住:**旧但好 → 能挪**、**坏 → 不能挪**、而提醒一条不丢。
    # 少了第二条,死锁就回来了;少了第三条,它会去挪一个半平移的库。
    from datetime import timedelta as _td
    def _造世界(停在, 实际=None):
        q = os.path.join(tempfile.mkdtemp(), "w.db")
        k = sqlite3.connect(q)
        k.executescript("create table ordr(id text, created text);"
                        "create table world_meta(k text primary key, v text);")
        k.execute("insert into world_meta(k,v) values('world_today',?)", (停在,))
        k.execute("insert into ordr(id,created) values('D1',?)",
                  ((实际 or 停在) + " 10:00",))
        k.commit(); k.close()
        return q

    _哑 = lambda *a, **kw: None
    _旧 = (date.today() - _td(days=46)).isoformat()   # 真实时钟:这三条验的就是「离真实今天差几天」那条检查,而它本身只能问时钟(见 查() 里同样标注的那一行);不用真实时钟造不出「旧了 46 天」这个场景
    _旧库 = _造世界(_旧)
    _坏全 = 查(_旧库, 说=_哑)
    _坏挪 = 查(_旧库, 说=_哑, 只问能不能挪=True)
    ck("数据旧了 46 天,问「自不自洽」→ **要说不自洽**(这个提醒不能丢)",
       any("太久了" in x for x in _坏全), _坏全)
    ck("同一个库,问「能不能挪」→ **要说能挪**(旧不是坏,而挪正是修它的动作)",
       not _坏挪, _坏挪)
    _歪库 = _造世界(_旧, 实际=(date.today() - _td(days=3)).isoformat())   # 真实时钟:同上,要造的是「库记的那天和数据实际那天对不上」,两个日期都得相对真实今天摆
    _坏歪 = 查(_歪库, 说=_哑, 只问能不能挪=True)
    ck("库真不自洽(记的那天和数据实际那天对不上),问「能不能挪」→ **也要说不能**",
       any("对不上" in x for x in _坏歪), _坏歪)

    # ── world_meta 逐键不挪(2026-11-03,④ 评价趋势那次事故)───────────────────
    # 值故意写成**会被日期正则匹配上**的样子:验的是「登记了所以不挪」,不是「格式碰巧躲过去」
    _窗库 = _造世界("2026-10-20")
    k = sqlite3.connect(_窗库)
    k.execute("insert into world_meta(k,v) values('rating_built_on','2026-10-20')")
    k.execute("insert into world_meta(k,v) values('rating_window','2026-07-01|2026-08-01|2026-09-01')")
    k.execute("insert into world_meta(k,v) values('rating_built_world','2026-10-20')")
    k.commit(); k.close()
    平移(_窗库, "2026-11-03", 说=_哑)
    k = sqlite3.connect(_窗库)
    _m = dict(k.execute("select k, v from world_meta").fetchall()); k.close()
    ck("平移后 rating_window 一个字都没变(登记了逐键不挪;值长得像日期也不挪)",
       _m.get("rating_window") == "2026-07-01|2026-08-01|2026-09-01", _m)
    ck("平移后 rating_built_world 没挪(登记了;挪了的话 rating_check 算出的平移天数永远是 0)",
       _m.get("rating_built_world") == "2026-10-20", _m)
    ck("同一列里没登记的日期键照旧跟着挪(rating_built_on 2026-10-20 → 2026-11-03)",
       _m.get("rating_built_on") == "2026-11-03", _m)

    # ── 「不认识的参数就拒跑」那道守卫 ────────────────────────────────────
    # **真去跑一次自己**(不在这儿重实现一份判断)—— 守卫活在 `__main__` 里,
    # 而这个脚本**不带参数时会真的去平移**:守卫没了,拼错一个字母就不是
    # 「先自检再挪」,而是「跳过自检直接挪」,而两者在「它挪了」上长得一模一样。
    import subprocess as _sp
    _r = _sp.run([sys.executable, os.path.abspath(__file__), "--can-shif"],
                 capture_output=True, text=True, timeout=180)
    ck("参数拼错了要拒跑(退出码 2),不许当成「没这个参数」接着去平移",
       _r.returncode == 2 and "不认识这些参数" in (_r.stdout + _r.stderr),
       f"退出码 {_r.returncode}")

    # ── 「平移后重算」那张表里的脚本,**文件得真的在** ───────────────────
    #
    # ⚠️ 这一条是 2026-10-23 CI 逮出来的那个 bug 的守卫。当时表里写的是
    #     "tools/realign_report_periods.py --写"
    # 而执行处 `os.path.join(ROOT, 脚本)` 把**整串当成一个文件名** ——
    # `can't open file '.../realign_report_periods.py --写'`,平移整条中断。
    #
    # **为什么本地 241 条全绿**:`平移后重算` 只在「天 != 0 **且**是真库」时才跑,
    # 而 `--selftest` / `--check` 两条路都不满足 —— 真跑一次平移的只有
    # CI 的「从零重建数据库」。
    # > 一条参数传法写错了的表项,和一条写对了的,**在本地那片绿勾上长得一模一样** ——
    # > 因为没有任何一条判据去看过这张表。
    #
    # 这一条查**结构**(文件在不在、argv[0] 里有没有空格),不查某个具体脚本名 ——
    # 改名、加一个带参的新脚本,它都还管用。
    坏表项 = []
    for 脚本, _why in 平移后重算:
        if not isinstance(脚本, list) or not 脚本:
            坏表项.append(f"{脚本!r} 不是 argv 列表"); continue
        if " " in 脚本[0]:
            坏表项.append(f"{脚本[0]!r} 的脚本名里有空格 —— 参数要单独一格,"
                          f"不能跟在名字后面(那会被当成文件名的一部分)")
        if not os.path.exists(os.path.join(ROOT, 脚本[0])):
            坏表项.append(f"{脚本[0]!r} 这个文件不存在")
    ck(f"「平移后重算」{len(平移后重算)} 个脚本的文件都真的在、参数单独成格",
       not 坏表项,
       f"{坏表项} —— **这条路只有真跑平移才会走到**(CI 的「从零重建」),"
       f"本地门禁走不到,所以它必须在这里被验;"
       f"坏了的表现是平移跑到一半中断,**而平移已经落库了**")

    # ── 水位线(12-01):水位以下的种子挪、以上的新行不挪、后建的表不挪、world_meta 照挪 ──
    _wp = os.path.join(tempfile.mkdtemp(), "w.db")
    _w = sqlite3.connect(_wp)
    _w.executescript("create table ordr(id text, created text); create table world_meta(k text primary key, v text);")
    _w.execute("insert into ordr(id, created) values('S1','2026-11-01 10:00')")
    _w.execute("insert into world_meta(k, v) values('world_today','2026-11-01')")
    _w.execute("insert into world_meta(k, v) values('demo_day','2026-11-01')")     # 平移本身不重写的键 —— world_today 每次都被直接写,验不出「照旧挪」
    _w.commit()
    with _w:
        定水位(_w)
    _w.execute("insert into ordr(id, created) values('N1','2026-11-01 11:00')")          # 定水位之后新长的
    _w.execute("create table later(ts text)"); _w.execute("insert into later(ts) values('2026-11-01 12:00')")
    _w.commit(); _w.close()
    _r2 = 平移(_wp, "2026-11-04", 说=lambda *a: None)
    _w = sqlite3.connect(_wp)
    _o = dict(_w.execute("select id, created from ordr"))
    ck("水位线:种子行挪了 3 天", _o.get("S1") == "2026-11-04 10:00", _o)
    ck("水位线:定水位之后新长的行不挪", _o.get("N1") == "2026-11-01 11:00", _o)
    ck("水位线:定水位之后才建的表不挪", _w.execute("select ts from later").fetchone()[0] == "2026-11-01 12:00",
       _w.execute("select ts from later").fetchone())
    ck("水位线:world_meta 照旧挪(世界今天到了目标日、别的日期键也挪了)",
       _w.execute("select v from world_meta where k='world_today'").fetchone()[0] == "2026-11-04"
       and _w.execute("select v from world_meta where k='demo_day'").fetchone()[0] == "2026-11-04",
       dict(_w.execute("select k, v from world_meta where k in ('world_today','demo_day')")))
    _w.close()
    # ── 落地(12-04):种子客户被新订单指着 → 不挪;种子订单被新行指着 → 它和它的客户都不挪;没人指的种子照挪 ──
    _lp = os.path.join(tempfile.mkdtemp(), "l.db")
    _w = sqlite3.connect(_lp)
    _w.executescript("create table customer(id text, created text); create table ordr(id text, customer_id text, created text);"
                     "create table followup(id text, order_id text, ts text); create table world_meta(k text primary key, v text);")
    _w.executemany("insert into customer(id, created) values(?,?)", [("CA", "2026-11-01"), ("CB", "2026-11-01"), ("CC", "2026-11-01"), ("CD", "2026-11-03")])
    _w.execute("insert into ordr(id, customer_id, created) values('OB','CB','2026-11-01 09:00')")              # 种子订单,客户 CB
    _w.execute("insert into ordr(id, customer_id, created) values('OC','CC','2026-11-01 09:00')")              # 种子订单,客户 CC,没人指
    _w.execute("insert into world_meta(k, v) values('world_today','2026-11-01')")
    _w.commit()
    with _w:
        定水位(_w)
    _w.execute("insert into ordr(id, customer_id, created) values('NA','CA','2026-11-01 15:00')")              # 新单挂在种子客户 CA 上
    _w.execute("insert into followup(id, order_id, ts) values('F1','OB','2026-11-01 16:00')")          # 新跟进挂在种子订单 OB 上
    _w.execute("insert into ordr(id, customer_id, created) values('ND','CD','2026-11-02 10:00')")              # 新单挂在 CD 上,而 CD 的建档日已经被多挪到这张单之后
    _w.commit(); _w.close()
    平移(_lp, "2026-11-04", 说=lambda *a: None)
    _w = sqlite3.connect(_lp)
    _c, _o = dict(_w.execute("select id, created from customer")), dict(_w.execute("select id, created from ordr"))
    ck("落地:被新订单指着的种子客户不挪", _c.get("CA") == "2026-11-01", _c)
    ck("落地:被新行指着的种子订单不挪,它的客户也跟着不挪", _o.get("OB") == "2026-11-01 09:00" and _c.get("CB") == "2026-11-01", (_o, _c))
    ck("落地:建档日已经越过名下新单的,落回那张单的日期(只往早改)", _c.get("CD") == "2026-11-02" and _c.get("CA") == "2026-11-01", _c)
    ck("落地:没人指的种子照挪 3 天", _c.get("CC") == "2026-11-04" and _o.get("OC") == "2026-11-04 09:00", (_o, _c))
    _w.close()
    # ── 放出过的款落地(12-08):种子商品放出后上架日停在放出那天;没放出的待上架款、没有计划日的老款照挪 ──
    _pp = os.path.join(tempfile.mkdtemp(), "p.db")
    _w = sqlite3.connect(_pp)
    _w.executescript("create table product(spu text, status text, plan_on_shelf text, on_shelf_at text, created text);"
                     "create table world_meta(k text primary key, v text);")
    _w.executemany("insert into product(spu, status, plan_on_shelf, on_shelf_at, created) values(?,?,?,?,?)", [
        ("P放出", "待上架", "2026-11-01", None, "2026-10-20"),           # 排了期的新款,下面模拟放出
        ("P排着", "待上架", "2026-11-20", None, "2026-10-20"),           # 还没到期
        ("P老款", "上架", None, "2026-10-25", "2026-10-01")])            # 演示老款,没有计划日
    _w.execute("insert into world_meta(k, v) values('world_today','2026-11-01')")
    _w.commit()
    with _w:
        定水位(_w)
    _w.execute("update product set status='上架', on_shelf_at='2026-11-01' where spu='P放出'")     # arrival_card.上新 做的就是这一句
    _w.commit(); _w.close()
    平移(_pp, "2026-11-04", 说=lambda *a: None)
    _w = sqlite3.connect(_pp)
    _p = {r[0]: r[1:] for r in _w.execute("select spu, on_shelf_at, created, plan_on_shelf from product")}
    ck("放出过的款:上架日停在放出那天,整行不再挪", _p["P放出"][0] == "2026-11-01" and _p["P放出"][1] == "2026-10-20", _p)
    ck("放出过的款:没有计划日的老款照挪 3 天", _p["P老款"][0] == "2026-10-28" and _p["P老款"][1] == "2026-10-04", _p)
    ck("放出过的款:还排着的待上架款建档日照挪、计划日不挪", _p["P排着"][1] == "2026-10-23" and _p["P排着"][2] == "2026-11-20", _p)
    _w.close()
    # ── 整户落地(12-05):客户被新单挂上 → 名下的种子订单、种子订单的签收、种子跟进都不挪;同账户的另一份档案也算这一户;
    #    别的户照挪;样本客户(护)不落地 ──
    _hp = os.path.join(tempfile.mkdtemp(), "h.db")
    _w = sqlite3.connect(_hp)
    _w.executescript("create table account(id text, created text); create table customer(id text, account_id text, created text);"
                     "create table ordr(id text, customer_id text, created text); create table pickup(id text, order_id text, ts text);"
                     "create table followup(id text, customer_id text, ts text); create table world_meta(k text primary key, v text);"
                     "create table product(spu text, created text); create table ordr_item(id integer primary key, order_id text, spu text);")
    _w.executemany("insert into product(spu, created) values(?,?)", [("P1", "2026-10-04"), ("P2", "2026-10-04")])
    _w.executemany("insert into ordr_item(order_id, spu) values(?,?)", [("SA", "P1"), ("SB", "P2")])
    _w.execute("insert into account(id, created) values('UA','2026-10-01')")
    _w.executemany("insert into customer(id, account_id, created) values(?,?,?)",
                   [("HA", "UA", "2026-10-01"), ("HA2", "UA", "2026-10-02"), ("HB", None, "2026-10-01")])
    _w.executemany("insert into ordr(id, customer_id, created) values(?,?,?)",
                   [("SA", "HA", "2026-10-05 09:00"), ("SA2", "HA2", "2026-10-06 09:00"), ("SB", "HB", "2026-10-05 09:00")])
    _w.executemany("insert into pickup(id, order_id, ts) values(?,?,?)", [("PA", "SA", "2026-10-09 10:00"), ("PB", "SB", "2026-10-09 10:00")])
    _w.execute("insert into followup(id, customer_id, ts) values('FA','HA','2026-10-03 11:00')")
    _w.execute("insert into world_meta(k, v) values('world_today','2026-11-01')")
    _w.commit()
    with _w:
        定水位(_w)
    _w.execute("insert into ordr(id, customer_id, created) values('NH','HA','2026-11-01 15:00')")     # 新单挂在种子客户 HA 上
    _w.commit()
    _护落 = 落地的行(_w, 读水位(_w), 护={"HA", "HA2"})
    _w.close()
    平移(_hp, "2026-11-04", 说=lambda *a: None)
    _w = sqlite3.connect(_hp)
    _c, _o = dict(_w.execute("select id, created from customer")), dict(_w.execute("select id, created from ordr"))
    _p, _f = dict(_w.execute("select id, ts from pickup")), dict(_w.execute("select id, ts from followup"))
    ck("整户落地:挂上的客户名下的种子订单、订单的签收、种子跟进都不挪",
       _o.get("SA") == "2026-10-05 09:00" and _p.get("PA") == "2026-10-09 10:00" and _f.get("FA") == "2026-10-03 11:00", (_o, _p, _f))
    ck("整户落地:同一个账户下的另一份档案和它的订单也不挪", _c.get("HA2") == "2026-10-02" and _o.get("SA2") == "2026-10-06 09:00", (_c, _o))
    ck("整户落地:别的户照挪 3 天", _c.get("HB") == "2026-10-04" and _o.get("SB") == "2026-10-08 09:00" and _p.get("PB") == "2026-10-12 10:00", (_c, _o, _p))
    _商 = dict(_w.execute("select spu, created from product"))
    ck("整户落地:落地户的种子订单指着的共用商品也不挪(只往上传),别的商品照挪", _商.get("P1") == "2026-10-04" and _商.get("P2") == "2026-10-07", _商)
    ck("整户落地:样本客户不落地(点了名的那一户一行都不停)", not _护落.get("customer") and not _护落.get("ordr") and not _护落.get("pickup"), _护落)
    _w.close()
    # 12-05:一晚落地暴增就拒绝平移 —— 把上限临时调成 0,上面那个库再挪一天(这时 HA 一户 2 个客户已落地,上次记的也是 2 → 不算暴增;
    #          把记录清成 0 再挪 → 2 − 0 > 0 → 拒)
    _w = sqlite3.connect(_hp); _w.execute("update world_meta set v='0' where k='landed_customers'"); _w.commit(); _w.close()
    _旧限 = 单晚落地上限
    globals()["单晚落地上限"] = 0
    try:
        _r = 平移(_hp, "2026-11-05", 说=lambda *a: None)
    finally:
        globals()["单晚落地上限"] = _旧限
    _w = sqlite3.connect(_hp)
    ck("落地暴增:一晚多出来的户数超过上限 → 拒绝平移,世界日期没动",
       bool(_r.get("错")) and "落地的客户" in _r["错"] and _w.execute("select v from world_meta where k='world_today'").fetchone()[0] == "2026-11-04", _r)
    _w.close()
    # 12-05:派生表(每晚重算重插)指着的不算挂上 —— 种子订单 OC 只被 deal_credit 的新行指着,照挪
    _w = sqlite3.connect(":memory:")
    _w.executescript("create table customer(id text, created text); create table ordr(id text, customer_id text, created text);"
                     "create table deal_credit(id integer primary key, order_id text, created text);"
                     "create table world_meta(k text primary key, v text);")
    _w.execute("insert into customer(id, created) values('CC','2026-11-01')")
    _w.execute("insert into ordr(id, customer_id, created) values('OC','CC','2026-11-01 09:00')")
    with _w:
        定水位(_w)
    _w.execute("insert into deal_credit(order_id, created) values('OC','2026-11-01')")
    _w.commit()
    _落 = 落地的行(_w, 读水位(_w))
    ck("落地:只被重算的派生表(成交归因)指着的种子订单不算挂上,它和它的客户照挪", not _落.get("ordr") and not _落.get("customer"), _落)

    # 接线:重建流程盖章之后定水位线 —— 少了这一步,重建出来的库没有水位线,悄悄退回「全挪」
    _rb = open(os.path.join(ROOT, "tools", "rebuild.sh"), encoding="utf-8").read()
    _i, _j = _rb.find("db_build.py --盖章 --重建时"), _rb.find("shift_world.py --定水位")
    ck("接线:rebuild.sh 盖章之后定水位线", 0 <= _i < _j, f"盖章在 {_i}、定水位在 {_j}")

    print(f"\n{'❌ ' + str(len(挂)) + ' 条挂了' if 挂 else '✅ ' + str(len(过)) + ' 条全过'}")
    return 1 if 挂 else 0


if __name__ == "__main__":
    # ⚠️ **不认识的参数一律拒跑。** 这个脚本**不带参数时的动作是「真的去平移」** ——
    # 所以把 `--can-shift` 拼错一个字母,它不会报错,会**跳过自检直接挪**。
    # > 一个「自检通过了所以挪」和一个「参数没认出来、自检压根没跑就挪」,
    # > **在「它挪了」这件事上长得一模一样。**
    # (2026-10-18 加 `--can-shift` 时顺手堵的:新参数给 bash 调用,
    #  而这个仓库为 bash 栽过四次 —— 中文参数名在 launchd 的 locale 下还可能变形,
    #  所以那个参数**另留了一个纯 ASCII 的名字**,定时任务用 ASCII 那个。)
    _认得的参数 = {"--selftest", "--db", "--check", "--能不能挪", "--can-shift", "--定水位",
                "--到", "--to", "--落回", "--补挪行", "--行", "--做"}
    _野参数 = [a for a in sys.argv[1:] if a.startswith("-") and a not in _认得的参数]
    if _野参数:
        print(f"\033[31m❌ 不认识这些参数:{_野参数}\033[0m")
        print("   **不认识就不跑** —— 这个脚本不带参数时会真的去平移,"
              "静默忽略一个拼错的参数等于「跳过自检直接挪」。")
        print(f"   认得的:{sorted(_认得的参数)}")
        sys.exit(2)
    if "--selftest" in sys.argv: sys.exit(_自测())
    # ── `--db`:对哪个库动手 ───────────────────────────────────────
    # 开它是为了**在副本上做端到端**(整库挪几百天,看判码/分布守不守恒)——
    # 以前要另搭一套临时目录才做得到,于是那条欠账一直挂着。
    # 解析放在这里(不是模块级),理由见文件开头 `DB` 那段:重绑 `DB` 会反掉守卫。
    库 = DB
    for i, a in enumerate(sys.argv):
        if a == "--db" and i + 1 < len(sys.argv): 库 = sys.argv[i + 1]

    if "--定水位" in sys.argv:
        _c = sqlite3.connect(库)
        with _c:
            _水 = 定水位(_c)
        _c.close()
        print(f"✅ 定了水位线:{len(_水)} 张表,{sum(_水.values())} 行以下是种子(之后新长的不再跟着挪)")
        sys.exit(0)
    if "--补挪行" in sys.argv:
        # 一次性修复:`--补挪行 1 --行 "ordr:65,69;customer:3"` 只数,加 `--做` 才写。写真库前先在副本上演练(--db 副本)。
        _天 = int(sys.argv[sys.argv.index("--补挪行") + 1])
        _行 = {}
        for _段 in sys.argv[sys.argv.index("--行") + 1].split(";"):
            _t, _ids = _段.split(":")
            _行[_t] = {int(x) for x in _ids.split(",")}
        _r = 补挪行(库, _行, _天, 真做="--做" in sys.argv)
        if _r.get("错"):
            print(f"\033[31m❌ {_r['错']}\033[0m"); sys.exit(1)
        print(f"✅ 补挪行:{_r}")
        sys.exit(0)
    if "--落回" in sys.argv:
        # 只做「落回挂上那天」、不平移:落地机制上线那天用一次(12-04,用户拍「等机制做完」由机制落回);平移里每次也会自己做
        _c = sqlite3.connect(库)
        with _c:
            _水 = 读水位(_c)
            _n = 落回挂上那天(_c, _水, 落地的行(_c, _水))
        _c.close()
        print(f"✅ 落回挂上那天:{_n} 行的 created 往早改了" if _水 else "ℹ️ 这个库没定水位线,没有落地这回事,什么也没改")
        sys.exit(0)
    if "--能不能挪" in sys.argv or "--can-shift" in sys.argv:
        # 自动平移开跑前问的就是这一个问题:**这个库坏没坏**(坏了再挪更说不清)。
        # 「数据旧不旧」不在这个问题里 —— 旧是该挪的理由,见 `查()` 的 docstring。
        print("演示世界 · 能不能挪" + ("" if 是真库(库) else f"(副本 {库})") + "\n" + "=" * 76)
        坏 = 查(库, 只问能不能挪=True)
        rc = _自测()      # 代码本身坏了也不该挪
        print()
        if 坏 or rc:
            print(f"\033[31m❌ 这个库现在不能挪:{len(坏)} 处不自洽\033[0m"); sys.exit(1)
        print("\033[32m✅ 能挪(库是自洽的;旧不旧不在这个问题里)\033[0m")
        sys.exit(0)
    if "--check" in sys.argv:
        print("演示世界的日期 · 自洽检查" + ("" if 是真库(库) else f"(副本 {库})") + "\n" + "=" * 76)
        坏 = 查(库)
        rc = _自测()
        print()
        if 坏 or rc:
            print(f"\033[31m❌ 世界日期 {len(坏)} 处不符合预期\033[0m"); sys.exit(1)
        print("\033[32m✅ 世界日期自洽\033[0m")
        sys.exit(0)
    到 = None
    for i, a in enumerate(sys.argv):
        if a in ("--到", "--to") and i + 1 < len(sys.argv): 到 = sys.argv[i + 1]
    到 = 到 or os.environ.get("LANXIU_SEED_TODAY") or date.today().isoformat()   # 真实时钟:同上,CI 和复现靠 LANXIU_SEED_TODAY 钉住

    # ── 互斥标记 ──────────────────────────────────────────────────
    # ⚠️ 这一条是并行会话(eureka-c5)2026-09-26 指出来的,而它是对的:
    # 这个脚本一次要重写 **115 个日期列 / 32 万个值**,中途被别人读到的库
    # 是**平移到一半的库** —— 而「库坏了」和「库正在被平移」长得一模一样。
    # `tools/rebuild.sh` 早就有 `.rebuilding` 标记,这里一直没有;
    # 而「谁都能直接敲这一行」和 09-18 栽的那三次是同一形状:
    # **调用方的守卫只护得住调用方。**
    标记 = 标记路径(库)
    老 = None
    if os.path.exists(标记):
        try: 老 = int(open(标记).read().strip())
        except Exception: 老 = None
    if 老 is not None:
        活着 = True
        try: os.kill(老, 0)
        except (ProcessLookupError, PermissionError): 活着 = (老 is not None and False)
        except Exception: 活着 = True
        if 活着:
            print(f"❌ 另一个平移正在跑(pid {老})—— 两个同时改同一个库,"
                  f"只会得到一个日期对不上的库,而它看起来完全正常")
            sys.exit(1)
        # 进程没了但标记还在 = 上一次被中断了。**这时候库可能是半平移的**,
        # 所以不静默接着跑:让人先跑 --check 看一眼。
        print(f"⚠️ 有一个残留的平移标记(pid {老} 已经不在了)——"
              f"**上一次可能被中断在一半**。\n"
              f"   先跑 `python3 tools/shift_world.py --check` 看世界自不自洽;"
              f"确认没问题再删掉 {标记} 重跑。")
        sys.exit(1)
    open(标记, "w").write(str(os.getpid()))
    import atexit as _atexit
    _atexit.register(lambda: os.path.exists(标记) and os.remove(标记))

    print(f"把演示世界平移到 {到}" + ("" if 是真库(库) else f" · 副本 {库}"))
    print("=" * 76)
    r = 平移(db=库, 到=到)
    if r.get("错"):
        print(f"\033[31m❌ {r['错']}\033[0m")
        print("   新加的表/列里有日期就要在 tools/shift_world.py 里登记:"
              "复述结构化日期的跟着挪,记「业务哪天定的」的不挪")
        sys.exit(1)
    print(f"\033[32m✅ 世界现在停在 {r['到']}\033[0m")
