#!/bin/bash
# 从零重建整个库 —— **一条命令,而且跑完 check.sh 要全绿。**
#
# ## 为什么要有它
#
# `HANDOFF.md` 曾经写着「库是可再生的……别去抢救某个特定的库文件」,
# 而 2026-09-16 实测:照那三步重建,`./check.sh` **红 26 项**。
#
# > 库能一直是绿的,**只因为没有人从零重建过它**。
#
# 而那句话会让人真的把库删掉。**一个「能跑」的库和一个「重建得出来」的库
# 长得一模一样** —— 直到有人换台机器,或者照着那句话动手。
#
# 这个脚本就是那句话的兑现:**步骤只有一处,不在文档里手抄一份。**
# `intent/db-not-regenerable.md` 的验收条件 ② 要求文档和它一致,
# 而「一致」的做法是**文档指向这个脚本**,不是抄一遍。
#
# ## 顺序不能换
#
#   seed.py          建表 + 主数据 + 种子订单 + 真值标注
#   run_journey.py   一条完整客户旅程(预约→量体→方案→下单→生产→交付)
#   grow_customers.py 客户补到 1000 个(账户 / 着装人 / 同意 / 量体都齐)—— **先有人,再放量**
#   simulate_sales.py 6 个月标品销量(库存预警要它才算得出可售天数)
#   order_mix.py     把其中一批改成定制单 + 重建售后/换货/维保 + 客户汇总按订单重算
#   backfill_rating.py    铺签收后的顾客评价
#   daily_fresh.py        「每日上新」那一步 —— 平移之后造一小批新记录 + 推进存量
#   seed_customer_tasks.py 造**客户族**的派单任务。交接里原来写「客户类还没造」——
#                         **不对**:客户族早有 79 条(预约到店 38 · 上门沟通 31 · 电话回电 7
#                         · 商机提醒 3),真缺口是「**接待任务 0 条**」这一整个类型。
#                         ⚠️ 它不只是补样本:`tasks.finish_task` 里那段**自动收尾**
#                         (「接待类任务做完了,把那条还开着的预约一并收尾」)写着「接待任务」,
#                         而库里是 0 条 —— **那一支从来没有数据走过**,
#                         `isolation_check` 那条判据也一直只在上门沟通上跑。
#                         造完会有 3 条预约被真的自动收尾。
#                         必须排在 shift_world 之后(要读 world_today)、
#                         backfill_opportunity 之后(商机提醒是它回捞出来的)。
#   seed_triage_samples.py  造研判队列的样本 —— **真调模型,模型真用工具**。
#                         triage 表一直是 0 条,而研判队列的验收门槛第一条是
#                         「样本量 0 不叫通过」。四段和置信度是 ops 从**过程信号**
#                         推的(查了几次数据、证据齐不齐),手填一条「置信度=高」
#                         等于把看板的分子分母一起编掉。
#                         ⚠️ **这一步每次重建都会真调模型**(用户 2026-10-11 拍的,
#                         没选录制回放)。代价说清:**CI 上调不动模型,所以 CI 的库里
#                         这张表是空的**,依赖它的判据在 CI 上一个字都没验 ——
#                         脚本会把这件事大声打印出来,但不会把 CI 判红。
#                         本机跑满 52 条约半小时;差评那 214 条**不跑**
#                         (方案自己声明「差评的 AI 辅助默认关闭」)。
#   touchpoint_history_seed.py  造接待触点(预约/到店流水/跟进)—— 这三张表的历史
#                         原来**只由 fakedata/mkt_sop_seed.py 顺带造,而它不在本配方里**
#                         (它不幂等,重跑撞 appointment.id)。后果 10-10 当场验到:重建一次
#                         预约 17456→79、日程 17587→220、跟进 10461→30,周报「进店客流」
#                         70→0 —— **而 37 步一步没少、check.sh 全绿**。
#                         **必须排在 lifecycle_history_seed 之前**:那一步按这三张表算
#                         「最近一次互动」,排在后面的话档位历史是在一个没人到过店的世界里算的。
#   seed_dispatch.py      造「派出去的任务」—— `schedule` 约 1.7 万行里绝大多数是
#                         `type='到店'` 的**接待记录**(end_ts 全是 NULL,10-11 重灌后 17391
#                         条;**别照抄这个数**,它跟着订单数走),真正的派单
#                         任务原来只有 93 条,撑不起「这周派了多少/谁手上压着/有没有
#                         逾期」。走写口正门(api.as_user + assign_task),所以权限照常
#                         生效、op_log 里有「谁干的」;回滚按台账不按 id 前缀(正门不
#                         让指定 id)。排在最后 —— 它只依赖 staff
#   seed_churned.py       造「真正流失过的老客户」—— 流失预警的 GONE / IMPROVING /
#                         「曾经是但现在没了」三支长期没有样本。前两支的根因是
#                         **库里最老的订单只有 364 天前,而「流失」要 365 天 —— 差一天**;
#                         第三支的根因不同:库里**没有一个人的 12 个月金额是往下走的**
#                         (末值低于自己峰值的 0 个)。排在造历史之前(历史要先有人有单)
#   teen_self_consent.py  给 14—18 周岁补「本人签」的身体数据同意(业务 10-10 晚:本人为准)。
#                         排在 shift_world / daily_fresh 之后:年龄按世界今天算,新着装人也要先造出来
#   lifecycle_history_seed.py  造「档位历史」(回算 12/9/6/3/0 五个时点)——
#                         ⚠️ **这一步 2026-10-09 才进配方**,而这张表是流失预警的训练样本。
#                         在那之前配方里**一步都没有造它**,所以 CI 的库里它永远是空的,
#                         依赖它的判据在 CI 上一个字都没验。
#   lifecycle_refresh.py  按世界今天重算档位并对齐历史
#   ⚠️ **后两步接进配方不只是为了建表。** 2026-10-09 并行会话查出一类问题:
#      `lifecycle_history` 在配方里一步都没有造 —— 于是**CI 的库里它永远是空的**,
#      依赖它的判据在 CI 上一个字都没验,而绿勾看起来完全正常。
#      > 一个「这个功能的取数都对」的绿勾,和一个「CI 上这个功能的数据根本不存在」的,
#      > **长得一模一样。**
#      所以每日那两步要在**从零重建**里也真跑一遍(它们都幂等,重复跑不翻倍)。
#                         ⚠️⚠️ **必须排在 shift_world 之后。** 2026-09-27 CI 连红两次:
#                         `seed.py` 重建之后世界回到**建库基准日 2026-08-31**,
#                         而 shift_world 才把它挪到真实的今天(+27 天)。
#                         排在平移之前的话,造数看到的「今天」是 08-31 ——
#                         它按「8 月」给月度目标,随后平移把那批评价**挪成了 9 月**,
#                         **而目标是按 8 月给的**。业务拍的「三个月上升」当场被抹掉大半
#                         (设计升 0.30,实现只有 0.10~0.18)。
#                         这是「签收月 vs 评价月」那个错的**第三个位置**:
#                         前两次在一个文件里,这一次藏在**步骤顺序**里。
#                         机械防线见 `backend/rating_check.py` 的
#                         「造数之后世界没有再被平移过」那一条。
#   clamp_future_done.py  把「有已发生的事落在今天之后」的单**整条时间线**挪回来
#                         ⚠️ 2026-09-27 扩了判据:原来只认「完工日在未来」,
#                         而「**签收**在未来」是另一种未来(19 个包裹),它一张也选不到
#                    ⚠️ **必须排在 shift_world 之前。** 它原来只由 shift_world 事后调用,
#                    而并行会话 2026-09-26 新加的「平移前置闸」挡在平移之前 ——
#                    于是从零重建会卡住:修它的工具排在拦它的闸后面。
#                    (种子里那 7 张单的完工日来自一个写死的 2026-09-15 上限,
#                     而锚点是 08-31;直接改那个上限会破「量体→投产 ≥20 天」那条 assert,
#                     真正晚的是那几条量体记录 —— 所以这一轮靠事后压,不动造数。)
#   level_customer_orders.py  削峰:把「一个人买了 162 次」摊给同店少单客户
#                    (业务 2026-09-26 定。**排在最后、shift_world 之前** ——
#                     它要读客户建档日和订单下单日比大小,得等所有造单的步骤都跑完)
#                    (业务 2026-09-18 的数据集规格,intent/order-aftersale-dataset.md)
#   seed_fitting.py  白坯试衣记录(要先有定制订单行)
#   backfill_contracts.py --写  给 10-10 之后已确认的定制单补订单确认书(10-27 才进重建)。
#                    ⚠️ 10-15 补那 56 份时是**对着现库跑了一次**,没进这张步骤表 —— 于是 10-27 从零重建
#                    order_contract 一条都没有,合同页冒烟当场红(「前 5 页订单里找不到一张有确认书的」)。
#                    **一次性补数也要进重建**,不然下一次重建就把它丢了。排在账户合并之后:确认书快照要认最终的客户
#   seed_reports.py  每家店一份上一个完整周的周报草稿(10-27 加)。经营报告原来全靠人在聊天里存,
#                    重建一次就全没了,报告页冒烟红在「只填了 2 个节点」。走 store_report → save_report 正门;
#                    正文是照取数包拼的、开头写明不是模型写的;只存草稿不确认
#   seed_test_customers.py  集成验证专用测试客户(IT- 开头,每家店一个,用户 10-26 拍)。**排在最后一批、门店码回填之前**
#                    (回填要在最后一批 —— shop_code_check 盯着;它自己也写门店码,放回填前面两边都对):
#                    前面造数看不到它们,账户号 UIT- 不占顺序编号(多一个号会让后面账户整体错位);不进统计(merge.人头条件)
#   seed_triage_tasks.py  几条 AI 真跑得动的未研判工单(**必须排在 seed_triage_samples 之后**)
#     ⚠️ 2026-10-15:它在 `daily_fresh` 里也会跑(「不够 3 条就补到 3 条」),
#        但那一步排在第 181 行 —— **那时 seed.py 造的 52 条工单还没被研判**,
#        补足一数「够用」就不补;紧接着 `seed_triage_samples` 把它们全研判掉,
#        于是**从零重建出来的库,队列里一条能点的都没有** ——
#        正是用户 2026-10-15 抱怨的那个状态(「给我做几个能跑的呀」)。
#        > 一个「补足跑过了」和一个「它跑的时候还不需要补」,
#        > **在重建日志上长得一模一样。**
#        脚本在流程里、逻辑也对,**只是位置不对**:它检查的时候条件还没成立。
#   add_cust_advisor.py --建列   订单上冗余「客户现在归谁」那一列的**三个触发器** + 回填
#                         ⚠️ **必须紧跟 seed.py**:那一列写在建表语句里(seed 第 933 行
#                         就会按它建索引 `ix_ordr_cust_adv`),而**触发器不在建表语句里**,
#                         所以 seed 插的那 2.6 万单这一列是 NULL —— 这一步回填它们。
#                         之后每一步造的新单由触发器自动填,不用再管。
#   add_cust_advisor.py --校验   **触发器的体检**,排在所有造数之后。
#                         它应该**一行都不用回填** —— 填了就说明有写口绕过了触发器,
#                         那是要去查的事。⚠️ **这行注释故意不照抄门店码那一步的命令** ——
#                         判据查的就是那个串,注释里写一遍的话,
#                         攻击把步骤表里真正那一项删掉之后,判据照样绿
#                         (咬合当场逮住过;今天在 daily_shift.sh 上已经踩过一次)。
#                         它和门店码那一步(上面倒数第二项)**不是一回事**:
#                         后者是真的回填(门店码没有触发器,靠每轮补),
#                         这一个是**验触发器还在工作**。
#                         > 一个「触发器在工作」和一个「触发器没了但每轮有人回填」,
#                         > 在那一列的数据上长得一模一样。
#   make_todo.py     待办清单(从 intent/ 生成)
#
# ⚠️ **后面每一步都依赖前面那一步的产物**,跳一步不会报错,
# 只会让某几张表空着 —— 而空表和「有数据但都是 0」在库里长得一样。
#
# 用法: ./tools/rebuild.sh
set -e
cd "$(dirname "$0")/.."

# ── 互斥标记:**「库坏了」和「库正在被重建」长得一模一样** ─────────────
# 2026-09-18 一天里,另一个会话三次读到重建到一半的库:一次报「表从 67 掉到 64」、
# 一次 `no such table: fitting`、一次门禁加 48 条咬合一起红 —— 每次都先花几分钟
# 确认「是不是我改坏了」。这两种情况该触发的动作正好相反:前者要去查,后者只要等。
# 标记里写进程号:check.sh / bite_run.py 看见它**而且那个进程还活着**就停下说明原因;
# 进程已经不在(上次重建崩了留下的)就当没看见 —— 不能让一个残留文件永远卡住门禁。
# ── 两种用法,差别只在「有没有一个库要被删掉」 ──────────────────────────
# 2026-09-20 外部审阅点出:`start.sh` 首次启动只跑了 `seed.py` —— **15 步里的第 1 步**。
# 2026-09-21 在隔离副本里实测:这样起出来的库 **65 张表 / 12886 行**,
# 而实际在用的库是 **79 张表 / 198646 行**;`roster` / `fitting` / `call_transcript`
# 等 **14 张表根本不存在**,订单只有 46 张(实际 26587 张)。
#
# 而 `start.sh` 当时只看了一眼「库文件在不在」——
# **一个只跑了第 1 步的空壳库,和一个跑完 15 步的库,在那个 `[ -f ]` 眼里长得一模一样。**
# 它还不会崩:首页照常打开,直到有人点进排班才 `no such table`。
#
# 修法**不是**让 start.sh 来调这个会删库的脚本(审阅明确反对:不能让每次启动
# 都执行一个有删除行为的脚本),而是给它一个**自己会拒绝删东西**的入口:
#
#   ./tools/rebuild.sh                删库重建 —— 人主动敲,有 3 秒反悔时间
#   ./tools/rebuild.sh --fresh-only   只在**没有库**的时候建;库已经在了就直接退出,
#                                     所以它**不可能删掉任何人的数据**。start.sh 用这个。
#
# 注意拒绝的判断写在**这个脚本里面**,不是写在调用方 ——
# 调用方的守卫只护得住调用方,而谁都能直接敲这一行。
#
# 步骤表仍然只有下面那一份。**分叉的是入口,不是步骤** ——
# 两份步骤表会各自漂移,而「漂了」和「没漂」在跑完的库上又是长得一样的。
FRESH_ONLY=0
if [ "$1" = "--fresh-only" ]; then FRESH_ONLY=1; fi

MARK=backend/.rebuilding
if [ -f "$MARK" ] && kill -0 "$(cat "$MARK")" 2>/dev/null; then
  echo "❌ 另一个重建正在跑(pid $(cat "$MARK")),两个同时写同一个库只会得到一个半成品"
  exit 1
fi
echo $$ > "$MARK"
# ⚠️ 这两个新文件挂在**同一个** trap 上。
#    再写一句 `trap ... EXIT` 不是「再加一个」,是**把上面那个顶掉** ——
#    于是 $MARK 不再被清理,而「重建在跑」这个标记留着的后果是
#    每日平移从此天天让开(daily_shift.sh 第 ② 条)。
STEP_TIMES="${TMPDIR:-/tmp}/rebuild.$$.times"
# ⚠️ **每一步的输出写进「这一轮自己的」文件,不是一个固定路径。**
#    原来三处都写死 `/tmp/rebuild-step.out` —— 两个会话同时重建就**互相覆盖**,
#    而被覆盖的恰好是失败那一步的详情(`tail -15` 读的就是它)。
#    check.sh 为同一个坑改过一次(2026-10-09),这里漏了。
STEP_OUT="${TMPDIR:-/tmp}/rebuild-step.$$.out"
trap 'rm -f "$MARK" "$STEP_TIMES" "$STEP_OUT"' EXIT
if [ "$FRESH_ONLY" = 1 ]; then
  if [ -f backend/lanxiu.db ]; then
    echo "❌ --fresh-only 只管「从无到有建库」,而 backend/lanxiu.db 已经在了 —— 它不会去动它。"
    echo "   真要重建,请直接敲 ./tools/rebuild.sh(它会先说清楚要删什么,并留 3 秒反悔)。"
    exit 1
  fi
  echo "📦 首次建库:下面 53 步**全跑完**才算建好,少一步都会让某几张表空着。"
else
  echo "⚠️  这会删掉 backend/lanxiu.db 重新生成。Ctrl-C 可中止,3 秒后开始。"
  sleep 3
fi

# ⚠️ **变量名用 ASCII。** 第一版写的是 `for 步 in ...`,bash 报
# `not a valid identifier`,于是**循环体一步都没跑** ——
# 而脚本照样打印了「✅ 重建完成」。
# `set -e` 没救它:那个错发生在循环语法解析,不是命令失败。
#
# **一个什么都没做的脚本,和一个做完了的脚本,输出长得一模一样。**
DONE=0
: > "$STEP_TIMES"
BUILD_T0=$SECONDS
# ⚠️ **场合标签(backfill_scene)排在造旅程之前**(2026-09-22 挪的):
# 白坯试衣必试的三类里「婚服」按商品的「婚礼婚服」场合标签认,而旅程会把订单推到开裁 ——
# 标签还没挂的话婚服判不出、闸判「判不了」、旅程卡在待生产,**时间没挪回过去,留下一批未来日期**
# (数据规范 C4 / A15 当场红)。场合标签只依赖商品和知识库,放前面不缺任何输入。
for STEP in "backend/seed.py" "backend/migrate.py" "tools/add_shop_code.py --建列" "tools/add_cust_advisor.py --建列" "tools/backfill_scene.py" "tools/run_journey.py 42" "tools/grow_customers.py" "tools/simulate_sales.py" \
            "tools/order_mix.py" "tools/backfill_order_measure.py" "backend/seed_fitting.py" "backend/seed_pickup.py" "backend/seed_repair.py" "tools/backfill_color.py" \
            "tools/backfill_transcript.py" "tools/backfill_terms.py" "tools/backfill_opportunity.py" "tools/backfill_roster.py" "tools/backfill_credit.py" "tools/ensure_tables.py" "backend/migrate.py" "tools/add_shop_code.py --建列" "tools/backfill_fixtures.py" "tools/backfill_biz_fields.py" "tools/backfill_link.py" "tools/backfill_wattr.py" \
            "tools/seed_factory_feed.py" "backend/seed_pickup.py --铺到包裹" "tools/seed_pending_orders.py" \
            "tools/clamp_future_done.py" "tools/level_customer_orders.py" \
            "tools/shift_world.py" "tools/backfill_rating.py" \
            "tools/daily_fresh.py --做" "tools/teen_self_consent.py --做" "tools/seed_churned.py --做" \
            "tools/touchpoint_history_seed.py --做" \
            "tools/lifecycle_history_seed.py --做" \
            "tools/lifecycle_refresh.py --做" "tools/seed_dispatch.py --做" \
            "tools/seed_customer_tasks.py --做" "tools/seed_new_products.py --做" \
            "tools/seed_triage_samples.py --做" \
            "tools/seed_triage_tasks.py --写" \
            "tools/unify_account_advisor.py --做" \
            "tools/merge_account_duplicates.py --做" \
            "tools/backfill_contracts.py --写" \
            "tools/seed_reports.py" \
            "tools/seed_test_customers.py" \
            "tools/backfill_browse.py" \
            "tools/add_shop_code.py --做" \
            "tools/add_cust_advisor.py --校验" \
            "tools/make_todo.py"; do
  printf "\n\033[1m▸ %s\033[0m\n" "$STEP"
  STEP_T0=$SECONDS
  python3 $STEP > "$STEP_OUT" 2>&1 || {
    echo "  ❌ 这一步失败了,后面的不跑 —— **跳过一步不会报错,只会让某几张表空着**"
    tail -15 "$STEP_OUT" | sed 's/^/     /'
    exit 1
  }
  # ⚠️ 记的是**起、止两个时刻**(都相对重建开始),不是一个时长。
  #    为什么:`SECONDS` 是整秒,记时长的话每步 ±1 秒、四十步**累积**起来
  #    足以把下面那个「空档」搅浑 —— 而那个数正是这本账的全部价值。
  #    记起止就能把「步与步之间的空档」单独算出来、单独列出来,
  #    **而今天那 215 秒就是一个空档**。
  printf '%s\t%s\t%s\n' "$((STEP_T0 - BUILD_T0))" "$((SECONDS - BUILD_T0))" "$STEP" >> "$STEP_TIMES"
  tail -2 "$STEP_OUT" | sed 's/^/     /'
  DONE=$((DONE + 1))
done

# **自己证明干了活。** 不加这一条的话,上面那个 bug 会一直以「✅」收场。
# ⚠️ **加步骤要改这个数。** 2026-10-09 加了 daily_fresh / lifecycle_refresh 两步,
# 忘了改 —— `backend/firstrun_check.py` 当场逮到「步骤表 31 步,自校验却写着 29 步」。
# 这个数存在的理由正是「循环没跑全,而上面看起来是顺利的」,所以它自己不能过期。
if [ "$DONE" -ne 53 ]; then
  echo "❌ 只跑了 $DONE 步(应该 53 步)—— **循环没跑全,而上面看起来是顺利的**"
  exit 1
fi
# ── 给库盖章:是哪次提交、哪一版造数逻辑建的(10-26 和并行会话商定)────────────────
# 记在库自己身上(world_meta 的 build_* 键),任何读库的人都查得到 —— 夜跑、门禁、评测。
# 不然「新代码 + 旧库」跑出来的成绩单,和条件一致的那份长得一模一样。放在循环外:不算一步、不改上面那个数
python3 backend/db_build.py --盖章 --重建时 || { echo "❌ 库没盖上章 —— 读库的人认不出这是哪一版造数建的"; exit 1; }
# ── 定水位线(用户 12-01 拍,台账第一百零四条):重建出来的全是种子,之后每晚平移只挪它们;新长的行按真实时间走 ──
python3 tools/shift_world.py --定水位 || { echo "❌ 没定上水位线 —— 之后新长的行会被当成种子每晚平移,永远停在今天"; exit 1; }
# ── 耗时账(2026-10-19 加的,和 check.sh 那本是同一件事)────────────────────
# ⚠️ 最要紧的是最后那行 **「归不到任何一步的 N 秒」**。
#    2026-10-19 CI 上有一次 215 秒的停顿,就落在 order_mix 退出之后、
#    下一步的标题打出来之前 —— 那地方这个脚本只做了一次 `DONE` 加一。
#    **按步去看的话,它会被算到 order_mix 头上**,于是两个会话都以为
#    order_mix 从 14 秒变成了 229 秒,去查一个根本没变过的脚本。
# ⚠️ 这一段只打印、**不参与判红**,自己崩了也不许带倒重建(`|| true`)。
if [ -s "$STEP_TIMES" ]; then
  python3 -c 'import sys
步 = []
for ln in open(sys.argv[1], encoding="utf-8"):
    f = ln.rstrip("\n").split("\t")
    if len(f) == 3:
        try:
            步.append((int(f[0]), int(f[1]), f[2]))
        except ValueError:
            pass
total = int(sys.argv[2])
if not 步:
    raise SystemExit(0)
# 空档 = 上一步止 → 下一步起;再加上头尾两段
空档 = [(步[i + 1][0] - 步[i][1], "↑ 这一步之后的空档:" + 步[i][2]) for i in range(len(步) - 1)]
空档.append((步[0][0], "↑ 第一步之前(建库脚本自己的准备)"))
空档.append((total - 步[-1][1], "↑ 最后一步之后(收尾)"))
走 = sum(b - a for a, b, _ in 步)
空 = sum(d for d, _ in 空档)
print("\n\033[1m建库耗时账(秒)—— 共 %d 步,只列 ≥ 1 秒的\033[0m" % len(步))
for a, b, n in sorted(步, key=lambda r: r[0] - r[1]):
    if b - a >= 1:
        print("  %6d  %s" % (b - a, n))
print("  " + "-" * 62)
print("  各步之和 %d 秒 · 空档合计 %d 秒 · 整个重建 %d 秒" % (走, 空, total))
大空 = sorted((d, n) for d, n in 空档 if d >= 5)
if 大空:
    print("  \033[1m⚠️ 有 ≥ 5 秒的空档 —— 这些时间不属于任何一步:\033[0m")
    for d, n in reversed(大空):
        print("    %6d  %s" % (d, n))
    print("     空档不是哪一步变慢了。2026-10-19 CI 上有一次 215 秒的空档落在")
    print("     order_mix 之后,**按步去看就成了「order_mix 从 14 秒变成 229 秒」** ——")
    print("     两个会话都去查了一个根本没变过的脚本。")
else:
    print("  ✓ 没有 ≥ 5 秒的空档(每一秒都归到了某一步)")' "$STEP_TIMES" "$((SECONDS - BUILD_T0))" || true
else
  # ⚠️ **这本账自己坏了也要出声。** 静默跳过的话,下次要查「哪一步慢」时
  #    只会发现表不见了 —— 而那和「重建本来就没跑几步」长得一模一样。
  printf "\n⚠️ 建库耗时账是空的 —— 记账那一步自己坏了(不影响重建成败)\n"
fi
printf "\n\033[32m✅ 重建完成(%s 步全跑到)\033[0m —— 现在跑 ./check.sh,**全绿才算真的重建得出来**。\n" "$DONE"
