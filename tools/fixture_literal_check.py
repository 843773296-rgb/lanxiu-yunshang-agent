#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""夹具不写死对象 · 检查脚本里写死的编号 / 工号 / 日期,存量登记成欠账,只许少不许多(用户 2026-12-10 拍「编号、工号、日期都管」)

## 为什么要有这个
检查体系体检(2026-12-09)数出来:约 37 次门禁红里,最大的一类(10 次)是「夹具依赖共享库里的现成对象或某个日期」——
库一重建、时间一平移、数据一合并,检查就红在一条和改动无关的地方。CLAUDE.md 第 8 节早写着「夹具不许写死会漂的东西」,
而那句话只是约定,没有东西盯。这条把它变成棘轮:**现在有多少先认下来,新写的不许再加。**

## 查什么
扫 git 跟踪的检查脚本(文件名以 `_check.py` 结尾,不含管理后台和虚拟环境),用语法树取**字符串字面量**
(说明文字 docstring 不算、注释不算),数三类写死的东西:
  · 编号:客户 / 着装人 / 任务 / 商机这类「字母 + 四位以上数字」的号,和 19 位的长订单号
  · 工号:八位、以 6000 开头的员工号
  · 日期:形如 年-月-日 的四位年份日期
期望值是**登记的存量**(`tools/fixture_literal_debt.json`,每个文件每一类各一个数):哪个文件哪一类比登记的多就红;
少了就提示重新登记(`--登记`,只会往小里写)。没登记过的文件上限是 0。

## 明知的局限(用户选这个口径时已知)
「检查自己造出来的测试数据」和「拿去库里找现成对象」机器分不清,所以新检查自己造夹具也会被拦 ——
那种情况在那一行末尾写注释 `夹具自造`(带理由),这一行就不算;豁免了多少行每次都印出来,免得囤积没人看见。
"""
import ast
import io
import json
import os
import re
import subprocess
import sys
import tokenize

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
G, R, D, Y = "\033[32m", "\033[31m", "\033[0m", "\033[33m"
账本 = os.path.join(ROOT, "tools", "fixture_literal_debt.json")
本文件 = "tools/fixture_literal_check.py"      # 自测里要举例,自己不扫自己
豁免标 = "夹具自造"

类们 = {
    "编号": re.compile(r"(?<![A-Za-z0-9_])(?:(?:C|W|SC|OP|A)\d{4,}|64880\d{14})(?![A-Za-z0-9_])"),
    "工号": re.compile(r"(?<![0-9A-Za-z_])6000\d{4}(?![0-9])"),
    "日期": re.compile(r"(?<![0-9])20\d\d-\d\d-\d\d(?![0-9])"),
}


def _说明文字们(树):
    """模块 / 类 / 函数开头那段 docstring 的节点 id —— 那是给人读的说明,不是夹具。"""
    出 = set()
    for n in ast.walk(树):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body:
            头 = n.body[0]
            if isinstance(头, ast.Expr) and isinstance(头.value, ast.Constant) and isinstance(头.value.value, str):
                出.add(id(头.value))
    return 出


def _豁免行们(源码):
    出 = set()
    try:
        for t in tokenize.generate_tokens(io.StringIO(源码).readline):
            if t.type == tokenize.COMMENT and 豁免标 in t.string:
                出.add(t.start[0])
    except Exception:
        pass
    return 出


def 数(源码):
    """纯函数:一份源码 → ({类: [(行号, 命中的串)]}, 豁免掉几处)。解析不了的回 None(调用方单独报,不当成 0)。"""
    try:
        树 = ast.parse(源码)
    except SyntaxError:
        return None
    说明, 免行 = _说明文字们(树), _豁免行们(源码)
    出, 免 = {k: [] for k in 类们}, 0
    for n in ast.walk(树):
        if not (isinstance(n, ast.Constant) and isinstance(n.value, str)) or id(n) in 说明:
            continue
        for 类, 判 in 类们.items():
            for m in 判.finditer(n.value):
                if n.lineno in 免行 or getattr(n, "end_lineno", n.lineno) in 免行:
                    免 += 1
                else:
                    出[类].append((n.lineno, m.group(0)))
    return 出, 免


def 比(实际, 登记):
    """纯函数:实际 / 登记 = {文件: {类: 数}} → (超的 [(文件, 类, 登记数, 实际数)], 降的 [同形状])。没登记的文件当 0。"""
    超, 降 = [], []
    for f in sorted(set(实际) | set(登记)):
        for 类 in 类们:
            a, b = (实际.get(f) or {}).get(类, 0), (登记.get(f) or {}).get(类, 0)
            if a > b: 超.append((f, 类, b, a))
            elif a < b: 降.append((f, 类, b, a))
    return 超, 降


def 自测():
    bad = []
    好 = '"""说明里举个例子 C12345、2026-01-01、60000001 不算"""\nx = 1  # 注释里的 C99999 也不算\nname = "CSV2024"\n'
    r = 数(好)
    if r is None or any(r[0].values()) or r[1]:
        bad.append(f"说明文字 / 注释 / 不像编号的串不该算:{r}")
    坏 = 'a = "C12345"\nb = ["60000011", "SC7041"]\nq = "select * from ordr where id=\'6488012800001279984\' and created>\'2026-09-01\'"\n'
    r = 数(坏)
    if r is None or len(r[0]["编号"]) != 3 or len(r[0]["工号"]) != 1 or len(r[0]["日期"]) != 1 or r[0]["编号"][0][0] != 1:
        bad.append(f"三类都该数到、行号要落在那一行:{r}")
    免 = 'a = "C12345"  # 夹具自造:下面 INSERT 进副本的\nb = "C54321"\n'
    r = 数(免)
    if r is None or len(r[0]["编号"]) != 1 or r[1] != 1 or r[0]["编号"][0][0] != 2:
        bad.append(f"带豁免注释的那一行不算、别的行照算、豁免数要报:{r}")
    if 数("def (:\n") is not None:
        bad.append("解析不了要回 None,不能当成 0 处")
    超, 降 = 比({"a.py": {"编号": 2, "日期": 1}, "新.py": {"工号": 1}}, {"a.py": {"编号": 1, "日期": 3}, "走了.py": {"编号": 4}})
    if 超 != [("a.py", "编号", 1, 2), ("新.py", "工号", 0, 1)] or ("a.py", "日期", 3, 1) not in 降 or ("走了.py", "编号", 4, 0) not in 降:
        bad.append(f"超的 / 降的没分对(没登记的文件上限该是 0):{超} {降}")
    return bad


def 取样本():
    def 列(根):
        return subprocess.run(["git", "-c", "core.quotepath=false", "ls-files", "*_check.py"], cwd=根, capture_output=True, text=True)
    r = 列(ROOT)
    if r.returncode != 0 and os.environ.get("LANXIU_SRC_ROOT"):     # 咬合副本不带 .git:清单向原检出要,内容读副本里的
        r = 列(os.environ["LANXIU_SRC_ROOT"])
    出 = []
    for f in r.stdout.split("\n"):
        if not f or "/.venv/" in f or f.startswith("管理后台/") or f == 本文件:
            continue
        try:
            出.append((f, open(os.path.join(ROOT, f), encoding="utf-8").read()))
        except Exception:
            pass
    return 出


def 现算(样本):
    实际, 明细, 坏文件, 免 = {}, {}, [], 0
    for f, s in 样本:
        r = 数(s)
        if r is None:
            坏文件.append(f); continue
        免 += r[1]
        n = {k: len(v) for k, v in r[0].items() if v}
        if n:
            实际[f], 明细[f] = n, r[0]
    return 实际, 明细, 坏文件, 免


# ── 咬合记录(规格在 tools/bite_specs.json,bite_run 能重放)────────────────
咬合 = [
    ("给一条没写死编号的检查加一行写死的客户号", "比登记的欠账多"),
    ("把数说明文字那一步关掉(说明里举的例子也算进来)", "说明文字 / 注释 / 不像编号的串不该算"),
]


def main():
    print("夹具不写死对象 · 检查脚本里写死的编号 / 工号 / 日期(存量登记成欠账,只许少不许多)\n" + "=" * 72)
    bad = 自测()
    if bad:
        for b in bad: print(f"  {R}❌ {b}{D}")
        print(f"{R}❌ 自测没过,真跑不算数{D}"); return 1
    样本 = 取样本()
    实际, 明细, 坏文件, 免 = 现算(样本)
    if "--登记" in sys.argv:
        旧 = json.load(open(账本, encoding="utf-8")) if os.path.exists(账本) else None
        if 旧 is not None:
            超, _ = 比(实际, 旧)
            if 超:
                print(f"{R}❌ 有 {len(超)} 处比登记的多 —— `--登记` 只往小里写,不替新增的开口子;先把新增的改掉或加豁免注释{D}"); return 1
        json.dump(实际, open(账本, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)
        print(f"  已登记:{len(实际)} 个文件 → {os.path.relpath(账本, ROOT)}"); return 0
    合计 = {k: sum((v.get(k, 0) for v in 实际.values())) for k in 类们}
    print(f"  样本量:扫了 {len(样本)} 个检查脚本(来路:git ls-files);写死的 " + "、".join(f"{k} {合计[k]} 处" for k in 类们)
          + f",涉及 {len(实际)} 个文件;带「{豁免标}」注释豁免掉 {免} 处;自测过")
    if not 样本:
        print(f"{R}❌ 一个都没扫到 —— 不是「都对」,是没东西可验{D}"); return 1
    坏 = []
    if 坏文件:
        坏.append(f"有 {len(坏文件)} 个检查脚本解析不了(没数,不是 0 处):{'、'.join(坏文件[:5])}")
    if not os.path.exists(账本):
        print(f"{R}❌ 欠账账本不在({os.path.relpath(账本, ROOT)})—— 没有登记就没有东西可比,不是通过{D}"); return 1
    登记 = json.load(open(账本, encoding="utf-8"))
    超, 降 = 比(实际, 登记)
    if 超:
        坏.append(f"写死的编号 / 工号 / 日期比登记的欠账多:{len(超)} 处文件·类别超了 —— 夹具请现查现造(从库里按条件取一条,或自己插一条),"
                  f"确实是自己造的测试数据就在那一行末尾注释「{豁免标}:理由」")
        印 = 10
        for f, 类, b, a in 超[:印]:
            新 = [f"{i} 行 {s}" for i, s in 明细.get(f, {}).get(类, [])][-max(a - b, 1):]
            print(f"       · {f} · {类}:登记 {b} → 现在 {a}(靠后的:{';'.join(新[:4])})")
        if len(超) > 印: print(f"       …… 上面只印了 {印} 处,**一共 {len(超)} 处**")
    最多 = sorted(((sum(v.values()), f) for f, v in 实际.items()), reverse=True)[:5]
    print("  写得最多的:" + "、".join(f"{f}({n})" for n, f in 最多))
    print(f"  {'❌' if 超 else '✅'} 比登记多的:{len(超)} 处;比登记少的:{len(降)} 处")
    if 降 and not 超:
        print(f"{Y}  ℹ️ 有 {len(降)} 处已经比登记的少了 —— 跑 `python3 {本文件} --登记` 把账本改小(不改的话,下次有人加回来也不会红){D}")
    for x in 坏: print(f"{R}❌ {x}{D}")
    print(f"{G}✅ 夹具没有新增写死的对象{D}" if not 坏 else "")
    return 1 if 坏 else 0


if __name__ == "__main__":
    sys.exit(main())
