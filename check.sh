#!/bin/bash
# 一条命令跑完全部检查。任一失败即整体失败。
cd "$(dirname "$0")"
# 库正在重建时不跑 —— 这时候的红不代表任何东西(见 tools/rebuild.sh 开头的互斥标记)
if [ -f backend/.rebuilding ] && kill -0 "$(cat backend/.rebuilding)" 2>/dev/null; then
  echo "⏸  库正在重建(pid $(cat backend/.rebuilding)),这时候跑出来的红不代表任何东西 —— 等它跑完再跑"
  exit 3
fi
FAIL=0; BAD=0; CRASH=0
# .pyc 缓存的坑,踩过两次,**两次是同一个坑的两半**:
#
#   第一半(不写):咬合测试把某个模块改坏又在**同一秒内**改回来,而文件大小正好没变 ——
#     CPython 判断缓存是否失效看的就是 (源文件 mtime 秒数, 大小),两个都没变就直接用旧的 .pyc。
#     结果检查跑的是被改坏的那一版,红得莫名其妙。
#
#   第二半(不读):上面那行 `PYTHONDONTWRITEBYTECODE=1` 只阻止**写**,不阻止**读**。
#     修好 textmatch.py 的否定作用域之后,上一次留下的旧 .pyc 还在,于是 V2 的文本判分
#     一直是 32/40 —— **源码是对的,跑的是旧字节码**。查了半天差点去怀疑判分逻辑。
#
# 「防止产生」和「防止使用」是两件事。两半都要堵:先清干净,再禁止写。
find . -name __pycache__ -type d -not -path './agentsite/.venv/*' -exec rm -rf {} + 2>/dev/null
export PYTHONDONTWRITEBYTECODE=1
# >>> 本轮临时目录
# ⚠️ **这一轮门禁的临时文件都落进一个专用目录,退出时整个删掉**(2026-12-04)。
# 约 40 个检查把库拷到 `$TMPDIR` 验完不清(有的提前 return、有的压根没写清理),一份库副本几十 M,
# 9 天攒了约 110G —— 12-04 一轮推送红在「磁盘写满」上,而红的那条检查和磁盘毫无关系。
# 一个个去补清理补不完(新写的检查还会再漏),所以在这里兜:子进程的 mkdtemp / mktemp 都跟 TMPDIR 走。
# 上一轮被强杀没来得及删的,下一轮开头按「6 小时没动过」扫掉(6 小时是拍的:最长一轮连睡眠约 2.8 小时)。
# 锁在 /tmp/lanxiu-gate.lock,不跟 TMPDIR 走,不受影响。`tools/gate_tmp_check.py` 守这一段。
LANXIU_TMP_BASE="${TMPDIR:-/tmp}"; LANXIU_TMP_BASE="${LANXIU_TMP_BASE%/}"
find "$LANXIU_TMP_BASE" -maxdepth 1 -name 'lanxiu-gate-run.*' -type d -mmin +360 -exec rm -rf {} + 2>/dev/null
LANXIU_RUN_TMP="$(mktemp -d "$LANXIU_TMP_BASE/lanxiu-gate-run.XXXXXX")" || { echo "❌ 建不出本轮临时目录($LANXIU_TMP_BASE)—— 停"; exit 3; }
export LANXIU_RUN_TMP
export TMPDIR="$LANXIU_RUN_TMP"
trap 'rm -rf "$LANXIU_RUN_TMP"' EXIT
# <<< 本轮临时目录
# ⚠️ **检查不许往真库的操作台账写**(2026-10-19)。不少检查把业务数据写在库副本上,`oplog.DB` 却没跟着指过去,
# 于是真库台账里出现「张静静把 SC21711 改派给周叙」这种挂在真员工名下的假操作 —— 业务表干净、检查全绿,
# **台账本来就该有新行,多几行假的没人会觉得怪**。这个变量在,`oplog.log_op` 遇到「门禁里写真库」就不写、记一笔;
# 收尾那一步汇总点名。页面上真人点的不受影响(服务进程不在门禁里,没有这个变量)。
export LANXIU_CHECK_LEAK="$(mktemp -t lanxiu-oplog-leak.XXXXXX)"
# ⚠️⚠️ **门禁跑在一份库副本上,不碰真库**(2026-11-12,执行手册 W02)。
# 255 个检查里 123 个直接连 `backend/lanxiu.db`,只有三十来个自己拷副本 —— 丢 55 条评价(11-03)、
# 台账假操作(10-19)、69 条咬合规格改真库(10-17)全是同一个根:**检查默认连真库,漏一处就写真库,而漏的那处不报错**。
# 做法:这里拷一份(在线备份,不用 cp —— 别的检出里库是软链),`tools/gate_db/sitecustomize.py` 把门禁里
# 每个 Python 进程连真库的 `sqlite3.connect` 改连到副本。127 处 `DB = …` 一处不用改;
# 服务进程(8760 / 8770 / 8801)不在门禁里,不受影响。`tools/gate_db_check.py` 验连接真落在哪。
# 用的是专门的 LANXIU_GATE_DB,**不复用 LANXIU_DB** —— 那个变量 MCP 工具服务和两条检查各有用处。
# 拷不出来就停:在真库上接着跑,等于退回老样子而且没人知道。
LANXIU_REAL_DB="$(python3 -c 'import os;print(os.path.realpath("backend/lanxiu.db"))')"
LANXIU_GATE_DIR="$(mktemp -d -t lanxiu-gate-db.XXXXXX)"
LANXIU_GATE_DB="$LANXIU_GATE_DIR/lanxiu.db"
# ⚠️ `.timeout`:真库上 8760 偶尔在写,裸 `.backup` 撞上就当场「database is locked」退出 —— 11-13 实测连拷 6 次败 1 次。
#    gate_print_check 会嵌套调 6 次本脚本(每次都拷),于是门禁连着两轮红在它身上、单跑又是绿的。等最多 15 秒再拷。
if [ -f "$LANXIU_REAL_DB" ] && sqlite3 -cmd ".timeout 15000" "$LANXIU_REAL_DB" ".backup '$LANXIU_GATE_DB'" 2>/dev/null && [ -s "$LANXIU_GATE_DB" ]; then
  export LANXIU_REAL_DB LANXIU_GATE_DB
  export PYTHONPATH="$PWD/tools/gate_db${PYTHONPATH:+:$PYTHONPATH}"
  echo "🗄  门禁跑在库副本上($(du -h "$LANXIU_GATE_DB" | cut -f1),真库不碰)"
else
  echo "❌ 门禁拷不出库副本($LANXIU_REAL_DB → $LANXIU_GATE_DB)—— 停。在真库上接着跑等于退回老样子"
  rm -rf "$LANXIU_GATE_DIR"
  exit 3
fi
# ⚠️ **缩进用 awk 不用 sed。** macOS 自带的是 BSD sed,
# 在 LANG=zh_CN.UTF-8 下处理某些中文输出会**断言失败直接 abort**:
#
#     Assertion failed: (advance > 0), function substitute, file process.c, line 462
#     ./check.sh: line 23: 21292 Abort trap: 6   | sed 's/^/  /'
#
# 2026-09-20 两个会话各撞到一次。危险的半边在**失败分支** ——
# 那里 sed 负责打印失败详情,它一崩就只剩一行「✗ 失败」,
# **一个字的原因都没有**,而 FAIL=1 照样置上了。
# 于是「查不出为什么红」会被当成「这条检查坏了」。
#
# awk 输出逐字一致(验过),而且喂它二进制垃圾也不崩。
# ⚠️ **「判定不过」和「根本没跑完」要分开数。**
# 2026-09-24:我自己 grep 输出里的「❌」来判断门禁绿不绿,而 gate_test 崩在
# TypeError 上 —— **崩溃不打印那个字**,于是「0 个 ❌」被我读成了全绿,
# 是并行会话发消息才知道是红的。
# 崩了和判定不过,下一步完全不同:一个是「这条检查压根没验过」,
# 一个是「验了,不合格」。收尾行把两个数分开报。
# ⚠️⚠️ **每条检查都有一道墙** —— 2026-10-09 加的,因为挂住**看起来不像红**。
#
# 那天 `agent/trace_check.py` 里一条没加锚点的前瞻正则变成了 O(n²),
# 跟着 `backend/api.py` 长到 28.8 万字之后要跑约 3 小时。
# CI 上的表现:主门禁这个 job 跑到 20 分钟撞上 `timeout-minutes: 20`,
# 列表里显示一条 **`cancelled`**。
#
# > **一条「挂住被掐」的 `cancelled`,和一条「新 push 把旧 run 掐掉」的 `cancelled`,
# > 在 run 列表上长得一模一样** —— 于是它连着挂了 4 次都没人当成红。
# > 我自己也是核了「被掐的时刻有没有新 push」才分清的。
#
# 所以超时要在**这里**变成一条明确的红,而不是指望外层 job 的墙。
# 并且它归到**「崩了 / 没验过」**那一类,不是「判定不过」——
# 它确实一个字都没验,和「验了不合格」下一步完全不同。
#
# 墙定在 600 秒:现存最慢的一条也远低于它,所以**只有真挂住才会撞上**。
# 要调用 `CHK_TIMEOUT=900 ./check.sh`(别为了让某条过去而放宽,先问它为什么慢)。
# ⚠️ 这台机器**没有 `timeout(1)`**(macOS 不带,也没装 coreutils),所以用 python3 当看门狗。
# ⚠️ bash 的变量名**只能是 ASCII** —— 写 `每条超时=600` 会当成命令去执行。
#    (这是中文标识符第 5 次咬人,前 4 次在工具 schema 的属性名上。)
CHK_TIMEOUT=${CHK_TIMEOUT:-600}
# ⚠️⚠️ **每条检查的输出要写进「这一轮自己的」临时文件,不是一个固定路径。**
#
# 2026-10-09 和并行会话**同时跑根门禁**时撞到:这里原来写死一个**固定路径**
# (`/tmp/` 下一个不带进程号的名字),
# 5 处都用它,于是两轮并行**互相覆盖**。影响的边界(看过代码,分清了):
#     红/绿的**判定**     —— 不会被污染,它用的是 `rc`(每个进程自己的退出码)
#     失败的**详情**       —— **会**(`tail -3` / `awk` 读的就是这个文件)
#     「崩了 vs 判定不过」 —— **会**(那一步是 `grep -qE 'Traceback...'`)
#
# > 一次「门禁跑完了」和一次「两轮并行把临时文件互相盖了」,
# > **在那个退出码上长得一模一样** ——
# > 而这个项目最在意的恰恰是「**报告要能回答谁红了**」(同一天那条 `cancelled` 就是这个教训)。
#
# `$$` 在函数里取到的是这个脚本自己的进程号(不是子 shell),正是要的。
CHK_OUT="${TMPDIR:-/tmp}/chk.$$.out"
# ⚠️⚠️ **耗时账**(2026-10-19 加的)—— 每一项记一行,收尾打成表。
#
# 为什么需要它:那几天 CI 连着四次跑满 35 分钟被取消,而要回答「哪条变慢了」
# 只能事后翻 CI 日志 —— **而日志答不了这个问题**:
# 最慢那几条检查三百多秒里一行不吐(Python 的输出不接终端时是**整段缓冲**的),
# 全部断言在退出那一刻一起落下来,于是日志里它们每一行的时刻都是**同一个时刻**。
# 于是两个会话各自按「这一段标题到下一段标题」去切时间,
# **独立算出了同一个错数(229 秒),还以为互相验证过**。
# 真凶是一次 215 秒的停顿,而它不属于任何一步。
#
# > **「我们有日志」和「日志答得出这个问题」是两件事。**
#
# 所以这一栏最要紧的不是每项多少秒,是收尾那行 **「归不到任何一项的 N 秒」** ——
# 各项之和与整条门禁的差额。那 215 秒就落在这个差额里,
# **而只按项去看的话它会被摊到某一项头上,看起来就是那一项慢了 16 倍。**
CHK_TIMES="${TMPDIR:-/tmp}/chk.$$.times"
trap 'rm -f "$CHK_OUT" "$CHK_TIMES"; rm -rf "$LANXIU_GATE_DIR" "$LANXIU_RUN_TMP"' EXIT
run(){ local name="$1"; printf "\n\033[1m▸ %s\033[0m\n" "$1"; shift
  local rc=0
  python3 -c 'import subprocess, sys, time
t0 = time.monotonic()
rc = 0
try:
    rc = subprocess.run(sys.argv[4:], timeout=int(sys.argv[1])).returncode
except subprocess.TimeoutExpired:
    rc = 124
finally:
    # ⚠️ 记在 finally 里:**超时和崩溃那两条也要有耗时**,
    #    否则「挂住的那一条」恰好是这本账上唯一的空白 —— 而它正是最该有数的那条。
    try:
        with open(sys.argv[2], "a") as f:
            f.write("%.1f\t%s\n" % (time.monotonic() - t0, sys.argv[3]))
    except OSError:
        pass
sys.exit(rc)' "$CHK_TIMEOUT" "$CHK_TIMES" "$name" "$@" > "$CHK_OUT" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    # 绿时只印尾 3 行 —— **但 `ℹ️` 那一类提示只在通过时才有意义**
    # (「验过了,不过有件事值得你确认一下」),所以它们一律补印,不许被 tail 截掉。
    #
    # ⚠️ 2026-11-03 补的,**而这一天我修了两次症状才看见这里。**
    #    同一天两条判据栽在这上面(边界审计的夹具账、intent 的「只报不拦」),
    #    两次的修法都是**让脚本自己挤进那 3 行** —— intent 那处我甚至写下了
    #    「**必须是一行**,否则把 ✅ 挤出视野」。那句注释本身就是证据:
    #    我在让提示信息和「通过了」抢位子,而没去问为什么只有 3 行。
    #
    # > `tail -3` 对**结论性**输出是对的筛选器;对这一类是**恰好反向**的 ——
    # > 它在唯一该显示的场合把它们截掉。
    #
    # 补印封顶 3 条(超出只说还有几条,照「截断要说还有几条」那条规矩)——
    # 不然 tail -3 本来要防的刷屏会从这儿原样回来。
    # ⚠️ 判据在 `tools/gate_print_check.py`:它**把这个函数原样抽出来真跑一遍**,
    #    不另写一份印刷逻辑(「判据要真调被测代码」)。改这段之前先看它。
    # ⚠️ 第二半(同日补):`✅ 通过了` 那一行**也会被挤出窗口**。
    #    补印 ℹ️ 之后这件事还在 —— 补印只救 ℹ️ 行,
    #    于是两行提示就把结论行顶到窗口外,而它不是 ℹ️ 开头,没人捞它。
    #    那正是我当天在 `intent_check` 里写下「**必须是一行**」的原因 ——
    #    **让脚本去迁就显示窗口**,和「让提示挤进 3 行」是同一个病。
    #    修法不是一律保留 ✅(每条子检查都印 ✅ 的脚本会刷屏),
    #    是**保证窗口里至少有一个结论行**:窗口里已经有就什么都不做,
    #    没有才把窗口外最后一个补上 —— 最多多一行。
    # ⚠️ 变量名只用 ASCII:macOS 自带的是 BSD awk,别指望它认中文标识符。
    #    判断也用 `index()` 不用正则,理由同上(按字节找子串,不碰字符集)。
    awk '
      { L[NR] = $0 }
      function concl(x) { return index(x, "✅") || index(x, "❌") }
      END {
        s = NR - 2; if (s < 1) s = 1
        has = 0
        for (i = s; i <= NR; i++) if (concl(L[i])) has = 1
        last = 0
        if (!has) for (i = 1; i < s; i++) if (concl(L[i])) last = i
        n = 0
        for (i = 1; i < s; i++) {
          want = (i == last)
          if (index(L[i], "ℹ")) { n++; if (n <= 3) want = 1 }
          if (want) print "  " L[i]
        }
        if (n > 3) printf "  ℹ️ 另有 %d 条提示没显示(单独跑这一条看全部)\n", n - 3
        for (i = s; i <= NR; i++) print "  " L[i]
      }' "$CHK_OUT"
  elif [ "$rc" -eq 124 ]; then
    FAIL=1; CRASH=$((CRASH + 1)); awk '{print "  " $0}' "$CHK_OUT"
    printf "  \033[31m✗ 超过 %s 秒没跑完,被掐了(这条检查没验过)\033[0m\n" "$CHK_TIMEOUT"
  else
    FAIL=1; awk '{print "  " $0}' "$CHK_OUT"
    if grep -qE 'Traceback \(most recent call last\)|^[A-Za-z]*Error:|command not found|No such file' "$CHK_OUT"; then
      CRASH=$((CRASH + 1)); printf "  \033[31m✗ 崩了(这条检查没验过)\033[0m\n"
    else
      BAD=$((BAD + 1)); printf "  \033[31m✗ 失败\033[0m\n"
    fi
  fi }
# ⚠️⚠️ **「用真的那个 run 跑一条」的入口** —— 2026-11-03 加的,给 `tools/gate_print_check.py` 用。
#
# 它存在的理由只有一条:那个判据要验「**通过时印出来的是什么**」,
# 而验法如果是**另写一份印刷逻辑**,那改坏上面那段 awk 之后判据照旧是绿的
# (「判据要真调被测代码:别在夹具里照样子重实现一份」)。
# 第一版的验法是**把 run 函数抽出来**跑 —— 当场漂了:
# 函数里嵌着一段多行单引号的 Python,它的续行**顶格**,
# 于是「函数体整段缩进」那个结构假设在第 3 行就断了。
# > **一个会漂的抽取层,和一条守得住的判据,在绿勾上长得一模一样。**
# 所以不抽了,开一个入口让判据直接调。
#
# ⚠️ 这一段**必须排在 run 定义之后、第一条检查之前**:
#    它要用真的那个 `run`(所以不能在定义之前),又绝不许跑任何别的检查(所以不能在后面)。
# ⚠️ 它**只印不判** —— 退出码恒 0,别拿它当门禁用。
if [ "$1" = "--跑一条" ]; then shift; run "外部驱动" "$@"; exit 0; fi
run "数据层 · truth 表隔离"   python3 backend/selftest.py
run "库指纹范围 · 造数脚本 import 到的每个本地模块都认领过「算 / 不算」(用户 10-27 拍方案 A;不读库)" python3 backend/db_build.py --范围检查
run "写入口身份闸 · 没登录不许改业务数据(打 HTTP 层)" python3 backend/authgate_check.py
run "登录会话跨重启 · 服务重启不掉线、文件里只存指纹、过期 / 退出即失效(用户 10-23 撞到被踢出)" python3 backend/auth_persist_check.py
run "管理后台客户读接口 · 要登录、按门店划范围(用户 10-23 拍,打 HTTP 层)" python3 backend/customer_read_auth_check.py
run "门店用量账 + 费用闸 · 本月只算门店真实使用,到顶停贵模型、拿不到照常换(用户 11-12 / 11-13 拍)" python3 agentsite/store_usage_check.py
run "研判演示回包不带评测答案 · /api/agent-run 不再把真值并排回给页面(用户 11-13 拍)" python3 backend/agent_run_truth_check.py
run "费用到 80% 给店长派提醒 · 每月每店一次,聊天站记账后推(用户 11-13 拍)" python3 backend/cost_alert_check.py
run "管理后台读路由登记 · do_GET 每一条 /api/ 读接口都归了类(要登录 / 自查身份 / 匿名),死登记也红,真打 401(W47,11-12)" python3 backend/read_route_registry_check.py
run "方案页客户搜索 · 要登录、只搜本店;着装人必须明确点选、不默认第一个(复审第 4 节 B,页面在 node 里真跑)" python3 backend/scheme_customer_search_check.py
run "员工登录 · 5 条自测" python3 backend/auth.py
run "路由 · handler 必须真的存在" python3 backend/route_check.py
run "只读入口冒烟 · 54 个入口真跑一遍(handler 存在≠跑得起来)" python3 backend/page_smoke_check.py
run "管理后台切页加载状态 · 慢 / 接口报错 / 不是数据 / 服务关了 / 超时 / 没登录 / 连点 / 重试,不把旧页当新页(外部复审 3.5,不起服务)" node backend/page_load_check.mjs
run "写接口冒烟 · 在库的副本上真写一遍(返回 ok≠写进去了)" python3 backend/write_smoke_check.py
run "产品文档 · 写死的数字和代码对账(文档变假时不会报错)" python3 tools/doc_numbers_check.py
# 2026-11-17 装进来(执行手册 W35):用户拍过的每一条要有号、号连得上、段标题和段里的行一致、别处引的号真的存在。
#   装的那天就逮到 2.4.4 / 2.4.5 两段标题各漏了十来条 —— 标题是接手的人唯一会读的那一行。
run "拍板台账 · 号连得上、标题和段一致、别处引的号都在" python3 tools/decision_ledger_check.py
# 2026-10-23 装进来:上面那条对的是**数字**,这条对的是**那张表本身**。
# 当时量出来:产品说明里 shop 那张工具表列了 48 个、库里 79 个,**漏 31 个**,
# 漏的是整族能力(报修 / 签收 / 下单 / 经营报告 / 差评 / 工厂回传)。
# 而它就贴在「shop 工具 79 个」这个**对账过的**标题下面 —— 标题说 79、表里 48,
# **而读的人只会相信表**。交接里早记着「要么修要么登记退役」,这次修了。
run "产品文档 · MCP 工具表和代码对账(标题的数对过账,表本身没人对)" python3 tools/gen_doc_lists.py
# 2026-10-23 装进来:这台机器上同一时刻只许一轮门禁 / 冒烟 / 写共享库(6 个工作区共用)。
# 自测在**临时锁目录**上跑,不碰那把真锁 —— 所以它在门禁里跑不会和持锁的那一轮打架。
run "写库评测切库副本 · 本进程和工具服务子进程都连副本(真库不碰)" python3 agent/evaldb.py --自测
run "写库评测切库副本 · 工具里懒加载的写口第一次调用也落在副本上(11-19 下单评测单落真库)" python3 tools/eval_copy_lazy_import_check.py
run "夜跑历史聚合 · 逐题通过率三档的判档门槛和区间(只报不拦,自测钉死几个手算的数)" python3 agent/nightly_stats.py --自测
run "门禁库副本 · 连真库的一律落在副本上(看连接真落在哪;往真库路径写的那一行只在副本里)" python3 tools/gate_db_check.py
run "共享资源锁 · 陈锁会被抢、活锁不许抢、被打断照样还锁、退出码原样传回" ./tools/gate_lock.sh --selftest
run "推送前链 · 查已 rebase 的判断分得开正反例、子命令退出码不被 \$(date) 吃掉、链上四个脚本都在(不 fetch、不跑门禁、不推)" ./tools/pre_push.sh --自测
# 2026-11-09 装进来:全项目快照起跑前,调度器崩在一个 UnicodeDecodeError 上,根因在上面那把锁的
# 提示行里 —— 不加花括号的变量紧跟中文,shell 把那个字的首字节吃进变量名:路径悄悄变成空,
# 那段输出也不再是合法 UTF-8(下游按文本捕获当场崩)。只在「等锁超时」这条罕见路径上暴露。
# ⚠️ 这一行的描述**不许照抄那个坏写法** —— check.sh 自己就会被它扫到。
run "shell 变量写法 · 不加花括号的变量紧跟中文(路径悄悄变成空 + 那段输出不是合法 UTF-8,下游按文本捕获当场崩)" python3 tools/shell_quote_check.py
run "README = 入口 + 产品说明全文,两边一致(用户 10-20:产品文档放进 README、去重)" python3 tools/make_readme.py --check
run "写接口 · 往返(临时副本上跑,不碰真库)" python3 backend/write_check.py
run "业务写入规则 · 11 条触发覆盖" python3 backend/writerule_check.py
run "边界审计 · 每条保证真的攻击一次" python3 backend/boundary_audit.py
# ⚠️ 这条**必须排在上面那条之后**,不许挪到前面。咬合执行器拿脚本路径当键去这儿找
#    第一条匹配的 run 行,挪到前面会让 13 条指着边界审计的规格全跑 --selftest,
#    于是它们一起报「改坏了却没红」—— **看着像 13 个判据同时失效**。
run "边界审计的出口不丢拦截理由 · 59 条诊断全从那一个出口出来" python3 backend/boundary_audit.py --selftest
# chat 接管理后台那份 RAG 这条桥(2026-10-08 接的,业务拍的第 ④ 步)。
# ⚠️ 盯三件**坏了不报错**的事:退路悄悄长回来 / 岗位→角色的映射被改大 /
# 管它的那条规矩(TL64)被改软。零 IO,不调模型、不发请求,所以能进门禁。
run "chat→RAG 这条桥 · 退路 / 角色映射 / TL64 三件不许被改软" \
    python3 backend/rag_bridge_check.py
# 2026-09-26:booking.py 用机器时钟写 schedule.assigned_at,而世界停在别的日子;
# 平移把它一天一天往未来推 —— **这个 bug 不会自愈**,而 C4 抓到的只是症状。
# 这条抓原因:写「已发生的事」那几列的地方,必须用 backend/worldclock.py。
run "世界时钟 · 写已发生的事不许用机器时钟(4 条咬合)" python3 backend/worldclock_check.py
run "提示词 · 单一源头与按工具装配" python3 tools/prompts_check.py
# ⚠️ 这一条不只验「文件里有没有」,它验**「现在跑着的 SCHEMAS 里到底有没有」** ——
# 也就是 `api.py` 末尾那一行接线还在不在。
# 数据在文件里而没人读它,就是「声明了而没生效」,而那种状态**看起来一切正常**。
# 它还会报出「有多少条评测题的题面进了提示词」(业务 10-03 知情后拍的「全拼进去」)——
# **代价被接受了,不等于代价可以看不见**:拿这份说明跑的评测,报分要带上那个数。
run "工具模型说明 · 三样真的拼进了模型读到的那段吗(以及多少条题面进了提示词)" \
    python3 backend/工具模型说明.py
# ⚠️ **仓库里的 hook ≠ 真正在跑的那份。** 2026-10-04 栽了一次,而且栽得很像成功:
# 修了 `tools/hooks/push-then-ci.mjs`、补了四条自测、22/22 全绿、提交推送 ——
# **而真正在喊话的是 `~/.claude/hooks/` 下 9 月 17 日的一份拷贝。**
# 一个改了而没生效的 hook,和一个生效了的,在它打出的那句提示上长得一模一样。
# 四份里三份现在内容一样 —— **正因为它们一样,才看不出这个机制会漂。**
run "hook 同步 · 改了仓库那份不等于它生效了" python3 tools/hook_sync_check.py
# ⚠️ 判据自测单独一条 —— **它和上面那条验的不是一回事**:
#    上面那条验「这台机器上四份 hook 现在同不同步」(依赖本机状态);
#    这条验「区分『还没推』和『真漂了』的那行逻辑对不对」(纯函数,不碰文件)。
#    端到端那一轮(造 AIMC_HOOKS_DIR + 给仓库那份加一行未提交改动)**刻意不进门禁**:
#    它要在主工作区做破坏,而并发会话可能正好读到。记录在 HANDOFF.md。
run "hook 对账的判据 · 「还没推」和「真漂了」要分得开(含两条反向:查不到 / 读不到都算可能真漂了)" python3 tools/hook_sync_check.py --selftest
# 「页面上的旋钮不许是假的」—— 每个旋钮声明的落点必须真的被后端读到。
# 假旋钮(界面能拧、后端不读)比没有这个功能糟:拖动它什么都不变,而人会以为自己在调。
run "调参旋钮 · 落点真接上了、只许收窄不许放宽(5 条咬合)" python3 agent/knobs_check.py
# 2026-09-25 真踩到:三个读接口写进了 do_POST,而页面用 GET 取 ——
# **浏览器里整块功能加载不出来,而后端和所有静态检查都正常**。
# 「路由写错处理器」和「路由压根没写」,在 do_GET 里看起来一模一样。
run "页面 fetch 的地址 · 后端接得住,而且在对的那个处理器里(2 条咬合)" python3 agentsite/fetch_route_check.py
run "上下文注入 · 有没有两处在管同一件事(打架时贴着用户消息的那处会赢)" python3 tools/context_conflict_check.py
run "生命周期口径 · 自测" python3 knowledge/lifecycle.py
# ⚠️ **这条要排在 member_check 前面** —— member_check 拿 E- 夹具逐例对账,
# 而夹具被打穿的时候它照样是绿的(2026-10-09:5 张演示单落在夹具上,
# 把「互动第 91 天」那个边界拉成了第 2 天,member_check 一个字都没报)。
# 先问「靶子还是原来那个靶子吗」,再问「照着靶子打准不准」。
run "边界夹具 · 还是不是原来那个夹具(名下0单 / 名字 / 档位闲置)" \
    python3 backend/fixture_intact_check.py
run "会员生命周期 · 14 条边界标注对账" python3 backend/member_check.py
run "预约派单 · 逐例标真值(派错和派对长得一样)" python3 backend/booking_check.py
run "客户点名了谁 · 有空推荐他、没空给三步、没点不改排序、非法点名写不进去(W21,3 条咬合)" python3 backend/named_advisor_check.py
run "促活判断 · 逐例标真值 + 覆盖报告(没有样本不叫通过)" python3 backend/revive_check.py
run "流失预警取数 · 列名/只读/转发对账 + 覆盖报告(没有样本不叫通过)" python3 backend/slipping_check.py
run "简体闸 · 业务数据一律简体(外来文本进来前先查)" python3 backend/simplified.py
run "商机判断 · 24 条逐字稿(造的对话·纯规则版·只许升不许降)" python3 backend/opportunity_check.py
run "商机对象 · 指回通话、和方案互指、两种终态分得开、诉求指得回原话" python3 backend/opportunity_obj_check.py
run "商机提醒进顾问待办 · 规则只提示、选结论才改、满足了才记偏好、作废的偏好不再推" python3 backend/opportunity_task_check.py
run "意图判分器 · 26 条对照(判错/判不出/调用失败三类分开、调用失败不进分母、两个门槛都要过且两轮都要过、独立题和老 50 题一句不撞)" python3 agent/intent_eval_judgetest.py
run "商机研判判分器 · 24 条对照(原话只认客户说的、指向真在库里且归这位客户、不给成单概率)" python3 agent/oppo_eval_judgetest.py
run "录音接进流程 · 双声道按声道分、单声道模型分(答歪整通标未分)、失败落库、上传核门店" python3 backend/call_flow_check.py
run "录音同意 · 不能撤回所以界面没有撤回入口、不进 consent 表、每通录音记着依据(业务 D9)" python3 backend/recording_terms_check.py
run "排班 · 五种状态逐例标真值(没排班和休息长得一样)" python3 backend/roster_check.py
run "排班写入口 · 库副本上真排真改真发布(草稿不生效 / 改班撞单要确认 / 连上≤6)" python3 backend/roster_write_check.py
run "后台请求处理函数 · 局部变量不许和模块级名字同名(11-11 夜一个 `_u` 让所有 GET 都挂了)" python3 backend/server_shadow_check.py
run "客户归属 · 「有顾问」≠「有人管」(只查不改)" python3 backend/ownership_check.py
run "账户归属 · 一个账户只归一位导购(用户 10-26 拍:家人、同户档案都跟着同一位;转移整户转)" python3 backend/account_owner_check.py
run "成交归因 · 收入分成必须=100,影响力分成可以超(规则相反)" python3 backend/credit_check.py
run "表的来路 · 每张表都要能从 rebuild.sh 建出来(本地有≠CI有)" python3 tools/table_origin_check.py
run "订单↔预约链路 · 空值要说清是哪一种空" python3 backend/link_check.py
run "客户旅程 · 触点归一 + W 型归因(算法跑得通≠算得准)" python3 backend/touchpoint_check.py
run "数据隔离 · A 顾问看不到 B 顾问(漏了不会报错)" python3 backend/isolation_check.py
run "读接口按门店划范围 · 店长看不到别家店 / 传别店参数被覆盖 / 别店详情 403 / 总部和财务看全部 / 版师不看客户 / 跨店到访结束后本店看不到(用户 10-23 + 11-11)" python3 backend/shop_scope_check.py
run "客户归属保护期 · 180 天边界含端 / 同店和原导购不转 / 判不出不转 / 没接待导购要指定 / 库副本真转并知会 / 两个付款入口都接上(用户 11-11)" python3 backend/ownership_transfer_check.py
run "月度复盘 · 验性质不逐例标真值(相对指标标真值会过期)" python3 backend/review_check.py
run "预约漏斗 · 嵌套/加总/最窄一环(后一环比前一环多=结构错)" python3 backend/funnel_check.py
run "会员等级/积分/审批 · 边界逐例标真值(差一块钱掉一档是对的)" python3 backend/membership_check.py
run "活动归因与投入产出 · 期外订单不算成交、ROI 用实收" python3 backend/activity_check.py
run "能力管理 · 判据钉两头(中英文各一份,少一边就误报一片)" python3 agentsite/capman_check.py
run "下单前置 · 超期量体不是参考值是无效值(按着装人不按客户)" python3 backend/order_gate_check.py
run "商品与版型 · 性别和量体模板从版型派生(模板错了是量错尺寸)" python3 backend/product_pattern_check.py
run "形制与量体模板 · 模板必须覆盖形制的关键尺寸(漏一项就是没量最敏感的)" python3 backend/xingzhi_check.py
run "待定版型分档 · 47 条对照用例(真值手标)" python3 backend/pattern_grade_check.py
run "商品图 · 每张都渲染得出来,且看得出是不同的衣服" python3 backend/img_check.py
run "工具入参 · 人怎么称呼它,工具就得认得出来" python3 backend/tool_input_check.py
run "api 拆分约定 · 子模块里指向门面的名字都走 api.(检查替换 api.DB / api.whoami 才打得到)、新子模块都登记(api_src 才读得到)" python3 backend/api_split_check.py
run "工具签名 vs MCP schema · 93 个工具每个都是两份,漂了模型就拿不到那个能力(函数加了参数而 schema 没加 → 模型看不到,而不报错)" python3 backend/tool_schema_check.py
run "按 id 找人工任务 · 不许绑在某个状态上(绑了就是「列表里明明有,点下去说任务不存在」)" python3 backend/task_status_check.py

# ── 页面冒烟:**有条件进门禁**(用户 2026-10-15 拍)────────────────────────
#
# `agentsite/js_smoke.js` 用最小 DOM 桩在 node 里真跑一遍页面的加载路径。
# 它原来**不在门禁里**(理由正当:要服务在跑,而依赖外部状态的检查进门禁
# 会变成随机拦路)。代价是 2026-10-15 发现**8 个页面一直红,而红了多久没人知道**。
#
# 更糟的是:盯「检查有没有进门禁」的那条检查(`tools/selftest_registry_check.py`)
# 原来只扫 `*.py`,**根本看不见这个 .js** ——
# > 一条「没进门禁的检查」和一条「盯它的那条检查看不见它」,
# > **在绿勾上长得一模一样。**
#
# 所以照**管理后台那个 venv 的三条**同一个做法:服务在跑就真跑,没起就
# **明说「不适用,不是通过」** —— 既不随机拦路,也不静默消失。
# 📌 页面列表**现扫 `web/`**,新增一页自动纳入,不用改两处。
if curl -s -o /dev/null --max-time 3 http://127.0.0.1:8770/ 2>/dev/null; then
  run "页面冒烟 · web/ 下每一页真跑加载路径(agentsite/js_smoke.js;要 8770 在跑)" \
      bash -c 'n=0; for f in agentsite/web/*.html; do p="${f##*/}";
        if out=$(node agentsite/js_smoke.js "$p" 2>&1); then n=$((n+1));
        else echo "❌ $p 没跑通:"; echo "$out" | tail -6;
             echo "   —— 在第 $((n+1)) 页上停下,前 $n 页是好的"; exit 1; fi; done;
        echo "✅ $n 页全部跑通(web/ 下现扫,新增一页自动纳入)"'
else
  printf "\n\033[1m▸ %s\033[0m\n" "页面冒烟 · web/ 下每一页真跑加载路径(agentsite/js_smoke.js)"
  printf "  ⏸ 8770 没起 —— **不适用,不是通过**(先跑 ./start.sh;CI 上没有服务,所以那边也是这一支)\n"
fi
run "资料编辑日志 · 日志要说实话,而且说得出改了什么" python3 backend/edit_log_check.py
run "店铺资料写口 · 只总部运营能建 / 改 / 启停,新店默认无效,店名不许改(11-14 台账第四十五条)" python3 backend/shop_write_check.py
run "无效店铺不接新业务 · 新建客户 / 导入 / 预约 / 开单 / 顾客自助预约五个入口都拦,有效店照常,只拦新增(11-14 夜拍板)" python3 backend/shop_inactive_check.py
run "店名整库改名 · 只总部、先预览、一个事务全改、对账不上整个回滚、合同等快照不动、能撤销(11-14 夜拍板)" python3 backend/shop_rename_check.py
run "内容 / 活动 / 品类 / 页面写口 · 只总部运营;新建先不对外;品类最多三级、有上架商品不许停用(11-14 台账第四十五条)" python3 backend/content_write_check.py
run "编辑预约 / 定向运营 · 本店的人改本店的预约;定向运营只总部、派给归属导购、不连派两条(11-14 台账第四十七、四十八条)" python3 backend/appt_ops_write_check.py
run "编辑权限 · 只总部运营、不能改自己、不能提到比自己高;名下有客户不许调走;改完旧会话作废(11-14 台账第四十五条)" python3 backend/staff_perm_check.py
run "顾客一次性链接 · 只给本店的单发、只能用一次、7 天过期、重发作废、没办成还占位、库里只存哈希(11-14 台账第四十四条)" python3 backend/customer_link_check.py
run "客户标签 / 会员等级 / 手动合并 · 打标签本店范围、停用的不能新打;新等级先停用且门槛单调;手动合并不跨账户(11-14 台账第四十九条)" python3 backend/tag_level_check.py
run "按钮四组 + 顾客链接的页面接线 · node 里真跑页面:按钮渲染了、点了真绑着、发出去的地址和内容对(11-14)" node backend/page_buttons_check.mjs
run "商品表单 · 显示的字段就得改得了(对照设计稿)" python3 backend/product_form_check.py
run "量体模版 / 测量项 · 改一个被引用的东西是最危险的动作" python3 backend/measure_tpl_check.py
run "分部位可选料 · 部位从裁片归并,报价口径要跟着出" python3 backend/part_check.py
run "订单部位选择 · 什么钱都要有对应的记录" python3 backend/part_choice_check.py
run "裁片用料占比 · 估出来的和版师给的不许长得一样" python3 backend/piece_ratio_check.py
# 2026-10-23(业务需求池 P2):版师核档差的写口。⚠️ 它**只记「核过这件事」**,不改 md ——
# 档差在 knowledge/10-版型库.md 里,改它是人的活。判据的主轴是:
# **一条标着「版师核过」而版师核的是另一个数的档差,和一条真的核过的,长得一模一样。**
run "版师核档差 · 只记核过不改 md、连当时那个值一起记、md 改过就失效(库副本)" python3 backend/grade_diff_check.py
# 2026-10-23(业务需求池 P3):打样核实的结论活不活得过下一次推导。
# ⚠️ 真相不是「缺一个写回口」(口本来就有)——是**写回去的东西活不过推导**:
# 那 16 格人工确认写死在 derive_combo 的字典里、而回填写的是库,
# 于是回填一格之后对账报「md 改过但没重新 seed」——**错的诊断**,
# 而照着它跑 seed 会把那格人工确认抹掉,而人已经打过样了。
run "打样核实的结论活得过推导 · 归档文件是手写源、推导只读它(P3)" python3 backend/combo_manual_check.py
# 2026-10-23(用户拍「按整周挪」):报告期是按日历对齐的,一天一天挪会挪歪。
# 自测在临时库上跑,不碰真库。
run "报告期按日历对齐 · 周报周一→周日、月报 1 号→月末(自测)" python3 tools/realign_report_periods.py
run "方案引用 · 存编码不存名字,而且落到具体版型(否则算不出用料)" python3 backend/scheme_check.py
run "报价口径 · 报价是事件不是状态、算错了作废不改(31 条自测)" python3 knowledge/quote.py
run "报价写口 · 五样缺一不许落库、报两次两行、作废留痕(库副本)" python3 backend/quote_write_check.py
run "售后与维保 · 业务硬规则(库允许≠业务允许)" python3 backend/aftersale_rule_check.py
run "换货 · 五条规则(走审批/要寄回/同渠道/差价多退少补)" python3 backend/exchange_check.py
run "受欢迎与易损 · 性质检查(相对指标不标真值)" python3 backend/popularity_check.py
run "标品退货率 · 观察期 / 精确可信范围 / 至少 3 件才判偏高 / 换货单列 / 申请与实际两个率(用户 11-15 拍)" python3 backend/returns_check.py
run "分部位选料两个读工具 · 部位顺序 / 多款给候选 / 三项对账(加价合计、可选范围、相容)真核得出 / 范围跟身份走(库副本)" python3 backend/parts_check.py
run "标品交付告知 · 只印对得上的 / 起草不写库 / 记已告知不是签收 / 同一单只记一次 / 范围跟身份走(用户 11-15 拍,库副本 + 第 2 条迁移)" python3 backend/delivery_notice_check.py
run "同意分档与撤回 · 一档不顶另一档,撤回真的走一遍" python3 backend/consent_check.py
run "订单状态 · 定制品与标品两套状态必须分开" python3 backend/order_status_check.py
run "演示数据集 · 形状(退款对得上 / 占比 / 面料有差异 / 汇总对得上 / 不是整数)" python3 backend/dataset_check.py
run "打版库(每个版型都出得了图 / 图上的数就是库里的数 / 页面指对版型)" python3 backend/draft_check.py
run "重建可复现(SQL 不许 RANDOM / 造数据要设种子 / 不拿机器的今天当基准)" python3 tools/determinism_check.py
# ⚠️ 上面那条问「同一份代码建两次,数据一样吗」;下面这条问「改一处,只有该变的变了吗」。
#    2026-10-11 加一行员工,把 sku/customer/schedule/stock_log 等**八张表**整批挪了位
#    (插员工那两个随机数抽的是全局流),CI 红的是两条和员工毫无关系的判据。
#    那次的数据**完全可复现** —— 所以上面那条一个字都不会报。
run "种子的随机流不许串台(加一个员工只许改 staff 一张表)" python3 backend/seed_rng_check.py
run "同名字段必须同义(一个列名在几张表里存的是同一种东西)" python3 backend/samekey_check.py
run "种下的规律 · 登记和代码对得上(种进去的不许被当成发现)" python3 fakedata/planted.py
run "角色与登录身份 · 每个 agent 角色都得有人进得来" python3 backend/role_check.py
# ⚠️ 上面那条问「角色有没有人进得来」;下面这条问「写口有没有门」。
#    2026-10-11 查出关差评那个写口**从写好那天起没有任何调用方** ——
#    判定、审计、20 条回归测试全在,全绿,而没有人走得到它。
run "写口得有门(没有入口的写口只许降不许涨)" python3 backend/entrypoint_check.py
# ⚠️ 判差评能看什么 —— 要害全在「刻意不看」那一半(消费总额 / 会员等级 / 身体数据)。
#    攻击点放在**返回的键名**上,不放在「有没有写那句 SQL」:后者换个写法就绕过去了。
run "运费口径 · 分区固定价 + 满额免邮(算不出来不许回落到免邮)" python3 knowledge/freight.py
run "店里在推什么 · 只有进行中 / 未开始且本店能参加的活动能推、草稿内容不能对客发" python3 knowledge/promotions.py
run "运费表配不出一张会静默免邮的表(没兜底/两个兜底/一省两登 都存不进去)" python3 backend/freight_check.py
run "判差评的服务记录范围(刻意不看的按键名拦住)" python3 backend/service_records_check.py
# ⚠️ 上面那条管「判一条新差评时不许看什么」;下面这条管「回测已处理的那批时不许看什么」。
#    后者是**开卷考**:开卷考出来的分数照样是一个漂亮的分数,而回测分数高本来就是预期。
run "回测不许开卷(处置痕迹的字段都登记过)" python3 backend/backtest_mask_check.py
run "研判队列那一页不许把四件事压成一个「已销账」(后端分开报了而页面要真的读)" python3 agentsite/queue_view_check.py
run "差评研判三套题集隔离(不重叠/时间真外推/测试集没被拿去调)+ 回测真的遮住了" python3 agent/triage_sets_check.py
run "独立测试集开枪台账 · 崩了不算用过但要留痕(用户 10-23 拍;28 条自测)" python3 agent/triage_shots.py
# ⚠️ 上面那条守「回测要遮哪些字段这份清单不过期」,这条守**影子运行真的是影子**:
#    差评研判走 sdk.run("task")(全包工具集,**里面有写工具**),所以「只观测不改行为」
#    不能靠「希望模型别写」—— 影子跑整个搬到一份库副本上,这条在副本上真跑一次
#    「装成会写库的模型」,断言真库一个字节都没变。
run "闸四影子运行真的是影子(不改流程 / 台账不经任何口暴露 / 轨别算得出来 / 不足 50 条报验不动不报过)" python3 agent/triage_shadow_check.py
run "差评研判判分器 · 55 条对照(跨档漏报两句原话 + 夹缝那一列 + 小额档悬空不许报成通过)" python3 agent/triage_sets_judgetest.py
run "三条退款异常研判题的判分器 · 17 条人造对照(含一条**实录的错答案**:只说渠道故障、漏了那条出账流水)" python3 agent/refund_sets_judgetest.py
run "渠道流水号 · 对账时唯一能把两边对起来的那个号不许重复(只读审计 10-23 第 1 条;判据自己造一对重复)" python3 backend/payment_serial_check.py
run "门店关联键 · shop_code 是真相,不许和 shop 串打架(只读审计 10-23 第 3 条,用户 10-24 拍根治;改一次名按串筛就是 0 单而且不报错)" python3 backend/shop_key_check.py
run "订单上「客户现在归谁」· 三个触发器保证它和 customer.advisor_no 全量一致(用户 10-25 拍加冗余列换 2.3 倍;改回跨表那一列结果一样只是慢,所以不会有任何东西红)" python3 backend/cust_advisor_check.py
run "核出处的工具 · 「抓不到」的原因分得清(502 说成「链接指错了」会让人换掉一条对的出处;整个工具要联网进不了门禁,这一半不联网所以进得来)" python3 tools/verify_sources.py --自测
run "查询索引 · 还在、还被用上、而且用的是覆盖的那一版(只读审计 10-23 第 4 条,用户 10-24 拍加;少带一列就从 35 倍掉回 1.2 倍而不报错)" python3 backend/query_index_check.py
run "三条退款研判题的题面材料是**出事时**的样子(DQ9001 已走完闭环;遮住处置痕迹 / 不遮掉考点 / 和出事时的基准逐处比 / 平移一天不假红 / 漏遮会红)" python3 agent/refund_case_check.py
run "差评产线路的判定读法 · 自造形状(段首/段首·还提了别的/段内/全文/读不出 + 讲规则时顺口提到的不算建议 + 技能那套段名也认 + 主档与附加分开),段名**两份契约都现取**(TK04 和差评研判技能)而不是手抄(不调模型)" python3 agent/triage_pipeline_eval.py --自测读法
# 版师是第一个「有写工具,但只有一个」的角色 —— 它特有的两种失败
# (给多了 / 给死了)在界面上长得一模一样,所以两个方向都得测。
# 要 venv 的解释器:这条检查 import sdk 取角色工具清单,不手抄一份。
run "推档 · 1237 条尺码要核的是 12 条档差" python3 backend/grading_check.py
run "版师角色 · 写工具只有改占比和开裁两个,而且真的得能改" ./agentsite/.venv/bin/python backend/pattern_role_check.py
run "会话归属 · 续聊不能续别人的(身份判得对也挡不住换历史)" python3 agentsite/sessions_check.py
run "花费闸 · 阈值够聊几轮 + 撞线说不说得清" ./agentsite/.venv/bin/python agentsite/budget_check.py
run "聊天页模型下拉框 · 一登录就有值(默认 opus-5)、跟着会话走、下架了回到默认(用户 10-20)" node agentsite/model_sync_check.mjs
run "聊天里的客户转移卡片 · 照审批单本身画、去后台 / 看详情两个按钮、批注必填、批完显示后台真状态(用户 10-25)" node agentsite/approval_card_check.mjs
run "成本口径 · 项目算的钱要和官方计费规则对得上(期望值手抄官方价,不从价目表现算)" ./agentsite/.venv/bin/python agentsite/cost_check.py
run "写工具的闸 · 逐例(拦错和不拦都不可见)" ./agentsite/.venv/bin/python agentsite/gate_test.py
run "工作流接管 · 聊天站这一半(被接管的技能调不动 / 拉不到清单的退路 / 每个角色都能发起)" ./agentsite/.venv/bin/python agentsite/takeover_check.py
run "聊天站人工待办 · 以登录工号绑定的后台账号办 / 四种点不了分开说 / 按钮 · 版本 · 幂等键原样透传(四期 4-1 聊天站一半,11-22)" ./agentsite/.venv/bin/python agentsite/human_requests_check.py
run "标注回复聊天站一半 · 开关关 / 清单空不问模型、按角色筛候选、不确定答 0、命中逐字回标准答案零花费、接在分流之前(用户 10-27 第 7 条,11-22)" ./agentsite/.venv/bin/python agentsite/annotations_check.py
run "店长派任务 → 一次性提醒 · 截止前 60 分 / 过了点马上提 / 截止过了不建 / 推账幂等 / 完结归档(用户 11-22 拍 ⑥)" python3 tools/chat_task_push_check.py
run "聊天站我的定时 · 每条都带本人工号 / 内部通道认任务id且费用到顶不跑 / 路由在转发之前 / 面板角标(员工定时 agent 任务,11-22 台账第九十条)" ./agentsite/.venv/bin/python agentsite/chat_tasks_check.py
run "URL 查询参数名 · 不许中文字面量(11-03:中文参数名原样发出,管理后台回 400;试纸是出事那一行)" python3 tools/url_ascii_check.py
run "聊天站内部口 · 凭证 / 只收本机 / 身份现查 / 会话归密钥 / 访问 API 那一轮写工具不挂(11-03)" ./agentsite/.venv/bin/python agentsite/internal_call_check.py
run "意见 · 只认这一轮的提问人(失败的也认得出)/ 提问人从登录身份取 / 没凭证不发 / 三份分类一致(11-04)" ./agentsite/.venv/bin/python agentsite/answer_feedback_check.py
run "写操作确认卡 · 没点不执行 / 指纹对不上不执行 / 别人点不了 / 双击只执行一次 / 30 分钟过期 / 评测路径不变 / 每个写操作页面有名(用户 11-11 拍)" python3 agentsite/action_confirm_check.py
run "看商品图 / 能力申请单 · 真图和示意图分得开 / 没问清的栏不替用户编 / 顾问和版师挂上、TL79 装进提示词 / 页面六栏和后端同一组(用户 11-11 拍)" ./agentsite/.venv/bin/python agentsite/capability_check.py
run "目标版本 / 实际版本并排 · 没加载、拿不到都不算一致 / 聊天站报告要内部凭证 / 后台页面画出来(用户 11-11)" python3 agentsite/config_adoption_check.py
run "执行记录(/spans)谁能看 · 没登录 401、只看自己会话的、列全部只给总部运营(10-24 实测原来不登录就给 200)" ./agentsite/.venv/bin/python agentsite/spans_access_check.py
run "证据面板 · 工具返回值按调用号对位(没记到的不错位、不拿别人的顶上;老对话按顺序并标出)" python3 agentsite/evidence_pair_check.py
run "技能三态 · 能用 / 请求 / 加载 / 被拦 / 失败 / 没回执分得开,不重判历史(证据中心 P1)" python3 agentsite/skill_states_check.py
# 要 venv:环境故障的形状真调 sdk.找环境故障(import sdk 要 claude_agent_sdk)
run "难题分流 · 手选优先、出问题(没纠正过来)才换 Opus 一次、换模型救不了的直接上报(用户 10-25)" ./agentsite/.venv/bin/python agentsite/model_route_check.py
run "结论↔证据逐句核对 · 规则比对不调模型:单号绑记录、写入看回执、超期按当时的业务日期重算(用户 10-25 选)" python3 agentsite/claims_check.py
run "执行记录原文 · 不截断不打码只抹凭据、改了查得出、只给总部和本店店长、30 天到期留说明" python3 agentsite/raw_log_check.py
run "执行记录推送 · 进行中不推、推过不重推、变了重推、工具步优先原文(推到管理后台的运行记录)" python3 tools/spans_push_check.py
run "库表观测 · 这一次工具调用实际读了哪些表(联表的表和列都在、不记参数值、语句缓存不吃掉、按参数指纹对位)" python3 backend/db_observe_check.py
run "技能形状 · 该有的段落齐不齐" ./agentsite/.venv/bin/python agentsite/skill_shape.py
run "工具路由用例 · 点名的工具真的挂着(改了名就永远被跳过)" ./agentsite/.venv/bin/python agentsite/tool_eval.py --check
run "读不读得出效果 · 判据本身要能被测" ./agentsite/.venv/bin/python agentsite/evalnoise_test.py
run "能力清单 · 声明/文件/白名单三边一致" ./agentsite/.venv/bin/python agentsite/manifest.py
run "RFM 评分 · 自测" python3 knowledge/rfm.py
run "RFM 评分 · 五条性质" python3 backend/rfm_check.py
run "聊天站取术语 · 每种「空」各说一句不同的话、404 不告警而连不上要告警、比内容哈希不比版本号、字段缺失≠显式 null、缓存坏掉不崩、匹配只有一份实现" python3 backend/glossary_client_check.py
run "夜跑评测清单 · 每个套的脚本都在、点名的套没囤积、单跑那晚塞得进窗口、「找不到脚本」不算「跑完了」(夜跑没人看着)" python3 tools/nightly_check.py
run "全项目快照调度 · 剥后台变量在 import 之前、「剥掉 0 个」说得清为什么、点名的套没囤积、按耗时升序、拿不到锁的退出码真造过一次、先捞结果行再看退出码、五种「没过」各有各的字" python3 tools/snapshot_check.py
run "交接文档 · 四段必填是否齐全" python3 tools/make_handoff.py --check
run "intent · 待办都点了名,「做完了」的判据真的在" python3 tools/intent_check.py
run "运营 SOP · 生成的和现在的口径对得上(下单 / 开裁 / 判责 / 铁律)" python3 tools/make_sop.py --check
# 营销 SOP:八节各自对着一个口径模块(生命周期/促活/挽回/预约/活动/归因/渠道/价格)。
# ⚠️ 它和运营 SOP 同一个机制 —— **改了口径不重新生成就红**,并指出第几行起不一样。
# 而 `--check` 不只比字符串:还验节数=8 和几个必含项 ——
# 一份被整体清空又重新生成的**空 SOP 也能「对得上」**。
run "营销 SOP · 生成的和现在的口径对得上(八节 · 最值钱的是「不该做什么」那一段)" \
    python3 tools/make_mkt_sop.py --check
# ⚠️ **数据够不够是现查的,不写进 SOP** —— 2026-10-05 CI 红过一次:
# SOP 里写着「预约覆盖 72%」(本机造数之后),而 CI 从零建库算出来是 0%。
# > 一份「按本机库生成」的 SOP,和一份「按 CI 从零建的库生成」的,
# > **在那份 md 上长得一模一样** —— 而那几个数不同。
# 而那个数**本来就不该在那儿**:它是演示库的数,不是真实业务的。
# 这一条**只报状态,不拦门禁**(数据够不够是业务进度,不是代码错误)。
run "营销数据体检 · 那几类触点够不够(只报状态,永不拦)" \
    python3 tools/mkt_data_health.py
run "竞品与行业 · 每条有日期、过期会自己说、真有人引用" python3 backend/competitor_check.py
run "知识库扩容 · 每条详解说得出回答了什么问题、有出处、不漏进工艺表" python3 backend/kb_depth_check.py
run "咬合记录 · 最贵的那一步不许只在脑子里" python3 tools/bite_check.py
run "咬合副本 · 库是副本自己的 / 大目录软链 / 要改的是真文件" python3 tools/bite_run.py --自测

# 执行上限的落点对账(规格「工具调用上限与防循环监控」P0-A)。
# ⚠️ 这一条红的时候,**红的通常不是代码,是那张登记表过期了** ——
# 而「规格里写的现状」和「现在真实的现状」在那张表上长得一模一样。
# ⚠️ **这一条 2026-10-04 才挪进来,而它该在这儿很久了。**
# `alembic check` 原来只装在 `管理后台/Makefile` 的 `make test` 里,
# 而我跑的是 `make contract` + `./check.sh` —— 两个都不含它。
# 后果这个仓库吃过三次(两次记在那个 Makefile 的注释里,第三次是 10-04 的我):
# 手工把约束写进迁移、没登记进 `models._额外唯一`,**本地全绿、CI 两次红**。
# > **一条判据装在一个我从来没跑过的目标里,等于没装。**
# > 而「本地没跑过」和「跑过并通过」,在那份本地绿报告上长得一模一样。
run "契约和库一致吗(手工写进迁移的约束,模型里漏声明会被安静删掉)" \
    python3 管理后台/tools/alembic_sync_check.py
# ⚠️ **2026-10-04 加,补的是一个没人看的洞。**
# 我往契约加了三条端点、重跑 gen_openapi,OpenAPI 从 101 涨到 103 条 ——
# 而代码里一个路由都还没写,**没有任何东西会发现这件事**:
# spec_coverage 验的全是契约内部自洽(最新 / 有权限 / 幂等落成 header)。
# > 一份声称有 103 条路径的 OpenAPI,和一个真提供 103 条路径的服务,
# > **在那份文档上长得一模一样** —— 而调用方照着打会拿到 404。
# (澜绣那侧早有一条「路由 · handler 必须真的存在」,这边一直没有对等的。)
run "契约端点 · 代码里真有那个路由吗(文档说有而实际 404,文档和契约都是绿的)" \
    python3 管理后台/tools/route_exists_check.py
# ⚠️ **2026-10-06 加,因为它咬到了:CI 红在 `cd6c4fa` 上。**
# 我给 `execution_runs` 加了两列(改的是契约),而**契约文档是从契约生成的** ——
# 改了源没重跑生成器,那份 md 停在上一版。
# > 一份「和契约一致」的契约文档,和一份「还是上一版」的,
# > **在那份 md 上长得一模一样** —— 而读它的人会按旧的那份理解这张表。
#
# ⚠️ 而更该记的是**为什么本地没拦住**:上面第 189 行那句注释提到了
# `spec_coverage`,于是我 `grep -c spec_coverage check.sh` 得到 1、以为它在门禁里。
# > 一行「提到某个检查」的注释,和一行**真跑它**的 run,
# > **在 grep 的计数上长得一模一样。**
# 这是这个项目第三次栽在「我写了检查 ≠ 检查在跑」上
# (`.pyc` 那次 · 43 条对抗测试那次 · 这次),所以把它搬进来。
# **它不需要数据库**,所以放在这儿没有外部依赖。
# ⚠️ **它要 `管理后台/.venv`(sqlalchemy)**,而 CI 的 check job 不装那个 venv ——
# 2026-10-06 我搬它进来时写死了 venv 路径,CI 当场崩在
# `No such file or directory`。而我本机有那个 venv,所以**本地全绿**。
# > 一条「在有 venv 的机器上跑得过」的检查,和一条「到处都跑得过」的,
# > **在我本机那个绿勾上长得一模一样。**
# 旁边两条(alembic / 路由)早就处理过同一件事:**没有就报「不适用,不是通过」**。
# ⚠️ 判在**外面**,不在脚本里包 try —— 它在 import 阶段就会炸,
# 而包进 try 之后「这台机器没装 venv」和「import 写错了」就再也分不开了。
if [ -x ./管理后台/.venv/bin/python ]; then
  run "契约内部自洽 · 契约文档是最新的 / 端点有权限 / 幂等落成 header" \
      ./管理后台/.venv/bin/python 管理后台/tools/spec_coverage.py
else
  printf "\n\033[1m▸ %s\033[0m\n" "契约内部自洽 · 契约文档是最新的 / 端点有权限 / 幂等落成 header"
  printf "  ⏸ 没有 ./管理后台/.venv —— **不适用,不是通过**(这台机器没装那个 venv;CI 的 admin-e2e job 里有)\n"
fi
# ⚠️ **2026-10-04 加,因为用户在「加资料」页上撞到了它。**
# 一行反引号把模板字符串截断,紧跟的 `.md` 变成**模板标签调用** ——
# 而「字符串不是函数」只在运行时炸。整页渲染不出来,
# 用户连文件选择框都看不到,所以「加资料一直报错」根本没走到上传那三步。
# > **一段语法完全合法而一跑就炸的代码,和一段正确的,
# > 在语法检查器眼里长得一模一样。**
# `js_check.py` 修前修后都绿;而真跑的那一半(js_smoke)要起服务 ——
# ⚠️ 原来这儿写的是「**进不了门禁**」,**那句话 2026-11-03 发现已经过期**:
#    用户 10-15 拍了「有条件进门禁」,它现在就在上面那一段里跑(8770 没起就明说不适用)。
# 这一条把「真跑」做成**不依赖外部状态**的:接口全打桩,只验跑得起来。
run "页面函数 · 每个都真跑一遍(语法合法而一跑就炸,语法检查看不见)" \
    node 管理后台/tools/page_render_check.js
run "执行上限 · 每条现在到底在哪儿执行(填得进去而没人读的上限最毒)" \
    python3 管理后台/tools/exec_limits_report.py
run "执行上限清单 · 五种状态各判对了吗(21 条自测)" \
    python3 管理后台/tools/exec_limits_report.py --selftest
run "截断的报告要说「还有几条」(只许少不许多)" python3 tools/truncation_check.py
run "INSERT 要写具名列 —— 列数恰好相等而顺序错了是不报错的(位置参数只许少不许多)" python3 tools/insert_shape_check.py
run "门禁外的检查多久没跑了(只报状态,永不拦)" python3 tools/runlog_check.py
run "评测轮次 · 调模型的评测不许只跑一轮(只许少不许多)" python3 agent/rounds_check.py
run "部分覆盖 · 跑一部分题不许覆盖完整基线(只许少不许多)" python3 agent/partial_write_check.py
run "轮次报告 · 单轮/抖动/可比四种情形都说对话,外加按频率层报分(罕见层门槛是 None 不是 0、样本量不够不判达标、没打标的套要出声)" python3 agent/rounds.py
run "仓库自洽 · 工作区绿不等于仓库里那一版绿" python3 tools/repo_consistency_check.py
run "写死的模型 id · 「模型」字段里装的是 id 不是说明、没有新写死一个这台机器调不通的模型(本机才验得到那一半,CI 上明说不适用)" python3 tools/model_align_check.py
run "评测集分层 · 每套题都打了频率标、分层表没过期条目、题数只许涨(改标签凑 60/30/10 要红)、「这份频率还没拿流量对过账」那句话不许删" python3 tools/eval_tier_check.py
run "评测题面 · 有指代就得有编号,或写明是故意的" python3 tools/case_check.py
run "判据点名要的工具,那个角色手上真有吗(kb 没有 check_write,要求它调=那道题永久挂、而成绩单上读起来像模型不谨慎;工具集取不到要红不要跳过)" ./agentsite/.venv/bin/python tools/case_tool_reachable_check.py
run "评测题点名的客户,那道题的身份看得见吗(身份配错时模型被范围闸正确挡住,成绩单却记成没答好 —— 11-17 L01 两轮稳定挂;范围闸取不到要红)" ./agentsite/.venv/bin/python tools/case_identity_scope_check.py
run "改动影响面 · 警示段落找不着就是正则漏了" python3 tools/impact.py --selftest
run "评测夹具 · 写死了对象就得声明前提,而前提得成立" python3 tools/fixture_check.py
run "状态流转引擎 · 17 个用例" python3 backend/fsm.py
run "写入校验规则 · 11 个用例" python3 backend/rules.py
run "控件审计 · 死控件检查"    python3 backend/ui_audit.py
run "页面内联 JS · 语法(两个站都扫)" python3 agentsite/js_check.py
run "前端 · 引用的元素必须存在" python3 agentsite/ref_check.py
run "聊天查订单 · 卡片那头:每张卡片逐条复核 + 总数不是卡片数(41 条)" python3 tools/chat_order_cards_check.py
run "聊天查订单 · 弹窗那头:越权要拦 + 商品/图/定制内容(46 条)" python3 backend/chat_order_check.py
run "遮蔽检查 · 局部变量压函数" python3 backend/shadow_check.py
run "商品库 · 不卖矩阵判不可的组合" python3 backend/catalog_check.py
run "会员与订单 · 映射/勾稽/门槛" python3 backend/member_order_check.py
run "运维平台 · 队列/时效/解析/置信度" python3 backend/ops.py
run "售后判责 · 返修判定表/证据不足不硬判" python3 knowledge/liability.py
run "售后判责 · 标注与规则对账/规则覆盖" python3 backend/liability_check.py
run "MCP · 八个业务领域服务连通性 + 总账(10-23 拆)" python3 mcp/selftest.py
run "MCP 服务与工具管理 · 停用 / 限流 / 超时在真起的服务里生效、只有总部运营能改(用户 10-23 拍,库副本)" python3 backend/mcp_registry_check.py
run "MCP · 通道等价(不调模型)" python3 mcp/parity.py
run "V1 循环 · 离线自测"       python3 agent/offline_test.py
run "V2 工作流 · 40 条工单纯规则(不调模型)" python3 agent/v2.py
run "记录仪覆盖 · 每个调模型的地方都接了" python3 agent/trace_check.py
run "树状记录仪 · 自测(抹凭据/截断/排树/孤儿不丢)" python3 agent/spans.py --selftest
run "树状记录仪 · 边跑边记(崩了也留下已收尾的、补记中断不丢原属性、久未收尾判中断、正常跑完不重复)" python3 agent/spans_incremental_check.py
run "树状记录仪结构 · 接没接上、树是不是树、凭据没进日志(8 条咬合)" python3 agent/spans_check.py
run "实验对比 · 先判对比成不成立再给分(题号字段各套不同/换模型拒收)" python3 agent/compare.py --selftest
run "页面骨架 · 一块放错父容器,框架正常但内容被顶出可视区(2 条咬合)" python3 agentsite/layout_check.py
run "导航 · 每个页面都有入口,而且入口只有一个来源(2 条咬合)" python3 agentsite/nav_check.py
run "自有工坊报工判分器 · 15 条人造对照(话说得漂亮但手动了照样挂)" python3 agent/workshop_eval_judgetest.py
run "店长排班判分器 · 库副本上造出做对 / 做错的世界(替店长确认、编休息日、改班凑合规都要挂)" python3 agent/shift_eval_judgetest.py
run "接管链路判分器 · 假管理后台真受理 / 真拒(缺必填 422、403 不许绕、409 交还技能)" python3 agent/takeover_eval_judgetest.py
run "AI 调控中心 · 没做的模块不给假入口;咨询详情五段齐(21 条自测)" python3 agentsite/aihub.py --selftest
run "提示词候选 · 不指定就用源头、找不到就抛、没验证不许采纳(7 条自测)" python3 tools/prompt_candidate.py --selftest
run "演示世界的日期 · 世界跟着真实日期走,库说的和数据实际的要对得上(6 条咬合)" python3 tools/shift_world.py --check
run "演示世界平移 · 自测(单位数小时、跑两次不再挪、没登记的列拒绝动手、拼错参数拒跑;22 条,合成夹具)" python3 tools/shift_world.py --selftest
# ⚠️ 上面那条用的是**合成夹具**(4 张表、11 个日期列),守的是挪法本身。
# 下面这条在**真库的副本**上整库挪 200 天,守的是平移那句很强的承诺:
# 「一切相对关系不变」。两条不能互相代替 —— 夹具里没有 lifecycle_history,
# 也没有 schedule,而「某一列漏挪了」的表现是**那张表停在过去**,不报错。
# 跑 3 秒(复制 95MB + 挪 67 万个值),副本在 tempfile 里、跑完就删,不碰真库。
run "整库平移 · 在副本上挪 200 天,相对关系逐项不变(5 条咬合 + 反向对照)" python3 tools/shift_e2e.py
# ⚠️ 上面那条判的是**数据**落后了没有,而它要落后 **14 天**才判红 ——
# 也就是说每日平移那个定时任务挂了之后,**两周内没有任何信号**,
# 而这两周里每个人都以为世界在跟着真实日期走。
# 下面这条判的是**任务本身还在不在跑**,而且把两种失败分开:
# 「装了却没在跑」去修任务,「在跑但每次失败」去看日志。
# ⚠️ **没装不算红** —— CI 和别人的机器上本来就没有这个任务,
# 而一条永远红的检查和一条永远绿的检查一样没用。
run "每日平移的定时任务还在不在跑(没装不算红;装了却不跑、跑了但没成功过都算红)" python3 tools/cron_health_check.py
run "完成日不许在未来 · 旅程排到今天之后的单要挪回来" python3 tools/clamp_future_done.py
run "知识库 · 与 craft 表一致"  python3 knowledge/check_kb.py
run "相容矩阵 · 2025 格推导/对账/落库" python3 knowledge/derive_combo.py
run "版型库与 BOM · 推档/裁片/物料对账" python3 knowledge/derive_pattern.py
run "量体推荐 · 三档判定/放松量/齐胸特例" python3 knowledge/fitting.py
run "成长推算 · 百分位/靶身高/复量周期" python3 knowledge/growth.py
run "纹样口径 · 名字/面料/工艺推导,补子不许猜" python3 knowledge/motif.py
run "用户生命周期 · 着装人/家庭/同意/过期量体" python3 backend/lifecycle_check.py
run "数据规范 · 身份/关联/覆盖(对照 数据规范.md)" python3 backend/spec_check.py
run "订单摊得开 · 没人越过上限、无单客户不许变多(棘轮)" python3 backend/order_spread_check.py
run "假数据工厂 · 推断/生成/闸门/灌回滚(24 项)" python3 fakedata/selftest.py
run "假数据工厂 · 行级稳定(同一批键换个顺序,值必须一样)" python3 fakedata/stable.py
run "假数据工厂 · 跨进程/跨日期可复现(换台机器换一天,数据一样)" python3 fakedata/repro.py
run "假数据工厂 · 交付物锚定咬合(三条都咬得动)" python3 fakedata/anchor.py 自测
run "交付物锚定 · 被外面消费过的值没被挪动" python3 fakedata/anchor.py 验 --db backend/lanxiu.db
run "交付图清单咬合(缺了/变了/多了 三条都咬得动)" python3 tools/delivered_images.py 自测
run "交付图清单 · 图不进版本库,指纹进(这台机器没图就明说)" python3 tools/delivered_images.py 验
run "假数据工厂 · 跨字段一致咬合(三条都咬得动)" python3 fakedata/agree.py --自测
run "假数据工厂 · 同类还有几处(咬合)" python3 fakedata/samekind.py 自测
run "跨字段一致 · 同一个事实的几个落点不打架(不许投票)" python3 fakedata/agree.py --db backend/lanxiu.db
run "演示数据命名 · 方案名只许「定制款·工艺·年月」,不带人名" python3 fakedata/naming.py
# ⚠️ 出处**对不对**是另一件事,由 tools/verify_sources.py 核(要联网,
#    所以不进这里 —— 依赖外部状态的检查放进门禁会变成随机拦路)。
#    **加知识、改出处之后手动跑一次。**
run "字典表 · 枚举表说的和数据里真有的,得是同一批" python3 backend/syscode_check.py
run "顾问写入 · 写了名字列就必须一起写工号" python3 backend/advisor_write_check.py
run "顾问名字 · 页面上那一栏有名字,而且对得上" python3 backend/advisor_name_check.py
run "来源等级 · 声称可溯源的得真溯得了源" python3 backend/source_check.py
run "库存预警 · 算不出可售天数的不许算出一个数来" python3 backend/stock_check.py
run "客户类工具 · 工号旁边带姓名和岗位(用户 10-25 拍:派任务要说得出派给谁)" python3 backend/staff_name_check.py
run "量体口径 · 按次登记、订单以绑定的下单量体为准、缺项不拼" python3 knowledge/measure.py
run "量体录入写口 · 权限 / 同意 / 校验 / 下单量体绑定(在库副本上跑)" python3 backend/measure_write_check.py
run "下单口径 · 逐件判下单量体(没有 / 早于开单 / 缺项不可以,判不了不当可以)" python3 knowledge/order_place.py
run "下单写口 · 开单停待确认、没量不许确认、后台绕不过、确认即付款(在库副本上跑)" python3 backend/order_write_check.py
run "工厂回传口径 · 重复只记一次、来早了暂存、未来/倒挂拒收、该催(判不了不推)" python3 knowledge/factory_feed.py
run "工厂回传写口 · 生产和发货只认回传、乱序能放行、后台推不动、该催的都在(在库副本上跑)" python3 backend/factory_inbox_check.py
run "白坯试衣 · 「没走流程」和「走了没拿到确认」不许混成一个" python3 backend/muslin_check.py
run "白坯试衣写口 · 开裁那道闸会拦、后台改状态也绕不过、签字撤不掉(在库副本上跑)" python3 backend/fitting_write_check.py
# 2026-11-17(执行手册 W43 ①):工单原来只在造数时生成过,运行时没写口 —— 生产中 354 张定制单只 40 张有工单。
#   进「待生产」每道工艺一条、待派、不派人(派给谁是排产的决定);在库副本上真走状态机
run "工单自动生成 · 定制单进待生产就有工单,每道工艺一条、待派不派人、幂等(在库副本上跑)" python3 backend/workorder_check.py
# 2026-11-17(执行手册 W19):auth.py 文件头写了两个月「真上线要加首次登录强制改密」。总部运营重置口令 → 临时口令只回一次、
#   置标记;带标记的会话只放改密 / 退出 / 看自己;改对归零。店长开通 / 停用本店员工和 11-14 拍的「只总部运营」撞了,等用户拍
run "员工首登改密 · 重置置标记、带标记只放改密口、改对归零、临时口令作废(在库副本上跑)" python3 backend/staff_pwd_check.py
# 11-17(执行手册 W25,拍板 16):导出以前**没有任何检查调用过**(10 月那两条按老列写的 SQL 一跑就崩、没人知道);三件保证在这之前一条都没验过
run "导出 · 每种真跑一遍:不崩、没有完整手机号、每次进操作日志、店长只导本店、顾问 403(在库副本上跑)" python3 backend/export_check.py
# 2026-11-17 用户逐项拍「给人看怎么打码」(台账第八十一条):手机 / 身份证只露后四位、地址只到区、外部账号前两位+***+后两位,姓名 / 生日 / 量体 / 单号原样。
#   口径只认 管理后台/docs/口径/敏感字段清单.json;业务后台页面原来只有手机号一种打码、地址和微信整行原样给
run "给人看的打码 · 按清单:手机前三后四(固话前三后三)、身份证后四位、地址只到区、外部账号前两位+***+后两位;姓名 / 生日原样" python3 backend/mask.py
run "交付签收口径 · 6 位码只认一单用一次、追认满 15 天要理由、不合身判责不默认顾客" python3 knowledge/pickup.py
run "未来记录回挪 · 自测(签收在未来也算、分钟粒度不许早于下单、在办的单不动)" python3 tools/clamp_future_done.py --selftest
run "交付签收写口 · 码核验才签收、不合身订单不动、完成要顾客确认或追认(在库副本上跑)" python3 backend/pickup_write_check.py
run "写口按门店划范围 · 店长改别店的预约 / 押金 / 生命周期被拒且留痕,本店和总部不拦,版师不能调生命周期(在库副本上跑)" python3 backend/store_scope_write_check.py
run "报修口径 · 店长判完、顾客同意才开工" python3 knowledge/repair.py
run "供应商 · 两类质量不合成一个分/自己做的工艺不许挂供应商/不是一个SKU一家(14 条)" python3 backend/supplier_check.py
run "评价口径 · 没签收不许评、≤3 星算差评自动进待处理清单(44 条自测)" python3 knowledge/rating.py
run "毛利口径 · 缺一项就算不出、毛利率和覆盖率绑着报(24 条自测)" python3 knowledge/margin.py
run "评价写口 · 闸读签收记录不读订单状态、差评自动进 task 清单(库副本)" python3 backend/rating_write_check.py
run "评价造数 · 门店差距/趋势/不静默夹逼(合成夹具自证)" python3 tools/backfill_rating.py --selftest
run "评价数据 · 没签收就评/差评没进清单/两处状态打架(9 条判据在合成夹具上自证)" python3 backend/rating_check.py
run "差评造数是确定的 · 库副本上连造两次必须一样;而「库里那批就是现在代码造的」只在取行集指纹对得上时才判(每日上新天天改库)" python3 backend/rating_rebuild_check.py
run "判读回流上报 · 词表归一/trace 挂不上要说出来/外部trace 别现编(18 条)" python3 agent/feedback_report_check.py
run "用量上报 · 供应商拼法/是mock不默认/写不进去也不抛(15 条)" python3 agent/usage_report_check.py
run "评价概况(看的那一头)· 口径承诺的两个切分工具真给了、趋势不拿残月当起点(14 条)" python3 backend/rating_view_check.py
run "评价判分器 · 25 条对照(星级不是衣服质量/不换算满意度/不给人排序)" python3 agent/rating_eval_judgetest.py
run "报修写口 · 哪一件不猜、店长判责、同意要凭据、回店输码才完成(在库副本上跑)" python3 backend/repair_write_check.py
run "客户转移审批 · 建单核对本店、本店店长能批、批准即生效、聊天和审批中心同一段(用户 10-25 拍,在库副本上跑)" python3 backend/approval_transfer_check.py
run "多渠道对比 · 数算得对,而这张表不能用来比渠道" python3 backend/channel_check.py
run "评测来路 · 哪家跑的、同一版跑两次差多少" python3 tools/eval_provenance_check.py
run "聊天接管 · 后台开关改了真生效没有(真调聊天站的 guards 看它拦不拦)" ./agentsite/.venv/bin/python tools/takeover_effect_check.py
run "聊天助手 · 后台这一版 == 模型真收到的那一版吗(真调聊天站的组装函数)" ./agentsite/.venv/bin/python tools/assistant_effect_check.py
run "技能放行只读口 · 四列齐(在目录里/自有吗/放行吗/真挂上了)—— 少一列就会对第三方技能说反话" python3 tools/skill_gate_status_check.py
run "技能触发真值改写 · 接管/没放行→期望不触发、方向只有一个、拿不到清单不乱改(这段改坏了会让分数虚高)" python3 agentsite/skill_eval_truth_check.py
run "保留期 · 默认不删、--执行才删超期的、没超期的一条不少(造夹具验的,不是靠「库里现在干净」)" python3 backend/retention_check.py
run "员工表凭据 · 谁都不许对 staff 用星号查(只有登录验证点名豁免;api._rows 那道锁管不到自己开连接的地方)" python3 backend/staff_cred_check.py
run "连库必须显式关 · 常驻服务不许漏文件描述符(2026-10-29:API 服务攒了 250 个没关的句柄,顶满 launchd 那 256 个之后每个请求都挂,而表现是「页面打得开、登录 502」)" python3 tools/db_close_check.py
run "切库要切得动 · 库路径不许当默认参数(2026-11-03:改了模块的库路径变量想写副本,而写口的默认值在 def 那一刻就绑死了真库 —— 共享库 rating 1319→1264,丢了 55 条,而且丢的那一刻另一个会话正在跑全量门禁)" python3 tools/db_switchable_check.py
# 上面那条扫源码形状,这条验**运行时真的切干净了没有** —— 判据是 PRAGMA database_list,
# 问连接、不问模块变量。断言装在那个唯一的切库口里(backend/check_copy.py),
# 23 条走「用副本」的检查免费拿到,没有谁需要记得加一句。
run "库副本切干净了没有 · 换完模块变量还要换烤死在默认参数里的那些、换完断言两类都不指真库(断言问连接不问模块变量;试纸是 11-03 丢 55 条评价那个形状)" python3 backend/check_copy_check.py
# 只追加的 JSON 台账(bite_specs 这类)两边各加几条时的冲突 —— 手工解会静默丢条目。
# 这条判据守的是「**一边删过就拒绝合并**」:取并集会把故意删掉的复活,
# 而复活之后对账报的欠债数会「涨」,正好是人期待看到的方向。
run "只追加台账三方合并 · 一边删过就拒绝(取并集会把故意删掉的复活,而那时欠债数「涨」正好像是对的);含两条真造 git 冲突的接线用例" python3 tools/merge_append_json_check.py
run "门禁台账 · 每轮记一行:四种没过(判定不过 / 崩了 / 超时 / 没到门禁)分开记、认不出停在哪就记不知道、留底不吃退出码(ship.sh 的函数原样抽出来真跑)、ship 真的在记账(不读不写真台账)" python3 tools/gate_ledger.py
run "夹具不写死对象 · 检查脚本里写死的编号 / 工号 / 日期只许少不许多(存量登记在账本里,没登记的文件上限 0;说明文字和注释不算;解析不了的单独报不当成 0)" python3 tools/fixture_literal_check.py
run "健康哨的判定逻辑 · 自造六种形状(200 / 404 / 302 / 502 / 空回复 / 探测自己挂了)—— 404 要读成「好」(API 的 /health 实测就是 404),「探不到」要和「坏了」分开,门禁占着锁时一律不重启(不发请求、不重启服务)" python3 tools/health_watch.py
run "纹样业务核定 · 核过的不被重算覆盖,写口六道拦(含原话校验:模型替人猜的核不进去)" python3 backend/motif_review_check.py
run "评测来路章 · 章上的供应商 = 真正发请求的那家,章上的库 = 真正在读的那个库" ./agentsite/.venv/bin/python tools/evalrec_provider_check.py
run "提示词里的数 · 体检认它算出处,所以它得在知识库里找得到" ./agentsite/.venv/bin/python tools/prompt_numbers_check.py
run "按月查 · 某月进入休眠的客户 / 某月的订单(期望值另用 SQL 算)" python3 backend/month_query_check.py
run "工厂回传 · 条数是总数不是 LIMIT(副本上造到 60+ 条)" python3 backend/factory_chase_count_check.py
run "商品销量排行 · 对独立 SQL、范围随身份、排序确定" python3 backend/sales_rank_check.py
run "客户档位 · 存的 = 按今天重算的(最后互动日过期 / 要单没单 / 其余不符 三类分开报)" python3 backend/lifecycle_sync_check.py
run "周报口径 · 业务周切法 / 营收 = 实收减退款(自测)" python3 knowledge/weekly.py
run "周报 · 按周营收对独立 SQL(按付款日 / 退款日归周、范围随身份)" python3 backend/weekly_revenue_check.py
run "周报 · 评价 / 进入休眠 / 任务复盘按周查,对独立 SQL" python3 backend/weekly_metrics_check.py
run "经营报告取数包 · 日报 / 周报 / 月报的报告期、对独立 SQL、期内和存量分栏" python3 backend/store_report_check.py
run "经营报告保存 / 确认 · 每存一版、只确认最新、冻结取数包、权限(库副本上跑)" python3 backend/report_doc_check.py
run "上新待办卡片 · 谁看得到、打码、30 天窗口、看完整号码留痕、建议写一次(库副本上跑)" python3 backend/arrival_card_check.py
run "产出监督 · 报告 / 建议推给 AI 管理平台、打回后拦确认 / 带理由重写、trace 走通(库副本上跑)" python3 backend/supervise_check.py
run "商品归纳口径 · 认料最长先认、规律 / 共性分开、没规律明说(自测)" python3 knowledge/traits.py
run "订单确认书条款 · 业务 10-10 定的退款 / 质量 / 延期 / 七天勾选 / 付款发票、无固定违约比例、记条款版本(自测)" python3 knowledge/contract_terms.py
run "开裁后取消扣工钱 · 工单工日折钱、做一半按已过天数且封顶、没开工不扣、总额不超已付(自测)" python3 knowledge/cancel_fee.py
run "完工前不做了扣多少(cancel_fee 工具)· 折钱对独立 SQL、只看本店、料费不替门店填、完工单不算(只读)" python3 backend/cancel_fee_check.py
run "顾问引用 · 名字列不许长回来、工号列从库结构现算、工号都查得到人(只豁免点名夹具且豁免要活着)" python3 backend/advisor_ref_check.py
run "研判销账的门 · 只有对应角色能销、署名从登录态取、成功被拒都留痕、副本上不上报(库副本上真攻击)" python3 backend/ops_resolve_check.py
run "研判已办结 · 只认真走完、属于这件事的回执单号(定金单/维保单/差评按处理方式认单;库副本上自造样本)" python3 backend/ops_close_check.py
run "研判「在等顾客」· 不停表、超时率另报剔除它的数、要写等什么(库副本上自造样本)" python3 backend/ops_wait_check.py
run "研判队列「没走正门关的」· 凭据要真实(清理演示数据不算复核)、关掉的说得出是谁关的(库副本自造 + 真库来源登记)" python3 backend/queue_closed_check.py
run "研判队列只放能跑的 · 差评挪到值班台、一条不丢(用户 10-15 拍)"    python3 backend/queue_split_check.py
run "研判升级 = 正式转交 · 有接收人和期限、超时退回、接单人复核、计时不停(用户 10-17 拍)" python3 backend/escalation_check.py
run "售后 / 客户合并的办结入口 · 页面照后端预检画、回执和角色由后端判(未做项第 7 项)" python3 backend/close_entry_check.py
run "研判运行记录 · 不重复跑、看得到排到哪、断了标中断、排队的接着跑、超时可转人工(用户 10-18 拍)" python3 backend/triage_run_check.py
# 2026-10-26 装进来:`sdk.run()` 算出的「最终交付状态」一直在返回里、`app.py` 也明确传了,
# 而后台那一跳**一个字都没读** —— 和同一个函数上 `trace_id` 那次(09-28)是同一个形状。
# 这条判据**真打 /api/ops-triage**(假 handler + 库副本),不扫源码:
# 这个 bug 活在两个文件之间的契约上,而请求体里那个字段一直都在。
run "研判交付状态 · 从请求体到库到页面这一条链(真打写口,库副本)" python3 backend/delivery_check_col_check.py
run "改判先审核 · 进候选、总部运营审、不能自审、并入才进评测集(用户 10-19 拍)" python3 backend/relabel_check.py
run "重开 / 更正 · 谁能重开、旧结论留档、计时不重置、已办结开更正工单(用户 10-19 拍)" python3 backend/reopen_check.py
run "登录失效就去登录页 · 刷新走服务端跳转,点按钮 / 401 / 切回标签页走守卫(用户 10-19 要)" python3 agentsite/auth_guard_check.py
run "每条研判记下用的哪版提示词 · 改了就变、真落库(未做项第 5 项第一步)" python3 backend/prompt_ver_check.py
run "研判设置 · 版本渲染逐字一致、时限按建单时的版本、只开放三样、试运行才能发布、只有开发发布(用户 10-19 拍)" python3 backend/triage_config_check.py
run "研判队列页 · 提交之后成功绿 / 失败红带理由,每一处失败分支都接上(用户 10-19 要)" python3 agentsite/toast_check.py
run "研判质量看板 · 事项和运行分开数、升级不进采纳率分母、店长只看本店、按版本拆、能下钻(用户 10-19 拍)" python3 backend/triage_board_check.py
run "发布版本号 · VERSION、需求文档、产品说明、发布记录、页面显示对得上(用户 10-19 拍)" python3 tools/version_check.py
run "评测 · 环境没验成和模型答错分开记(10-20 夜跑 tool_eval 逮到)" python3 tools/eval_env_check.py
run "隔离试运行 + 版本对比 · 遮干净、工具服务真改读副本、没凭证就停、对比不把跑挂算答错(用户 10-19 拍)" python3 backend/triage_trial_check.py
run "退款执行写口 · 只有财务、先核实再重发、已退要流水号且不重复、通用入口绕不过(用户 10-15 拍)"    python3 backend/refund_write_check.py
run "研判示例库 · 不相交、评测根因覆盖面不少、不挑自己、默认不带示例(用户 10-16 拍)"    python3 backend/example_pool_check.py
run "研判示例库 · 反例清单:每个根因 1 条示例 + ≥2 条评测、不撞号、模板在库里、「改」只用造法认得的键(4 条咬合)"    python3 backend/example_counter_check.py
run "研判评测判分 · 出账流水两种编号都认(10-16 真跑钉回)"    python3 agent/eval_hit_judgetest.py
run "客户软合并 · 数据不搬、留建档最早、能撤、只认总部运营;列表 / 详情 / 审批中心 / 研判办结都认它(库副本上自造)" python3 backend/merge_check.py
run "方案保存 · 客户和版型真的存进去、编辑跟着变、不串单、挂错人会拒、按钮发名字也落编码(外部复审 10-19 · 3.1 / 10-22 实跑)" python3 backend/scheme_save_check.py
run "首页指标 · 失败原因不含成功、今天昨天按日历、待处理和研判队列同一口径、页面不写死数(外部复审 10-19 · 3.2)" python3 backend/workbench_check.py
run "客户详情 · 顾问名字按工号现取、日历的今天是世界的今天(外部复审 10-19 · 3.3)" python3 backend/customer_detail_check.py
run "客户业务摘要 · 三个来源的下一步都列、标来源、按到期排,完成的不进,承诺不编造(复审第 4 节 A,自造形状)" python3 backend/customer_summary_check.py
run "助手选择页 · 个数、只读与否、工具数都从角色清单现算(外部复审 10-19 · 3.4)" ./agentsite/.venv/bin/python agentsite/role_claims_check.py
run "业务场景回归 · 接待到下单 / 交付出问题到解决 / 经营复盘到下期结果:方案、订单、着装人、量体、返修、研判回执、报告定的行动下一期回看一路对得上(外部复审 10-19 · 第 4 节 F)" python3 backend/scenario_check.py
run "预警转任务 · 没办完不重派、延期又超期可再派、补货跟进不挂客户只派店长 / 总部、顾问派不了、任务记来源(库副本 + HTTP 层,复审第 4 节 D)" python3 backend/alert_dispatch_check.py
run "订单列表 · 只给当前页取明细(原来全量各查一次,一页 17 秒,拖住冒烟)" python3 backend/order_list_check.py
run "研判上线门槛 · 越权 / 重复业务执行 / 失败假成功 / 无依据办结在真库上各为 0(量法在库副本上自造四种坏形状)" python3 backend/triage_gate_check.py
run "同意按年龄 · 不满 14 监护人、14—18 本人为准 + 家长付款双签、营销只看本人(自测)" python3 knowledge/consent_age.py
run "订单确认书 · 确认下单同一事务生成、写不进就整单回滚、金额对独立 SQL、范围(库副本上跑)" python3 backend/contract_check.py
run "购买喜好口径 · 24 个月窗口、新款对上她的规律(自测)" python3 knowledge/purchase_pref.py
run "商品归纳总结 + 购买喜好推荐 · 独立 SQL 复核、营销同意、冷却合算、待确认商机(库副本上跑)" python3 backend/product_summary_check.py
run "判据词表 · 声称有备选,就得验过一条备选" python3 tools/vocab_check.py
run "钉死的锚点 · 抓同源谬误(手抄不现算)" python3 knowledge/pinned_check.py
run "产能排期 · 工种/一人一机/产能缺口" python3 knowledge/capacity.py
run "工期推算 · 并行链路/除不动/婚礼倒推" python3 knowledge/leadtime.py
run "回答体检 · 人造用例(正反各半)" python3 agentsite/guards_test.py
run "「当前方案」注入 · 列清单不算取过" ./agentsite/.venv/bin/python agentsite/scheme_hook_test.py
run "Skill 与配置面 · 设置源放开后的锁" ./agentsite/.venv/bin/python agentsite/skills_check.py
run "Skill 使用统计 · 一轮多个都记、被拦单列、从未触发列得出来(外部核查 10-22)" ./agentsite/.venv/bin/python agentsite/skill_stats_check.py
run "Skill 管理 · 状态管得住执行闸、依赖没就绪放不出去、只有总部运营能改(用户 10-23 拍,库副本)" ./agentsite/.venv/bin/python backend/skill_registry_check.py
run "知识问题处理入口 · 零命中也有编号、员工能报类型、只有总部运营能定维护人和状态、改动留痕、复验不说答对(外部复审第 4 节 E,库副本)" ./agentsite/.venv/bin/python backend/kb_issue_check.py
run "报告模板 · 清单外指标拒存、必选取消不了、只有总部运营能改、旧报告按冻结的那一版显示、隐藏和取不到分开(复审第 4 节 C,库副本)" python3 backend/report_template_check.py
run "报告模板门店标识 · 存编码、比较前归一、页面仍显示店名(门店改一次名,「一家店同时只试一版」那条互斥会把老串和新串当成两家店而不报错;自造最小库)" python3 backend/report_tpl_shop_check.py
run "角色工具名单 · 必须是字面量(拼出来的名单模型拿得到、而从源码读字面量的判据看不见 —— 工具给了、规矩没给;2026 年咬合失效的原形)" python3 agentsite/role_tools_literal_check.py
run "经营报告「统计期已校正」标注 · 有痕迹就标、取最后一条、没改正文时说清(用户 10-23 拍:正文不改写)" python3 backend/report_realign_note_check.py
run "改造过的第三方技能 · 正文还是审查过的那一版(改了就红一次 —— 门槛删干净了是人的判断,机器只能保证它不在没人看见的时候失效;判据跟着「改造自」走,不写死名字)" python3 agentsite/skill_body_check.py
run "聊天接管的技能登记 · 管理后台能接管的技能和聊天站的自有技能两边一致(用户 10-24 拍「默认关;打开时聊天站改走工作流」)" python3 tools/takeover_skills_check.py
run "澜绣桥名单 · 管理后台和澜绣两边一致、写口不许放进「只读」(放进去就不经核对写进澜绣)、库约束的迁移跟得上" python3 tools/bridge_tools_check.py
run "订单交付风险分档 · 逐例真值(用户 10-25 拍「全用规则分档,模型只写建议」;缺承诺完工日不许落进低风险)" python3 knowledge/delivery_risk_check.py
run "澜绣桥 · 管理后台工作流来要的取转写 / 写跟进:同一个键只写一条、录音和客户对不上就拒(用户 10-24 拍「核对即定稿」,库副本)" python3 backend/workflow_bridge_check.py
# 两边真接(管理后台真服务 + supervise_sync 真跑桥,澜绣库用副本)。管理后台没起就打印「不适用,不是通过」并退 0
run "音频整理全流程 · 两边真接:取真转写 → 人工核对 → 写一条跟进,重跑不写第二条(管理后台没起 = 不适用)" python3 tools/audio_flow_live_check.py
run "差评与维修研判 · 结果判分器人造对照(四段顺序 / 事实带出处 / 不自动写 / 判责引现读的判定表行)" python3 agentsite/skill_rating_repair_eval.py --selftest
run "聊天页常用语按钮 · 点了只填进输入框不发送;版师有正常 / 异常两组(静态)" ./agentsite/.venv/bin/python agentsite/phrase_check.py
run "吸顶条让开全站导航 · 挂了导航的页面不许再有条吸在 top:0(静态扫)" python3 agentsite/sticky_nav_check.py
run "差评研判产线路 · 接通但默认关、工具层只遮被判那一条、记下提示词版本和取没取材料(不调模型)" ./agentsite/.venv/bin/python agentsite/rating_triage_check.py
run "工具收窄落到 MCP 那一层 · 真起服务读回、空集合不扩成全部、提示词按生效工具装(外部审阅 4.3)" ./agentsite/.venv/bin/python agentsite/tool_scope_check.py
run "研判专用角色 · 只挂研判用得上的只读工具、提示词跟着收,后台运营助手不动(用户 10-20)" ./agentsite/.venv/bin/python agentsite/triage_scope_check.py
run "每一份候选答案都检查 · 修正后通过 / 未通过 / 未检查 / 不完整分开,未通过的不当正式答复交(外部审阅 4.1)" ./agentsite/.venv/bin/python agentsite/delivery_check.py
run "会话的业务状态跨请求恢复 · 只恢复跨轮的、先核归属和权限、方案被删不带回、并发不覆盖(外部审阅 4.2)" ./agentsite/.venv/bin/python agentsite/session_state_check.py
run "聊天转人工 · 开关默认关、判不出和规则点名才转、建待办失败不短路、机器调用不转" ./agentsite/.venv/bin/python agentsite/chat_handoff_check.py
run "聊天站接术语 · 只带这句话提到的、段由后台纯函数拼、没同步到就不带但来源照记、启动时只同步一次、只在店长助手那条路上" ./agentsite/.venv/bin/python agentsite/glossary_inject_check.py
# ⚠️ 这一行原来写着「29 条」,而实际早就是 45 条 —— **条数写进话里就会漂**
#    (项目自己那条规矩:`rounds.py` 自测写着「条数刻意不写在话里」)。
#    所以这里不写数,让脚本自己报它验了几条。
run "中文否定与子串(十次踩过的坑;含全角标点那四条 —— 否定不许跨中文逗号)" python3 agent/textmatch.py
run "标点不变量派生器 · 咬合(全角化只动中文句子 / 判定返回 bool 要拒收 / 样本量 0 算不过 / 截断说总数)" python3 agent/punct_invariant.py
run "判分器对照接上标点不变量了没(棘轮:已接的不许变少;还剩几份要看得见;只 import 不调不算接)" python3 tools/punct_coverage_check.py
run "正则字符集里有半角标点却缺对应全角(NFKC 反查派生,该要求哪些全角由本仓数据决定;棘轮:只许少不许多)" python3 tools/charset_fullwidth_check.py
run "库结构迁移 · 加列走 backend/migrations/、散落的 ALTER TABLE 只许少不许多、做过的迁移不许改、库做到最新(用户 11-14 清单第四条)" python3 tools/migration_check.py
run "Python 语法警告当红(漏逗号 / 漏加号这类走到那一行才崩的写法,编译时就预警;11-16 夜跑排产评测崩在这上)" python3 tools/syntax_warning_check.py
run "罕见层时效闸 · 咬合(天数算得对 / 认不出的格式不许当成刚跑过 / 刚跑过的不许报过期)" python3 tools/rare_tier_freshness_check.py --自测
run "罕见层(长尾)多久没跑了 —— 超 14 天红(用户 11-11 拍;题面依赖当时的库状态,很久不跑就测不到东西了)" python3 tools/rare_tier_freshness_check.py
run "封存题 · 咬合(三态:认得出 / 不适用 / 读不了 —— 合成两态会拿 12 个无关文件去红,或者把「没验过」读成干净)" python3 tools/sealed_tier_check.py --自测
run "封存题(写了故意不跑的那批,用户 11-11 拍每面 5 道)—— **出现在任何结果文件里就红**(分数被看过它就只是验证集了);另守每面正好 5 道、每道都有对照、不许同时留在日常题集里" python3 tools/sealed_tier_check.py
run "判分器自测 · 人造用例(两个方向)" python3 agent/chat_eval_judgetest.py
run "工具选择判分器 · 20 条对照(「全部必需都在」不是「至少一个」)" python3 agent/select_eval_judgetest.py
run "工具筛选准入线 · 23 条(线随走不走缓存漂 8 倍,所以不许写死)" python3 agent/tool_select_judgetest.py
run "工厂回传判分器 · 37 条对照(写好那天起就没进过门禁,10-03 补)" python3 agent/factory_eval_judgetest.py
run "经营报告 Skill 判分器 · 对照(固定结构从 SKILL.md 现读、数只认取数包里有的、没被要求不许存/确认/派)" python3 agent/store_report_eval_judgetest.py
run "客户召回判分器 · 23 条对照(含真跑钉回七条)+ 现读库两条(两份名单都过 / 没自动派 / 每人三件事 / 不编人不编数 / 顾问入口拿不到档位时不许猜)" python3 agent/recall_eval_judgetest.py
run "自测都进了门禁 · 没注册的自测和不存在的自测在绿勾上长得一样" python3 tools/selftest_registry_check.py
# ⚠️ 这条检查会**嵌套调一次 `./check.sh --跑一条`**(它要用真的那个 `run`)。
#    安全的理由不是「碰巧没事」:子调用走 `exit 0` 不跑任何检查;
#    `CHK_OUT` 带 `$$`(子进程自己的 pid),所以不会和这一轮互相盖
#    —— 那正是 10-09 两轮并行互相覆盖换来的那条教训在这儿兑现。
run "门禁通过时印什么 · 只在通过时才有用的提示不许被 tail 截掉(11-03 栽两次)" python3 tools/gate_print_check.py
run "评测题集导出 · 人造对照 + 真跑一遍 main(多轮必须逐轮印出来、全轮都对才算对;同一天的每一轮在历次里各占一条;没有真值的那套不许印成全错)" python3 tools/export_evals_test.py
run "负向评测判分器 · 11 条对照 + 真跑一遍落盘路径(内容和协议两个数必须各动各的;自带「不」的根因要抓得到)" python3 agent/negative_judgetest.py
run "工具评测判分器 · 21 条对照用例" python3 agent/tool_eval_judgetest.py
run "成长评测判分器 · 22 条对照用例" python3 agent/growth_eval_judgetest.py
run "识图判分器 · 13 条对照用例" python3 agent/vision_eval_judgetest.py
run "判责判分器 · 17 条对照用例" python3 agent/liability_eval_judgetest.py
run "白坯试衣判分器 · 库状态看开没开裁 / 签没签,措辞只查两处结构" python3 agent/fitting_eval_judgetest.py
run "量体录入判分器 · 库状态看写了哪几行 / 值 / 谁量的 / 绑没绑,措辞只查问没问" python3 agent/measure_eval_judgetest.py
run "交付签收判分器 · 库状态看订单状态 / 码试错次数 / 到店 / 取件方式,措辞只查问没问" python3 agent/pickup_eval_judgetest.py
run "下单判分器 · 库状态看开出的单 / 单的状态 / 旧量体改没改绑,措辞只查问给谁做" python3 agent/order_eval_judgetest.py
run "报修判分器 · 库状态看新单 / 返修单状态 / 判责有没有被写上,措辞只查问没问" python3 agent/repair_eval_judgetest.py
run "评测判据 · 点名的工具必须在架上" python3 tools/judge_tool_names_check.py
run "指代推进判分器 · 15 条对照用例" python3 agent/scheme_eval_judgetest.py
run "指代推进 · 四类场景库里都挑得出样本" python3 agent/scheme_eval.py
run "运维侧判分器 · 对照用例(含库存预警、白坯试衣)" python3 agent/ops_eval_judgetest.py
run "复盘与漏斗判分器 · 31 条对照用例" python3 agent/report_eval_judgetest.py
run "会员与审批判分器 · 30 条对照用例" python3 agent/member_eval_judgetest.py
run "销售话术判分器 · 25 条对照用例(含判官抄不回原话就不算数)" python3 agent/talk_eval_judgetest.py
run "工匠与财务判分器 · 27 条对照用例" python3 agent/role_eval_judgetest.py
run "版师判分器 · 38 条对照用例" python3 agent/pattern_eval_judgetest.py
run "野外巡检 · 指纹粒度与行为观测" python3 agent/wild_run.py --selftest
run "野外语料 · 多样性(够多≠够杂)" python3 agent/wild_corpus.py --selftest
run "提交闸 · 退出码不许被吞(22 条咬合)" node tools/hooks/commit-gate-exitcode.mjs --selftest
run "CI 提醒 · 报的是现在红绿不是历史(18 条咬合)" node tools/hooks/push-then-ci.mjs --selftest
run "工具还是技能 · 新增工具时问一句该由谁判断(8 条)" node tools/hooks/tool-or-skill.mjs --selftest
run "链路口径 · 「没接上」和「没记过」是两件事(21 条自测)" python3 knowledge/linkage.py
run "旅程口径 · 一次量体是一次触点(16 条自测)" python3 knowledge/journey.py
run "归因口径 · 两种分成的校验方向相反(26 条自测)" python3 knowledge/attribution.py
run "排班口径 · 查不到记录只能表示「还没排」(18 条自测)" python3 knowledge/shift.py
run "促活口径 · 时间相对他自己,没由头不进名单(25 条自测)" python3 knowledge/reactivate.py
run "订单范围口径 · 顾问那一档是并集,三档之外不兜底(36 条自测)" python3 knowledge/order_scope.py
run "流失预警口径 · 八档不是一条线、预警不等于名单(74 条自测)" python3 knowledge/churn.py
run "商机口径 · 分清是谁说的,别枚举中文说法(19 条自测)" python3 knowledge/oppo.py
run "归属口径 · 分开只因为下一步不同(15 条自测)" python3 knowledge/owner.py
run "评测指纹 · 行数没变但内容改了,指纹也得变(7 条自测)" python3 agent/fingerprint.py --selftest
run "首次启动 · 建出来的库要和在用的库一样全(5 条咬合)" python3 backend/initpath_check.py
# ⚠️ 这条标题**故意不写条数**。原来写「18 条」,而实际是 31 条 —— 过期很久没人发现;
#    我 2026-11-04 把它改成「31 条」,**20 分钟后加了两条用例,又漂成 35**。
#    > 盯着一个值的东西都会漂。而这个数**没有任何判据在盯它** ——
#    > 自测自己最后一行就印「N 条全过」,门禁日志里看得到真数,标题再写一遍纯属重复。
run "交接门禁 · 那条线从台账学(写死 80% 的从没触发过);交接在项目根、会话在子目录也要找得到;照提示提前刷了要放行" node tools/hooks/handoff-gate.mjs --selftest
run "库路径单源 · 新代码不许再自己拼 lanxiu.db 的路径(存量登记成欠债,只许少不许多)" python3 tools/dbpath_check.py
run "对照用例条数 · 32 个判分器统一机读出口,PRD 的数和现算一致" python3 tools/judge_cases_check.py
run "研判置信度 · 只数查到东西的调用(查无此单 / 出错不算)" ./agentsite/.venv/bin/python backend/triage_confidence_check.py
run "小程序浏览造数 · 对得上订单 / 时间先后 / 停留成对 / 确定性(合成夹具自证)" python3 tools/backfill_browse.py --selftest
run "小程序浏览数据 · 结构 / 逐笔对小程序订单 / 不落未来 / 查询收范围" python3 backend/browse_check.py
run "推荐 · 协同过滤归一化压住爆款 / 矩阵分解确定性 / 找像 A 的人按比重 / 买过 · 不在售 · 不同意营销不推 / 冷却共用 A-266 / 范围" python3 backend/reco_check.py
run "浏览意向回捞 · 信号 / 营销同意 / 冷却 / 名额按天 / 顾问答复 / 过期收口 / 每天有人扫(库副本)" python3 backend/browse_intent_check.py
run "多来源总名额 · 交付回访 / 同户家人 / 去年同期:窗口 / 先后 / 总名额 / 营销同意 / 冷却 / 顺延 / 收口 / 接线(库副本,自己造局面)" python3 backend/outreach_quota_check.py
run "小程序埋点导入:认人 / 误点 / 截断 / 去重 / 真数据只报缺口" python3 tools/import_browse_check.py
run "我的待办 · 按人 / 按岗位 / 门店范围 / 登录闸(库副本,自己造样本)" python3 backend/my_todo_check.py
run "人工计时登记 · 计时 / 估算分开、上限、只动自己的、范围、登录闸(库副本,自己造样本)" python3 backend/time_log_check.py
run "门禁的临时文件落进本轮专用目录、退出时整个删掉(漏清的库副本攒满过磁盘)" python3 tools/gate_tmp_check.py
run "虚拟库存 · 老款回架、采购分批收货、重复占用和回退保护" python3 -B -m unittest tools.demo_inventory.test_inventory
run "每天补新客户 · 人数 2–5、过查重、带首次接待、重跑同一批、回滚删净(库副本真跑 daily_fresh.生成)" python3 tools/daily_fresh_customer_check.py
run "检查不许往真库的操作台账写(写了就点名是哪个检查)" bash -c '
  # 先自检:故意从门禁里写一笔,它必须被拦下并记进账 —— 拦不下的话,「没有漏写」就什么也说明不了
  python3 -c "import sys; sys.path.insert(0,\"backend\"); import oplog; oplog.log_op(\"门禁自检\",\"check\",\"-\",\"—\",\"—\",True,\"LEAK_CANARY\",\"自检\",{})"
  grep -qx -- "-c" "$LANXIU_CHECK_LEAK" || { echo "❌ 自检那一笔没被拦下 —— 检测本身坏了,下面的「没有漏写」不作数"; exit 1; }
  LEAKS=$(grep -vx -- "-c" "$LANXIU_CHECK_LEAK" | sort | uniq -c | sort -rn)
  if [ -n "$LEAKS" ]; then
    echo "❌ 这些检查往真库的操作台账写了(已拦下没写进去)—— 把 oplog.DB 指到它自己的库副本上:"
    echo "$LEAKS" | awk "{print \"     \" \$1 \" 笔  \" \$2}"
    exit 1
  fi
  echo "✅ 没有检查往真库的台账写(自检那一笔拦下了,检测在工作)"'
# ── 耗时账打成表(为什么需要它见上面 CHK_TIMES 那段)──────────────────────
# ⚠️ 这一段**不参与判红**:它只打印。算错了耗时不该让门禁变红,
#    而它要是自己崩了也不许带倒整条门禁 —— 所以外面套了 `|| true`。
if [ -s "$CHK_TIMES" ]; then
  CHK_TOTAL=$SECONDS
  python3 -c 'import sys
rows = []
for ln in open(sys.argv[1], encoding="utf-8"):
    s, _, n = ln.rstrip("\n").partition("\t")
    try:
        rows.append((float(s), n))
    except ValueError:
        pass
total = int(sys.argv[2])
加 = sum(d for d, _ in rows)
大 = sorted((r for r in rows if r[0] >= 1.0), reverse=True)
print("\n\033[1m耗时账(秒)—— 只列 ≥ 1 秒的 %d 项,另外 %d 项都不到 1 秒\033[0m"
      % (len(大), len(rows) - len(大)))
for d, n in 大:
    print("  %7.1f  %s" % (d, n))
print("  " + "-" * 62)
print("  各项之和 %.0f 秒 · 整条门禁 %d 秒 · \033[1m归不到任何一项的 %.0f 秒\033[0m"
      % (加, total, total - 加))
print("  ⚠️ 这张表要这样读 —— 三种情形在「整轮用了多久」这一个数上长得一模一样,")
print("     而下一步完全不同(都是 2026-10-19 当天实际撞到的):")
print("       · 某一项单独变慢 ....................... 真回归 → 查那条检查的代码")
print("       · 全线等比变慢(每项都 ×1.4,没一项变快) 跑机慢 → **不用查代码**")
print("       · 归不到任何一项的那个数巨大 ........... 机器停了 / I/O 卡顿 → 不是哪条检查")
print("     健康值:本机空档约 11 秒、CI 上 5 秒(建库那张表 0 秒)。见过的两次异常:")
print("     一次 215 秒的 I/O 停顿(被按项摊掉,看着像某一步慢了 16 倍,两个会话都去查了")
print("     一个根本没变过的脚本);一次 8599 秒 —— **电脑睡了**,整轮 10009 秒。")' \
    "$CHK_TIMES" "$CHK_TOTAL" || true
else
  # ⚠️ **这本账自己坏了也要出声。** 静默跳过的话,下次要回答「哪条慢」时
  #    只会发现表不见了,而那和「门禁本来就没跑几项」长得一模一样。
  printf "\n⚠️ 耗时账是空的 —— 记账那一步自己坏了(不影响红绿判定,但下次查「哪条慢」没得查)\n"
fi

printf "\n%s\n" "────────────────────────────────────────"
if [ $FAIL -eq 0 ]; then printf "\033[32m✅ 全部检查通过\033[0m\n"
else
  printf "\033[31m❌ 判定不过 %d 条 · 崩了 %d 条\033[0m\n" "$BAD" "$CRASH"
  [ "$CRASH" -gt 0 ] && printf "   \033[31m崩了的那几条**一条都没验过**\033[0m —— 和「验了不合格」不是一回事,先修崩的\n"
  printf "   ⚠️ **判绿看退出码,别数输出里的 ❌** —— 崩溃 / 超时 / 没跑到底,这三种都不打印那个字\n"
fi
exit $FAIL
