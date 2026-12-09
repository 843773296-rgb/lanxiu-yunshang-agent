#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""门禁台账 —— **每一轮推送门禁自动记一行:几点起、多久、过没过、红在哪。**

## 为什么

2026-12-09 做检查体系体检时想回答三个问题:上线一次平均要跑几轮?哪条检查老出假红?
一轮到底多久?—— **一个都答不出数**。每一轮红在哪只散在交接文件的句子里,
日志放在临时目录,机器一重启就没了(12-07 那轮红因至今不知道)。

> 一条「老出假红的检查」和一条「偶尔拦住真问题的检查」,**在没有台账的时候长得一模一样** ——
> 都只是某个人记得「它好像红过」。

## 记什么(一轮一行,追加写,不改旧行)

    起 / 止 / 秒数 · 退出码 · 提交 · 检出 · 参数 · 停在哪一步 · 跑到的检查项数 · 红的每一条(标题 + 哪一类)

⚠️ **四种「没过」分开记**,因为下一步完全不同:

    判定不过    这条检查验了,不合格            → 看它说的是什么
    崩了        这条检查**没验过**              → 先修崩的
    超时        这条检查**没验过**,而且可能是机器忙 → 先看负载,别先改代码
    没到门禁    停在 rebase / 扫密钥 / 咬合重放   → 门禁里的检查一条都没跑,**不是全过**

## 怎么用

    python3 tools/gate_ledger.py            # 自测(默认;不读真台账、不写真台账)
    python3 tools/gate_ledger.py --看       # 最近 20 轮 + 红得最多的检查
    python3 tools/gate_ledger.py --看 50

`--记` 只由 `tools/ship.sh` 调,人不用手敲。台账在本检出的 `.feynman/gate-ledger.jsonl`(不进版本库);
`--看` 会把同一个仓库其它检出的台账一起读进来(只读)。

⚠️ **记账失败不许影响红绿**:`ship.sh` 里它排在取完退出码之后,自己失败只印一句提醒。
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
账 = os.path.join(ROOT, ".feynman", "gate-ledger.jsonl")
推送脚本 = os.path.join(HERE, "ship.sh")

G, R, Y, D = "\033[32m", "\033[31m", "\033[33m", "\033[0m"

_颜色 = re.compile(r"\x1b\[[0-9;]*m")

# `check.sh` 的 `run` 在每条没过的检查后面印的那一行:两个空格 + **红色转义** + ✗ + 三种说法之一。
# ⚠️ 对着**没去色的原文**比:检查自己的输出也被 `run` 缩进两格,原文顶格印一句不带颜色的
#    「✗ 失败」到这里就是「两格 + ✗ 失败」—— 去了色再比,它和门禁印的那一行一模一样。
_红 = r"^  \x1b\[31m✗ "
_没过 = [
    (re.compile(_红 + r"失败\x1b\[0m\s*$"), "判定不过"),
    (re.compile(_红 + r"崩了"), "崩了"),
    (re.compile(_红 + r"超过 \d+ 秒没跑完"), "超时"),
]

# `pre_push.sh` 每一步失败时印的那句话 → 停在哪一步。
_步骤 = [
    ("fetch 失败", "拉远端"),
    ("HEAD 还没包含 origin/main", "没 rebase"),
    ("密钥扫描 rc=", "扫密钥"),
    ("咬合重放 rc=", "咬合重放"),
    ("门禁 rc=", "全量门禁"),
    ("第二次 fetch 失败", "推前再拉"),
    ("门禁期间 main 动了", "推前发现主干动了"),
    ("push rc=", "推送"),
]


# ── 解析:纯函数 ─────────────────────────────────────────────────────
def 解析(文本):
    """从一轮的输出里读出:跑到了几条检查、红了哪几条(各是哪一类)、停在哪一步。"""
    标题, 项数, 红 = None, 0, []
    停在 = None
    for 行 in 文本.splitlines():
        净 = _颜色.sub("", 行).rstrip("\r")
        if 净.startswith("▸ "):
            标题 = 净[2:].strip()
            项数 += 1
            continue
        for 式, 类 in _没过:
            if 式.match(行.rstrip("\r")):
                红.append({"标题": 标题 if 标题 else "(没认出是哪一条)", "类": 类})
                break
        if "❌" in 净:
            for 话, 步 in _步骤:
                if 话 in 净:
                    停在 = 步
    return {"检查项数": 项数, "红": 红, "停在": 停在}


def 成一行(文本, 起, 止, 退出码, 提交="", 检出="", 参数=""):
    读 = 解析(文本)
    if 退出码 == 0:
        结果 = "过"
    elif 读["停在"] is None:
        # 退出码非零,却没认出停在哪一步 —— **照实说不知道**,不许猜成「全量门禁」
        结果, 读["停在"] = "没过", "不知道"
    else:
        结果 = "没过"
    return {
        "起": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(起)),
        "止": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(止)),
        "秒": int(止 - 起),
        "退出码": 退出码,
        "结果": 结果,
        "停在": 读["停在"],
        "检查项数": 读["检查项数"],
        "红": 读["红"],
        "提交": 提交,
        "检出": 检出,
        "参数": 参数,
    }


def 追加(行, 路径=None):
    路径 = 路径 or 账
    os.makedirs(os.path.dirname(路径), exist_ok=True)
    with open(路径, "a", encoding="utf-8") as f:
        f.write(json.dumps(行, ensure_ascii=False) + "\n")


def 读账(路径):
    """(行, 读不了的行数)。读不了的行**数出来**,不静默丢。"""
    行们, 坏 = [], 0
    if not os.path.exists(路径):
        return 行们, 坏
    with open(路径, encoding="utf-8") as f:
        for l in f:
            if not l.strip():
                continue
            try:
                行们.append(json.loads(l))
            except ValueError:
                坏 += 1
    return 行们, 坏


def 汇总(行们):
    """轮数、过的轮数、每条检查红过几次(分类)。"""
    红账 = {}
    for r in 行们:
        for x in r.get("红", []):
            k = (x.get("标题", ""), x.get("类", ""))
            红账[k] = 红账.get(k, 0) + 1
    return {
        "轮数": len(行们),
        "过": sum(1 for r in 行们 if r.get("结果") == "过"),
        "红账": sorted(红账.items(), key=lambda kv: (-kv[1], kv[0])),
    }


# ── 入口 ────────────────────────────────────────────────────────────
def _git(*a):
    try:
        return subprocess.run(["git", "-c", "core.quotepath=false", *a], cwd=ROOT,
                              capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:
        return ""


def _各检出的账():
    路 = [账]
    for l in _git("worktree", "list", "--porcelain").splitlines():
        if l.startswith("worktree "):
            p = os.path.join(l[9:], ".feynman", "gate-ledger.jsonl")
            if p not in 路:
                路.append(p)
    return 路


def 记(argv):
    def 取(名, 默认=""):
        return argv[argv.index(名) + 1] if 名 in argv and argv.index(名) + 1 < len(argv) else 默认
    日志 = 取("--日志")
    try:
        with open(日志, encoding="utf-8", errors="replace") as f:
            文本 = f.read()
    except OSError as e:
        print(f"  {Y}⚠️ 台账:读不到这一轮的输出({e})—— 照样记一行,红在哪记成不知道{D}")
        文本 = ""
    行 = 成一行(文本, float(取("--起", "0")), float(取("--止", "0")), int(取("--rc", "1")),
               提交=_git("rev-parse", "--short", "HEAD"), 检出=os.path.basename(ROOT),
               参数=取("--参数"))
    追加(行)
    红 = "、".join(f"{x['标题'][:24]}…({x['类']})" for x in 行["红"][:3]) or "无"
    更多 = f",另有 {len(行['红']) - 3} 条" if len(行["红"]) > 3 else ""
    print(f"  📒 台账记了一行:{行['结果']} · {行['秒'] // 60} 分钟 · 跑到 {行['检查项数']} 条检查 · "
          f"停在 {行['停在'] or '—'} · 红:{红}{更多}")
    return 0


def 看(n):
    全, 坏 = [], 0
    有 = 0
    for p in _各检出的账():
        行们, b = 读账(p)
        有 += 1 if 行们 else 0
        全 += 行们
        坏 += b
    if not 全:
        print("  台账还是空的 —— 还没有哪一轮 ship 记过(**不是「没红过」**)")
        return 0
    全.sort(key=lambda r: r.get("起", ""))
    近 = 全[-n:]
    print(f"  共 {len(全)} 轮(来自 {有} 个检出),下面是最近 {len(近)} 轮" +
          (f";另有 {坏} 行读不了" if 坏 else ""))
    for r in 近:
        红 = ";".join(f"{x['标题'][:30]}({x['类']})" for x in r.get("红", [])[:2])
        多 = f" 等 {len(r['红'])} 条" if len(r.get("红", [])) > 2 else ""
        色 = G if r.get("结果") == "过" else R
        print(f"  {r.get('起', '')[:16]} · {r.get('秒', 0) // 60:>3} 分 · {色}{r.get('结果')}{D}"
              f" · {r.get('检出', '')} {r.get('提交', '')}"
              + (f" · 停在 {r['停在']}" if r.get("停在") else "") + (f" · {红}{多}" if 红 else ""))
    总 = 汇总(全)
    print(f"\n  {总['轮数']} 轮里过了 {总['过']} 轮。红得最多的检查:")
    for (标题, 类), 次 in 总["红账"][:10]:
        print(f"    {次:>3} 次 · {类} · {标题[:70]}")
    if len(总["红账"]) > 10:
        print(f"    …… 另有 {len(总['红账']) - 10} 条")
    if not 总["红账"]:
        print("    (没有一条检查红过)")
    return 0


# ── 自测 ────────────────────────────────────────────────────────────
咬合 = [
    ("把「崩了」那一类并进「判定不过」(没验过的检查被记成验了不合格)",
     "四种没过各记各的类"),
    ("ship.sh 的 跑并留底 改成取管道最后一段的退出码(tee 永远 0,红的一轮被记成过、还会推上去)",
     "留底不吃退出码"),
    ("把 ship.sh 里记台账那一行去掉(台账永远是空的,而空台账读着像没红过)",
     "ship 真的在记账"),
]

_样 = """\
推送前链 · 2026-12-09 11:10:00

\033[1m▸ 第一条 · 好的\033[0m
  ✅ 3 条全过

\033[1m▸ 第二条 · 验了不合格\033[0m
  ❌ 某条判据
  \033[31m✗ 失败\033[0m

\033[1m▸ 第三条 · 崩的\033[0m
  Traceback (most recent call last):
  \033[31m✗ 崩了(这条检查没验过)\033[0m

\033[1m▸ 第四条 · 挂住的\033[0m
  \033[31m✗ 超过 600 秒没跑完,被掐了(这条检查没验过)\033[0m

\033[1m▸ 第五条 · 自己的输出里也有那个字\033[0m
  ✗ 失败
    ✗ 失败
  这一行是检查自己印的:✗ 失败
  ✅ 通过
\033[31m❌ 门禁 rc=1(锁脚本印的「被包的命令退出码」才是真相)\033[0m
"""


def _抽函数(源, 名):
    """把 ship.sh 里的 shell 函数原样抽出来(从 `名() {` 到顶格的 `}`)。"""
    m = re.search(r"^" + re.escape(名) + r"\(\) \{\n.*?^\}\n", 源, re.S | re.M)
    return m.group(0) if m else None


def 自测():
    条 = []

    def ck(好, 话, 细=""):
        条.append(bool(好))
        print(f"  {G + '✅' + D if 好 else R + '❌' + D} {话}" + (f"\n      {细}" if 细 and not 好 else ""))

    读 = 解析(_样)
    类 = [x["类"] for x in 读["红"]]
    ck(类 == ["判定不过", "崩了", "超时"], "四种没过各记各的类(判定不过 / 崩了 / 超时,各一条,顺序对)", f"实得 {类}")
    ck([x["标题"][:3] for x in 读["红"]] == ["第二条", "第三条", "第四条"],
       "红的那一条记的是它自己的标题,不是上一条或下一条", f"实得 {[x['标题'] for x in 读['红']]}")
    ck(读["检查项数"] == 5, "跑到几条检查数得对(5 条)", f"实得 {读['检查项数']}")
    ck(len(读["红"]) == 3, "检查自己输出里的「✗ 失败」不算数(只认门禁印的那一行)", f"实得 {len(读['红'])} 条")
    ck(读["停在"] == "全量门禁", "停在哪一步认得出(全量门禁)", f"实得 {读['停在']}")

    重放 = 解析("\033[31m❌ 咬合重放 rc=1 —— 攻击死了一条,先修规格或判据\033[0m\n")
    行 = 成一行("\033[31m❌ 咬合重放 rc=1 —— 攻击死了一条\033[0m\n", 100, 400, 1)
    ck(重放["停在"] == "咬合重放" and 行["检查项数"] == 0 and 行["结果"] == "没过",
       "没到门禁那一步:记成「没过 · 停在咬合重放 · 跑到 0 条」,不是「没有红 = 过」", f"实得 {行}")
    谜 = 成一行("什么都没印\n", 0, 60, 3)
    ck(谜["结果"] == "没过" and 谜["停在"] == "不知道", "退出码非零却认不出停在哪:照实记「不知道」,不猜", f"实得 {谜}")
    好 = 成一行(_样.split("▸ 第二条")[0], 0, 2220, 0)
    ck(好["结果"] == "过" and 好["秒"] == 2220 and 好["红"] == [], "过的一轮:结果「过」、秒数对、红是空的", f"实得 {好}")

    # 追加 / 读回 / 汇总,在临时文件上真走一遍
    with tempfile.TemporaryDirectory() as T:
        p = os.path.join(T, "账.jsonl")
        追加(成一行(_样, 0, 60, 1), p)
        追加(成一行(_样, 100, 160, 1), p)
        追加(好, p)
        with open(p, "a", encoding="utf-8") as f:
            f.write("这一行不是 json\n")
        行们, 坏 = 读账(p)
        总 = 汇总(行们)
        ck(len(行们) == 3 and 坏 == 1, "台账追加写、读得回;读不了的行数出来(3 行 + 1 行坏的)", f"实得 {len(行们)} / {坏}")
        首 = 总["红账"][0] if 总["红账"] else None
        ck(总["轮数"] == 3 and 总["过"] == 1 and 首 and 首[1] == 2,
           "汇总:3 轮过 1 轮,同一条检查红两次数成 2", f"实得 {总['轮数']} / {总['过']} / {首}")

    # ship.sh 那一头:函数原样抽出来真跑,接线逐行看
    try:
        with open(推送脚本, encoding="utf-8") as f:
            源 = f.read()
    except OSError:
        源 = ""
    函 = _抽函数(源, "跑并留底")
    if not 函:
        ck(False, "留底不吃退出码(ship.sh 里的 跑并留底 原样抽出来真跑)", "ship.sh 里找不到这个函数")
    else:
        with tempfile.TemporaryDirectory() as T:
            底 = os.path.join(T, "底.txt")
            本 = 函 + f'\nSHIPLOG="{底}"\n跑并留底 sh -c "echo 印了一行; exit 7"\necho "得=$?"\n'
            出 = subprocess.run(["bash", "-c", 本], capture_output=True, text=True, timeout=30).stdout
            try:
                with open(底, encoding="utf-8") as f:
                    留 = f.read()
            except OSError:
                留 = ""
            ck("得=7" in 出 and "印了一行" in 出 and "印了一行" in 留,
               "留底不吃退出码(ship.sh 里的 跑并留底 原样抽出来真跑:命令退 7 就得 7,输出照印、也留了底)",
               f"输出 {出!r} · 留底 {留!r}")
    活 = [l.strip() for l in 源.splitlines() if l.strip() and not l.strip().startswith("#")]
    跑 = [l for l in 活 if l.startswith("跑并留底 ./tools/pre_push.sh")]
    ck(len(跑) == 1 and "rc=$?" in 跑[0],
       "ship 走的是 跑并留底 这条路,退出码当场取(同一行,中间不夹别的命令)", f"实得 {跑}")
    记行 = [l for l in 活 if "tools/gate_ledger.py --记" in l]
    ck(len(记行) == 1 and '--rc "$rc"' in 记行[0] and "--日志" in 记行[0],
       "ship 真的在记账(有一行未注释的调用,带着退出码和这一轮的输出)", f"实得 {记行}")
    后 = 源.split("tools/gate_ledger.py --记")[-1] if 记行 else ""
    ck(bool(记行) and "exit $rc" in 后, "记账排在取退出码之后,ship 最后退的仍是门禁那个数", "记账那一行后面没有 exit $rc")

    ok = all(条)
    print(f"\n  样本:自造 {len(条)} 条判据;真台账没读也没写")
    print((G + f"✅ 门禁台账自测 {len(条)} 条全过" + D) if ok else
          (R + f"❌ 门禁台账自测 {条.count(False)} 条不过 —— **台账会记错,或者记账会改变门禁的红绿**" + D))
    return 0 if ok else 1


def main():
    a = sys.argv[1:]
    if "--记" in a:
        return 记(a)
    if "--看" in a:
        i = a.index("--看")
        n = int(a[i + 1]) if i + 1 < len(a) and a[i + 1].isdigit() else 20
        return 看(n)
    return 自测()


if __name__ == "__main__":
    sys.exit(main())
