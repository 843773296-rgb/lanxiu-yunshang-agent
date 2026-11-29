#!/usr/bin/env python3
"""从 git 历史生成《项目日志》。

**为什么能这么生成:** 这个项目的提交信息本身就写了「为什么这么改」和「踩了什么坑」,
不是「fix bug」那种。所以日志不用另写一遍 —— 直接把提交信息组织起来就是。

> 反过来说这也是个约束:**提交信息写得敷衍,日志就是敷衍的。**
> 想要好日志,就得在提交的那一刻把话说清楚。

用法:
    python3 tools/make_log.py            # 生成 澜绣云裳agent-项目日志.md
    python3 tools/make_log.py --publish  # 生成并发飞书
"""
import os
import os, re, subprocess, sys, collections

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _库路径():
    """11-29 库路径单源第 30 批:库地址走 backend/dbpath(LANXIU_DB 优先;不设时仍是真库)。
    backend 追加在 sys.path 末尾,不盖住本目录的同名模块。"""
    try:
        import dbpath
    except ImportError:
        import sys as _s
        _s.path.append(os.path.join(ROOT, "backend"))
        import dbpath
    return dbpath.路径()

# ⚠️ 文件名**必须带项目名**。2026-09-27 发飞书时发现它一直叫「项目日志」——
# 而 `tools/feishu_publish.py` 的 `prune_same_name()` 会**按文件名清掉同名旧文档**,
# 那个飞书文件夹不止这一个项目在用。也就是说:哪天别的项目也有一份「项目日志」,
# 这边一发就把它**静默删掉**了 —— 没有报错,只是那份文档不在了。
# (这次没造成损失:发布输出里没有「已清理同名旧文档」,说明那个文件夹里原本没有同名的。)
OUT = os.path.join(ROOT, "澜绣云裳agent-项目日志.md")
SEP = "\x1e"      # 记录分隔符,用不可见字符,免得撞上正文里的符号


def git(*a):
    return subprocess.run(["git", "-C", ROOT, *a], capture_output=True,
                          text=True, check=True).stdout


def commits():
    raw = git("log", "--reverse", f"--pretty=format:%H{SEP}%ad{SEP}%s{SEP}%b{SEP}",
              "--date=format:%Y-%m-%d %H:%M")
    out = []
    for chunk in raw.split(SEP + "\n"):
        parts = chunk.strip().split(SEP)
        if len(parts) < 3: continue
        h, d, subj = parts[0].strip(), parts[1], parts[2]
        body = parts[3] if len(parts) > 3 else ""
        # 把归属行去掉,它们不是日志内容
        body = re.sub(r"^(Co-Authored-By|Claude-Session|🤖 Generated).*$", "",
                      body, flags=re.M).strip()
        out.append(dict(h=h[:7], date=d, subj=subj, body=body))
    return out


def stats():
    con = None
    db = _库路径()
    rows = {}
    if os.path.exists(db):
        import sqlite3
        c = sqlite3.connect(db)
        for label, sql in [("商品", "product"), ("SKU", "sku"), ("相容矩阵", "craft_combo"),
                           ("知识条目", "craft"), ("版型", "pattern"), ("推档尺码", "size_spec"),
                           ("物料", "material"), ("师傅", "artisan")]:
            try: rows[label] = c.execute(f"SELECT COUNT(*) FROM {sql}").fetchone()[0]
            except Exception: pass
    # 只数版本库登记的:原来 find 整个目录,把 .claude/worktrees 下每个工作副本、仓外搬回来的技能
    # 全算进去 —— 11-18 06:40 定时生成写成 5589,而真数 1177(此前的 4342 也早已虚高)。
    py = str(len(subprocess.run(["git", "-C", ROOT, "ls-files", "*.py"],
                                capture_output=True, text=True).stdout.split()))
    checks = subprocess.run(["bash", "-c", f"grep -c '^run ' {ROOT}/check.sh"],
                            capture_output=True, text=True).stdout.strip()
    rows["Python 文件"] = py
    rows["check.sh 检查项"] = checks
    return rows


def build():
    cs = commits()
    by_day = collections.OrderedDict()
    for c in cs: by_day.setdefault(c["date"][:10], []).append(c)
    st = stats()

    L = ["# 澜绣云裳智能体 · 项目日志", "",
         f"> 自动生成自 git 历史(共 {len(cs)} 次提交),最后更新 "
         f"{subprocess.run(['date','+%Y-%m-%d %H:%M'],capture_output=True,text=True).stdout.strip()}",
         "> 生成方式:`python3 tools/make_log.py`", "",
         "**这份日志能自动生成,是因为提交信息里写了「为什么这么改」和「踩了什么坑」,"
         "不是「fix bug」那种。** 反过来说也是个约束:提交信息写得敷衍,日志就是敷衍的。", "",
         "---", "", "## 当前规模", "", "| | |", "|---|---|"]
    for k, v in st.items(): L.append(f"| {k} | {v} |")
    L += ["", "---", "", "## 变更记录", ""]
    for day, items in by_day.items():
        L.append(f"### {day}  ·  {len(items)} 次提交")
        L.append("")
        for c in items:
            L.append(f"#### {c['subj']}")
            L.append(f"`{c['h']}` · {c['date'][11:]}")
            L.append("")
            if c["body"]:
                L.append(c["body"])
                L.append("")
        L.append("---")
        L.append("")
    return "\n".join(L)


# ── 手写区 ────────────────────────────────────────────────────────
# 这个文件是**全量重建**的。栽过一次:我用 `cat >>` 往里追加了一段
# 127 行的手写综述,下一次生成把它抹了 —— **而且抹得悄无声息**,
# 要不是有人问起「日志做了吗」,那段就永远没了。
#
# 根子在于:**生成的文件里不能有手写内容,除非生成器知道要保留它。**
# HANDOFF.md 那边早就写清了同一条(「自动区一律不许手写 —— 手写会漂」),
# 我在这边犯了它。
#
# 原来这里接一份手写综述(`with_notes`),读的文件名是 `澜绣云裳agent-项目日志-手记.md` ——
# **那个文件从来不存在**(根目录那份叫 `项目日志-手记.md`),所以手记一次也没进过日志,而且不报错。
# 2026-11-18 用户拍「不接,就归档」:那份 9 月的综述已搬进 docs/归档/,日志只由提交记录生成。
# 读不到的路径整段删掉,免得以后有人以为它在起作用。
# 教训还在:生成的文件里不许手写内容 —— 真要再加手写段,先让生成器认得它、再加一条检查盯着它真被读到了。


if __name__ == "__main__":
    md = build()
    open(OUT, "w", encoding="utf-8").write(md)
    print(f"写好 {OUT}  ({len(md.splitlines())} 行 / {len(md)} 字符)")
    if "--publish" in sys.argv:
        # ⚠️ 别写死某台机器的临时目录 —— 公开仓库里那是一段没人用得上的路径,
        #    而且它暴露了本机用户名。用环境变量,取不到就退回系统临时目录。
        import tempfile
        sp = os.environ.get("CLAUDE_SCRATCHPAD") or tempfile.gettempdir()
        os.makedirs(sp, exist_ok=True)
        dst = os.path.join(sp, "澜绣云裳agent-项目日志.md")
        open(dst, "w", encoding="utf-8").write(md)
        # 用本仓库自己的发布脚本(11-18 改):原来调的是另一个项目 ~/Desktop/chatgpt 里那份,
        # 它的登录缓存过期后每天 06:40 都卡在「等待授权超时」,而本仓库这份的登录一直有效。
        # 目标文件夹沿用原来那份的默认(通用文件夹),项目日志不是产品文档,不进产品文件夹。
        env = dict(os.environ)
        env.setdefault("FEISHU_FOLDER", "PJWWffc04lhlBJd7uYIcmWYWnde")
        subprocess.run(["python3", os.path.join(ROOT, "tools", "feishu_publish.py"), dst], env=env)
