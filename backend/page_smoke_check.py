#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读入口冒烟 —— **每个 GET 能走到的页面函数,都拿真数据真跑一遍。**

## 为什么要有这个

`route_check.py` 已经静态查过「路由指向的 handler 真的存在」。
2026-09-17 一天之内,同一类洞在**六个地方**露出来:

    measure_of / customer_detail   读了已删的 measured_by 列        → KeyError
    aftersale_detail               SQL 里点名已删的 advisor 列      → no such column
    maintain_detail                同上
    appt_detail                    SQL 用 a.*,取值时才炸           → KeyError
    export_csv("customers")        SQL 里点名已删的 advisor 列      → no such column
    export_csv("oplog")            按的是早就不存在的老 schema       → no such column

**六处全绿地躺在门禁里**:99 步 + CI 全绿,没有一条检查发现。

> **「handler 存在」和「handler 跑得起来」是两件事。**
> 静态检查看得见前者,看不见后者 —— 而它们在代码里长得一模一样。

最后那条尤其说明问题:`oplog` 导出按的是一个**早就不存在的 schema**,
也就是说**它从上线起就没被跑过一次**。没有人会发现,直到有人真去点那个按钮。

## 只碰读的

冒烟只调 `do_GET` 能走到的函数。**写接口一律不碰** —— 一个会往库里写东西的
冒烟检查,跑一次脏一次,而脏了之后别的检查会红,红的原因却和真问题无关。
`export_csv` 是特例:它带 `actor` 参数看着像会记日志,实测**库里一行没变**,
所以放进来了 —— **实测,不是看着像。**

## 判据

对每个入口:拿库里**真实存在**的参数调它,要求

  1. 不抛异常;
  2. 返回的不是 `{"error": ...}` —— 拿真参数还报「不存在」,说明查法和存法对不上;
  3. 返回的不是空的。

## 那张对照表是手写的,所以它自己也要被查

`用例` 是手写的。手写的东西会漂:新加一个页面而没往表里加一行,
这道检查就**悄悄少验一个入口**,而它照样全绿 —— 正是今天这六个洞的处境。

所以第一条检查是「**`do_GET` 能走到的模块级函数,要么在用例表里,要么在豁免表里**」,
两张表都从源码现推,**把「漏了一行」从静默变成红的**。
"""
import ast, os, re, sqlite3, sys


def _还有(清单, n):
    """截断时交代还有几条 —— 截断的和完整的长得一模一样(tools/truncation_check.py)。"""
    清单 = list(清单)
    return f" ……还有 {len(清单) - n} 条(共 {len(清单)})" if len(清单) > n else ""

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import server  # noqa: E402

import sys as _sys_db; _sys_db.path.insert(0, HERE)
from dbpath import 路径 as _库路径   # 11-27 库路径单源第 19 批
DB = _库路径()
# 在库副本上跑(10-19 改):导出 / 写口都会记台账,原来全记进真库、挂在真员工名下
import check_copy; check_copy.用副本("pagesmoke-")

# 取一个真实参数:("SQL", 语句) 在跑的时候现查;别的照原样传。
def SQL(s): return ("SQL", s)

# 入口 → 一组参数。一个入口可以有多组(export_csv 四种导出各算一次)。
# 取一整行当 dict —— 身份参数要的是 {no,name,role,shop},不是单个值。
# **和 SQL 同一种形状**(二元组),解析也在同一处 —— 我第一版自造了一个类,
# 而取参那段只认二元组,于是三条用例全抛 AttributeError。
def SQL行(s): return ("SQL行", s)


def 带身份的handler():
    """给 `chat_order_detail` 用的假 handler —— 它的身份**从 cookie 取**。

    ⚠️ 这个入口和别的不一样:它不从参数拿身份,而是 `_me(handler)` 从
    Cookie 里的 token 换(整个权限体系的地基)。所以冒烟要给它一个真会话,
    **否则它会正确地返回「看不到」,而冒烟会把那当成失败**。
    > 一次「权限拦住了」和一次「页面炸了」,在那个非空返回上长得不一样,
    > 而**在「冒烟没过」这件事上长得一模一样** —— 所以身份要先备好。

    发的是**总部运营**的会话:冒烟要的是「这个入口跑得通」,
    而三档权限本身由 `backend/chat_order_check.py` 的 31 条专门验。
    """
    import datetime as _dt
    import auth as _auth
    运 = server.rows("SELECT no,name,role,shop FROM staff "
                     "WHERE role='总部运营' AND status='启用' LIMIT 1")
    if not 运:
        return None
    tok = "page-smoke-总部运营"
    with _auth._LOCK:
        _auth._SESS[tok] = dict(dict(运[0]), at=_dt.datetime.now())

    class _H:
        headers = {"cookie": f"lx_token={tok}"}
    return _H()


用例 = {
    # ── 详情页:参数是一个真实 id ───────────────────────────────────
    "task_detail":      [(SQL("SELECT id FROM task LIMIT 1"),)],
    "shop_detail":      [(SQL("SELECT code FROM shop LIMIT 1"),)],
    "product_detail":   [(SQL("SELECT spu FROM product LIMIT 1"),)],
    "activity_detail":  [(SQL("SELECT code FROM activity LIMIT 1"),)],
    "page_detail":      [(SQL("SELECT code FROM page LIMIT 1"),)],
    "aftersale_detail": [(SQL("SELECT id FROM aftersale LIMIT 1"),)],
    "maintain_detail":  [(SQL("SELECT id FROM maintain LIMIT 1"),)],
    # 这一个是整件事的由来:量体那一段读了一个已经删掉的列
    "customer_detail":  [(SQL("SELECT customer_id FROM measure_rec LIMIT 1"),)],
    "appt_detail":      [(SQL("SELECT id FROM appointment LIMIT 1"),)],
    "craft_doc":        [(SQL("SELECT id FROM ordr WHERE kind='定制品订单' LIMIT 1"),)],
    "rush_compare":     [(SQL("SELECT id FROM ordr WHERE kind='定制品订单' LIMIT 1"),), (SQL("SELECT id FROM ordr WHERE kind='定制品订单' LIMIT 1"), "2027-12-31")],   # 12-02 交期方案比较
    # 订单日志:**挑一张分批发的单**(两个包裹)—— 一单一个包裹的老单跑不到「多包裹」那条路
    "order_log_page":   [(SQL("SELECT order_id FROM pkg WHERE void_at IS NULL GROUP BY order_id "
                              "HAVING COUNT(*)>1 LIMIT 1"),),
                         (SQL("SELECT id FROM ordr WHERE kind='定制品订单' AND status='完成' LIMIT 1"),)],

    # ── 列表页与只读视图:空查询 = 用户刚打开那一页 ──────────────────
    "activity_list":    [({},)], "aftersale_list":  [({},)], "appt_list_q":   [({},)],
    "approval_list":    [({},)], "content_list":    [({},)], "customer_list": [({},)],
    "download_list":    [({},)], "guide_perf":      [({},)], "factory_feed_page": [({},)], "invite_list":   [({},)],
    # 自有工坊待报工(2026-09-25):入参是**身份**,不是单据号 —— 三种身份各跑一次,
    # 因为它的范围是跟身份走的(工匠只看自己名下、店长看本店、顾问压根报不了),
    # **只验一种身份等于没验隔离**。
    "自有工坊待报工": [
        (SQL行("SELECT no,name,role,shop FROM staff WHERE role='店长' AND status='启用' LIMIT 1"),),
        (SQL行("SELECT no,name,role,shop FROM staff WHERE role='工匠' AND status='启用' LIMIT 1"),),
        (SQL行("SELECT no,name,role,shop FROM staff WHERE role='顾问' AND status='启用' LIMIT 1"),)],
    "kb_search":        [({},)], "maintain_list":   [({},)], "measure_items": [({},)],
    "measure_tpls":     [({},)], "order_list":      [({},)], "page_list":     [({},)],
    "freight_zones":    [({},)],
    "product_list":     [({},)], "schedule_list":   [({},)], "shop_list":     [({},)],
    "staff_list":       [({},)], "stock_list":      [({},)], "stock_log_list":[({},)],
    "syscode_list":     [({},)], "task_list":       [({},)],
    "appt_list":        [()],    "approvals":       [()],    "category_tree": [()],
    "combo_matrix":     [()],    "lifecycle_page":  [()],    "op_logs":       [()],
    "scheme_list":      [()],    "workbench":       [()],

    # ── 导出:四种各跑一次。**少跑一种就少发现一个 bug** —— oplog 那条
    #    正是只有真跑到才会露出来的。外加一个不存在的 kind,验它不给空文件。
    "export_csv": [("customers", {}), ("orders", {}), ("workorders", {}), ("oplog", {}),
                   ("根本没有这种导出", {})],
    # ── 聊天里点开订单卡片的那条(2026-10-06 加)────────────────────
    # ⚠️ **它不该进豁免表** —— 豁免那张表的注释写着「每一条都要写清为什么,
    # 否则会变成懒得写用例就往里扔的垃圾桶」,而这一条**没有理由可写**:
    # 它是真的页面入口,而且是管权限的那种。
    # 身份从 cookie 取(`_me`),所以参数里要带一个真会话的 handler ——
    # 不带的话它会**正确地**返回「看不到」,而冒烟会把那当成失败。
    # 聊天里点开客户转移卡片的那条(2026-10-25 加):身份是**参数**(server 从会话换好再传进来),
    # 用总部运营 —— 它能看全部;范围本身由 approval_transfer_check 的 HTTP 层那几条专门验
    "approval_detail": [(SQL("SELECT id FROM approval ORDER BY applied_at DESC LIMIT 1"),
                         SQL行("SELECT no,name,role,shop FROM staff WHERE role='总部运营' AND status='启用' LIMIT 1"))],
    # 聊天里录音上传卡问进度那条(2026-11-03 加):参数顺序是 (身份, 录音号),返回 (dict, 状态码)。
    # 用总部运营(能看全部);「只看得到本店」由 call_upload_flow 那几条专门验
    "call_status": [(SQL行("SELECT no,name,role,shop FROM staff WHERE role='总部运营' AND status='启用' LIMIT 1"),
                     SQL("SELECT id FROM call_audio ORDER BY created DESC LIMIT 1"))],
    "chat_order_detail": [(SQL("SELECT id FROM ordr WHERE kind='定制品订单' LIMIT 1"),
                           ("带身份", None)),
                          # 标品单也跑一遍:定制那条路会走 `item_part_choice`,
                          # 标品不走 —— **两条路都要跑过**,
                          # 否则「标品单点开会炸」这件事要等顾问点下去才知道
                          (SQL("SELECT id FROM ordr WHERE kind='标品订单' LIMIT 1"),
                           ("带身份", None))],
}
# 按门店划范围(用户 10-23 拍;11-11 补齐):这些入口多了一个 `本店` 参数,带上它走的是另一条 SQL ——
# 只跑「跨店 / 不带」那一种,本店那条路拼错了也照样绿(11-11 当场撞上:工作台本店那条 JOIN 写反,崩)。
# 所以每个都再拿一家**真实存在的门店**跑一遍
_一家店 = SQL("SELECT shop FROM staff WHERE role='店长' AND status='启用' AND shop IS NOT NULL LIMIT 1")
for _fn, _参 in {
        "task_list": ({}, _一家店), "appt_list_q": ({}, _一家店), "staff_list": ({}, _一家店),
        "schedule_list": ({}, _一家店), "order_list": ({}, _一家店), "approval_list": ({}, _一家店),
        "aftersale_list": ({}, _一家店), "maintain_list": ({}, _一家店), "guide_perf": ({}, _一家店),
        "factory_feed_page": ({}, None, _一家店), "lifecycle_page": (None, _一家店),
        "appt_list": (_一家店,), "scheme_list": (_一家店,), "workbench": (_一家店,),
        "op_logs": (200, _一家店), "approvals": (None, _一家店)}.items():
    用例[_fn] = 用例[_fn] + [_参]
用例["export_csv"] = 用例["export_csv"] + [(k, {}, "冒烟", _一家店) for k in ("customers", "orders", "workorders", "oplog")]

# 豁免:不是页面入口,是工具函数。**每一条都要写清为什么**,
# 否则这张表会变成「懒得写用例就往里扔」的垃圾桶。
豁免 = {
    "_agent":   "取当前 agent 配置的小工具,不是页面",
    "_simple":  "列表页的公共实现,由上面那些 *_list 覆盖到",
    "填顾问名": "按工号填名字的工具,advisor_name_check 专门盯它",
    "_人头":    "数人头的 WHERE 片段(10-14 软合并:按人算),不是页面;工作台 / 门店 / 生命周期页的冒烟覆盖到它,merge_check 专门验口径",
    # 下面这几个 do_POST 也在用,不是「某个页面」——
    # 它们坏了会让**一大片**一起红,不需要单独冒烟。
    "rows":     "取数的底层函数,每个页面都在用",
    # 2026-10-24 进来的:`/api/customers` 那个分支要按**门店码**收范围,
    # 而算门店码得把**调用方那条连接**传给 `shop_key.门店条件()` ——
    # 不能让 shop_key 自己开连接:检查都是在库副本上跑的,
    # 自己开连接就会去读**真库**的 shop 表(CLAUDE.md §7 那条「检查切库前先 import 写口」同族)。
    "_conn":    "连库 + 注册世界时钟那两个 SQL 函数的底层工厂,不是页面;每个取数和写口都在用,它坏了会让一大片一起红",
    "_me":      "从会话取当前登录人",
    "_wtoday":  "取世界的今天(ISO 串),纯函数,不是页面;11-11 夜排班接口 /api/roster 用它定默认周 —— 排班读写在库副本上由 roster_write_check 真跑",
    "_要登录":  "判一个读接口要不要登录(点名清单),不是页面;customer_read_auth_check 逐个打 HTTP 层验它",
    "_u":       "解 URL 参数",
    "_eval":    "评测入口的取数,不是页面",
    "_truths":  "truth 表的读口,backend/selftest.py 专门盯它(不许经工具层暴露)",
    "研判回包": "研判演示回包去掉评测答案的纯函数(不取数),backend/agent_run_truth_check.py 专门盯它",
    # 按门店划范围(用户 10-23 拍;11-11 补齐)那一批的小工具:都不是页面,
    # 用上面「带 本店 再跑一遍」的那些用例覆盖到;范围对不对由 customer_read_auth_check 打 HTTP 层验
    "_店范围":  "从登录身份换门店范围(None = 跨店),不是页面",
    "_店片":    "按门店筛的 WHERE 片段,不是页面;各列表页带 本店 的冒烟覆盖到",
    "_是本店":  "单条记录是不是本店,详情页 403 用,不是页面",
    "_不是本店": "拼 403 的那句话,不是页面",
    "_actor_of": "从会话取当前登录人的名字(导出记台账用),不是页面",
}

咬合 = [
    ('从用例表里删掉 chat_order_detail(聊天点开订单那条从此不被冒烟,而检查照样绿)',
     'do_GET 走得到的函数,都在用例表或豁免表里'),
    ('把 measure_of 那处修复整个退回去(既不造 measured_by 字段,也不兜底)—— 这正是 2026-09-17 之前的样子',
     '每个只读入口都拿真数据跑得通'),
    ('从用例表里删掉 customer_detail 那一行(某个页面从此不被验,而检查照样绿)',
     'do_GET 走得到的函数,都在用例表或豁免表里'),
]

FAIL = []


def ck(name, ok, n, msg=""):
    print(f"  {'✅' if ok else '❌'} {name}(验了 {n} 个){'  ' + msg if msg else ''}")
    if not ok:
        FAIL.append(name)
    if n == 0:
        print("     ⚠️ 样本量 0 —— **这不叫通过,这叫没扫到东西**")
        FAIL.append(name + "(样本量 0)")


def do_get_里调的():
    """从源码现推 `do_GET` 里直接调用的模块级函数。

    **不手抄一份清单** —— 手抄件不会自己告诉你它旧了,而这道检查的全部意义
    就是「新加的入口不许悄悄漏掉」。带点的调用(`self.x()`)不算:
    属性要运行时才知道,静态判会误报。
    """
    tree = ast.parse(open(os.path.join(HERE, "server.py"), encoding="utf-8").read())
    定义 = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name == "do_GET":
            return sorted({x.func.id for x in ast.walk(n)
                           if isinstance(x, ast.Call) and isinstance(x.func, ast.Name)
                           and x.func.id in 定义})
    return []


def main():
    print("只读入口冒烟 · 拿真数据真跑一遍")
    print("=" * 96)

    # ── ① 对照表不许漏 ────────────────────────────────────────────────
    入口 = do_get_里调的()
    漏 = [f for f in 入口 if f not in 用例 and f not in 豁免]
    多 = [f for f in 用例 if f not in 入口]
    ck("do_GET 走得到的函数,都在用例表或豁免表里", not 漏 and not 多, len(入口),
       (f"漏了 {漏} " if 漏 else "") + (f"表里多出 {多}" if 多 else "") or
       "**漏一行不会报错,只会让某个入口从此不被验** —— 所以先查这个")

    # ── ② 每个都拿真数据跑一遍 ────────────────────────────────────────
    c = sqlite3.connect(DB)
    坏, 跑了 = [], 0
    for fn in sorted(用例):
        f = getattr(server, fn, None)
        if f is None:
            坏.append(f"{fn}:server 里没有这个函数"); continue
        for args in 用例[fn]:
            真参 = []
            缺 = False
            for a in args:
                if isinstance(a, tuple) and len(a) == 2 and a[0] == "带身份":
                    h = 带身份的handler()
                    if h is None:
                        坏.append(f"{fn}:库里没有在职的总部运营 —— "
                                 f"**拿不到身份不算通过**")
                        缺 = True; break
                    真参.append(h)
                elif isinstance(a, tuple) and len(a) == 2 and a[0] in ("SQL", "SQL行"):
                    cur = c.execute(a[1]); row = cur.fetchone()
                    if not row or row[0] is None:
                        坏.append(f"{fn}:库里取不到真参数(`{a[1]}`)—— **拿不到样本不算通过**")
                        缺 = True; break
                    # SQL行:**按游标的列名自己组 dict** —— 这个连接没开 row_factory,
                    # 取回来的是普通元组,`dict(row)` 会炸。
                    真参.append(dict(zip([d[0] for d in cur.description], row))
                                if a[0] == "SQL行" else row[0])
                else:
                    真参.append(a)
            if 缺:
                continue
            跑了 += 1
            标 = f"{fn}({', '.join(repr(x)[:16] for x in 真参)})"
            try:
                out = f(*真参)
            except Exception as e:
                坏.append(f"{标} 抛了 {type(e).__name__}: {e}"); continue
            # 返回 (dict, 状态码) 的入口:判的是那个 dict —— 不拆开的话,一个带 error 的元组照样「非空」、照样算通过
            if isinstance(out, tuple) and len(out) == 2 and isinstance(out[0], dict):
                out = out[0]
            if isinstance(out, dict) and out.get("error"):
                坏.append(f"{标} 拿真参数却返回 error:{out['error']}")
            elif not out:
                坏.append(f"{标} 返回空 —— 真实存在的参数不该查不到东西")
    c.close()

    ck("每个只读入口都拿真数据跑得通", not 坏, 跑了,
       ("；".join(坏[:3]) + _还有(坏, 3) if 坏 else
        "**页面炸了和页面空着,在静态检查眼里一模一样** —— 只有真跑一次分得开"))

    print("=" * 96)
    if FAIL:
        print(f"\033[31m❌ {len(FAIL)} 条没过:{FAIL}\033[0m")
        return 1
    print(f"\033[32m✅ {跑了} 次调用、{len(入口)} 个入口全部拿真数据跑通\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
