#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""门禁的临时文件落进本轮专用目录、退出时整个删掉(2026-12-04)。

逼出这条检查的那次翻车:约 40 个检查把库副本拷到 $TMPDIR 不清,9 天攒了约 110G,一轮推送红在「磁盘写满」。
治法在 check.sh 开头那一段(两行标记之间):建本轮目录 → 把 TMPDIR 指过去 → 退出时整个删。这里验三件:

  1. 真跑那一段(从 check.sh 里原样抠出来,不重写):子进程 mkdtemp 的目录落在本轮目录里;壳退出后本轮目录和里面的东西都没了
  2. check.sh 里后面每一条 EXIT trap 都还带着删本轮目录(bash 的 trap 是整条替换,后写的不带就等于没删)
  3. 那一段排在 check.sh 第一次用 mktemp 之前(排在后面的话,前面建的临时文件就落在外面)
  4. 在门禁里跑时:这个进程自己的临时目录就是本轮目录(不在门禁里单跑 → 这条没东西可验,照实说,不算验过)
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
起, 止 = "# >>> 本轮临时目录", "# <<< 本轮临时目录"

咬合 = [
    ("TMPDIR 不指到本轮目录", "子进程建的临时目录落在本轮目录里"),
    ("退出时不删本轮目录", "壳退出后,本轮目录和里面漏清的东西都没了"),
    ("后面那条 EXIT trap 不带本轮目录", "check.sh 里每一条 EXIT trap 都带着删本轮目录"),
]

过, 坏 = [], []


def ck(名, ok, 细=""):
    (过 if ok else 坏).append(名)
    print(f"  {'✅' if ok else '❌'} {名}{'  ' + str(细)[:300] if 细 and not ok else ''}")


def main():
    源 = open(os.path.join(ROOT, "check.sh"), encoding="utf-8").read()
    if 源.count(起) != 1 or 源.count(止) != 1:
        print(f"❌ check.sh 里找不到那一段的两行标记({起} / {止})—— 一条都没验")
        return 1
    a, b = 源.index(起), 源.index(止)
    段 = 源[a:b]

    print("▸ 真跑那一段")
    基 = tempfile.mkdtemp(prefix="gate-tmp-check-")
    try:
        尾 = '\npython3 -c "import tempfile; print(tempfile.mkdtemp(prefix=\'leak-\'))"\necho "RUN=$LANXIU_RUN_TMP"\n'
        r = subprocess.run(["/bin/bash", "-c", 段 + 尾], capture_output=True, text=True, env=dict(os.environ, TMPDIR=基), timeout=60)
        行 = r.stdout.strip().splitlines()
        漏 = 行[0] if 行 else ""
        本轮 = next((x[4:] for x in 行 if x.startswith("RUN=")), "")
        实 = os.path.realpath
        ck("子进程建的临时目录落在本轮目录里",
           bool(漏 and 本轮) and 实(漏).startswith(实(基) + os.sep + "lanxiu-gate-run.") and 实(os.path.dirname(漏)) == 实(本轮),
           (r.returncode, r.stdout[-200:], r.stderr[-200:]))
        ck("壳退出后,本轮目录和里面漏清的东西都没了", bool(漏 and 本轮) and not os.path.exists(漏) and not os.path.exists(本轮),
           (漏, 本轮, os.listdir(基)))
    finally:
        subprocess.run(["rm", "-rf", 基])

    print("▸ check.sh 的写法")
    后 = 源[b:]
    traps = [x for x in 后.splitlines() if re.match(r"\s*trap\s+.*\bEXIT\b", x)]
    ck(f"check.sh 里每一条 EXIT trap 都带着删本轮目录(那一段之后有 {len(traps)} 条)",
       all("$LANXIU_RUN_TMP" in x and "rm -rf" in x for x in traps), traps)
    前 = [x for x in 源[:a].splitlines() if "mktemp" in x and not x.lstrip().startswith("#")]
    ck("那一段排在 check.sh 第一次用 mktemp 之前", not 前, 前)

    print("▸ 在门禁里")
    本轮 = os.environ.get("LANXIU_RUN_TMP")
    if 本轮:
        ck("这个进程自己的临时目录就是本轮目录", os.path.realpath(tempfile.gettempdir()) == os.path.realpath(本轮),
           (tempfile.gettempdir(), 本轮))
    else:
        print("  ⏭  不在门禁里(单跑):「这个进程自己的临时目录就是本轮目录」没东西可验 —— 不算验过")

    if 坏:
        print(f"❌ 门禁临时目录:{len(坏)} 条不过(验了 {len(过) + len(坏)} 条)")
        return 1
    print(f"✅ 门禁的临时文件落进本轮专用目录、退出时整个删掉(验了 {len(过)} 条)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
