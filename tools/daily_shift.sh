#!/usr/bin/env bash
# 每天把演示世界挪到当天 —— 定时任务调的就是这一行。
#
# 为什么需要它:数据不挪的话每天往后落一天,而**落的过程没有任何提示** ——
# 直到有人问「下周有哪些单」,发现一条都没有。那正是 2026-09-24 用户撞到的事。
#
# ⚠️⚠️ **变量名一律 ASCII。** bash 不接受中文变量名(这个仓库栽过四次)。
# 本机是 zsh、launchd 跑的是 bash/sh,而 zsh 允许中文变量名 ——
# **「我敲着能跑」和「定时任务能跑」的差别可以只是一个 shell。**
#
# ## 六条刻意的设计(①—④ 是原版的,⑤⑥ 是 2026-09-29 装定时任务时加的)
#
#   ① **可反复跑**:已经在今天就什么都不做(shift_world 自己判,差 0 天直接返回)
#   ② **重建进行中就让开**:两个进程同时写同一个库,只会得到一个半成品
#   ③ **跑完自己核一遍**:挪完要世界自洽(库说的那天 = 数据实际的那天),
#      不自洽就以非零退出 —— 定时任务的失败**默认是没人看的**,所以要留在日志里
#   ④ 日志**带时间戳、只追加**:要回答的是「它到底有没有跑」,不是「最后一次怎么样」
#   ⑤ **开跑前也核一遍**:③ 和 ⑤ 问的是两个问题 ——
#      跑前核是「这个库能不能挪」(半平移的库上再挪一次只会更说不清),
#      跑后核是「我挪完有没有挪坏」。**两道都要。**
#   ⑥ **记两个时间戳**(见下),这样「任务没在跑」和「在跑但每次失败」分得开
#
# ## ⚠️ 为什么是两个时间戳
#
#     .feynman/world-shift-tried   每次都记,**在干活之前记**
#     .feynman/world-shift-ok      成功了才记
#
# 两种失败下一步完全不同:
#   · 「尝试过」也旧了 → **任务根本没在跑**(没装上/被卸了/机器一直关机)→ 修任务
#   · 「尝试过」新、「成功过」旧 → **在跑但每次都失败** → 看日志
# 只记一个的话,这两种在那个时间戳上长得一模一样。
# 「尝试过」要在干活**之前**记:放到后面记,脚本挂在中途时它也不会更新,
# 于是两种又混回一起了。
#
# 判它健康不健康:`python3 tools/cron_health_check.py`(已进 check.sh)。
set -u
cd "$(dirname "$0")/.." || exit 1
LOG=".feynman/daily-shift.log"
TRIED=".feynman/world-shift-tried"
OK=".feynman/world-shift-ok"
mkdir -p .feynman
say(){ printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"; }

# ⚠️ **让开的那两种情况不更新「尝试过」** —— 它们不是失败,
# 但也不是「跑过一次」。更新了的话,一个永远在重建的机器会显得任务很健康。
if [ -f backend/.rebuilding ]; then
  say "跳过:有重建在跑(backend/.rebuilding 还在)"; exit 0
fi
if [ ! -f backend/lanxiu.db ]; then
  say "跳过:还没有库(没重建过)"; exit 0
fi

date '+%Y-%m-%dT%H:%M:%S' > "$TRIED"
say "开始"

# ⑤ 开跑前先核:世界不自洽的时候**不要挪** ——
#    往一个半平移的库上再挪一次,只会得到一个更说不清的库。
#
# ⚠️⚠️ **问的是 `--can-shift`,不是 `--check`(2026-10-18 用户拍的 B 案)。**
# 原来这里用 `--check`,而 `--check` 把「数据离今天 > 14 天」也算作不自洽 ——
# 于是机器关两周之后就死锁了:落后 > 14 天 → 自检红 → **这里拒绝平移** →
# 继续落后 → 永远红。日志里每天写一行「开跑前就不自洽,这次不挪」,
# 只有人手跑一次 shift_world.py 才解得开。
#   · 「有日期没跟着挪 / 有人手改过库」= 库坏了 → 该拒绝(这里要的就是它)
#   · 「数据停在 46 天前」      = 库好着只是旧了 → **那恰恰是该挪的理由**
# 这道闸问的本来就是「这个库**能不能**挪」(见上面 ⑤ 的原话),所以换成那个问题。
# ⚠️ 用 ASCII 那个名字(另有同义的中文名 `--能不能挪`):launchd 的 locale
# 可能让中文参数变形,而参数认不出来时 shift_world 会**拒跑**(退出码 2),
# 这里会当成「不能挪」而让开 —— 宁可不挪,也不要跳过自检去挪。
if ! OUT0=$(python3 tools/shift_world.py --can-shift 2>&1); then
  printf '%s\n' "$OUT0" | sed 's/^/    /' >> "$LOG"
  say "❌ 开跑前就不自洽,**这次不挪** —— 人要看一眼上面那几行"; exit 1
fi

if OUT=$(python3 tools/shift_world.py 2>&1); then
  printf '%s\n' "$OUT" | sed 's/^/    /' >> "$LOG"
else
  printf '%s\n' "$OUT" | sed 's/^/    /' >> "$LOG"
  say "❌ 平移失败"; exit 1
fi

# ③ 跑完自己核一遍
if OUT2=$(python3 tools/shift_world.py --check 2>&1); then
  date '+%Y-%m-%dT%H:%M:%S' > "$OK"
  say "✅ 完成,世界自洽"
else
  printf '%s\n' "$OUT2" | sed 's/^/    /' >> "$LOG"
  say "❌ 挪完了但世界不自洽 —— 去看上面那几行。**「成功过」那个时间戳没有更新**"; exit 1
fi

# ── ⑦ 每日上新(2026-10-09 加的)───────────────────────────────────────
#
# 上面那几步只把**日期**往前挪,**一条新记录都没有**。
# 用户 2026-10-09 的原话:「数据这几天没上新」「每天看到的是同一个世界,只是日期变了」。
#
# ⚠️ **两步的先后不能换**:
#   先 `daily_fresh`(造新单 / 跟进 / 预约 / 评价 + 推进存量),
#   再 `lifecycle_refresh`(按世界今天重算档位并对齐历史)——
#   新单改了「最近互动」这类事实,档位要跟着变,否则 `lifecycle_sync_check` 的 C 类会红。
#
# ⚠️ **它们的失败不改「成功过」那个时间戳** —— 那个戳说的是「平移成功了」,
# 而平移确实成功了。两件事混进一个戳,就分不清是哪一步坏的。
# 失败只记日志 + 让整轮以非零退出(定时任务的失败默认没人看,所以要留在日志里)。
# ── 跨月就重造评价(用户 2026-11-03 拍「自动重造」)──────────────────────────
# 评价的趋势按「今天所在月之前三个完整月」造;世界一跨月,那批数据就和该看的月份对不上
# (11-03 ④ 评价趋势红的病根)。没跨月这一步什么都不写。
# ⚠️ 知情代价(用户拍的时候摆过):**这是换考卷** —— 评测真值跟着这批评价变,跨月前后的分数不能直接比。
# 拿共享资源锁:别撞上正在跑的门禁(11-03 的误写正是撞在别人的门禁中间)。拿不到锁就不重造,
# 门禁会红在「评价数据的三个月窗口就是今天该看的那三个月」,并给出手动重造那一行
if OUT_R=$(./tools/gate_lock.sh --who "每日平移·跨月重造评价" python3 tools/backfill_rating.py --跨月才重造 2>&1); then
  printf '%s\n' "$OUT_R" | sed 's/^/    /' >> "$LOG"
  say "✅ 评价窗口核过(跨月就已重造)"
else
  printf '%s\n' "$OUT_R" | sed 's/^/    /' >> "$LOG"
  say "❌ 跨月重造评价没做成 —— 门禁会红在评价窗口那条;手动:./tools/gate_lock.sh python3 tools/backfill_rating.py --跨月才重造"
fi
FRESH_FAIL=0
if OUT3=$(python3 tools/daily_fresh.py --做 2>&1); then
  printf '%s\n' "$OUT3" | sed 's/^/    /' >> "$LOG"
  say "✅ 每日上新完成"
else
  printf '%s\n' "$OUT3" | sed 's/^/    /' >> "$LOG"
  say "❌ 每日上新失败 —— 回滚:python3 tools/daily_fresh.py --回滚"; FRESH_FAIL=1
fi
if OUT4=$(python3 tools/lifecycle_refresh.py --做 2>&1); then
  printf '%s\n' "$OUT4" | sed 's/^/    /' >> "$LOG"
  say "✅ 档位按今天重算完成"
else
  printf '%s\n' "$OUT4" | sed 's/^/    /' >> "$LOG"
  say "❌ 档位重算失败 —— 存的档位和今天的事实对不上了,页面报的人数会是旧的"; FRESH_FAIL=1
fi

# ── ③ 新造的那些行补上门店码 ─────────────────────────────────────────
# ⚠️ **这一步 2026-10-25 才加,而缺口从门店关联键那条线做完的第一天就在。**
# `tools/rebuild.sh`(从零重建)把回填那一步排在倒数第二步,
# ⚠️ **这行注释故意不照抄那条命令**:判据查的就是那个串,
# 注释里写一遍的话,删掉下面真正那一行之后判据照样绿(咬合当场逮住过)。
# 所以**重建出来的库全有码**;而每日这条路径只跑平移 + 上新,
# `daily_fresh` 造的新单 / 跟进 / 预约 / 评价带着门店串**而没有码**。
# 于是:重建完当天全绿 → 夜里平移造了新行 → **第二天早上**门禁红在
# 「每一行的 shop_code 都和它的 shop 串对得上」,而没有任何人改过代码。
#
# > 「回填排在最后」那句话**只在那条流水线里有意义** ——
# > 每日这条路径根本没有「最后」。
# > **一个「重建得出来的库」和一个「每天都还对得上的库」,是两件事。**
#
# 回填幂等(只填空的、只改对不上的),放在上面两步**都跑完之后**,两者一起兜住。
if OUT5=$(python3 tools/add_shop_code.py --做 2>&1); then
  printf '%s\n' "$OUT5" | sed 's/^/    /' >> "$LOG"
  say "✅ 新行的门店码补齐"
else
  printf '%s\n' "$OUT5" | sed 's/^/    /' >> "$LOG"
  say "❌ 门店码回填失败 —— 明天门禁会红在「shop_code 和 shop 串对得上」"; FRESH_FAIL=1
fi

# ── ④ 订单上那一列的触发器体检 ───────────────────────────────────────
# ⚠️ **这一步和上面那步性质不同。** 上面是**真的回填**(门店码没有触发器,
# 靠每日补一次);这一步是**验触发器还在工作** —— 它应该一行都不用填。
# 填了就说明有写口绕过了触发器,或者触发器被谁删了(**触发器活在库里,
# 而库不进版本库** —— 谁手工重建一次库而没跑 `--建列`,它就没了)。
# > 一个「触发器在工作」,和一个「触发器没了但每天有人回填」,
# > **在那一列的数据上长得一模一样** —— 而下一步完全不同。
if OUT6=$(python3 tools/add_cust_advisor.py --校验 2>&1); then
  printf '%s\n' "$OUT6" | sed 's/^/    /' >> "$LOG"
  say "✅ 订单冗余列的触发器在工作(一行都不用回填)"
else
  printf '%s\n' "$OUT6" | sed 's/^/    /' >> "$LOG"
  say "❌ 订单冗余列体检没过 —— **去查哪个写口绕过了触发器**,别当成回填一下就好"; FRESH_FAIL=1
fi

# ── ⑤ 让常驻服务认到新的「今天」(2026-12-08)──────────────────────────
# `seed.TODAY` 是进程 **import 时算一次**的常量(api_report 等十几处 `from seed import TODAY`)。
# 平移把库里的 world_today 挪了,而 8760 / 8770 / supervise 这三个常驻进程**不重启就一直拿着旧的那一天**。
# 活证明:supervise 12-04 起的,12-07 和 12-08 两天 08:00 的经营日报都被它自己拒了 ——
# 「2026-12-07(日报)还没到(今天 2026-12-05)」;12-06 那份没报错,但把过完的一天报成了「这一期还没过完」。
# 平时推送后常重启,把这件事盖住了;连着几天不推就露出来。
# > 一个「服务在跑」和一个「服务在跑、但活在三天前」,**在健康检查的 200 上长得一模一样。**
# aimc 不在名单里:它不 import seed(取数由 supervise 代跑),而且 kickstart 它会留孤儿 uvicorn。
# 只在装了这些 launchd 任务的机器上做;CI / 没装的环境明说「不适用」。想跳过:LANXIU_SHIFT_NO_RESTART=1。
if [ "${LANXIU_SHIFT_NO_RESTART:-0}" = "1" ]; then
  say "ℹ️ 没重启常驻服务(LANXIU_SHIFT_NO_RESTART=1)—— 它们还拿着启动那天的「今天」"
elif ! command -v launchctl >/dev/null 2>&1; then
  say "ℹ️ 没重启常驻服务:这台机器没有 launchctl(不适用,不是做过了)"
else
  # 夜跑评测还在跑就先等(并行会话 12-08 提醒):它 04:30 截止开新套,但开了的那套可能跑过 05:10(运维评测单套跑过 138 分钟),
  # 这时重启 8770 / supervise 会把它正在调的服务拉掉,那套记成失败。最多等 RESTART_WAIT_MAX 分钟(120,拍脑袋:
  # 等到 07:10 前后,赶在 08:00 的经营日报之前);还没完也重启 —— 日报拿着旧日期比一套评测重跑更糟,日志里照实写。
  RESTART_WAIT_MAX=120; WAITED=0
  while pgrep -f "tools/nightly_eval.py" >/dev/null 2>&1 && [ "$WAITED" -lt "$RESTART_WAIT_MAX" ]; do
    [ "$WAITED" -eq 0 ] && say "ℹ️ 夜跑评测还在跑,等它结束再重启常驻服务(最多等 $RESTART_WAIT_MAX 分钟)"
    sleep 300; WAITED=$((WAITED + 5))
  done
  if pgrep -f "tools/nightly_eval.py" >/dev/null 2>&1; then
    say "⚠️ 等了 $WAITED 分钟夜跑评测还没完 —— 照样重启(日报不能拿着旧日期);正在跑的那套评测可能记成失败"
  elif [ "$WAITED" -gt 0 ]; then
    say "ℹ️ 夜跑评测结束了(等了约 $WAITED 分钟)"
  fi
  for SVC in backend agentsite supervise; do
    if ! launchctl print "gui/$(id -u)/com.lanxiu.$SVC" >/dev/null 2>&1; then
      say "ℹ️ com.lanxiu.$SVC 没装,不重启(不适用,不是做过了)"
    elif launchctl kickstart -k "gui/$(id -u)/com.lanxiu.$SVC" >> "$LOG" 2>&1; then
      say "✅ 重启了 com.lanxiu.$SVC —— 让它认到新的「今天」"
    else
      say "❌ com.lanxiu.$SVC 没重启成 —— 它还活在启动那天,日报 / 周报会拒做或把日期算错;手动:launchctl kickstart -k gui/\$(id -u)/com.lanxiu.$SVC"; FRESH_FAIL=1
    fi
  done
fi

# 日志留最近 3000 行。不截的话它会一直长 ——
# 而④说的是「要答得出它到底有没有跑」,三千行足够答上几个月。
if [ -f "$LOG" ] && [ "$(wc -l < "$LOG")" -gt 3000 ]; then
  tail -n 3000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi

# ⚠️ **非零退出要放在最后**(日志截断之后)—— 提前 exit 会把截断那一步跳掉,
# 而日志一直长的后果要几个月后才看得出来。
if [ "$FRESH_FAIL" -ne 0 ]; then
  say "❌ 这一轮有步骤失败(见上面)—— 平移本身是成功的,「成功过」那个戳照常更新了"
  exit 1
fi
