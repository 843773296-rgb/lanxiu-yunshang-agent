#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成《待办清单.md》—— **从 `intent/` 和库里现算,不手写。**

业务要一份「还有哪些没做」的文本。手写一份的下场这个项目见过:
`HANDOFF.md` 里那条「22 个形制没录」**早已清零,却在文档里挂了很久**,
而下一个人会照着去重做。

所以这份清单:

  **条目**   从 `intent/*.md` 读 —— 那是「这件事本身是什么」的唯一来源
  **数字**   从库里 / 检查里**现算** —— 欠多少条、还剩几个,一律不写死
  **顺序**   按「谁能动」分组:**要业务拍板的** / **等外部数据的** / **我能做的**

> 手写的清单会漂,而漂了不报错 —— 它只是安静地把一件做完的事留在上面。
"""
import sys as _sys
import datetime
import io, glob, os, re, sqlite3, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "待办清单.md")


def _库路径():
    """11-30 库路径单源第 31 批:库地址走 backend/dbpath(LANXIU_DB 优先;不设时仍是真库)。
    backend 追加在 sys.path 末尾,不盖住本目录的同名模块。"""
    try:
        import dbpath
    except ImportError:
        sys.path.append(os.path.join(ROOT, "backend"))
        import dbpath
    return dbpath.路径()


def _db():
    c = sqlite3.connect(_库路径())
    c.row_factory = sqlite3.Row
    return c


def 现算():
    """每一条待办**现在**的数 —— 键是 intent 的文件名。"""
    d, c = {}, _db()
    try:
        # 数的是登记行数(裁片**种类**数),不是要裁几块 —— 一片 qty=2 在表里也只有一行
        n = c.execute("SELECT COUNT(*) FROM pattern_piece WHERE ratio IS NOT NULL").fetchone()[0]
        # 数的是登记行数(裁片**种类**数),不是要裁几块 —— 一片 qty=2 在表里也只有一行
        k = c.execute("SELECT COUNT(*) FROM pattern_piece WHERE ratio_src='行业规范'").fetchone()[0]
        # 数的是登记行数(裁片**种类**数),不是要裁几块
        k2 = c.execute("SELECT COUNT(*) FROM pattern_piece WHERE ratio_src='版师'").fetchone()[0]
        d["piece-ratio-review"] = (f"**{k}/{n}** 片到「行业规范」档(规则对过行业面积法、数没核过),"
                                   f"{k2} 片版师核过")
    except Exception: pass
    try:
        sys.path.insert(0, os.path.join(ROOT, "knowledge"))
        import source as S
        欠 = sum(1 for r in c.execute("SELECT src_type,src_name,src_url FROM craft")
                 if not S.溯源(r["src_type"], r["src_name"], r["src_url"])[0])
        总 = c.execute("SELECT COUNT(*) FROM craft").fetchone()[0]
        d["knowledge-source-debt"] = f"还欠 **{欠}/{总}** 条(首次扫出 46,已还到这个数)"
    except Exception: pass
    try:
        童 = c.execute("SELECT COUNT(DISTINCT pattern) FROM size_spec WHERE caveat LIKE '%身高码%'").fetchone()[0]
        无幅 = c.execute("SELECT COUNT(*) FROM material WHERE width_cm IS NULL AND cat IN ('里料','衬料')").fetchone()[0]
        特体 = c.execute("SELECT COUNT(DISTINCT wearer_id) FROM body_feature").fetchone()[0]
        d["pattern-knowledge-gaps"] = (f"童装档差 **{童}** 个版型等着重推;"
                                       f"里料/衬料 **{无幅}** 种没门幅;"
                                       f"**{特体}** 位着装人有体型特征而无修版量")
    except Exception: pass
    try:
        九 = 0
        for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if any(x[1] == "advisor" for x in c.execute(f"PRAGMA table_info({t})")): 九 += 1
        d["advisor-columns"] = f"**{九}** 张表的名字列还留着(引用已全部建好,删列要先改 38 个页面)"
    except Exception: pass
    try:
        sh = open(os.path.join(ROOT, "check.sh"), encoding="utf-8").read()
        脚本 = set(re.findall(r"run .*?([\w/]+\.py)", sh))
        无 = sum(1 for m in 脚本
                 if os.path.isfile(os.path.join(ROOT, m))
                 and "\n咬合 = [" not in open(os.path.join(ROOT, m), encoding="utf-8").read())
        d["judge-audit"] = f"**{无}/{len(脚本)}** 个检查脚本还没写咬合记录"
    except Exception: pass
    c.close()
    return d


def 读(p):
    t = open(p, encoding="utf-8").read()
    题 = re.search(r"^#\s+(.+)$", t, re.M)
    缺段 = []

    def 取(k):
        # ⚠️ **冒号可有可无。** 2026-10-06 栽过:30 份 intent 写
        # `- **要解决什么**:`,而 `opportunity-and-call-notes.md` 那份三个段标题
        # **都没写冒号** —— 于是这个正则一条都匹配不上,`取()` 返回空串,
        # 下面 `if x["要解决"]` 为假,**整节正文被静默跳过**。
        # > 一条「正文被跳过」的待办,和一条「正文本来就没写」的,
        # > **在生成出来的清单上长得一模一样** —— 而生成器没有报错的理由:
        # > 它拿到了空串,而空串是合法的。
        # 那条待办有 344 行、记着四步都做完了,而清单上只剩一行标题。
        m = re.search(rf"- \*\*{k}\*\*[::]?\s*(.+?)(?=\n- \*\*|\Z)", t, re.S)
        if not m:
            缺段.append(k)
            return ""
        # ⚠️ **要把 intent 里的缩进剥掉。**
        # intent 文件里那几段是挂在 `- **要解决什么**:` 下面的,每行缩进两格;
        # 原样搬进新文档,markdown 会**把它们渲染成代码块** ——
        # 表格不成表格、加粗不加粗。生成的文档不是复制粘贴,**是重排版**。
        行 = m.group(1).split("\n")
        出 = [行[0].strip()]
        for x in 行[1:]:
            y = x[2:] if x.startswith("  ") else x
            出.append(y.rstrip())
        return "\n".join(出).strip()
    状 = re.search(r"\*\*状态\*\*[::]\s*`?([^`\n((]+)`?", t)
    # ⚠️ **先取,再检查** —— `缺段` 是在 `取()` 里填的。
    # 2026-10-06 第一版把 `if 缺段` 写在 `return` 之前、而 `取()` 在
    # return 那一行才执行 —— 于是**检查跑在填充之前,缺段永远是空的**。
    # 咬合当场抓到(改坏一个段标题,它一声不响)。
    # > 一处「检查写在了调用之前」的代码,和一处写对了的,
    # > **在那次正常生成上长得一模一样** —— 两边都不喊。
    三段 = {k: 取(k) for k in ("要解决什么", "明确不做什么", "怎么算做完")}
    # ⚠️ **读不到正文要喊出来,不许静默跳过。**
    # 「这一节本来就没写」和「我没解析出来」是两件事,而它们都表现为空白。
    if 缺段:
        print(f"  ⚠️ {os.path.basename(p)}:读不到 {缺段} 这几段 —— "
              f"**清单上那一节会只剩标题**。段标题要写成 "
              f"`- **要解决什么**`(冒号可省)", file=_sys.stderr)
    return dict(name=os.path.basename(p)[:-3],
                题=(题.group(1) if 题 else os.path.basename(p)),
                状态=(状.group(1).strip() if 状 else "(没写)"),
                要解决=三段["要解决什么"], 不做=三段["明确不做什么"],
                做完=三段["怎么算做完"])


分组 = {
    "等人的活": ("① 要人做的 —— 我做不了,或不该替你做",
                "这几件**不是技术待办**。有的要业务拍板,有的要外部资料,"
                "有的是某个岗位本身的活。**替它猜出来的东西会一直被当成真的用。**"),
    "进行中":   ("② 我能接着做的", "有明确的完成判据,而且判据已经有检查盯着。"),
    "做完了":   ("③ 已经做完的(留档,别重做)",
                "**写在这儿是因为「做完了却还挂着」真的发生过**:"
                "「22 个形制没录」那条在交接文档里挂了很久,而它早已清零。"),
    "已否决":   ("④ 拍过板的「不做」", "**「还没做」和「决定不做」在代码里长得一模一样**,所以分开列。"),
}


def main():
    live = 现算()
    items = [读(p) for p in sorted(glob.glob(os.path.join(ROOT, "intent", "*.md")))
             if not p.endswith("README.md")]
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True).stdout.strip()
    L = [f"# 待办清单",
         "",
         f"> **这份文件是生成的,不要手改** —— `python3 tools/make_todo.py`。",
         f"> 条目来自 `intent/`,数字**从库里现算**。",
         f"> 生成于 {datetime.datetime.now():%Y-%m-%d %H:%M} · 代码 `{head}`",  # 真实时钟:写的是 md 的生成时间,不进库
         "",
         "手写的清单会漂,而漂了不报错 —— 它只是安静地把一件做完的事留在上面。",
         "这个项目为这件事栽过:「22 个形制没录」在交接文档里挂了很久,**而它早已清零**。",
         ""]
    for 状, (标题, 说明) in 分组.items():
        这组 = [x for x in items if x["状态"] == 状]
        if not 这组: continue
        L += ["---", "", f"## {标题}", "", 说明, ""]
        for x in 这组:
            L += [f"### {x['题']}", ""]
            if x["name"] in live:
                L += [f"**现在的数**:{live[x['name']]}", ""]
            if x["要解决"]: L += ["**要解决什么**", "", x["要解决"], ""]
            if x["不做"]:   L += ["**明确不做什么**", "", x["不做"], ""]
            if x["做完"]:   L += ["**怎么算做完**", "", x["做完"], ""]
    L += ["---", "",
          f"共 {len(items)} 条。每一条的完整来龙去脉在 `intent/<名字>.md`,",
          "而「现在停在哪」在 `HANDOFF.md` —— **前者不该变,后者随时在变**。"]
    # ⚠️ **内容没变就不写文件**(2026-10-15)。
    #
    # `tools/intent_check.py` 的第 ⑤ 条会**真的跑这个脚本**来比对,
    # 而它比的是**剥掉时间戳之后**的内容。于是每跑一轮全量,
    # 哪怕一个字没变,这个文件也会被盖上一个新时间戳 + 新提交号 ——
    # 两个并行会话各跑一次,`git pull` 就撞一次,而**撞的内容永远是那一行**。
    # > 一条「检查」和一条「顺手改了文件的检查」,**在绿勾上长得一模一样** ——
    # > 而后者会让两个检出每次都冲突。
    #
    # 📌 保证一点没少:内容真变了照旧写(带新时间戳),`intent_check` 照旧
    #    发现过期并提示「记得一起提交」。省掉的只有「没变也盖一遍时间戳」。
    新文 = "\n".join(L) + "\n"
    import re as _re
    _剥 = lambda t: _re.sub(r"> 生成于 .*\n", "", t)
    try:
        旧文 = io.open(OUT, encoding="utf-8").read()
    except OSError:
        旧文 = None
    if 旧文 is not None and _剥(旧文) == _剥(新文):
        return                      # 只有时间戳会变 —— 不碰它
    open(OUT, "w", encoding="utf-8").write(新文)
    print(f"生成 {OUT}:{len(items)} 条")
    for 状, (标题, _) in 分组.items():
        n = sum(1 for x in items if x["状态"] == 状)
        if n: print(f"   {标题.split('——')[0].strip():28} {n} 条")


if __name__ == "__main__":
    main()
