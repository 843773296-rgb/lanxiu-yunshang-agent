#!/usr/bin/env python3
"""澜绣云裳管理后台 · 本地服务。数据全部来自 lanxiu.db,页面结构对齐 Figma 18 个页面。"""
import json, os, sqlite3, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, unquote
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "knowledge"))
import api as backend
import fsm, rules
import lifecycle as _lc     # 生命周期口径的唯一源头,页面不再自己抄一份
import stockalert as _sa     # 「快没了」件数线的唯一源头(业务 2026-09-22 定 ≤5),页面不再自己写一个数
import auth                     # 员工登录:**角色只从服务端会话取,不从请求体读**
import source as _src            # 来源档位的口径(README 那张表是唯一源头),页面不再自己抄一份
import internal_token as _内部令牌  # 内部口(8770 研判线程调的两个)只认本机令牌头,见 do_POST 入口身份闸




def _conn(path=None):
    """连库,并注册 `wnow()` / `wtoday()` 两个 SQL 函数(**世界时钟**)。

    ⚠️ 为什么用自定义 SQL 函数,而不是把时间当参数传进去:
    这个文件里有 **16 处**把时间写在 SQL 字符串里(`wnow()`)。
    改成绑定参数要动十几处参数元组,每一处都是一次出错机会;
    而注册一个同名函数只需把 SQL 里那个调用换掉,**参数元组一个都不用动**。

    ⚠️ 这一族 2026-09-26 查了一整天,而**这一处是第十个,也是最难扫到的一个**:
    并行会话从格式上认出来的 —— 那 49 条 `ordr.updated` 带**秒**(`%H:%M:%S`),
    而所有 `_now()` 都是 `%H:%M`,**带秒的只有 SQL 里的 `datetime('now')` 产生得出来**。
    我那条「模块的时间源不许是机器时钟」的判据扫的是 `def _now/...` 的函数体,
    **SQL 字符串里的时间函数它看不见** —— 这是那条判据的第二个盲区。
    """
    import sqlite3 as _s3, sys as _sy, os as _o
    _sy.path.insert(0, _o.path.dirname(_o.path.abspath(__file__)))
    import worldclock as _wc
    c = _s3.connect(path or DB)
    c.create_function("wnow", 0, lambda: _wc.当下().strftime("%Y-%m-%d %H:%M:%S"))
    c.create_function("wtoday", 0, lambda: _wc.今天().isoformat())
    return c

def _wnow():
    """**世界的当下**(格式化好的),不是机器的当下。

    ⚠️ 2026-09-26:`backend/worldclock_check.py` 扫出这个文件写了
    `customer.last_interact` / `ordr.cut_at` / `ordr.finished_at` ——
    这几列都会被 `tools/shift_world.py` 平移,而它们当时用的是机器时钟。
    后果:记录落在机器的今天、世界停在别的日子,然后每日平移把它**又往后挪一天**,
    **平移每跑一次多推一天,永远不会自愈**(booking.py 就是这么让门禁 C4 红的)。
    判据:那一列会不会被平移;会的话就必须用世界时钟写。
    """
    import worldclock
    return worldclock.当下()


def _wtoday():
    """世界的今天(ISO 字符串)。"""
    import worldclock
    return worldclock.今天().isoformat()

要登录的读 = (
    "/api/workbench", "/api/tasks", "/api/lifecycle", "/api/wearers", "/api/wearer-plan",
    "/api/fit-customers", "/api/schemes", "/api/oplog", "/api/appts2", "/api/appts", "/api/orders",
    "/api/aftersales", "/api/maintains", "/api/guide-perf", "/api/approvals", "/api/approval-list",
    "/api/schedule", "/api/staff", "/api/factory-feed",
    "/api/my-todo",       # 12-02 我的待办(复审 V3 · 5.5):汇总派给我的 / 轮到我岗位的事,带客户号和订单号
    "/api/time-log",      # 12-03 人工计时登记(复审 V3 · 5.2 基线):员工自己的计时记录,店长看本店
    "/api/roster",      # 店长排班(11-11 夜):员工排班表也是员工信息,不登录不给
    "/api/scheme-customers", "/api/scheme-wearers",   # 方案页搜客户 / 列着装人(复审第 4 节 B,10-23)
    # 研判队列(2026-10-25 补)。10-23 收那 26 个时**故意漏了它**,理由是运维平台服务端
    # 不带 cookie 来取队列、加闸会让自动研判悄悄坏掉。那个理由现在不成立:取队列改成
    # 直接调 `ops.队列载荷()`(同机同仓,`agentsite/app.py` 早就直接 import 它拿研判提示词)。
    # ⚠️ 它泄的东西和这份清单上其它接口**不是一种形状**:别的接口是字段里有客户姓名电话,
    # 它是 `ai_root_cause` —— **模型写的研判根因**,「同一客户跨店重复建档」那一类
    # 整句写着姓名、生日、详细地址。实测不登录从两个端口都能翻到 40 位客户的这三项。
    # **字段级的脱敏对它无效**(PII 不在结构里,在自由文本里),只有这道闸挡得住。
    "/api/ops-queue",
    # ── 2026-11-12 逐条审 do_GET 时补的(执行手册 W47;守在 read_route_registry_check)──
    # 这几条原来**谁都能匿名读**,而返回里有客户 / 员工的个人信息:
    "/api/task-ref",      # 填任何客户号 / 单号 → 回「李望舒(C10046)」:客户姓名 + 门店,不分店
    "/api/agent-run",     # 真调一次模型(花钱),回包带研判结论原文(11-13 起不再带真值,见 研判回包)
    "/api/stock",         # 预警「已跟进」里带接活员工的姓名
    "/api/stock-log",     # 操作人列是「工号 姓名」,ref 是订单号
    "/api/invites",       # 邀请码核销:哪位客户(客户号)哪天用了哪个活动的码
    "/api/downloads",     # 导出任务:谁(工号)导了哪批客户档案、按什么条件
    "/api/shops",         # 每家店的店长姓名(员工)
    "/api/browse-intent-effect",   # 12-01 工作台「浏览意向效果」卡:按顾问列姓名 + 想看率;范围在 opportunity_store.可见顾问
)
要登录的读_前缀 = (
    "/api/task/", "/api/export/", "/api/appt/", "/api/chat-order/", "/api/aftersale/",
    "/api/maintain/", "/api/order-log/",
    # 2026-11-12 补(同上):
    "/api/ops-",          # 运维平台读口一整族。ops-detail 回研判全行(ai_root_cause 里有客户姓名生日地址),
                          # ops-manual 回差评工单行;ops-queue 本来就在上面。ops-backlog / ops-health 只是计数,
                          # 跟着整族一起收 —— 页面都在登录后的运维平台里调,不收前缀就得一条条记、迟早漏一条
    "/api/rush-compare/", # 交期方案比较(12-02):订单的配置和交期,和工艺文档同一级
    "/api/craft-doc/",    # 工艺文档:订单全行 + 着装人姓名 / 性别 / 生日 + 量体数据
    "/api/shop/",         # 门店详情:本店员工花名册(登录名、最后登录、锁定状态)+ 操作日志(句子里带客户姓名)
    "/api/activity/",     # 活动详情:操作日志(句子里带客户姓名)+ 活动带来的订单
    "/api/product/",      # 商品详情:操作日志、编辑记录(员工姓名)、下过这款的订单
)

# ── 读路由的另外两类(2026-11-12,W47)── 每一条 do_GET 里的 `/api/` 路由**必须**落在
# 「要登录」「自查身份」「匿名」三类之一,`read_route_registry_check.py` 逐条核,没分类的一条就红;
# 这两张表里登记了、而 do_GET 里已经没有的路径也红(豁免不许囤积)。
# 新加读接口时:带客户 / 员工个人信息 → 进上面的 `要登录的读`;别往这两张表里塞。
自查身份的读 = {
    # 分支自己调 `_me(self)`,**在取数之前**就拦(没登录回 401,或回一个不带任何数据的壳)
    "/api/me": "只回登录者自己;没登录回 401",
    "/api/customer-tags/": "没登录 401(11-14 打标签弹窗:这位客户打了哪些标签 + 标签字典);写口另按本店范围拦",
    "/api/pieces": "没登录 401(11-14 裁片用料维护页:版型和裁片占比,不含个人信息)",
    "/api/pattern-rules": "没登录 401(11-14 三张口径表只读展示)",
    "/api/contract/": "没登录 401;范围在 order_contract._能看",
    "/api/arrival-calendar": "没登录 401(商品排期本身不含个人信息)",
    "/api/arrival-cards": "没登录 401;范围在 arrival_card._可见",
    "/api/reports": "没登录 401;范围在 report_doc.列",
    "/api/report/": "没登录 401;范围在 report_doc.取",
    "/api/task-file/": "没登录 401;只给任务负责人 / 本店店长",
    "/api/unassigned": "没登录 401;非店长回空",
    "/api/refund-state": "没登录 401",
    "/api/triage-compare": "没登录 401;只给总部运营 / 店长",
    "/api/triage-board": "没登录 401;范围在 triage_board.看板",
    "/api/triage-config": "没登录 401",
    "/api/triage-run": "没登录 401",
    "/api/mcp": "没登录 401",
    "/api/mcp-health": "没登录 401",
    "/api/kb-issues": "没登录 401;非总部只看自己问的",
    "/api/kb-issue/": "没登录 401;非总部只看自己问的",
    "/api/skills": "没登录 401",
    "/api/skill/": "没登录 401",
    "/api/report-templates": "没登录 401",
    "/api/report-template/": "没登录 401",
    "/api/customers": "没登录 401;按门店码划范围",
    "/api/customers2": "没登录 401;按门店划范围",
    "/api/customer/": "没登录 401;别家店客户 403",
    "/api/my-tasks": "tasks.my_tasks 没登录在查询前回 error",
    "/api/my-staff": "tasks.my_staff 没登录 / 非店长在查询前回 []",
    "/api/approval/": "approval_detail 没登录在查询前回「看不到」(和不存在同一句话)",
    "/api/call-status/": "call_status 没登录在查询前回 401",
    "/api/workshop-todo": "自有工坊待报工 角色不对(含没登录)在查询前回空",
}
匿名的读 = {
    # 不含任何客户 / 员工个人信息,不登录也能读
    "/api/task-types": "任务类型清单(规矩表)",
    "/api/activities": "进行中活动的编码 / 名称 / 类型 / 门店",
    "/api/fabrics": "面料资料与规格",
    "/api/scheme-options": "方案页可选的工艺 / 面料 / 版型",
    "/api/products": "商品列表(库存、销量只是计数)",
    "/api/categories": "类目树",
    "/api/measure-items": "量体项目字典",
    "/api/measure-tpls": "量体模板(客户数只是计数,改动人只有工号)",
    "/api/freight-zones": "运费分区表(每区客户只是计数)",
    "/api/contents": "内容运营文章列表(作者只有工号)",
    "/api/pages": "装修页面列表",
    "/api/page/": "装修页面区块",
    "/api/syscodes": "系统编码表",
    "/api/kb": "工艺 / 材质知识",
    "/api/kb-matrix": "工艺 × 材质相容矩阵",
    "/api/levels": "会员等级配置 + 各级人数(计数)",
    "/api/tags": "客户标签字典(人数只是计数)",
}


def _要登录(p):
    return p in 要登录的读 or p.startswith(要登录的读_前缀)


def _me(handler):
    """从 Cookie 里的 token 换出当前登录的员工。没登录返回 None。

    **这是整个权限体系的地基。** 在它之前,role 是请求体里的一个字符串 ——
    `check_write` 判「顾问不能补录、店长可以」判得再对,
    也拦不住任何人在请求里写上「店长」。
    **一条链上有一环是约定,整条链就只有约定那么强。**
    """
    ck = handler.headers.get("cookie") or ""
    tok = ""
    for part in ck.split(";"):
        k, _, v = part.strip().partition("=")
        if k == "lx_token": tok = v
    return auth.who(tok)


# ── 按门店划范围(用户 10-23 拍;11-11 补齐)───────────────────────────────
# 10-23 只收了客户档案那三个口;订单 / 预约 / 售后 / 工作台……这一批照旧给全公司的数。
# 口径:读跨店角色(总部运营 / 售后 / 财务)看全部,其余只看本店。
# 财务那一个是用户 11-11 拍的「财务也看全部门店」—— 只放宽读,写操作照旧认 `backend.跨店角色`。
# **范围只从登录身份来,不从请求参数来** —— 店长在 URL 里写别家店也会被本店覆盖。
# ⚠️ 没挂门店的非跨店角色(版师 / 工匠)给一个**谁也对不上**的值 → 一行都看不到。
#    用户 11-11 确认就该这样:「可以,他们不用看客户资料」。
# 不能让「没挂门店」落成空串:`门店条件(空串)` 返回「不加条件」,那就成了看全部 —— fail-open。
没挂门店 = "(没挂门店)"


def _店范围(handler):
    """None = 跨店(看全部);否则是这个人那家店的显示串(没挂门店的给 `没挂门店`)。"""
    u = _me(handler) or {}
    if u.get("role") in backend.读跨店角色:      # 用户 11-11 拍「财务也看全部门店」
        return None
    return u.get("shop") or 没挂门店


def _店片(本店, 别名=""):
    """按门店筛的 WHERE 片段 + 参数。跨店给 ("1=1", []),拼进 AND 里不改语义。
    按门店码筛(shop_key.门店条件)—— 门店改过名之后按串筛会一行都查不到,而且不报错。"""
    if 本店 is None:
        return "1=1", []
    import shop_key as _SK, contextlib as _cl
    with _cl.closing(_conn()) as c:
        片, 参 = _SK.门店条件(c, 本店, 别名)
    return (片 or "1=1"), 参


# ── 跨店到访:记录在本店、客户档案在别家店(用户 11-11 拍)────────────────────
# 原话:「如果归属发生改变那么他就是你的客户,就可以看;如果归属不改变,则保留到店记录,
#       且预约-到店完成,或者预约-预约失效期间可看。」
# 落法:客户档案已经归本店 → 照常全可见;档案还在别家店 → 预约 / 到店类记录只在「进行中」可见,
# 结束了(到店完成 / 取消 / 失效 / 爽约)本店就看不到 —— **记录不删**,只是不给本店看。
# 状态出处:预约 = fsm.SM["bk-appt"] 六个状态(已预约→已到店→已完成 / 已取消 / 已过期 / 爽约)
#          + booking.py 新建预约写的「待确认」(库里实有 31 条,状态机没登记它);
#          任务 = 库里 schedule.status 实有的值(有效 / 完结 / 已完成 / 取消 / 无效,11-11 实测)。
# ⚠️ 「已到店」算进行中:人在店里、这次到访还没完成 —— 用户说的是「到店完成」才结束。
# ⚠️ 两组之外冒出来的新状态:按**已结束**处置(看不到)—— 宁可少看一条,不放别家店的客户出来。
预约状态_进行中 = ("待确认", "已预约", "已到店")
预约状态_已结束 = ("已完成", "已取消", "已过期", "爽约")
任务状态_进行中 = ("有效",)
任务状态_已结束 = ("完结", "已完成", "取消", "无效")
# 哪几类任务算「预约 / 到店」记录(schedule.type 实有值里挑的)。订单跟踪、电话回电这些不算 ——
# 用户那句话没说到它们,现状不动,等用户拍
到店类任务 = ("预约到店", "到店", "接待任务")


def _到访片(本店, 状态列, 客户别名, 进行中):
    """跨店到访那条规矩的 WHERE 片段:档案归本店,或者这条记录还在进行中。跨店角色给 1=1。"""
    if 本店 is None:
        return "1=1", []
    片, 参 = _店片(本店, 客户别名)
    return f"({片} OR {状态列} IN ({','.join('?' * len(进行中))}))", [*参, *进行中]


def _是本店(本店, 店串):
    """单条记录的门店是不是本店。跨店恒真;比码不比串(改名后串对不上),对不上码再比串。"""
    if 本店 is None:
        return True
    if not 店串:
        return False
    if 店串 == 本店:
        return True
    import shop_key as _SK, contextlib as _cl
    with _cl.closing(_conn()) as c:
        a, b = _SK.码(c, 店串), _SK.码(c, 本店)
    return a is not None and a == b


def _不是本店(本店, 什么="这条记录"):
    """看别家店的单 → 403。措辞和客户详情那条一样。"""
    return {"error": f"{什么}不是本店的(你是 {本店}),看不了", "code": "NOT_YOUR_SHOP"}


def _写口本店(me):
    """**写操作**按门店划范围(11-24,全项目体检高危第 2 条):读口 11-11 就按店划完了,写口一直没跟上 ——
    A 店顾问登录后构造请求能批量取消 B 店的预约、把别店客户改成「流失」,页面上看不到别店数据,接口却不拦。
    None = 跨店(认 `backend.跨店角色`:总部运营 / 售后;财务只放宽了读,写照旧只本店);其余 = 这个人那家店;
    没挂门店的非跨店角色(版师 / 工匠)给一个谁也对不上的值 → 一条都改不了。
    me 为 None(没有会话的内部调用)不在这里判 —— 身份闸在各自的调用点。"""
    if not me:
        return None
    if me.get("role") in backend.跨店角色:
        return None
    return me.get("shop") or 没挂门店


# 状态机 → 目标记录归哪家店。不在表里的:店铺 / 商品 / 活动 / 页面 / 内容 / 下载任务是全公司一份的主数据或个人任务,
# 归 fsm.主数据岗 的角色闸管;**押金(bk-deposit)故意不按店划** —— 退押金是财务 + 两位店长复核的流程(店长复核要「另一位店长」,
# 而一家店只有一位店长,另一位必然来自别店),门店闸放上去会把复核规则拦死;它自己的身份规则在 refund_write 里。
# 方案自己没有门店列,跟着客户档案走。
_写口记录归店 = {
    "bk-appt":    lambda r: r["shop"],
    "bk-task":    lambda r: r["shop"],
    "bk-order":   lambda r: r["shop"],
    "fe-scheme":  lambda r: (rows("SELECT shop FROM customer WHERE id=?", r["customer_id"]) or [{"shop": None}])[0]["shop"],
}


def _日志片(本店):
    """操作日志按「谁做的」划门店:只看本店员工留下的那几条(op_log 没有门店列,
    target 又是十几种单据号混着,按 target 反查要逐类型写一遍)。
    认人:actor 等于本店员工的名字,或 actor 里带本店员工的工号(「自有工坊报工·600000xx」那种)。"""
    if 本店 is None:
        return "1=1", []
    片, 参 = _店片(本店)
    人 = rows(f"SELECT no, name FROM staff WHERE {片}", *参)
    if not 人:
        return "0", []
    名 = [x["name"] for x in 人 if x["name"]]
    号 = [x["no"] for x in 人 if x["no"]]
    条 = [f"actor IN ({','.join('?' * len(名))})"] if 名 else []
    条 += ["actor LIKE ?"] * len(号)
    return "(" + " OR ".join(条) + ")", 名 + [f"%{n}%" for n in 号]


def _role_of(handler, fallback="顾问"):
    """当前角色。**登录了就用登录身份,没登录就用最低权限** ——
    绝不读请求体里的 role(那是自称)。"""
    u = _me(handler)
    return (u or {}).get("role") or fallback


# ⚠️ 2026-11-12(W01)起 **do_POST 里不再用这两个兜底** —— 写口一律先过入口身份闸,
# 角色和操作人从闸放进来的那个会话取。它俩只剩 do_GET 在用(导出记台账),
# 兜底也从真实员工名「魏欣新」改成「未登录」:没人登录时不替一个真人署名。
def _actor_of(handler, fallback="未登录"):
    u = _me(handler)
    return (u or {}).get("name") or fallback

HERE=os.path.dirname(os.path.abspath(__file__))

def scheme_list(本店=None):
    """已有方案清单。写成模块级函数而不是在路由里直接查 ——
    do_GET 内部有个局部变量也叫 rows,会把模块级的 rows() 函数整段遮蔽掉。"""
    if 本店 is None:
        return dict(rows=rows("SELECT * FROM scheme ORDER BY updated DESC"))
    # 按门店划范围(用户 10-23 拍;11-11 补齐):方案按客户归店
    片, 参 = _店片(本店, "c")
    return dict(rows=rows(f"SELECT s.* FROM scheme s JOIN customer c ON c.id=s.customer_id "
                          f"WHERE {片} ORDER BY s.updated DESC", *参))

def scheme_status(sid):
    r=rows("SELECT status FROM scheme WHERE id=?",sid)
    return r[0]["status"] if r else None

def _now():
    import time as _t; return _t.strftime("%Y-%m-%d %H:%M")

def _agent():
    sys.path.insert(0, os.path.join(HERE,"..","agent")); import v1; return v1
def _eval():
    sys.path.insert(0, os.path.join(HERE,"..","agent")); import eval as _e; return _e
def _truths():
    """只在跑完之后判分时读 —— 绝不进模型上下文。"""
    return _eval().truths()
def 研判回包(r, tr):
    """研判演示的回包:**不带评测答案**(用户 11-13 拍「收:接口不再返回答案」)。
    去掉 truth / judge 两个键(判分说明会复述真值根因);再兜一层:任何字符串值里出现
    真值根因 / 期望动作 / 期望证据原文的键也去掉 —— 模型自己的结论(finding)例外,那是它的答案不是我们的。
    守在 backend/agent_run_truth_check.py。"""
    out = {k: v for k, v in r.items() if k not in ("truth", "judge")}
    答案 = [str(tr.get(k)) for k in ("root_cause", "expected_action", "expected_evidence", "note")
           if tr.get(k) and len(str(tr.get(k))) >= 4]
    for k in list(out):
        if k == "finding":
            continue
        s = json.dumps(out[k], ensure_ascii=False) if not isinstance(out[k], str) else out[k]
        if any(a in s for a in 答案):
            out.pop(k)
    return out
# 库路径走单源(W02 第③步,11-22):LANXIU_DB 优先;服务进程不设它,照旧是 backend/lanxiu.db
from dbpath import 路径 as _库路径   # noqa: E402
DB=_库路径()
def rows(sql,*a):
    c=_conn(); c.row_factory=sqlite3.Row
    try: return [dict(r) for r in c.execute(sql,a)]
    finally: c.close()

# 第一代「Agent 草稿」(drafts.json 文件 + gen_draft / set_draft_status)11-24 删了(用户拍,体检高危第 3 条):
# 它和 8770 研判队列是同一张工单两套结论,采纳不留痕不记谁点的。研判只走研判队列(backend/ops.py 的 triage 表)那一套。

def workbench(本店=None):
    # 按门店划范围(用户 10-23 拍;11-11 补齐):`本店` 为 None 是跨店(看全部),否则每个数都只算本店
    片c, 参c = _店片(本店, "c2")
    片, 参 = _店片(本店)
    日片, 日参 = _日志片(本店)
    片a, 参a = _店片(本店, "a"); 访, 访参 = _到访片(本店, "a.status", "c", 预约状态_进行中)
    # 待处理 = 研判队列里**还没结束**的那些 —— 「结束」用 ops.queue 的 done(业务 09-28 拍的两个权威来源),
    # 不在首页另写一套。原来按类型全量取(10-19 外部复审 3.2):26 件财务任务里 23 件早已处理,首页照样报 26。
    import ops as _ops
    开着 = [x for x in _ops.queue() if not x["done"]]
    _看 = _ops.看得到的工单(本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐)
    if _看 is not None: 开着 = [x for x in 开着 if x["task_id"] in _看]
    def _开(类型):
        ids = [x["task_id"] for x in 开着 if x["type"] == 类型]
        return rows(f"SELECT * FROM task WHERE id IN ({','.join('?'*len(ids))}) ORDER BY id", *ids) if ids else []
    fin=_开("财务人工任务")
    mrg=_开("客户合并确认")
    待复核 = {类型: sum(1 for x in 开着 if x["type"] == 类型 and x["state"] == "待复核") for 类型 in ("财务人工任务", "客户合并确认")}
    已升级 = {类型: sum(1 for x in 开着 if x["type"] == 类型 and x["state"] == "已升级") for 类型 in ("财务人工任务", "客户合并确认")}
    # 押金 / 退款轨迹按押金的客户归店(按门店划范围,用户 10-23 拍;11-11 补齐)
    # ⚠️ LEFT JOIN 不是 JOIN:跨店(片 = 1=1)时要和原来一样,押金单 / 客户对不上的轨迹也照算
    #    (workbench_check 自造的那几条轨迹就挂在一个不存在的押金号上);本店时 c2 那一侧的条件自然把它们筛掉
    _押="deposit d LEFT JOIN customer c2 ON c2.id=d.customer_id"
    _轨="refund_trace t LEFT JOIN deposit d ON d.id=t.deposit_id LEFT JOIN customer c2 ON c2.id=d.customer_id"
    amt=rows(f"SELECT SUM(d.amount) s FROM {_押} WHERE d.status IN ('退款失败','退款审批中') AND {片c}",*参c)[0]["s"] or 0
    fail=rows(f"SELECT COUNT(*) c FROM {_押} WHERE d.status='退款失败' AND {片c}",*参c)[0]["c"]
    appr=rows(f"SELECT COUNT(*) c FROM {_押} WHERE d.status='退款审批中' AND {片c}",*参c)[0]["c"]
    retry=rows(f"SELECT AVG(n) a FROM (SELECT COUNT(*) n FROM {_轨} WHERE {片c} GROUP BY t.deposit_id)",*参c)[0]["a"] or 0
    # 草稿采纳率那两行 11-24 随第一代草稿卡一起删了(第一轮 ship 的咬合重放逮到 NameError:删了定义漏了用处 —— merge_check / page_smoke 对照红)

    trend=rows(f"""SELECT substr(t.ts,1,10) d, COUNT(*) n, SUM(t.req_amount) amt
                  FROM {_轨} WHERE {片c} GROUP BY 1 ORDER BY 1""",*参c)
    # 「失败原因」只数失败:原来对全部返回码分组,SUCCESS 也排进了「Top 失败原因」(10-19 外部复审 3.2)
    codes=rows(f"""SELECT t.resp_code c, COUNT(*) n, SUM(t.req_amount) amt
                  FROM {_轨} WHERE t.resp_code!='SUCCESS' AND {片c} GROUP BY 1 ORDER BY amt DESC""",*参c)
    lifec=rows(f"SELECT lifecycle l, COUNT(*) n FROM customer WHERE {_人头()} AND {片} GROUP BY l ORDER BY n DESC",*参)   # 按人(10-14);按门店划范围(11-11)
    # 「当日 / 较昨日」按**世界的今天和昨天**取(10-19 外部复审 3.2):原来取最后两个有记录的日子 ——
    # 昨天没记录时,「较昨日」比的其实是更早的某一天。今天没记录就是 0;昨天没记录(或为 0)就不给「较昨日」
    import worldclock as _wc, datetime as _d
    今 = _wc.今天().isoformat(); 昨 = (_wc.今天() - _d.timedelta(days=1)).isoformat()
    按天 = {r["d"]: r for r in trend}
    def _当(k, d): return (按天.get(d) or {}).get(k) or 0
    def dod(k):
        if not _当(k, 昨): return None
        return round((_当(k, 今) - _当(k, 昨)) / _当(k, 昨) * 100, 1)

    # `shop` 那一列留着给页面显示;**筛和比一律用 shop_code**。
    # 门店串:分组出来的是显示名,页面要拿它当标题 —— 这一处按串分组是对的。
    # 按门店划范围(用户 10-23 拍;11-11 补齐):店里的人只看到自己那一家
    shops=rows(f"""SELECT shop, shop_code, COUNT(*) cust, SUM(order_cnt) orders, SUM(paid_amount) amt
                  FROM customer WHERE {片} AND shop!='' GROUP BY shop, shop_code ORDER BY shop""",*参)   # 门店串:看板按门店显示名分组,`shop!=''` 是「非空」不是门店筛
    for sh in shops:
        sh["deposit"]=rows("""SELECT COUNT(*) c FROM deposit d JOIN customer c2
                              ON d.customer_id=c2.id WHERE c2.shop_code=?""",sh["shop_code"])[0]["c"]
        # ⚠️ 原来这儿写的是 `sh["shop"]!="SH003 杭州湖滨店"` —— **写死了门店的显示串**。
        # 那家店改个名,这一行就判成「开着的」,而页面上只是多出一家店,**不报错**。
        # 编码不会因为改名而变,所以比编码。
        sh["open"]= sh["shop_code"]!="SH003"

    return dict(
      trend=trend, codes=codes, lifecycle=lifec, dod=dict(n=dod("n"),amt=dod("amt")),
      shops=shops, finance=fin, merge=mrg,
      # 按门店划范围(用户 10-23 拍;11-11 补齐):预约按预约的门店,操作留痕按「谁做的」
      # 跨店到访(用户 11-11 拍):已结束的、档案在别家店的预约不算进本店的数,和预约列表一致
      appt=dict(total=rows(f"SELECT COUNT(*) c FROM appointment a LEFT JOIN customer c ON c.id=a.customer_id WHERE {片a} AND {访}",*参a,*访参)[0]["c"],
                **{k:rows(f"SELECT COUNT(*) c FROM appointment a LEFT JOIN customer c ON c.id=a.customer_id WHERE a.status=? AND {片a} AND {访}",v,*参a,*访参)[0]["c"]
                   for k,v in [("booked","已预约"),("arrived","已到店"),("noshow","爽约")]}),
      oplog=dict(**{k:rows(f"SELECT COUNT(*) c FROM op_log WHERE allowed=? AND {日片}",v,*日参)[0]["c"]
                    for k,v in [("allow",1),("deny",0)]}),
      # 待处理卡片的细项 —— 原来「等待复核 4」「已核验 0」「已合并 0」「规则数 14」写死在页面里(10-19 外部复审 3.2)
      pend=dict(finance=dict(待复核=待复核["财务人工任务"], 已升级=已升级["财务人工任务"]),
                merge=dict(待复核=待复核["客户合并确认"], 已升级=已升级["客户合并确认"])),
      状态机数=len(__import__("fsm").SM),
      metrics=[
        dict(label="退款尝试(今日)",value=str(_当("n", 今)),unit="次",trend=dod("n"),
             sub=f"{今[5:]} · 昨天没有记录,不比" if not _当("n", 昨) else None),
        dict(label="涉及金额(今日)",value=f"{_当('amt', 今):,.2f}",unit="元",trend=dod("amt"),
             sub=f"{今[5:]} · 昨天没有记录,不比" if not _当("amt", 昨) else None),
        dict(label="财务人工任务",value=str(len(fin)),unit="件",sub="还没结束的(和研判队列同一口径)"),
        dict(label="客户合并确认",value=str(len(mrg)),unit="对",sub="还没结束的(和研判队列同一口径)"),
      ],
      metrics2=[
        dict(label="待退金额",value=f"{amt:,.2f}",unit="元",sub="失败与审批中合计"),
        dict(label="退款失败",value=str(fail),unit="笔",sub="已达重试上限"),
        dict(label="平均重试次数",value=f"{retry:.1f}",unit="次",sub="上限 3 次"),
        # 10-14 起按人数:并入别人的档案不另算(用户拍「一律按人」);没合并掉的疑似重复仍在里面
        dict(label="客户",value=str(rows(f"SELECT COUNT(*) c FROM customer WHERE {_人头()} AND {片}",*参)[0]["c"]),unit="人",sub="按人数;未确认的疑似重复仍各算一个"),
      ])

def _档案(cid):
    """任务详情页拿客户档案:这是服务端自己的内部读(页面本身已经过登录),按内部调用的规矩明说「我是系统」——
    11-24 起 get_customer 没身份就拒,再靠「没身份不限」这一页就打不开了。"""
    t = backend._ME.set(dict(backend.系统身份))
    try:
        return backend.get_customer(cid)
    finally:
        backend._ME.reset(t)


def task_detail(tid):
    t=rows("SELECT * FROM task WHERE id=?",tid)
    if not t: return {"error":"任务不存在"}
    t=t[0]
    if t["type"]=="财务人工任务":
        dep=t["ref_id"]
        return dict(task=t,kind="refund",deposit=backend.get_deposit(dep),
            trace=backend.get_refund_trace(dep),flow=backend.get_payment_flow(dep),
            customer=_档案(backend.get_deposit(dep).get("customer_id","")))
    a,b=t["ref_id"].split("|")
    ca,cb=_档案(a),_档案(b)
    fields=[("姓名","name"),("手机号","phone"),("归属门店","shop"),("归属顾问","advisor"),
            ("生日","birthday"),("地址","addr"),("建档日期","created"),("订单数","order_cnt"),
            ("累计实付","paid_amount"),("生命周期","lifecycle"),("会员等级","level"),("最近互动","last_interact")]
    cmp=[dict(label=l,a=ca.get(k),b=cb.get(k),same=(ca.get(k)==cb.get(k))) for l,k in fields]
    st=t["status"] if t["status"]!="待处理" else "待核验"
    return dict(task=t,kind="merge",a=ca,b=cb,compare=cmp,merge_status=st)

def ensure_oplog():
    with _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS op_log(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, machine TEXT,
          target TEXT, frm TEXT, too TEXT, allowed INT, code TEXT, reason TEXT, ctx TEXT)""")
ensure_oplog()

# log_op 搬去 backend/oplog.py —— 智能体那侧的写工具也要记台账,
# 两处各写一份总有一边会漏,而漏记的那边**看起来完全正常**。
from oplog import log_op   # noqa: E402


def ensure_editlog():
    with _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS edit_log(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, actor TEXT,
          actor_no TEXT, obj TEXT, target TEXT, title TEXT, source TEXT,
          changes TEXT)""")
ensure_editlog()


def diff_fields(old, new, 中文名):
    """算出**哪几个字段变了**,返回 [{字段, 改前, 改后}]。

    ⚠️ **只记真的变了的。** 把没改的字段也记一遍,日志会被噪声淹掉,
    而「淹掉」和「没记」在查的时候是一回事 —— 翻十屏找不到那一行。
    """
    out = []
    for k, cn in 中文名.items():
        a, b = old.get(k), new.get(k)
        if a is None and b is None:
            continue
        sa = "" if a is None else str(a)
        sb = "" if b is None else str(b)
        if sa != sb:
            out.append({"字段": cn, "改前": sa, "改后": sb})
    return out


def log_edit(actor, actor_no, obj, target, title, changes, source="后台"):
    """写一条资料编辑日志。

    ⚠️ **`changes` 为空时不写这条日志,而是记一条「什么都没改」。**
    悄悄不写会让「没改动」和「没记录」长得一样 —— 后者是 bug,前者不是,
    而在日志页面上它们都表现为「这次操作没留下痕迹」。
    """
    import json as _j
    if not changes:
        changes = [{"字段": "(无)", "改前": "", "改后": "",
                    "说明": "这次提交没有改动任何字段"}]
        title = title + "(无改动)"
    with _conn() as c:
        # 真实时钟:编辑台账记「谁在什么时候真的改了这一下」—— 那是运维痕迹,
        # 不是演示世界里的事。和 oplog.py 的 op_log.ts 同一条理由。
        c.execute("INSERT INTO edit_log(ts,actor,actor_no,obj,target,title,source,changes)"
                  " VALUES(datetime('now','localtime'),?,?,?,?,?,?,?)",
                  (actor, actor_no, obj, target, title, source,
                   _j.dumps(changes, ensure_ascii=False)))


# 商品字段的中文名 —— **日志给人看,不给机器看**。
# 记 `base_price` 那一行,查的人还要去翻字段表才知道那是售价。
商品字段名 = {"name": "商品名称", "category": "商品类目", "kind": "商品类型",
              "base_price": "销售价", "tag_price": "吊牌价", "unit": "计量单位",
              "gender": "性别", "template": "量体模版", "pattern": "版型",
              "points": "兑换积分", "commission_type": "佣金分配方式",
              "commission_val": "佣金比例/金额", "remark": "备注",
              "status": "上架状态", "img_main": "主图",
              "img_detail": "轮播图", "img_intro": "详情图"}

def transit(mid, target, to, ctx, actor, me=None):
    """统一入口:先过引擎,允许才落库,拒绝也留痕。

    me = 会话里的人。**给了就用它的角色覆盖 ctx 里的 role** —— ctx 来自请求体,角色写在那儿谁都能报
    (10-15 修:押金那两道闸按角色拦,而 /api/transit 原来把请求体的 ctx 原样交给状态机)。"""
    if me:
        ctx = dict(ctx or {}, role=me.get("role"), actor_no=me.get("no"))
    if mid=="bk-deposit":
        r=rows("SELECT * FROM deposit WHERE id=?",target)
        if not r: return {"error":"押金单不存在"}
        # 金额**只认库里的**(10-16 修:原来是 setdefault,请求体带个 amount=0 就绕过「≥1000 要财务复核」)
        cur=r[0]["status"]; ctx["amount"]=r[0]["amount"]
        # 退款失败之后的处理、登记已退 **只走退款写口**(10-15):这里就算带了流水号也只进 op_log,
        # 进不了 refund_trace —— 「同一流水号不许登记两笔」就查不了。通用入口点这两条一律指过去
        if (cur,to) in (("退款失败","退款处理中"),("退款处理中","已退")):
            return dict(ok=False,code="USE_REFUND_WRITE",frm=cur,to=to,
                        reason="退款失败之后的重新发起、登记已退,要走「退款处理」(财务,要填核实结论 / 渠道退款流水号),通用改状态不做这两步")
        # 复核也只走退款写口(10-16 用户拍「真的两个人点」):店长、≥1000 再加财务,各自登录各点一次,
        # 最后一个点完自动进退款处理中。通用入口没有「谁复核过」的记录可查,一律指过去
        if (cur,to)==("退款审批中","退款处理中"):
            return dict(ok=False,code="USE_REFUND_WRITE",frm=cur,to=to,
                        reason="退押金要店长复核(≥1000 再加财务复核),各自登录在「退款复核」里点,都点完自动发起退款")
        if (cur,to)==("已付","退款审批中") and not (me and me.get("no")):
            return dict(ok=False,code="NO_AUTH",frm=cur,to=to,reason="发起退押金要登录 —— 复核时要比对发起人是谁")
        ctx.setdefault("retries",rows("SELECT COUNT(*) n FROM refund_trace WHERE deposit_id=?",target)[0]["n"])
    elif mid=="bk-activity":
        r=rows("SELECT * FROM activity WHERE code=?",target)
        if not r: return {"error":"活动不存在"}
        cur=r[0]["status"]
    elif mid=="bk-content":
        r=rows("SELECT * FROM content WHERE code=?",target)
        if not r: return {"error":"内容不存在"}
        cur=r[0]["status"]
    elif mid=="bk-page":
        r=rows("SELECT * FROM page WHERE code=?",target)
        if not r: return {"error":"页面不存在"}
        cur=r[0]["status"]
    elif mid=="bk-download":
        r=rows("SELECT * FROM download_task WHERE id=?",target)
        if not r: return {"error":"任务不存在"}
        cur=r[0]["status"]
    elif mid=="bk-product":
        r=rows("SELECT * FROM product WHERE spu=?",target)
        if not r: return {"error":"商品不存在"}
        cur=r[0]["status"]
    elif mid=="bk-shop":
        r=rows("SELECT * FROM shop WHERE code=?",target)
        if not r: return {"error":"店铺不存在"}
        cur=r[0]["status"]
        # 启停只许总部运营:闸在 fsm.主数据岗(11-14),后台通用改状态也绕不过
    elif mid=="bk-task":
        r=rows("SELECT * FROM schedule WHERE id=?",target)
        if not r: return {"error":"日程任务不存在"}
        cur=r[0]["status"]
    elif mid=="bk-appt":
        r=rows("SELECT * FROM appointment WHERE id=?",target)
        if not r: return {"error":"预约不存在"}
        cur=r[0]["status"]
    elif mid=="bk-order":
        r=rows("SELECT * FROM ordr WHERE id=?",target)
        if not r: return {"error":"订单不存在"}
        cur=r[0]["status"]; ctx.setdefault("kind",r[0]["kind"])
        # 标品不走方案审核和生产 —— 把这条写进 ctx,拒绝时的话才说得具体
        ctx.setdefault("amount",r[0]["amount"])
        # 开裁要过白坯试衣那道闸 —— **在这里算,不信调用方传进来的结论**
        # (传进来的「可以」谁都能写)。算法和智能体那条写口是同一个函数。
        if to=="生产中" and r[0]["kind"]=="定制品订单":
            import fitting_write as _fw
            _g, _w, _ = _fw.过闸(target)
            ctx["白坯过闸"], ctx["白坯过闸_为什么"] = _g, _w
        # 确认下单要过下单量体那道闸(业务 09-22)—— 同样在这里现算,和智能体那条写口是同一个函数
        if r[0]["status"]=="待确认" and to=="待审核":
            import order_write as _ow
            _g2, _w2, _ = _ow.过闸(target)
            ctx["下单过闸"], ctx["下单过闸_为什么"] = _g2, _w2
        # 生产 / 发货只认工厂回传(业务 09-22)—— 同样现算:收件箱里有没有收下了的那条回传
        if to in ("已生产","待发货","已发货") and r[0]["kind"]=="定制品订单":
            import factory_inbox as _fi
            # 传 server 自己的库路径 —— 检查在副本上跑时只改了 server.DB,闸要查同一个库
            ctx["工厂回传"] = "有" if _fi.状态撑得住吗(target, to, db=DB) else None
        # 签收 / 完成的闸同理:**从 pickup 表现算**,传进来的「已核验」谁都能写
        if to in ("待完成","完成") and r[0]["kind"]=="定制品订单":
            _p = rows("SELECT fit_result, complete_by FROM pickup WHERE order_id=?", target)
            # 分批发货之后(业务 09-23)签收落到**件**:未作废包裹里的每一件都要签收合身。
            # 一件都没有(老数据没铺到件)时退回看订单级那一行 —— 否则历史单会被判成没签收。
            _it = rows("""SELECT i.item_id, t.fit_result FROM pkg k JOIN pkg_item i ON i.pkg_id=k.pkg_id
                          LEFT JOIN pickup_item t ON t.order_item_id=i.item_id
                          WHERE k.order_id=? AND k.void_at IS NULL""", target)
            if _it:
                ctx["试穿合身"] = "已核验" if all(x["fit_result"]=="合身" for x in _it) else None
            else:
                ctx["试穿合身"] = "已核验" if _p and _p[0]["fit_result"]=="合身" else None
            ctx["完成确认"] = _p[0]["complete_by"] if _p else None
    elif mid=="fe-scheme":
        r=rows("SELECT * FROM scheme WHERE id=?",target)
        if not r: return {"error":"定制方案不存在"}
        cur=r[0]["status"]
    else:
        return {"error":f"暂不支持 {mid}"}

    # 写口按门店划范围(11-24):目标记录不是本店的,状态机都不用问,直接拒、**拒绝也留痕**。跨店角色和没会话的内部调用不拦。
    if me and mid in _写口记录归店:
        _本 = _写口本店(me)
        _店串 = _写口记录归店[mid](r[0])
        if _本 is not None and not _是本店(_本, _店串):
            why = f"这条记录归 {_店串 or '没登记门店'},你是 {_本},改不了(写操作只能动本店的)"
            log_op(actor,mid,target,cur,to,False,"NOT_YOUR_SHOP",why,ctx)
            return dict(ok=False,code="NOT_YOUR_SHOP",reason=why,frm=cur,to=to)

    ok,code,why=fsm.check(mid,cur,to,ctx)
    log_op(actor,mid,target,cur,to,ok,code,why,ctx)
    if not ok: return dict(ok=False,code=code,reason=why,frm=cur,to=to)

    tbl={"bk-deposit":"deposit","bk-appt":"appointment","bk-shop":"shop","bk-task":"schedule",
         "bk-product":"product","bk-activity":"activity","bk-page":"page","bk-download":"download_task","bk-content":"content",
         "bk-order":"ordr","fe-scheme":"scheme"}[mid]
    key={"bk-shop":"code","bk-product":"spu","bk-activity":"code","bk-page":"code","bk-content":"code"}.get(mid,"id")
    _付款单 = None
    with _conn() as c:
        c.execute(f"UPDATE {tbl} SET status=? WHERE {key}=?",(to,target))
        if mid=="bk-content" and to=="已发布":
            c.execute("UPDATE content SET published=wnow() WHERE code=?",(target,))   # 发布时间 = 这次发布
        if mid=="bk-task" and to=="完结":
            c.execute("UPDATE schedule SET summary=? WHERE id=?",(ctx.get("summary") or "",target))
        if mid=="bk-task" and to=="取消":
            c.execute("UPDATE schedule SET cancel_reason=? WHERE id=?",(ctx.get("reason") or "",target))
        if mid=="bk-order":
            # **prd_status 由 status 派生,不单独流转。**
            # 让两套口径各自走,就是同一个事实两个来源 —— 而它们不一致时
            # 对账检查会红在「数据错」上,实际错的是「谁该跟着谁」。
            c.execute("UPDATE ordr SET prd_status=?,updated=wnow() WHERE id=?",
                      (fsm.ORDER_PRD.get(to, to), target))
            # 方案审核通过进「待生产」就给工坊建工单(执行手册 W43 ①,2026-11-17):每道工艺一条、状态「待派」、
            # **不派人** —— 派给谁、几个工日是排产的决定,这里只负责让工坊看得见这张单。规则在 workorder_auto,幂等
            if to=="待生产" and r[0]["kind"]=="定制品订单":
                import workorder_auto as _wo
                ctx["建了工单"] = _wo.生成(c, target, 谁=ctx.get("actor_no") or actor)
            # 几个到点就该落的时间戳 —— 不落的话「什么时候发的货」只能靠 op_log 翻
            if to=="生产中":
                # 开裁记录:它决定这一单按白坯新规还是旧规判(knowledge/muslin.适用新规)
                c.execute("UPDATE ordr SET cut_at=wnow(),cut_by=? WHERE id=?",
                          (ctx.get("actor_no") or actor, target))
            _stamp={"已生产":"produced_at","已发货":"shipped_at","完成":"finished_at",
                    "取消":"cancelled_at"}.get(to)
            if _stamp:
                c.execute(f"UPDATE ordr SET {_stamp}=wnow() WHERE id=?",(target,))
            if cur=="待付款" and to not in ("取消",):
                _付款单 = target      # 付款 = 成交:事务提交后判客户归属转移(用户 11-11 拍保护期)
        if mid=="bk-deposit" and to=="退款审批中":
            import refund_write as _rw
            _rw.建表(c); _rw.记发起(c, target, me, _rw._now(), ctx.get("note") or "")
        if mid=="bk-deposit" and to=="退款处理中":
            c.execute("""INSERT INTO refund_trace(deposit_id,attempt,ts,channel,req_amount,
                         resp_code,resp_msg,idem_key)
                         SELECT ?,COALESCE(MAX(attempt),0)+1,wnow(),'微信支付',
                         (SELECT amount FROM deposit WHERE id=?),'PENDING','处理中',?
                         FROM refund_trace WHERE deposit_id=?""",(target,target,ctx.get("idem_key"),target))
    # 商品的上下架也要进**资料编辑日志** —— 设计稿那块日志里写着「商品上架/下架」。
    # 状态流转本来就在 op_log 里,这里再记一条不是重复:
    # **两张表回答两个问题** —— op_log 回答「这次操作允不允许」(含被拒的),
    # edit_log 回答「这个商品被谁改过什么」。
    # 商品详情页上那块日志读的是后者,而**被拒的操作不该出现在商品的改动史里**
    # (它什么都没改)。所以这条只在流转成功之后写。
    if mid == "bk-product":
        log_edit(actor, ctx.get("actor_no"), "商品", target,
                 f"商品{to}",
                 [{"字段": "上架状态", "改前": cur, "改后": to,
                   "说明": ctx.get("note") or ""}],
                 ctx.get("source") or "后台")
    归属 = None
    if _付款单:
        # 客户归属保护期(用户 11-11 拍):在流转的事务之外判,出错不回滚这次流转,但写操作日志
        try:
            import ownership_transfer as _ot, worldclock as _wc
            with _conn() as c:
                归属 = _ot.成交后(c, _付款单, _wc.今天(), actor)
            _ot.记日志(归属, actor)
        except Exception as e:      # noqa: BLE001
            log_op(actor, "bk-order", target, cur, to, False, "OWNER_CHECK_FAIL", f"付款后判客户归属转移出错:{type(e).__name__}: {e}"[:200], ctx)
    return dict(ok=True,code="OK",frm=cur,to=to,reason=f"已从「{cur}」流转到「{to}」",
                **({"客户归属": {k: 归属.get(k) for k in ("转了吗", "理由", "知会任务", "指定导购任务") if 归属.get(k) is not None}} if 归属 else {}))

def adjust_lifecycle(cid,to,reason,actor,me=None):
    r=rows("SELECT lifecycle,matched,shop FROM customer WHERE id=?",cid)
    if not r: return {"error":"客户不存在"}
    cur=r[0]["lifecycle"]
    # 11-24(体检高危第 2 条):原来只取登录人姓名、不看角色不看门店 —— 版师也能把别店客户手工改成「流失」。
    # 角色:顾问 / 店长 / 跨店角色(总部运营、售后);门店:同写口其他地方,只能动本店客户。拒绝也留痕。
    if me:
        if me.get("role") not in ("顾问","店长") + tuple(backend.跨店角色):
            why=f"{me.get('role') or '?'} 不能人工调生命周期(顾问 / 店长 / 总部运营 / 售后才行)"
            log_op(actor,"bk-lifecycle",cid,cur,to,False,"WRONG_ROLE",why,{"reason":reason})
            return dict(ok=False,code="WRONG_ROLE",frm=cur,to=to,reason=why)
        _本=_写口本店(me)
        if _本 is not None and not _是本店(_本, r[0]["shop"]):
            why=f"这位客户归 {r[0]['shop'] or '没登记门店'},你是 {_本},改不了"
            log_op(actor,"bk-lifecycle",cid,cur,to,False,"NOT_YOUR_SHOP",why,{"reason":reason})
            return dict(ok=False,code="NOT_YOUR_SHOP",frm=cur,to=to,reason=why)
    with _conn() as c:
        c.execute("UPDATE customer SET lifecycle=?,manual_lc=?,manual_at=wtoday() WHERE id=?",
                  (to,to,cid))
    log_op(actor,"bk-lifecycle",cid,cur,to,True,"MANUAL",
           f"人工调整,30 天内优先。原因:{reason or '未填写'}",{"reason":reason})
    return dict(ok=True,frm=cur,to=to,reason="人工调整已生效,30 天内优先于每日重算")

def close_task(tid,result,note,actor):
    r=rows("SELECT * FROM task WHERE id=?",tid)
    if not r: return {"error":"任务不存在"}
    if r[0]["status"]!="待处理":
        log_op(actor,"task",tid,r[0]["status"],result,False,"TERMINAL",
               f"任务已是「{r[0]['status']}」,不可重复关闭",{})
        return dict(ok=False,code="TERMINAL",reason=f"任务已是「{r[0]['status']}」,不可重复关闭")
    with _conn() as c:
        c.execute("UPDATE task SET status=?,summary=? WHERE id=?",(result,note,tid))
    log_op(actor,"task",tid,"待处理",result,True,"CLOSE",note or "",{})
    return dict(ok=True,code="CLOSE",reason=f"任务已关闭:{result}")

def merge_transit(tid, to, note, me=None):
    """客户合并流转:店长发起 → 总部运营审批。规则见后台 PRD 6.2。

    ⚠️ 2026-10-14 两处改动(用户拍「现有硬合并改成软合并」):
    · 「已合并」原来是**硬合并**(三张表改指主档、覆盖主档字段、副档归档)—— 撤不回、只搬 3 张表。
      现在调 `merge.并入`:只在副档上记 merged_into,数据一行不搬,能撤。库里硬合并一次都没执行过。
    · 执行人原来写死「魏欣新」、角色读的是兜底「顾问」—— 同 10-12 修过的销账,**改成从登录态取**(me)。"""
    me = me or {}
    actor = f"{me.get('name') or '?'}({me.get('no') or '?'})"
    role = me.get("role") or "顾问"
    t=rows("SELECT * FROM task WHERE id=?",tid)
    if not t: return {"error":"任务不存在"}
    t=t[0]; cur=t["status"]
    if cur=="待处理": cur="待核验"
    ok,code,why=fsm.check("bk-merge",cur,to,{"role":role})
    log_op(actor,"bk-merge",t["ref_id"],cur,to,ok,code,why or (note or ""),{"role":role})
    if not ok: return dict(ok=False,code=code,reason=why)

    a,b=t["ref_id"].split("|")
    if to=="已合并":
        import merge as _mg
        try:
            r=_mg.并入(a, b, me, 来源="审批中心")
        except PermissionError as e:
            return dict(ok=False,code="ROLE",reason=str(e)[:200])
        if not r.get("ok"): return r
        with _conn() as c:
            c.execute("UPDATE task SET status=?,summary=? WHERE id=?",
                      ("已合并",f"{r['副档']} 并入 {r['主档']}(保留建档最早);软合并,数据未搬、能撤。"
                       f"订单与积分只关联不累计。{note or ''}",tid))
        return dict(ok=True,code="MERGED",主档=r["主档"],副档=r["副档"],
          reason=f"已合并:{r['副档']} 并入 {r['主档']}(保留建档最早);数据一行没搬,能撤;订单与积分只关联、不累计")
    with _conn() as c:
        c.execute("UPDATE task SET status=?,summary=? WHERE id=?",(to,note or "",tid))
    MSG={"待总部审批":"已提交总部运营审批","已核验":"已标记为非同一人,不再进入待核验队列",
         "已驳回":"总部运营已驳回,退回店长重新核验"}
    return dict(ok=True,code=to,reason=MSG.get(to,f"状态已更新为「{to}」"))

def customer_unmerge(cid, note, me=None):
    """客户详情页「撤销合并」(10-20 补的入口 —— 软合并 10-14 立项就写着「能撤」,而一直只有函数没有入口)。
    身份只从登录态取,角色闸在 merge.撤销 里(只有总部运营);原因必填,连同结果记进操作日志。"""
    import merge as _mg
    if not (note or "").strip():
        return dict(ok=False,code="NO_NOTE",reason="要写为什么撤 —— 会记进操作日志")
    try:
        return _mg.撤销(cid, me or {}, 来源="客户详情:"+note.strip()[:60])
    except PermissionError as e:
        return dict(ok=False,code="ROLE",reason=str(e)[:200])

def scheme_save(body, me=None):
    """保存定制方案(10-20 外部复审 3.1 修):

    原来**校验**读 `pt`(页面发的就是它),**新建入库**却读 `customer_id` / `pattern` —— 页面从来不发这两个名字,
    于是「按选中的版型校验通过、存进库里客户和版型是空的」;编辑那条 UPDATE 根本不碰这两列;
    执行人写死「魏欣新」、顾问写死「A01 林岚」。现在:
      · 字段**只认页面发的那一个名字**(`cust` / `pt`),校验和入库读同一个,不再一处一个名字
      · 编辑也更新客户和版型;选了一个库里没有的客户 → 拒,不静默存成无关联方案
      · 不选客户照旧允许(页面上就有「不选客户,自己挑码」)—— 那是试算,不是缺字段
      · 尺码、用件日期、人手、局部 / 整幅是**试算参数**,方案表没有这几列,不入库(页面上写明)
      · 执行人和顾问从登录态取;没登录记「未登录」、顾问留空,不猜一个
    存完回读,返回存进去的那一行 —— 「接口说成功」不算数,库里是什么才算。"""
    import scheme as _sch
    me = me or {}
    谁 = f"{me.get('name') or '未登录'}({me.get('no') or '-'})"
    客户 = (body.get("cust") or "").strip() or None
    版型 = str(body.get("pt") or "").strip() or None
    # 形制 / 面料 / 工艺**一律落编码**(10-22 修)。表上这三列存编码(seed.py 那段注释:名字一改历史方案全断),
    # 而**页面按钮发的是名字**(scheme.html 的 data-v=o.name)—— 10-20 修保存时夹具发的是编码,和页面各说各话,
    # 所以一直绿;照页面的发法在库副本上真存一次,库里落的是「唐制齐胸襦裙」「香云纱」,
    # 再显示就成了「唐制齐胸襦裙(认不出这是哪类编码)」。
    # > 一个「夹具发的」和一个「页面真发的」,在那条检查的 ✅ 上长得一模一样。
    # 名字和编码都收,翻译用 kb_combo 那一个口(api._resolve),不写第二份;认不出就拒,不静默存进去。
    错 = []
    def _码(v, 类):
        r, e = backend._resolve(str(v), 类)
        if r: return r["code"]
        错.append(f"认不出{类}「{v}」({e})"); return None
    形制 = _码(body.get("xz"), "形制") if body.get("xz") else None
    面料 = _码(body.get("mt"), "材质") if body.get("mt") else None
    工艺 = [_码(k, "工艺") for k in (body.get("kf") or []) if k]
    if 错:
        log_op(谁,"fe-scheme",body.get("id") or "新建","-","已保存",False,"BAD_OPTION","；".join(错)[:200],{})
        return dict(ok=False,code="BAD_OPTION",reason="；".join(错)[:300],issues=[])
    ok,iss=_sch.validate(xz=形制,mt=面料,
                         kf=工艺,ps=body.get("ps") or [],color=body.get("color"),
                         pattern=版型,size=body.get("size"),
                         need_date=body.get("need_date"),
                         scope=body.get("scope") or "局部",
                         workers=int(body.get("workers") or 2))
    if not ok:
        blocked=[i for i in iss if i["level"]=="block"]
        log_op(谁,"fe-scheme",body.get("id") or "新建","-","已保存",False,"INCOMPATIBLE",
               ";".join(f"{i.get('pair','')} {i['msg'][:40]}" for i in blocked)[:200],{})
        return dict(ok=False,code="INCOMPATIBLE",reason="选中的组合里有「不可」项,不能保存",issues=iss)
    if 客户 and not rows("SELECT 1 FROM customer WHERE id=?",客户):
        log_op(谁,"fe-scheme",body.get("id") or "新建","-","已保存",False,"NO_CUSTOMER",f"客户 {客户} 不存在",{})
        return dict(ok=False,code="NO_CUSTOMER",reason=f"没有客户 {客户} —— 不能存成一个挂错人的方案",issues=iss)
    sid=body.get("id") or f"SC{int(__import__('time').time())%100000:05d}"
    cur=rows("SELECT status FROM scheme WHERE id=?",sid)
    with _conn() as c:
        if cur:
            if cur[0]["status"]!="草稿" and cur[0]["status"]!="已保存":
                return dict(ok=False,code="NOT_EDITABLE",reason=f"「{cur[0]['status']}」的方案不可再编辑")
            c.execute("""UPDATE scheme SET name=?,customer_id=?,xz=?,mt=?,kf=?,color=?,ps=?,pattern=?,
                         status='已保存',updated=? WHERE id=?""",
                      (body.get("name"),客户,形制,面料,
                       ",".join(工艺),body.get("color"),
                       ",".join(body.get("ps") or []),版型,_now(),sid))
        else:
            # ⚠️ 具名列。原来是 `VALUES(?×13)`,而 `scheme` 加了 `pattern` 之后是 14 列 ——
            # **前台新建方案这条路一直在抛 500**,没有任何检查红过(insert_shape_check 首跑抓到)。
            c.execute("INSERT INTO scheme(id,customer_id,name,status,xz,mt,kf,color,ps,"
                      "pattern,advisor_no,note,created,updated)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (sid,客户,body.get("name") or "未命名方案","已保存",
                       形制,面料,",".join(工艺),
                       body.get("color"),",".join(body.get("ps") or []),
                       版型,me.get("no"),None,_now(),_now()))
    log_op(谁,"fe-scheme",sid,(cur[0]["status"] if cur else "-"),"已保存",True,"OK",
           ";".join(f"{i.get('pair','')} {i['kind']}" for i in iss) or "无问题",{})
    存了=rows("SELECT id,customer_id,pattern,advisor_no,status FROM scheme WHERE id=?",sid)[0]
    return dict(ok=True,id=sid,issues=iss,saved=存了)


def shop_list(q):
    kw=(q.get("q") or [""])[0].strip(); stt=(q.get("status") or [""])[0]
    rs=rows("SELECT * FROM shop ORDER BY code")
    import shop_key as _SK
    _c0 = _conn()          # 一条连接给整个循环用,别每家店开一次
    for r in rs:
        # 原来是 `shop LIKE '编码%'` —— 那个写法**碰巧**是改名安全的(前缀是编码),
        # 但它把「按门店筛」表达成了字符串前缀匹配,而手里本来就有编码。
        # 走 `门店条件()` 而不是裸 `shop_code=?` —— 它带着「回填还没到」的兜底,
        # 所以在**半建好的库**上也不会变成 0(见 shop_key.py 那段注释)
        _片, _参 = _SK.门店条件(_c0, r["code"])
        r["cust"]=rows(f"SELECT COUNT(*) c FROM customer WHERE {_片} AND {_人头()}",*_参)[0]["c"]   # 按人,归主档所在店
        r["staff"]=rows(f"SELECT COUNT(*) c FROM staff WHERE {_片}",*_参)[0]["c"]
    _c0.close()
    if kw: rs=[r for r in rs if kw in r["name"] or kw in r["code"]]
    if stt: rs=[r for r in rs if r["status"]==stt]
    d=_page(rs,q); d["facets"]=dict(status=["有效","无效"]); return d

def shop_detail(code):
    r=rows("SELECT * FROM shop WHERE code=?",code)
    if not r: return {"error":"店铺不存在"}
    s=r[0]
    import shop_key as _SK
    with _conn() as _c1:
        _片, _参 = _SK.门店条件(_c1, code)   # 同上:带「回填还没到」的兜底
    # ⚠️ **列名写死,不用星号** —— `staff` 表带着 pwd_algo / pwd_salt / pwd_hash,
    # 而这一行的结果**直接拼进接口返回**,`rows()` 只做 dict(r)、不剥任何列。
    # 用星号的话哈希和盐会进 HTTP 响应。(2026-10-27 并行会话 git grep 查出来的,
    # 当天我自己也在终端上犯过同一个错。)
    # 和 `api._rows` 那道锁同一条规矩,只是那道锁管不到 server.py 自己开的连接:
    # 一个「按列名查员工」和一个「SELECT * 查员工」,在「拿到了这些人」上长得一模一样。
    # 新加的展示列这里会漏 —— **漏一个展示列远好过泄露凭据**。
    s["staff"]=rows(f"SELECT no,name,role,shop,status,hired_at,updated_by,updated,login_name,fail_count,locked_until,last_login,adv_code,shop_code FROM staff WHERE {_片} ORDER BY role,no",*_参)
    s["cust"]=rows(f"SELECT COUNT(*) c FROM customer WHERE {_片} AND {_人头()}",*_参)[0]["c"]   # 按人,归主档所在店
    s["appt"]=rows(f"SELECT COUNT(*) c FROM appointment WHERE {_片}",*_参)[0]["c"]
    s["logs"]=rows("SELECT * FROM op_log WHERE target=? ORDER BY id DESC LIMIT 20",code)
    return s


# 店铺字段的中文名(日志给人看)。**这几个就是 save_shop 那条 UPDATE 真写的字段** ——
# 多记一个没写的,日志就会撒谎(edit_log_check 第一条讲的那种)。
店铺字段名 = {"manager": "店长", "phone": "联系方式", "province": "省市区", "addr": "详细地址"}
import re as _re_shop

def save_shop(d, me):
    """新增 / 编辑店铺资料(11-14,台账第四十五条:「本期未实现」按钮第一组)。

    **只有总部运营** —— 店铺是全公司一份的主数据,和商品、系统编码同级(见 save_product 的说明)。
    身份只从会话取(`me`),不认请求体里的角色。被拒也进 op_log。

    ## 三条不是顺手定的

    **① 店名这一期不许改。** 11 张表、约 5 万行存的是拼好的显示串「SH001 静安旗舰店」,
    写口拿它去 `shop_key.码()` 换门店码时是**整串精确比对**当前 shop 表。店名一改,
    凡是还带着老串的新写入(从员工 / 客户那一行抄 shop 的)都会换不出码 → shop_code 留空 →
    按门店筛**安静地少几行**(shop_key.py 文件头写的就是这个病)。
    要改名得连那 5 万行一起改写,是一次单独的整库操作,另拍。

    **② 新店建出来是「无效」。** 验收集那条「新建对象的初始状态未定义」(bk-shop-R8初始态):
    有效店铺会出现在选店、派单里,资料没核对完就对外生效不行。核对完用详情页「启用店铺」切
    (那条走状态机,同样只许总部运营)。和新商品默认「下架」同一个道理。

    **③ 店长只能指给这家店里在职的店长。** 这一栏页面上当「店长姓名」显示、店铺列表拿它对人,
    填一个不在店里的名字,页面照样显示得出来、而谁都联系不上。新店还没有员工,店长先空着。

    状态(有效 / 无效)**不在这里改** —— 走 /api/transit 的 bk-shop,启停要填原因。
    """
    角色 = (me or {}).get("role")
    谁 = (me or {}).get("name") or "?"
    新 = bool(d.get("new"))
    code = str(d.get("code") or "").strip().upper()
    目标 = code or "(新店)"
    def 拒(码, 为何):
        log_op(谁, "bk-shop", 目标, "新建" if 新 else "编辑", "拒绝", False, 码, 为何, {"role": 角色})
        return dict(ok=False, code=码, reason=为何)
    if 角色 != "总部运营":
        return 拒("WRONG_ROLE", f"店铺资料只有总部运营能改,当前角色:{角色 or '未知'}。"
                               f"店铺是全公司一份的主数据,门店改了别家店和总部看到的就不一样了")
    phone = str(d.get("phone") or "").strip()
    province = str(d.get("province") or "").strip()
    addr = str(d.get("addr") or "").strip()
    manager = str(d.get("manager") or "").strip()
    if phone and not _re_shop.fullmatch(r"[0-9+\- ]{7,20}", phone):
        return 拒("BAD_PHONE", "联系方式只能是数字、短横线和加号,7 到 20 位,例如 021-6200-1001")
    if len(province) > 30: return 拒("TOO_LONG", "省市区最多 30 个字")
    if len(addr) > 100: return 拒("TOO_LONG", "详细地址最多 100 个字")
    import shop_key as _SK
    if 新:
        name = str(d.get("name") or "").strip()
        if not _re_shop.fullmatch(r"SH\d{3}", code):
            return 拒("BAD_CODE", "店铺编码要写成 SH 加三位数字,例如 SH004")
        if rows("SELECT 1 FROM shop WHERE code=?", code):
            return 拒("DUP_CODE", f"店铺编码 {code} 已经有了")
        if not name: return 拒("NEED_NAME", "店铺名称必填")
        if len(name) > 20 or _re_shop.search(r"\s", name):
            return 拒("BAD_NAME", "店铺名称最多 20 个字、中间不能有空格(门店显示串是「编码 空格 店名」,多一个空格就拆错)")
        if name in _SK.不是门店的:
            return 拒("BAD_NAME", f"「{name}」是登记过的工坊 / 投放范围名,不能拿来当门店名")
        if rows("SELECT 1 FROM shop WHERE name=?", name):
            return 拒("DUP_NAME", f"已经有一家店叫「{name}」了")
        if manager:
            return 拒("NO_STAFF_YET", "新店还没有员工 —— 店长先空着,建好员工后在店铺详情里指定")
        with _conn() as c:
            c.execute("INSERT INTO shop(code,name,status,manager,phone,province,addr,updated)"
                      " VALUES(?,?,'无效','',?,?,?,wnow())", (code, name, phone, province, addr))
        log_op(谁, "bk-shop", code, "新建", "无效", True, "CREATE", f"{code} {name} · 新店默认无效,核对后再启用",
               {"role": 角色})
        log_edit(谁, (me or {}).get("no"), "店铺", code, f"新增店铺 {code} {name}",
                 [{"字段": cn, "改前": "", "改后": v} for cn, v in
                  (("店铺名称", name), ("状态", "无效"), ("联系方式", phone), ("省市区", province), ("详细地址", addr)) if v])
        return dict(ok=True, code="CREATE", id=code,
                    reason=f"已新增 {code} {name}。新店默认「无效」—— 资料核对完,到店铺详情点「启用店铺」")
    old = rows("SELECT * FROM shop WHERE code=?", code)
    if not old: return 拒("NO_SHOP", f"没有店铺 {code}")
    old = old[0]
    if d.get("name") not in (None, "") and str(d.get("name")).strip() != old["name"]:
        return 拒("NAME_LOCKED", "店名这一期不能在这里改:5 万多条业务记录存的是「编码 + 店名」的写法,"
                                 "只改店铺表会让新写入认不出是哪家店。要改名请找总部单独安排")
    if manager:
        with _conn() as _c:
            _片, _参 = _SK.门店条件(_c, code)
        ok_m = rows(f"SELECT no FROM staff WHERE {_片} AND role='店长' AND status='启用' AND name=?", *_参, manager)
        if not ok_m:
            return 拒("BAD_MANAGER", f"「{manager}」不是 {code} 在职的店长 —— 店长只能指给这家店里角色是店长、状态启用的员工")
    新值 = dict(manager=manager, phone=phone, province=province, addr=addr)
    with _conn() as c:
        # ⚠️ 这条 SET 的字段要和上面 店铺字段名 一模一样(日志只 diff 这几个)
        c.execute("UPDATE shop SET manager=?,phone=?,province=?,addr=?,updated=wnow() WHERE code=?",
                  (manager, phone, province, addr, code))
    改了 = diff_fields(dict(old), 新值, 店铺字段名)
    log_op(谁, "bk-shop", code, "编辑", "已保存", True, "UPDATE",
           "、".join(x["字段"] for x in 改了) or "无改动", {"role": 角色})
    log_edit(谁, (me or {}).get("no"), "店铺", code, f"编辑店铺 {code} {old['name']}", 改了)
    return dict(ok=True, code="UPDATE", id=code,
                reason=f"已保存:{'、'.join(x['字段'] for x in 改了)}" if 改了 else "没有改动(也留了一条记录)")

# 角色的级别:**只用来挡「给别人提到比自己高」**,不是权限表(权限表在 staff_list 的 matrix 和各写口的角色闸)
角色级别 = {"总部运营": 3, "店长": 2, "顾问": 1, "工匠": 1, "版师": 1, "财务": 1, "售后": 1}
门店角色 = ("店长", "顾问")          # 必须挂在一家门店上
总部角色 = ("总部运营", "财务", "售后", "版师")   # 不挂门店(页面显示「—— 总部」)
员工字段名 = {"role": "角色", "shop": "归属", "status": "状态"}

def save_staff_perm(d, me):
    """编辑员工权限:角色 / 归属门店 / 启用停用(11-14,台账第四十五条第四组)。

    用户拍的三条:**只总部运营**;**不能改自己**(给自己提权的门);**不能给别人提到比自己高**。
    另外几道是这一次补的保守闸,每一道都对着一个「改完页面正常、数据悄悄坏了」的形状:

      · 门店角色必须挂在一家门店上、工匠挂工坊、总部角色不挂门店 —— 否则按门店划范围的查询
        (店长只看本店)会把这个人算到「不认识」那一类
      · **名下还有客户 / 没办完的任务**,不许换门店、不许从顾问改走、不许停用 ——
        「一个账户只归一位导购」(10-26),导购走了客户还挂在他名下,客户转移的「同店接手」也对不上
      · 是某家店的现任店长,先在店铺资料里换人,才能降级或调走(店铺页上的店长名会对不上)
      · 改完**作废这个人所有登录会话**:会话里的角色是登录那一刻存的,不作废的话旧角色还能用 12 小时
    """
    import shop_key as _SK, auth as _auth
    no = str(d.get("no") or "").strip()
    角色 = (me or {}).get("role"); 谁 = (me or {}).get("name") or "?"
    def 拒(码, 为何):
        log_op(谁, "staff", no or "?", "改权限", "拒绝", False, 码, 为何, {"role": 角色})
        return dict(ok=False, code=码, reason=为何)
    # 用户 2026-11-17 20:3x 拍(执行手册 W19 店长那半):**店长只能停用本店的顾问**(紧急止损);
    # 开通、改角色、换门店、重置口令仍只总部运营 —— 11-14 台账第四十五条第四组「改员工权限只总部运营」不动,只在它旁边开这一道窄口。
    # 停用走的是下面同一条路:名下有客户 / 任务照样拒(HAS_WORK),停完作废他全部会话(当天就登不进)。
    店长只停用 = 角色 == "店长"
    if 角色 not in ("总部运营", "店长"): return 拒("WRONG_ROLE", f"改权限只有总部运营能做,当前角色:{角色 or '未知'}")
    if no == str((me or {}).get("no") or ""):
        return 拒("SELF_EDIT", "不能改自己的权限 —— 要改请找另一位总部运营" if not 店长只停用 else "不能停用自己 —— 要停请找总部运营")
    old = rows("SELECT no,name,role,shop,shop_code,status FROM staff WHERE no=?", no)
    if not old: return 拒("NO_STAFF", f"没有员工 {no}")
    old = old[0]
    if 店长只停用:
        想改 = {k for k in ("role", "shop", "status") if d.get(k) is not None and str(d.get(k)) != str(old[k] or "")}   # shop 传空串 = 要调成总部,也算想改
        if (想改 - {"status"}) or (d.get("status") or "") != "停用":
            return 拒("MANAGER_ONLY_OFF", "店长只能停用本店员工;开通、改角色、换门店要找总部运营")
        if old["status"] == "停用": return 拒("ALREADY_OFF", f"{old['name']} 已经是停用")
        我 = rows("SELECT shop_code FROM staff WHERE no=?", str((me or {}).get("no") or ""))
        if not 我 or not 我[0]["shop_code"] or 我[0]["shop_code"] != (old["shop_code"] or ""):
            return 拒("OTHER_SHOP", f"{old['name']} 不是你这家店的人 —— 店长只能停用本店员工")
        if old["role"] != "顾问":
            return 拒("ABOVE_ME", f"店长只能停用本店的顾问;{old['name']} 是{old['role']},要总部运营来停")
    新角色 = d.get("role") or old["role"]
    新状态 = d.get("status") or old["status"]
    新归属 = old["shop"] if d.get("shop") is None else str(d.get("shop") or "").strip()
    if 新角色 not in 角色级别: return 拒("BAD_ROLE", f"角色只能是 {' / '.join(角色级别)}")
    if 新状态 not in ("启用", "停用"): return 拒("BAD_STATUS", "状态只能是 启用 / 停用")
    我级 = 角色级别.get(角色, 0)
    if 角色级别[新角色] > 我级 or 角色级别.get(old["role"], 0) > 我级:
        return 拒("ABOVE_ME", f"不能把别人提到比自己高,也不能改比自己高的人(你是{角色})")
    with _conn() as _c:
        类, 码 = _SK.认得出(新归属, _SK.门店表(_c))
    if 新角色 in 门店角色 and 类 != "门店":
        return 拒("NEED_SHOP", f"{新角色}要挂在一家门店上(写成「SH001 静安旗舰店」这样)")
    if 新角色 == "工匠" and 类 != "工坊":
        return 拒("NEED_WORKSHOP", "工匠要挂在登记过的工坊上")
    if 新角色 in 总部角色 and 新归属:
        return 拒("HQ_NO_SHOP", f"{新角色}是总部岗位,不挂门店 —— 归属留空")
    动了人 = (新归属 != (old["shop"] or "")) or (新角色 != old["role"]) or (新状态 == "停用" and old["status"] != "停用")
    if 动了人:
        客 = rows("SELECT COUNT(*) n FROM customer WHERE advisor_no=?", no)[0]["n"]
        任 = rows("SELECT COUNT(*) n FROM schedule WHERE assignee_no=? AND status='有效'", no)[0]["n"]
        if (客 or 任) and (新归属 != (old["shop"] or "") or 新状态 == "停用" or old["role"] == "顾问"):
            return 拒("HAS_WORK", f"{old['name']} 名下还有 {客} 位客户、{任} 条没办完的任务 —— "
                                  f"先做客户转移 / 改派任务,再换门店、改角色或停用")
        if old["role"] == "店长" and rows("SELECT 1 FROM shop WHERE manager=? AND code=?", old["name"], old["shop_code"] or ""):
            if 新角色 != "店长" or 新归属 != old["shop"] or 新状态 == "停用":
                return 拒("IS_MANAGER", f"{old['name']} 是 {old['shop']} 的现任店长 —— 先在店铺资料里换店长,再降级、调走或停用")
    新值 = dict(role=新角色, shop=新归属, status=新状态)
    with _conn() as c:
        # ⚠️ SET 里「记进日志」的字段 = 员工字段名(shop_code 跟着 shop 走,updated_* 是戳)
        c.execute("UPDATE staff SET role=?,shop=?,status=?,shop_code=?,updated_by=?,updated=wnow() WHERE no=?",
                  (新角色, 新归属, 新状态, 码 if 类 == "门店" else None, (me or {}).get("no"), no))
    改了 = diff_fields(dict(old, shop=old["shop"] or ""), 新值, 员工字段名)
    下线 = _auth.作废(no) if 改了 else 0
    log_op(谁, "staff", no, "改权限", "已保存", True, "UPDATE",
           ";".join(f"{x['字段']} {x['改前'] or '空'}→{x['改后'] or '空'}" for x in 改了) or "无改动",
           {"role": 角色, "下线会话": 下线})
    log_edit(谁, (me or {}).get("no"), "员工", no, f"编辑权限 {no} {old['name']}", 改了)
    return dict(ok=True, code="UPDATE", id=no,
                reason=(f"已保存:{'、'.join(x['字段'] for x in 改了)}" + (f";{old['name']} 要重新登录才能用新权限" if 改了 else ""))
                       if 改了 else "没有改动(也留了一条记录)")


def reset_staff_pwd(no, me):
    """给员工重置口令(执行手册 W19,2026-11-17):回一个临时口令、**只回这一次**;对方下次登录必须先改密;他原来的会话全下线。

    谁能做:**只总部运营、不能给自己**(照 11-14 台账第四十五条第四组「改员工权限只总部运营」的口径;
    手册里「店长开通 / 停用本店员工」和那条拍板撞了,店长那半等用户另拍)。
    临时口令不进任何日志(进了等于写在台账里);日志只记「谁给谁重置了」。"""
    import auth as _auth
    no = str(no or "").strip(); 角色 = (me or {}).get("role"); 谁 = (me or {}).get("name") or "?"
    def 拒(码, 为何):
        log_op(谁, "staff", no or "?", "—", "重置口令", False, 码, 为何, {"role": 角色})
        return dict(ok=False, code=码, reason=为何)
    if 角色 != "总部运营": return 拒("WRONG_ROLE", f"重置口令只有总部运营能做,当前角色:{角色 or '未知'}")
    if no == str((me or {}).get("no") or ""): return 拒("SELF_EDIT", "不能重置自己的口令 —— 自己改走「改密」,忘了找另一位总部运营")
    old = rows("SELECT no,name,status FROM staff WHERE no=?", no)
    if not old: return 拒("NO_STAFF", f"没有员工 {no}")
    temp, 说 = _auth.set_temp_password(no)
    if not temp: return 拒("RESET_FAILED", 说)
    log_op(谁, "staff", no, "—", "重置口令", True, "PWD_RESET", f"给 {old[0]['name']} 重置口令,首登须改密;原有会话已下线", {"role": 角色})
    log_edit(谁, (me or {}).get("no"), "员工", no, f"重置口令 {no} {old[0]['name']}",
             [{"字段": "口令", "改前": "(原口令)", "改后": "(临时口令,首次登录必须改)"}])
    return dict(ok=True, code="PWD_RESET", temp=temp, reason=f"已给 {old[0]['name']} 重置;{说}")

def staff_list(q, 本店=None):
    kw=(q.get("q") or [""])[0].strip()
    ro=(q.get("role") or [""])[0]
    片, 参 = _店片(本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐):店里的人只看到本店员工
    rs=rows(f"SELECT no,name,role,shop,status,hired_at,updated_by,updated,login_name,fail_count,locked_until,last_login,adv_code,shop_code FROM staff WHERE {片} ORDER BY no",*参)  # 列名写死:staff 带 pwd_*,星号会把哈希和盐带出来(backend/staff_cred_check.py 盯着)
    if kw: rs=[r for r in rs if kw in r["no"] or kw in r["name"]]
    if ro: rs=[r for r in rs if r["role"]==ro]
    d=_page(rs,q)
    d["facets"]=dict(role=[r["v"] for r in rows("SELECT DISTINCT role v FROM staff ORDER BY v")])
    # PRD 第 8 章:角色 → 可执行操作的映射
    d["matrix"]={"顾问":["查看本人客户","新建跟进","新建预约"],
                 "店长":["顾问全部权限","客户转移","退款复核","补录 7 天内记录","发起客户合并"],
                 "财务":["退款财务复核(单笔≥1000元)","对账"],
                 "总部运营":["店长全部权限","审批客户合并","等级与积分人工调整","批量导出审批"]}
    return d

def schedule_list(q, 本店=None):
    kw=(q.get("q") or [""])[0].strip()
    stt=(q.get("status") or [""])[0]; ty=(q.get("type") or [""])[0]
    # 按门店划范围(用户 10-23 拍;11-11 补齐)。⚠️ 「到店」那一类 1.4 万条 shop 是空的(实测 11-11),
    # 只按 s.shop 筛会把它们全丢掉 —— 空着的按**经手顾问所在的店**归(到店是在顾问那家店发生的)
    片, 参 = _店片(本店, "s"); 片st, 参st = _店片(本店, "st")
    条 = "1=1" if 本店 is None else f"({片} OR (COALESCE(s.shop,'')='' AND {片st}))"
    # 跨店到访(用户 11-11 拍):到店类任务、客户档案在别家店的,只在任务还「有效」时可见;别的类型不动
    访, 访参 = _到访片(本店, "s.status", "c", 任务状态_进行中)
    访 = "1=1" if 本店 is None else (f"(s.customer_id IS NULL OR s.type NOT IN ({','.join('?' * len(到店类任务))}) OR {访})")
    访参 = [] if 本店 is None else [*到店类任务, *访参]
    rs=填顾问名(rows(f"""SELECT s.*, c.name cname FROM schedule s
               LEFT JOIN customer c ON s.customer_id=c.id
               LEFT JOIN staff st ON st.no=s.advisor_no WHERE {条} AND {访} ORDER BY s.start_ts DESC""",
               *([] if 本店 is None else 参 + 参st), *访参))
    if kw: rs=[r for r in rs if kw in r["id"] or kw in (r["cname"] or "")]
    if stt: rs=[r for r in rs if r["status"]==stt]
    if ty:  rs=[r for r in rs if r["type"]==ty]
    d=_page(rs,q)
    d["facets"]=dict(status=["有效","完结","取消","无效"],
                     type=[r["v"] for r in rows("SELECT DISTINCT type v FROM schedule ORDER BY v")])
    return d

# 设计稿的 10 个状态页签 vs 前端 PRD 11.1 的 6 个状态 —— 差集 D 实例
DESIGN_TABS=["全部","待确认","待付款","待审核","待生产","生产中","已生产","待发货","已发货","待完成","完成","取消"]
# 设计稿 10 个页签 → PRD 6 个状态的映射。**这不是「有 4 个没对应」,是多对一** ——
# 待审核/待生产/生产中 三个页签在 PRD 里都被归进「方案确认中」,
# 已生产/待发货 归进「待发货」,已发货/待完成 归进「待收货」。
# 订单表两个口径都存:status 是设计稿口径(页面筛选用),prd_status 是 PRD 口径(状态机用)。
TAB_MAP={"全部":None,"待确认":"待付款",
         "待付款":"待付款","待审核":"方案确认中","待生产":"方案确认中","生产中":"方案确认中",
         "已生产":"待发货","待发货":"待发货","已发货":"待收货","待完成":"待收货",
         "完成":"已完成","取消":"已关闭"}

def _图们(product_row):
    """这一款的图,**每一张都带出处**。

    ⚠️ **这是这段代码存在的主要理由。** 库里没有「实物照片」这一档 ——
    只有 AI 生成的效果图(`.png/.jpg/...`)和按属性现画的剪影(`.svg`)。
    > 一张现画的剪影,和一张 AI 效果图,**在那个图片框里长得一模一样** ——
    > 而顾问可能拿它给客户看,客户会以为那就是实物。

    `图来源()` 那段注释说的是同一件事:「『没做』和『做了』必须在界面上分得开,
    不能只有代码知道。」

    ⚠️ **地址结尾是 `.svg` 而出处可能是「生成图」,这两件事不矛盾** ——
    2026-10-06 我为此误判过一次。`/img/` 那一层按「**这一张出了没有**」决定
    发 png 还是现画 svg(地址不变,`content-type` 说实话),
    所以库里几千条 `.svg` 地址不用动。
    > 一个「地址和实际内容不一致」的 bug,和一个「刻意让地址保持稳定」的设计,
    > **在那个 `.svg` 后缀上长得一模一样** —— 差别要读那一层的代码才看得出。
    """
    import json as _j
    spu = product_row.get("spu")
    出 = {"主图": product_row.get("img_main"),
         "出处": 图来源(spu) if spu else None,
         "⚠️": "**两种都不是实物照片** —— 「生成图」是 AI 出的效果图,"
               "「示意图」是按商品属性现画的剪影。给客户看之前要说清"}
    for 键, 列 in (("细节图", "img_detail"), ("介绍图", "img_intro")):
        v = product_row.get(列)
        if not v:
            continue
        try:
            出[键] = _j.loads(v)
        except Exception:
            # ⚠️ 解析不了**不静默丢掉** —— 否则「这款没有细节图」和
            # 「那一列存了个解析不了的东西」在界面上长得一模一样。
            出[键] = {"⚠️ 解析不了": str(v)[:120]}
    return 出


def _补件上的商品(it):
    """给订单的每一件补上:商品信息 / 图(带出处) / **定制选了什么**。

    ## ⚠️ 定制内容是**按部件**的,不是一句话

    `item_part_choice` 一件可能有七八条:主身 / 袖 / 裙 / 内衬 × 面料 / 工艺,
    每条带材料、颜色、加价、说明。
    > 一句「定制:真丝素罗」和一张逐部件的清单,**在那个商品名上长得一模一样** ——
    > 而出了色差纠纷时,只有后者答得出「袖子当时选的是哪个色」。

    ## ⚠️ 两个加价都报,对不上**不调和**

    `ordr_item.custom_amount` 是客户实付的加价;
    逐条 `item_part_choice.amount` 加起来是选项标的加价。
    这两个数**应该相等**,而它们可以不等(改过选项、给过优惠、数据漂了)。
    > 一个「两个数恰好相等」的订单,和一个「我们只报了其中一个」的,
    > **在那一行加价上长得一模一样。**
    所以两个都给,不等时标出来 —— 不替它们挑一个。
    """
    spu = it.get("spu")
    if spu:
        p = rows("""SELECT spu, name, category, kind, status, base_price, unit,
                           gender, remark, img_main, img_detail, img_intro,
                           pattern, template FROM product WHERE spu=?""", spu)
        if p:
            pr = dict(p[0])
            it["商品"] = {k: pr.get(k) for k in
                        ("spu", "name", "category", "kind", "unit", "gender",
                         "pattern", "template")}
            # ⚠️ **商品标价和这一单实收不是一回事,而摆在一起会被读成「打了折」。**
            # 实测:这一款 `product.base_price` 是 56820,而订单行 `base_amount`
            # 是 4200 —— 差 13 倍(标价是整套、订单行按件/按当时的价)。
            # > 一个「商品当前标价」和一个「这一单当时的价」摆在一起而不说明,
            # > **在那两个数字上长得一模一样** —— 顾问会以为系统算错了,
            # > 或者更糟:以为给客户打过折,然后照着它去解释。
            it["商品"]["当前标价"] = pr.get("base_price")
            it["商品"]["⚠️ 当前标价不是这一单的价"] = (
                f"「当前标价」是商品现在的挂牌价;这一件当时的价看"
                f"`base_amount`({it.get('base_amount')})和 `total`"
                f"({it.get('total')})—— **两个数不该拿来相减当折扣**")
            # 「介绍」就是 remark —— 库里没有单独的长描述列,**不编一段出来**
            it["商品"]["介绍"] = pr.get("remark")
            it["图"] = _图们(pr)
            it["类目全路径"] = cat_paths().get(pr.get("category"))
    if it.get("sku"):
        k = rows("""SELECT code, spec, color, size, collar, price, img
                      FROM sku WHERE code=?""", it["sku"])
        if k:
            it["规格"] = dict(k[0])

    # ── 定制内容 ──────────────────────────────────────────────
    ch = rows("""SELECT kind, part, material, color, amount, note
                   FROM item_part_choice WHERE item_id=? ORDER BY part, kind""",
              it.get("id"))
    if ch:
        逐条 = [dict(x) for x in ch]
        标的 = round(sum(float(x.get("amount") or 0) for x in 逐条), 2)
        实付 = round(float(it.get("custom_amount") or 0), 2)
        it["定制内容"] = {
            "逐部件": 逐条,
            "部件数": len({x.get("part") for x in 逐条 if x.get("part")}),
            "选项标的加价合计": 标的,
            "订单行上的定制加价": 实付,
        }
        if abs(标的 - 实付) > 0.01:
            # ⚠️ **不调和,只报出来。** 哪个对要人去查(改过选项?给过优惠?)
            it["定制内容"]["⚠️ 两个加价对不上"] = (
                f"选项标的 {标的} vs 订单行上的 {实付},差 {round(实付 - 标的, 2)} —— "
                f"**不替它们挑一个**:可能是改过选项、给过优惠,也可能是数据漂了")
        if spu:
            pc = rows("SELECT xz, mt_opts, kf_opts, lead_days, note "
                      "FROM product_custom WHERE spu=?", spu)
            if pc:
                it["定制内容"]["这一款的可选范围"] = dict(pc[0])
    elif (it.get("custom_amount") or 0) > 0:
        # ⚠️ 收了定制加价**而一条部件选择都没有** —— 这是数据问题,要显形。
        # > 一件「没有定制明细」的定制品,和一件「标品」,
        # > **在那张订单上长得一模一样** —— 而前者收了钱却说不出收的是什么。
        it["定制内容"] = {"⚠️ 收了定制加价而没有部件明细":
                       f"这一件加价 {it['custom_amount']} 元,而 "
                       f"`item_part_choice` 里一条都没有 —— "
                       f"**这是数据问题,不是「没有定制」**"}
    return it


def chat_order_detail(oid, handler):
    """**聊天里点开一张订单卡片时,这张单的全部信息** —— 业务 2026-10-06 要的弹窗。

    ## ⚠️ 这个函数存在的全部理由是**权限在服务端再判一遍**

    卡片是工具按身份取数给的,前端只显示自己范围内那些。而弹窗要按订单号取数:
    > 一个「前端只显示自己范围内的卡片」的实现,和一个「服务端也拦住了」的,
    > **在界面上长得一模一样** —— 直到有人直接改 URL。

    所以这里**不信任何传进来的范围参数**,身份只从 Cookie 换
    (`_me`,和写口那套同一个地基)。

    ## 三档范围(和 `backend/api.py` 的 `_订单范围` 同一套口径)

        总部运营   全部门店
        店长       本店
        顾问       **他名下客户的单 ∪ 他经手下的单**(业务 2026-10-06 拍的并集)

    ⚠️ **看不到要和「不存在」分开报。**
    > 一句「订单不存在」和一句「这单不在你范围内」,**在界面上长得一模一样** ——
    > 而前者会让人去查数据,后者该去找店长。
    不过**对外都不泄露存在性**:两种都回 403 形状的 `看不到`,
    而**理由里分开说**(`为什么`)—— 既不骗自己人,也不告诉外人「这单存在」。
    """
    u = _me(handler)
    if not u:
        return {"看不到": True, "为什么": "没登录 —— 不知道你是谁就不知道该给你看什么"}
    r = rows("SELECT * FROM ordr WHERE id=?", oid)
    if not r:
        # ⚠️ 不存在也走同一个形状 —— 否则「存在但你看不到」和「不存在」
        # 可以靠两种不同的回复被区分出来,那本身就是一条信息泄露。
        return {"看不到": True, "为什么": "查不到这张单(可能不存在,也可能不在你范围内)"}
    o = r[0]
    # 判定在 `knowledge/order_scope`,**这儿一条判据都没有**。
    # 第一版我在这儿和 `backend/api.py` 各写了一份 ——
    # > 一份写在工具里的范围口径,和一份写在接口里的,**在各自的测试里都绿**,
    # > 而它们可以给出不同的名单:卡片列着而点开说看不到(顾问以为系统坏了),
    # > 或者更糟 —— 卡片没列而弹窗给得出来(那是一个拿 URL 就能捞数据的洞)。
    import sys as _s, os as _o
    _s.path.insert(0, _o.path.join(_o.path.dirname(_o.path.dirname(
        _o.path.abspath(__file__))), "knowledge"))
    import order_scope as _范
    cu = rows("SELECT advisor_no FROM customer WHERE id=?", o["customer_id"])
    归属 = cu[0]["advisor_no"] if cu else None
    role = u.get("role")
    能, 为什么 = _范.看得到吗(角色=role, 工号=u.get("no"), 门店=u.get("shop"),
                         单的门店=o["shop"], 单的顾问=o["advisor_no"],
                         客户归属顾问=归属)
    if not 能:
        return {"看不到": True, "为什么": 为什么}
    标 = _范.标(角色=role, 工号=u.get("no"),
              单的顾问=o["advisor_no"], 客户归属顾问=归属)

    明细 = rows("""SELECT id, sku, name, tag, price, qty, spu, base_amount,
                         custom_amount, total, wearer_id, pattern_version,
                         pattern_version_src FROM ordr_item WHERE order_id=?""", oid)
    for it in 明细:
        _补件上的商品(it)
    客 = rows("SELECT id, name, phone, level, shop FROM customer WHERE id=?",
             o["customer_id"])
    # ⚠️ 手机号**脱敏**(和别处同一条规矩:对外只给脱敏手机号)
    if 客:
        客 = dict(客[0])
        import mask as _mk      # 打码只认 管理后台/docs/口径/敏感字段清单.json(用户 11-22 拍:手机前三后四、固话前三后三)
        ph = 客.get("phone") or ""
        客["phone"] = _mk.手机(ph) if ph else None
    else:
        客 = None
    return {
        "订单": dict(o), "客户": 客, "明细": 明细, "我的标": 标,
        "看的范围": _范.范围话(角色=role, 门店=u.get("shop")),
        "⚠️ 口径": "这里的权限是**服务端重判的**,不信前端传来的任何范围 —— "
                 "一个只在前端过滤的实现,和一个服务端也拦住了的,"
                 "在界面上长得一模一样",
    }


def order_list(q, 本店=None):
    kw=(q.get("q") or [""])[0].strip()
    tab=(q.get("tab") or ["全部"])[0]
    kind=(q.get("kind") or [""])[0]; src=(q.get("source") or [""])[0]
    片, 参 = _店片(本店, "o")   # 按门店划范围(用户 10-23 拍;11-11 补齐):列表和下面的页签计数都只算本店
    片0, 参0 = _店片(本店)
    # 11-17(执行手册 W45 分页那半):筛和翻页都在 SQL 里做,只把这一页取进内存。
    # 原来整张 ordr(2.6 万行)LEFT JOIN 客户全读进来再 Python 筛、再切页 —— 实测空筛一次 511 ms;
    # 筛只看订单本身的字段,显示的内容一样;判据在 order_list_check(明细只给这一页)和 page_smoke。
    # 关键词用 instr(逐字包含,和 Python 的 `in` 一样大小写敏感);同一秒的单按单号兜底排序,翻页才不会串行
    条, 参数 = [片], list(参)
    if kw: 条.append("(instr(o.id, ?) > 0 OR instr(COALESCE(c.name, ''), ?) > 0)"); 参数 += [kw, kw]
    if kind: 条.append("o.kind=?"); 参数.append(kind)
    if src:  条.append("o.source=?"); 参数.append(src)
    # status 存的就是设计稿口径,直接按页签筛
    unmapped = tab != "全部" and tab not in TAB_MAP
    if tab != "全部": 条.append("o.status=?"); 参数.append(tab)
    哪些 = " AND ".join(条)
    page, per, st = _页参(q)
    total = rows(f"SELECT COUNT(*) c FROM ordr o LEFT JOIN customer c ON o.customer_id=c.id WHERE {哪些}", *参数)[0]["c"]
    rs=rows(f"""SELECT o.*, c.name cname FROM ordr o LEFT JOIN customer c
               ON o.customer_id=c.id WHERE {哪些} ORDER BY o.created DESC, o.id DESC LIMIT ? OFFSET ?""", *参数, per, st)
    d=_页(rs, total, page, per)
    # 明细和顾问名**只给这一页**取(10-21):原来对全部 26560 张单各查一次明细、再整表补顾问名,最后只显示 100 张 ——
    # 一页要 17 秒,后台订单页和页面冒烟都被它拖住(冒烟限时内翻不完 5 页,报成「找不到有确认书的单」)。
    # 筛选只看订单本身的字段,不看明细,所以先筛先分页、再补,显示的内容一样
    填顾问名(d["rows"])
    for r in d["rows"]:
        r["items"]=rows("""SELECT sku,name,tag,price,qty,spu,base_amount,custom_amount,total
                           FROM ordr_item WHERE order_id=?""",r["id"])
    d["tabs"]=[dict(name=t,mapped=(t in TAB_MAP),
                    prd=TAB_MAP.get(t) or ("全部" if t=="全部" else None)) for t in DESIGN_TABS]
    d["tab"]=tab; d["unmapped"]=unmapped
    d["facets"]=dict(kind=[r["v"] for r in rows("SELECT DISTINCT kind v FROM ordr")],
                     source=[r["v"] for r in rows("SELECT DISTINCT source v FROM ordr ORDER BY v")])
    d["prd_states"]=["待付款","方案确认中","待发货","待收货","已完成","已关闭"]
    # 11-17:原来 6 + 12 条 COUNT 各扫一遍表(每条 2–4 ms,合起来占这个接口一半时间),改成两条 GROUP BY 各扫一遍;形状不变,没有的状态照旧是 0
    按状态={r["s"]:r["c"] for r in rows(f"SELECT prd_status s, COUNT(*) c FROM ordr WHERE {片0} GROUP BY prd_status",*参0)}
    d["counts"]={s:按状态.get(s,0) for s in d["prd_states"]}
    # 每个设计稿页签下有多少单 —— 用来证明「多对一」而不是「筛不出数据」
    按页签={r["s"]:r["c"] for r in rows(f"SELECT status s, COUNT(*) c FROM ordr WHERE {片0} GROUP BY status",*参0)}
    d["tab_counts"]={t:按页签.get(t,0) for t in DESIGN_TABS if t!="全部"}
    d["tab_counts"]["全部"]=sum(按页签.values())
    return d

def cat_paths():
    """三级类目的全路径 —— 设计稿详情页写作「类目一-类目二-类目三」"""
    cs={r["code"]:r for r in rows("SELECT code,name,parent FROM category")}
    out={}
    for code,r in cs.items():
        parts=[]; cur=r
        while cur:
            parts.insert(0,cur["name"]); cur=cs.get(cur["parent"])
        out[code]="-".join(parts)
    return out

def 图来源(spu):
    """这一款的主图是**出好的真图**还是**现画的示意图**。

    ⚠️ 页面上这两种长得都挺正常,不标的话半年后有人问「商品图做完了吗」,
    他翻几页看到的都是图,会以为做完了 —— 而实际只有一小部分是真的。
    **「没做」和「做了」必须在界面上分得开**,不能只有代码知道。
    """
    d = os.path.join(HERE, "static", "img")
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        if os.path.isfile(os.path.join(d, f"{spu}-main{ext}")):
            return "生成图"          # AI 生成的效果图 —— **不是实物照片**,页面要标
    return "示意图"                  # 按商品属性现画的剪影


def 真图覆盖():
    """→ (有真图的款数, 商品总数)。按**商品**算,不按张数 —— 一款缺一张,它的详情页就是混搭的。"""
    n = 0
    for r in rows("SELECT spu FROM product"):
        n += 图来源(r["spu"]) == "生成图"
    return n, rows("SELECT COUNT(*) c FROM product")[0]["c"]


def product_list(q):
    kw=(q.get("q") or [""])[0].strip()
    f={k:(q.get(k) or [""])[0] for k in ("kind","status","category","gender")}
    rs=rows("""SELECT p.*, c.name cat_name FROM product p
               LEFT JOIN category c ON p.category=c.code ORDER BY p.spu""")
    for r in rs:
        sk=rows("SELECT stock,locked,status FROM sku WHERE spu=?",r["spu"])
        r["sku_n"]=len(sk); r["stock"]=sum(x["stock"] for x in sk)
        r["locked"]=sum(x["locked"] for x in sk)
        r["avail"]=r["stock"]-r["locked"]
        r["sold"]=rows("SELECT COUNT(*) c FROM ordr_item WHERE sku=?",r["spu"])[0]["c"]
    if kw: rs=[r for r in rs if kw in r["spu"] or kw in r["name"]]
    for k,v in f.items():
        if v: rs=[r for r in rs if r.get(k)==v]
    rs=_sort(rs,q,{"spu","name","base_price","stock","avail","updated"})
    d=_page(rs,q)
    # 只列末级类目(没有子节点的),否则筛选框里会混进一二级
    _leaf=[r["code"] for r in rows("""SELECT code FROM category c WHERE NOT EXISTS
             (SELECT 1 FROM category x WHERE x.parent=c.code) ORDER BY code""")]
    d["facets"]=dict(kind=["标品","定制品"],status=["上架","下架"],
      gender=["女","男","童","通用"],category=_leaf)
    d["catnames"]=cat_paths()
    for r in d["rows"]:
        r["img_src"]=图来源(r["spu"])
    有, 总 = 真图覆盖()
    d["img_cover"]=dict(有=有, 总=总)
    return d

# ── 图片字段的两种形状 ────────────────────────────────────────────────
# 设计稿要的是:
#   轮播图  分**端**(小程序用 / ipad用),各一套
#   详情图  分**组**(商品信息 / 保养 / 送货与退货),组名可自定义、可加新组
# 而原来两个字段都是平数组,表达不了。
#
# ⚠️ **读的时候两种都认。** 换格式最容易出的事是「新代码 + 旧数据」——
# 而旧数据不会报错,只会让页面上少一块图,**看起来像没上传过**。
def 读轮播图(v):
    """→ {"小程序": [...], "ipad": [...]}。旧的平数组当成「小程序」那一套。"""
    try: d = json.loads(v or "[]")
    except Exception: return {"小程序": [], "ipad": []}
    if isinstance(d, list):
        return {"小程序": d, "ipad": []}
    return {"小程序": d.get("小程序") or [], "ipad": d.get("ipad") or []}


def 读详情图(v):
    """→ [{"组名": ..., "图": [...]}]。旧的平数组当成一个叫「商品信息」的组。"""
    try: d = json.loads(v or "[]")
    except Exception: return []
    if isinstance(d, list) and (not d or isinstance(d[0], str)):
        return [{"组名": "商品信息", "图": d}] if d else []
    return [g for g in d if isinstance(g, dict)]


def craft_doc(order_id):
    """**工艺文档** —— 车间照着做、客户照着核的那一张。

    设计交互稿里这张表的列叫「位置 / 工艺 / 颜色 / 定制部件金额」,
    而那一列的**值是「真丝」—— 那是面料,不是工艺**。
    库里 `craft` 把「工艺」(45 条)和「材质」(45 条)分得很清,
    混着叫会让车间不知道该看哪张表。所以这里这一列叫「**面料**」。

    位置用 `knowledge/part.py` 那一套 —— 2026-09-14 裁决:
    交互稿里 pad 写「上身 / 袖子」而这张文档写「领口 / 裙摆」,两套对不上,
    **以 part.py 为准**。
    """
    o = rows("SELECT * FROM ordr WHERE id=?", order_id)
    if not o:
        return {"error": "订单不存在"}
    o = dict(o[0])
    o["items"] = []
    for it in rows("SELECT * FROM ordr_item WHERE order_id=? ORDER BY id", order_id):
        it = dict(it)
        # 按**部位**归拢,一个部位一块 —— 而不是面料一串、工艺一串。
        # 车间是按部位干活的:做领口的人要一眼看到「领口用什么料、做什么绣」。
        _ch = rows("SELECT kind,part,material,color,amount,note FROM item_part_choice "
                   "WHERE item_id=? ORDER BY id", it["id"])
        _g = {}
        for x in _ch:
            b2 = _g.setdefault(x["part"], {"部位": x["part"], "面料": None,
                                           "颜色": None, "工艺": [], "金额": 0.0,
                                           "说明": None})
            if x["kind"] == "面料":
                b2["面料"], b2["颜色"], b2["说明"] = x["material"], x["color"], x["note"]
            else:
                b2["工艺"].append(x["material"])
            b2["金额"] = round(b2["金额"] + (x["amount"] or 0), 2)
        it["choices"] = _ch
        it["parts"] = list(_g.values())
        # 量体:按这一行的着装人取,**取不到要说「没量过」,不能显示空表** ——
        # 空表和「量过但都是 0」在纸上长得一样,而车间会照着裁。
        it["measures"] = rows(
            "SELECT mi.name, r.value, mi.unit FROM measure_rec r "
            "JOIN measure_item mi ON mi.code=r.item "
            "WHERE r.wearer_id=? ORDER BY mi.sort", it.get("wearer_id") or "-")
        w = rows("SELECT name,gender,birthday FROM wearer WHERE id=?",
                 it.get("wearer_id") or "-")
        it["wearer"] = dict(w[0]) if w else None
        # **车间照着这张纸裁,所以这张纸上必须写清用的是版型的哪一版。**
        # 版型是会改的(客户体型超出档差范围就要改版),而改完之后
        # 一张三个月前的工艺文档和今天的长得一模一样。
        # ⚠️ 版本取的是**订单行上的快照**,不是现在那一版 ——
        # 现算会给出「今天」那一版,而车间当初裁的是「那天」那一版。
        # 回填的要标出来:**一个回填的快照假装是当时记的,就是在撒谎。**
        _pv = rows("SELECT p.code, p.name, p.version FROM product pr "
                   "JOIN pattern p ON p.code=pr.pattern WHERE pr.spu=?",
                   it.get("spu") or "-")
        if _pv:
            用 = it.get("pattern_version")
            it["pattern"] = {
                "编码": _pv[0]["code"], "名称": _pv[0]["name"],
                "下单时的版本": (f"v{用}" if 用 else "**没记**"),
                "来源": it.get("pattern_version_src") or "下单时记的",
                "现在是": f"v{_pv[0]['version']}",
                "提醒": (None if (用 and 用 == _pv[0]["version"]) else
                         "⚠️ **这一单用的版本和现在的不是同一版** —— "
                         "按现在这一版裁会和当初不一致"),
            }
        o["items"].append(it)
    # 备注的署名从编辑日志派生 —— 和商品详情页同一条:不另存一份
    e = rows("SELECT ts,actor FROM edit_log WHERE target=? ORDER BY id DESC LIMIT 1",
             order_id)
    o["remark_by"] = e[0]["actor"] if e else None
    o["remark_at"] = e[0]["ts"] if e else None
    return o



def rush_compare(order_id, need=None):
    """**交期方案比较**(复审 V3 · 5.4,用户 12-02 拍放在工艺文档页)。只读。

    这张订单每件定制品:版型(商品登记的版型)、面料(主身那块,没有主身取第一块)、工艺(去重)→
    knowledge/leadtime.rush_options 先倒推赶不赶得上,赶不上就把四种加急办法各重算一遍。
    **目标日期**:库里没有「客户要哪天穿」这一列(has_wear_date 全空),所以默认拿工厂最新承诺完工日,
    店员可以改成客户说的日子(?need=YYYY-MM-DD)。尺码按 M 算 —— 尺码只进用料、不进工期(试过 S / XL 天数一样)。
    取不全(版型没登记 / 面料没选 / 名字认不出)就照实写缺哪样,不硬算。"""
    import datetime as _dt
    import leadtime as _lt
    import factory_inbox as _fi
    o = rows("SELECT id, kind, status, paid_at, created FROM ordr WHERE id=?", order_id)
    if not o:
        return {"error": "订单不存在"}
    今 = _wtoday()
    # 工期从下单那天起算全程(付了款算付款那天,没付按建单那天);还没下单的(待付款)从今天起算
    起 = ((o[0]["paid_at"] or "")[:10] or (o[0]["created"] or "")[:10] or 今) if o[0]["status"] != "待付款" else 今
    承诺 = None
    try:
        with _cl.closing(_fi._c()) as _c:
            承诺, _ = _fi._最新承诺(_c, order_id)
    except Exception:          # noqa: BLE001 —— 工厂回传表不在也不影响手填日期
        承诺 = None
    目标 = (need or "").strip() or (承诺 or "")[:10]
    出 = {"订单": order_id, "今天": 今, "承诺完工日": 承诺, "目标日期": 目标 or None,
          "目标从哪来": "店员填的" if (need or "").strip() else ("工厂最新承诺完工日" if 承诺 else None),
          "从哪天算": 起, "件": [],
          "提醒": ("这一单已经开做(" + o[0]["status"] + "),换面料 / 简化工艺多半来不及改,方案只供和工厂、客户商量时参考"
                 if o[0]["status"] in ("生产中", "已生产", "已发货") else None)}
    if o[0]["kind"] != "定制品订单":
        出["说明"] = "标品不走生产,没有交期方案可比"
        return 出
    if not 目标:
        出["说明"] = "还没有承诺完工日(工厂没回接单或还没进生产);填客户要的日子再算"
        return 出
    try:
        _dt.date.fromisoformat(目标)
    except ValueError:
        return {"error": "日期要写成 2026-12-20 这样"}
    名 = backend._names()
    for it in rows("SELECT i.id, i.name, p.pattern FROM ordr_item i LEFT JOIN product p ON p.spu=i.spu "
                   "WHERE i.order_id=? AND i.tag='定制品' ORDER BY i.id", order_id):
        选 = rows("SELECT kind, part, material FROM item_part_choice WHERE item_id=? ORDER BY id", it["id"])
        面 = [x for x in 选 if x["kind"] == "面料" and x["material"]]
        面料 = next((x["material"] for x in 面 if x["part"] == "主身"), 面[0]["material"] if 面 else None)
        工艺 = list(dict.fromkeys(x["material"] for x in 选 if x["kind"] == "工艺" and x["material"]))
        件 = {"商品": it["name"], "版型": it["pattern"], "面料": 面料, "工艺": 工艺, "尺码": "M(只影响用料,不影响工期)"}
        缺 = ([] if it["pattern"] else ["商品没登记版型"]) + ([] if 面料 else ["没选面料"])
        m = kcs = None
        if 面料:
            m, e = backend._resolve(面料, "材质")
            if e: 缺.append(f"面料「{面料}」认不出:{e}")
        kcs = []
        for k in 工艺:
            r2, e2 = backend._resolve(k, "工艺")
            if e2: 缺.append(f"工艺「{k}」认不出:{e2}")
            else: kcs.append(r2["code"])
        if 缺:
            件["缺"] = 缺
        else:
            件["比较"] = _lt.rush_options(目标, 起, pattern=it["pattern"], size="M", material=m["code"], crafts=kcs,
                                        scope="局部", workers=2, craft_names=名, from_date=起)
        出["件"].append(件)
    if not 出["件"]:
        出["说明"] = "这张订单里没有定制品行"
    return 出


def product_detail(spu):
    r=rows("""SELECT p.*, c.name cat_name FROM product p
              LEFT JOIN category c ON p.category=c.code WHERE p.spu=?""",spu)
    if not r: return {"error":"商品不存在"}
    p=r[0]
    p["cat_path"]=cat_paths().get(p["category"],"")
    # **备注是谁写的、什么时候写的 —— 从编辑日志派生,不加两列。**
    # 设计稿在备注旁边标着操作人和时间(李天芳 2025-07-20 03:50)。
    # 加 `remark_by` / `remark_at` 两列当然做得到,但那就是**同一个事实两个来源**:
    # 日志里已经记着「备注 X → Y、谁、什么时候」,再存一份必然会漂
    # —— 有人直接改库、或者某条写入路径忘了同步,两边就对不上,而**不会报错**。
    # 派生的代价是多一次查询,收益是**不可能不一致**。
    _rm = rows("SELECT ts,actor FROM edit_log WHERE obj='商品' AND target=? "
               "AND changes LIKE '%备注%' ORDER BY id DESC LIMIT 1", spu)
    p["remark_by"] = _rm[0]["actor"] if _rm else None
    p["remark_at"] = _rm[0]["ts"] if _rm else None
    # 设计稿右侧那块「量体模板」显示的是**适用模板 + 字段列表** ——
    # 只显示模板名的话,看的人还要跳到另一个页面才知道这件衣服要量哪几项。
    p["tpl_items"]=[]
    if p.get("template"):
        _tc=str(p["template"]).split(" ")[0]
        p["tpl_items"]=[r["name"] for r in rows(
            "SELECT mi.name FROM tpl_item ti JOIN measure_item mi ON mi.code=ti.item "
            "WHERE ti.tpl=? ORDER BY ti.sort",_tc)]
    # ── 分部位可选料(设计稿的「部件」块)──────────────────────────
    import importlib.util as _ilu, os as _os
    _ps = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                        "knowledge", "part.py")
    _sp = _ilu.spec_from_file_location("part", _ps); _part = _ilu.module_from_spec(_sp)
    _sp.loader.exec_module(_part)
    _c2p = _conn()
    _po = rows("SELECT part,material,sort FROM part_option WHERE spu=? "
               "AND kind='面料' ORDER BY sort,material", spu)
    _by = {}
    for r in _po:
        _by.setdefault(r["part"], []).append(r["material"])
    # 每个部位吃多少米、这个数是估的还是版师核过的 —— **一起带出来**。
    # 只给米数不给来源的话,看的人会当成实测值去报价。
    _pt2 = p.get("pattern")
    p["parts"] = []
    for b in _part.部位顺序:
        if b not in _by:
            continue
        米, 源 = _part.部位用料(_c2p, _pt2, b) if _pt2 else (None, None)
        p["parts"].append(dict(部位=b, 可选材质=_by[b], 用料米=米, 用料来源=源))
    # **报价口径要跟着数据一起出** —— 只写在文档里的话,
    # 看页面的人不会去翻文档,而他会直接把这个价报给客户。
    p["part_note"] = _part.报价口径 if p["parts"] else ""
    if p["parts"]:
        # **按部位分摊算料费** —— 不再取「最贵那种料」当上限。
        # 每个部位取它自己可选料里最贵的(客户还没选),乘这个部位的米数。
        _prices = {r["name"]: r["price"] for r in rows("SELECT name,price FROM material")}
        _sum, _估 = 0.0, False
        for g in p["parts"]:
            _hit = [_prices[m] for m in g["可选材质"] if m in _prices]
            if _hit and g.get("用料米"):
                _sum += max(_hit) * g["用料米"]
            if g.get("用料来源") != "版师":
                _估 = True
        p["part_fabric_cost"] = round(_sum, 2)
        p["part_cost_est"] = _估
    _c2p.close()
    # ── 打版图 ──────────────────────────────────────────────────────
    # **不存文件,给的是现画的地址**:版型或号型一改,图跟着改。
    # 号型从 size_spec 现读 —— 写死 S/M/L 的话,童装(110–150)和均码就少一半。
    p["draft"]=None
    if p.get("pattern"):
        _sz=[r["size"] for r in rows(
            "SELECT DISTINCT size FROM size_spec WHERE pattern=? ORDER BY "
            "CASE size WHEN 'S' THEN 1 WHEN 'M' THEN 2 WHEN 'L' THEN 3 WHEN 'XL' THEN 4 ELSE 5 END, size",
            p["pattern"])]
        _pc=rows("SELECT name,qty FROM pattern_piece WHERE pattern=? ORDER BY name",p["pattern"])
        if _sz and _pc:
            p["draft"]=dict(pattern=p["pattern"], sizes=_sz,
                            pieces=[f"{r['name']}×{r['qty']}" for r in _pc],
                            url={z:f"/pattern/{p['pattern']}-{z}.svg" for z in _sz})
    p["img_src"]=图来源(spu)
    p["banner"]=读轮播图(p.get("img_detail"))
    p["intro_groups"]=读详情图(p.get("img_intro"))
    p["skus"]=rows("SELECT * FROM sku WHERE spu=? ORDER BY code",spu)
    p["orders"]=rows("""SELECT o.id,o.status,o.created,o.amount FROM ordr o
                        JOIN ordr_item i ON i.order_id=o.id WHERE i.sku=?
                        ORDER BY o.created DESC LIMIT 10""",spu)
    p["logs"]=rows("SELECT * FROM op_log WHERE target=? ORDER BY id DESC LIMIT 20",spu)
    # **资料编辑日志** —— 和上面那条不是一回事:
    # `op_log` 回答「这次操作允不允许」(含被拒的),`edit_log` 回答
    # 「这个商品被谁改过什么」。商品详情页上那块日志要的是后者。
    p["edits"]=rows("SELECT ts,actor,title,source,changes FROM edit_log "
                    "WHERE obj='商品' AND target=? ORDER BY id DESC LIMIT 30",spu)
    # 定制品的可选项:形制 + 可选面料 + 可选工艺。
    # 每一对「面料 × 工艺」的相容判定一并带出来 —— 顾问在商品页就能看到哪些组合要留意,
    # 不必等到配置页被拦才知道。
    pc=rows("SELECT * FROM product_custom WHERE spu=?",spu)
    if pc:
        d=dict(pc[0])
        mts=[x for x in (d.get("mt_opts") or "").split(",") if x]
        kfs=[x for x in (d.get("kf_opts") or "").split(",") if x]
        n2c={r["name"]:r["code"] for r in rows("SELECT code,name FROM craft")}
        cb={(r["craft"],r["material"]):r for r in rows("SELECT * FROM craft_combo")}
        grid=[]
        for k in kfs:
            for m in mts:
                hit=cb.get((n2c.get(k),n2c.get(m)))
                grid.append(dict(craft=k,material=m,
                                 verdict=hit["verdict"] if hit else "未定义",
                                 reason=hit["reason"] if hit else "相容矩阵尚未录入这一格,须转工艺负责人确认"))
        d["combo"]=grid
        d["undef"]=sum(1 for g in grid if g["verdict"]=="未定义")
        p["custom"]=d
    return p

def category_tree():
    all_=rows("SELECT * FROM category ORDER BY sort")
    top=[c for c in all_ if not c["parent"]]
    for t in top:
        t["children"]=[c for c in all_ if c["parent"]==t["code"]]
        for ch in t["children"]:
            ch["n"]=rows("SELECT COUNT(*) c FROM product WHERE category=?",ch["code"])[0]["c"]
        t["n"]=sum(ch["n"] for ch in t["children"])
    return top

def _预警派单(me, 类型):
    """预警页上「从这行派单」要的两样:这个人能不能派、能派给谁。**和写口同一个口径**(tasks.pool_for),
    页面不自己判角色 —— 页面判的只是按钮显不显示,真拦在写口。"""
    import tasks as _tk
    if not me or me.get("role") not in _tk.MANAGER_ROLES:
        return dict(能派=False, 可派=[])
    return dict(能派=True, 可派=[dict(no=x["no"], name=x["name"], role=x["role"])
                                 for x in _tk.pool_for(类型, me)])


def stock_list(q, me=None):
    import alert_dispatch as _ad
    kw=(q.get("q") or [""])[0].strip()
    low=(q.get("low") or [""])[0]
    rs=rows("""SELECT s.*, p.name pname, p.kind FROM sku s
               JOIN product p ON s.spu=p.spu ORDER BY s.code""")
    for r in rs: r["avail"]=r["stock"]-r["locked"]
    if kw: rs=[r for r in rs if kw in r["code"] or kw in r["pname"]]
    if low=="是": rs=[r for r in rs if r["avail"]<=_sa.快没了_件数]
    rs=_sort(rs,q,{"code","stock","avail","price"})
    d=_page(rs,q); d["facets"]=dict(low=["是","否"])
    # 预警档位 + 已跟进(复审第 4 节 D):档位按 stockalert.档 现算,只给这一页的行挂跟进情况
    _c=_ad._c()
    try: 档=_ad.全部sku档(_c)
    finally: _c.close()
    跟=_ad.跟进情况("库存预警",[r["code"] for r in d["rows"]])
    for r in d["rows"]:
        r["档位"]=档.get(r["code"])
        r["可派"]=r["档位"] in _ad.可派档
        if r["code"] in 跟: r["跟进"]=跟[r["code"]]
    d["派单"]=_预警派单(me,"补货跟进")
    d["alert"]=len([r for r in rows("SELECT stock,locked FROM sku") if r["stock"]-r["locked"]<=_sa.快没了_件数])
    return d

def measure_items(q):
    rs=rows("SELECT * FROM measure_item ORDER BY sort")
    for r in rs:
        r["used"]=rows("SELECT COUNT(DISTINCT tpl) c FROM tpl_item WHERE item=?",r["code"])[0]["c"]
    return dict(rows=rs,total=len(rs))

def measure_tpls(q):
    kw=(q.get("q") or [""])[0].strip(); stt=(q.get("status") or [""])[0]
    rs=rows("SELECT * FROM measure_tpl ORDER BY code")
    names={r["code"]:r["name"] for r in rows("SELECT code,name FROM measure_item")}
    for r in rs:
        its=rows("SELECT item FROM tpl_item WHERE tpl=? ORDER BY sort",r["code"])
        r["items"]=[names.get(x["item"],x["item"]) for x in its]
        r["item_codes"]=[x["item"] for x in its]
        r["used"]=rows("SELECT COUNT(*) c FROM product WHERE template LIKE ?",f"{r['code']}%")[0]["c"]
        r["recs"]=rows("SELECT COUNT(DISTINCT customer_id) c FROM measure_rec WHERE tpl=?",r["code"])[0]["c"]
    if kw: rs=[r for r in rs if kw in r["name"] or kw in r["code"]]
    if stt: rs=[r for r in rs if r["status"]==stt]
    d=_page(rs,q); d["facets"]=dict(status=["启用","停用"]); return d

# ── 运费表(业务 2026-10-12:分区固定价 + 满额免邮,运营后台可配)─────────────
#
# 判定口径全在 `knowledge/freight.py`,**这儿不抄一份** ——
# 页面只负责取数、校验、写回。
# 读表只有一处:`order_write.运费表()` —— 开单收的和这一页试算的必须是同一个读法
def _freight_zones_raw():
    import order_write as _ow
    return _ow.运费表()[0]


def _freight_free_over():
    import order_write as _ow
    return _ow.运费表()[1]


def freight_zones(q):
    """运费表这一页。**带着「这条规则管得到几单」那个数一起给** ——

    这张表真正收得到运费的只有 6.1% 的单(江浙沪占 82% 免邮、满额又免一批)。
    光给一张能改的表,看不出改它影响多大;而一个配错的区**每一单都是一次客诉**。
    """
    import freight as F
    zs = _freight_zones_raw()
    门 = _freight_free_over()
    行, 话 = F.查区域表(zs)
    # 每个区现在挂着多少客户 —— 改价之前要看得见影响面
    省到区 = {}
    for z in zs:
        for pv in F.省份清单(z["省份"]):
            省到区[pv] = z["区域"]
    兜底名 = next((z["区域"] for z in zs if z["兜底"]), None)
    计 = {z["区域"]: 0 for z in zs}
    for r in rows("SELECT province, COUNT(*) n FROM customer "
                  f"WHERE COALESCE(province,'')<>'' AND {_人头()} GROUP BY province"):   # 按人(10-14)
        计[省到区.get(F.规范省份(r["province"]), 兜底名)] = \
            计.get(省到区.get(F.规范省份(r["province"]), 兜底名), 0) + r["n"]
    for z in zs:
        z["挂着多少客户"] = 计.get(z["区域"], 0)
    # 试算几个样例,让人一眼看出这张表现在是什么行为(不用去下单验)
    # ⚠️ **「没省份」那一条必须在样例里。** 它是唯一会「要人确认」的分支,
    # 而一个在页面上看不见的分支,和一个不存在的分支,**在这一页上长得一模一样**。
    试 = [dict(省=sp, 货品金额=amt,
               结果=F.算运费(sp, amt, zs, 门))   # 门槛没配就让它报「算不出来」,不补 0(补 0 = 满 0 免邮)
          for sp, amt in (("上海市", 500), ("安徽省", 500), ("新疆维吾尔自治区", 500),
                          ("安徽省", 2500), ("广东省", 500), ("", 500))]
    # 挂着 0 客户的区:**它配得对不对,现在验不到** ——
    # 这是「空集合上所有性质都成立」在一张配置表上的样子
    空区 = [z["区域"] for z in zs if not z["挂着多少客户"]]
    return dict(rows=zs, total=len(zs), 满额免邮门槛=门,
                表配得对吗=dict(行不行=行, 说明=话),
                覆盖面=F.这张表管得到哪些单(),
                试算=试,
                挂着0客户的区=dict(
                    有哪些=空区,
                    要紧=("这几个区现在**一个客户都没有** —— 它们配得对不对,"
                          "在这个库上**验不到**(空集合上所有性质都成立)。"
                          "不是错,但别把「没报错」读成「配对了」"
                          if 空区 else None)),
                口径=dict(算法="满额免邮压过区域价;否则按收货省份找区取价",
                          哪个金额="**货品金额**(不是含运费的合计)—— "
                                   "用合计会绕回自己:运费加上去刚好够门槛 → 免运费 → 又不够门槛",
                          地址不明=F.地址不明怎么办,
                          历史订单="**只管新单,历史不动**(用户 2026-10-12 拍)—— "
                                   "老订单当时确实收了那笔运费,改了等于篡改账本"))


def save_freight(d, actor, role):
    """改运费表(区域增删改 / 改满额门槛)。

    ⚠️ **校验的是「改完之后的整张表」,不是这一行。**
    「兜底只能有一个」「同一个省不许登记在两个区」都是**表级**约束 ——
    逐行校验根本看不见它们,而配出来的表会在某个省份上静默取错价。
    """
    import freight as F
    if role not in ("总部运营",):
        return dict(ok=False, code="WRONG_ROLE",
                    reason=f"运费表只有总部运营能改(它是全店收钱的口径),当前角色:{role}")
    动作 = (d.get("action") or "").strip()
    zs = _freight_zones_raw()
    门 = _freight_free_over()

    if 动作 == "门槛":
        try:
            新门 = float(d.get("free_over"))
        except (TypeError, ValueError):
            return dict(ok=False, code="BAD_NUMBER",
                        reason=f"满额免邮门槛要填一个数,收到「{d.get('free_over')}」")
        if 新门 < 0:
            return dict(ok=False, code="BAD_NUMBER", reason="门槛不能是负数")
        with _conn() as c:
            c.execute("UPDATE freight_rule SET free_over=?,updated_by=?,updated=wnow() "
                      "WHERE id=1", (新门, d.get("actor_no") or "—"))
        log_edit(actor, d.get("actor_no"), "运费表", "满额免邮门槛", "改满额免邮门槛",
                 [{"字段": "满额免邮门槛", "改前": 门, "改后": 新门}], d.get("source") or "后台")
        log_op(actor, "freight_rule", "1", "—", "改门槛", True, "UPDATE",
               f"满额免邮门槛 {门} → {新门}", {})
        影响 = rows("SELECT COUNT(*) c FROM ordr WHERE COALESCE(goods_amount,0)>=? "
                    "AND COALESCE(goods_amount,0)<?",
                    min(门 or 0, 新门), max(门 or 0, 新门))[0]["c"]
        return dict(ok=True, code="UPDATE",
                    reason=f"满额免邮门槛 {门} → {新门}。**只对新单生效,历史不动**。"
                           f"参照:历史上有 {影响} 单落在这两个门槛之间")

    zone = (d.get("zone") or "").strip()
    if not zone:
        return dict(ok=False, code="NEED_ZONE", reason="区域名必填")

    # 先在内存里把表改成「改完之后的样子」,再整表校验 —— 不合格就一行都不落
    新表 = [dict(z) for z in zs]
    if 动作 == "删":
        目标 = next((z for z in 新表 if z["区域"] == zone), None)
        if not 目标:
            return dict(ok=False, code="NOT_FOUND", reason=f"没有「{zone}」这个区")
        if 目标["兜底"]:
            return dict(ok=False, code="NO_FALLBACK",
                        reason=f"「{zone}」是**兜底区**,删了之后没登记的省份就算不出运费 —— "
                               f"而算不出来要是回落到 0,就是整店静默免邮。"
                               f"先把别的区标成兜底,再删这个")
        新表 = [z for z in 新表 if z["区域"] != zone]
    elif 动作 in ("加", "改"):
        try:
            fee = float(d.get("fee"))
        except (TypeError, ValueError):
            return dict(ok=False, code="BAD_NUMBER",
                        reason=f"运费要填一个数,收到「{d.get('fee')}」")
        行新 = dict(区域=zone, 省份=(d.get("provinces") or "").strip(), 运费=fee,
                    兜底=bool(d.get("is_fallback")),
                    排序=int(d.get("sort") or 50), 状态="启用")
        旧 = next((z for z in 新表 if z["区域"] == zone), None)
        if 动作 == "加" and 旧:
            return dict(ok=False, code="DUP", reason=f"「{zone}」这个区已经有了,要改走「改」")
        if 动作 == "改" and not 旧:
            return dict(ok=False, code="NOT_FOUND", reason=f"没有「{zone}」这个区")
        新表 = [行新 if z["区域"] == zone else z for z in 新表] if 旧 else 新表 + [行新]
        if 行新["兜底"]:
            新表 = [dict(z, 兜底=(z["区域"] == zone)) for z in 新表]   # 兜底只能一个
    else:
        return dict(ok=False, code="BAD_ACTION", reason="action 只认 加 / 改 / 删 / 门槛")

    行, 话 = F.查区域表(新表)
    if not 行:
        return dict(ok=False, code="BAD_TABLE",
                    reason=f"这么改完之后整张表不合格:{话} —— **一行都没落**")

    with _conn() as c:
        if 动作 == "删":
            c.execute("DELETE FROM freight_zone WHERE zone=?", (zone,))
        else:
            c.execute("DELETE FROM freight_zone WHERE zone=?", (zone,))
            z = next(x for x in 新表 if x["区域"] == zone)
            c.execute("INSERT INTO freight_zone(zone,provinces,fee,is_fallback,sort,"
                      "status,updated_by,updated) "
                      "VALUES(?,?,?,?,?,'启用',?,wnow())",
                      (z["区域"], z["省份"], z["运费"], 1 if z["兜底"] else 0,
                       z["排序"], d.get("actor_no") or "—"))
            # 兜底改到这个区时,别的区要取消兜底
            if z["兜底"]:
                c.execute("UPDATE freight_zone SET is_fallback=0 WHERE zone<>?", (zone,))
    ch = [{"字段": "区域", "改前": (next((f"{z['省份']} / {z['运费']}" for z in zs
                                         if z["区域"] == zone), "(新增)")),
           "改后": ("(删除)" if 动作 == "删" else
                   f"{d.get('provinces') or ''} / {d.get('fee')}")}]
    log_edit(actor, d.get("actor_no"), "运费表", zone, f"{动作}运费区域", ch,
             d.get("source") or "后台")
    log_op(actor, "freight_zone", zone, "—", f"{动作}区域", True, 动作, 话, {})
    # 影响面:这个区现在挂着多少客户
    省 = F.省份清单(d.get("provinces") or "")
    n = 0
    if 省:
        qs = ",".join("?" * len(省))
        n = rows(f"SELECT COUNT(*) c FROM customer WHERE (province IN ({qs}) "
                 f"OR province IN ({qs})) AND {_人头()}", *省, *[x + "省" for x in 省])[0]["c"]   # 按人(10-14)
    return dict(ok=True, code=动作,
                reason=f"运费区域「{zone}」已{动作}。整表校验通过:{话}。"
                       f"**只对新单生效,历史不动**" +
                       (f";这几个省现在挂着 {n} 位客户" if 省 else ""))


def measure_of(cid):
    rs=rows("""SELECT r.*, i.name iname, i.unit FROM measure_rec r
               LEFT JOIN measure_item i ON r.item=i.code
               WHERE r.customer_id=? ORDER BY r.tpl, i.sort""",cid)
    if not rs: return []
    tpls={}
    for r in rs: tpls.setdefault(r["tpl"],[]).append(r)
    names={t["code"]:t["name"] for t in rows("SELECT code,name FROM measure_tpl")}
    # ⚠️ **量体人的名字要「造」出来,不是直接读。** 2026-09-16 全库删掉了名字列,
    # 而这里漏改了:`v[0]["measured_by"]` 当场抛 KeyError,客户详情页直接开不开。
    # 门禁 99 步 + CI 全绿都没发现 —— **没有一条检查真的调过这个函数**,
    # 只有 route_check 静态查过「这个 handler 存在」。
    # **「handler 存在」和「handler 跑得起来」是两件事。**
    填顾问名(rs)
    return [dict(tpl=k,name=names.get(k,k),at=v[0]["measured_at"],
                 # 取不到名字就退回工号,**不写空** —— 空白会让人以为「没人量过」,
                 # 而真实信息是「查不到这个工号对应的人」(advisor_name_check 管这件事)。
                 by=v[0].get("measured_by") or v[0].get("measured_by_no"),items=v)
            for k,v in tpls.items()]

def content_list(q):
    kw=(q.get("q") or [""])[0].strip()
    f={k:(q.get(k) or [""])[0] for k in ("kind","status","channel")}
    rs=rows("SELECT * FROM content ORDER BY published DESC")
    if kw: rs=[r for r in rs if kw in r["title"] or kw in r["code"]]
    for k,v in f.items():
        if v: rs=[r for r in rs if r.get(k)==v]
    rs=_sort(rs,q,{"code","title","published","views"})
    d=_page(rs,q)
    d["facets"]=dict(kind=[r["v"] for r in rows("SELECT DISTINCT kind v FROM content ORDER BY v")],
                     status=["已发布","草稿"],
                     channel=[r["v"] for r in rows("SELECT DISTINCT channel v FROM content ORDER BY v")])
    return d

def item_impact(code):
    """**停用/改这个测量项会影响谁。**"""
    return dict(
        模版=rows("SELECT COUNT(*) c FROM tpl_item WHERE item=?",code)[0]["c"],
        模版名=[r["name"] for r in rows(
            "SELECT t.name FROM tpl_item ti JOIN measure_tpl t ON t.code=ti.tpl "
            "WHERE ti.item=? LIMIT 4",code)],
        量体记录=rows("SELECT COUNT(*) c FROM measure_rec WHERE item=?",code)[0]["c"])


def _guard_measure_item(code, cur, to):
    """停用测量项的守卫。**停用是可逆的,但不是无害的。**

    一个还被模版引用的测量项被停掉之后:
      · 那几个模版**编辑时**才会报「测量项已停用」
      · 而**已经挂着这些模版的商品照样在用它** —— 量体页面还会量这一项
    两边就此不自洽,**而没有任何地方会报**。

    所以不是拦死 —— 是**要求先把它从模版里摘掉**:
    摘的那一步有自己的守卫(已经量过的不许摘),该拦的在那儿拦。
    """
    if to != "停用":
        return None
    imp = item_impact(code)
    if imp["模版"]:
        return (f"停不了:还有 {imp['模版']} 个模版引用着它"
                + (f"({'、'.join(imp['模版名'])})" if imp["模版名"] else "")
                + f",已有 {imp['量体记录']} 条量体记录。"
                  f"**停用之后这几个模版编辑时才会报错,而挂着它们的商品照样在量这一项** —— "
                  f"两边就此不自洽,而没有任何地方会报。"
                  f"请先把它从这几个模版里摘掉,再停用")
    return None


# 哪些表的状态切换要过守卫。**不在这张表里的照旧直接切** ——
# 加守卫是有代价的(多一次查询、多一条要维护的规则),只给真的会出事的加。
TOGGLE_GUARD = {"measure_item": _guard_measure_item}


# 哪几对(表, 键, 列)允许经通用开关翻状态(W01,2026-11-12)。
# ⚠️ 原来表名 / 键名 / 列名**直接从请求体拼进 SQL**,没有白名单、也不要登录 ——
# 一个不带 Cookie 的 `{"table":"staff","key":"no","val":"<工号>"}` 就能把任何员工停用
# (`staff.status` 恰好也用「启用 / 停用」,`auth.login` 看到不是「启用」就拒登),
# 而 `key` 拼进 WHERE 还是一个现成的 SQL 注入口。
# 这四对是页面上 `data-tgl` 实际用到的**全部**(index.html 量体项 / 量体模版 / 系统编码 / 标签四页);
# 要加一对,先想清楚那张表的「停用」会连带什么(参照下面 TOGGLE_GUARD 对量体项的守卫)。
TOGGLE_ALLOW = {("measure_item", "code", "status"), ("measure_tpl", "code", "status"),
                ("sys_code", "code", "status"), ("tag", "code", "status")}


def toggle(table,key,val,col="status",on="启用",off="停用",*,actor,role=None):
    # 不在白名单里**直接拒,一个字都不拼进 SQL** —— 判在拼之前,不是拼完再看
    if (table, key, col) not in TOGGLE_ALLOW:
        log_op(actor, str(table)[:40], str(val)[:40], "—", "—", False, "TOGGLE_NOT_ALLOWED",
               f"这一对不在通用开关白名单里:{str(table)[:40]}.{str(key)[:40]}.{str(col)[:40]}", {})
        return dict(ok=False, code="TOGGLE_NOT_ALLOWED",
                    reason="这张表 / 这一列不能经通用开关切换 —— 只有量体项、量体模版、系统编码、标签四类")
    # 店长以上才能切(用户 11-12 拍,台账第二十七条):停用一个量体项 / 编码,全店新建单据都选不到它 ——
    # 原来只要登录,顾问也能停用。角色只从登录会话取(W01),请求体里自报的不算
    if role not in MANAGER_ROLES:
        log_op(actor, table, str(val)[:40], "—", "—", False, "TOGGLE_ROLE",
               f"「{role}」不能切换启用 / 停用(店长以上才行)", {"role": role})
        return dict(ok=False, code="TOGGLE_ROLE",
                    reason=f"启用 / 停用要店长或总部运营来做,你是「{role}」—— 停用后全店新建单据都选不到这一项")
    r=rows(f"SELECT {col} s FROM {table} WHERE {key}=?",val)
    if not r: return {"error":"记录不存在"}
    cur=r[0]["s"]; to=off if cur==on else on
    g=TOGGLE_GUARD.get(table)
    if g:
        why=g(val,cur,to)
        if why:
            log_op(actor,table,val,cur,to,False,"TOGGLE_BLOCKED",why[:80],{})
            return dict(ok=False,code="TOGGLE_BLOCKED",reason=why)
    with _conn() as c: c.execute(f"UPDATE {table} SET {col}=? WHERE {key}=?",(to,val))
    log_op(actor,table,val,cur,to,True,"TOGGLE",f"{table} 状态切换",{})
    return dict(ok=True,code="TOGGLE",frm=cur,to=to,reason=f"已从「{cur}」切换为「{to}」")


def save_measure_item(d,actor,role="顾问"):
    """新建或编辑测量项。

    ⚠️ **改单位是这一页最危险的动作。**
    `measure_rec` 存的是一个**数**,单位在测量项上。把 cm 改成寸之后,
    **所有历史数值的含义全变了,而数值本身一个都没动** ——
    没有任何东西会报错,而所有按这个数算的东西(推荐尺码、成长预测、
    版型比对)全错。

    所以:**已经有量体记录的测量项,不许改单位。**
    真要换单位,正确的做法是新建一个项 + 把历史数据换算迁过去,
    那是一次有据可查的迁移,不是一次静默的改写。
    """
    if role not in ("总部运营","店长"):
        return dict(ok=False,code="WRONG_ROLE",
                    reason=f"测量项维护须由总部运营或店长操作,当前角色:{role}")
    code=(d.get("code") or "").strip()
    nm=(d.get("name") or "").strip()
    unit=(d.get("unit") or "").strip()
    if not nm: return dict(ok=False,code="NEED_NAME",reason="测量项名称必填")
    if not unit: return dict(ok=False,code="NEED_UNIT",reason="单位必填(cm / kg …)")
    try: req=int(d.get("required") or 0); srt=int(d.get("sort") or 99)
    except Exception: return dict(ok=False,code="BAD_NUMBER",reason="必填与排序必须是数字")
    old=rows("SELECT * FROM measure_item WHERE code=?",code) if code else []
    if code and not old:
        return dict(ok=False,code="NOT_FOUND",reason=f"测量项 {code} 不存在")
    重名=rows("SELECT code FROM measure_item WHERE name=? AND code!=?",nm,code or "-")
    if 重名:
        return dict(ok=False,code="DUP_NAME",
                    reason=f"已经有一个叫「{nm}」的测量项({重名[0]['code']})—— "
                           f"**同名两项在量体页面上分不出来**,量的人只能猜")
    if old:
        o=dict(old[0]); imp=item_impact(code)
        if o["unit"]!=unit and imp["量体记录"]:
            return dict(ok=False,code="UNIT_LOCKED",
                        reason=f"「{o['name']}」已有 {imp['量体记录']} 条量体记录,"
                               f"**不许改单位**({o['unit']} → {unit})。"
                               f"记录里存的是一个数,单位在这儿 —— 改了之后"
                               f"**所有历史数值的含义全变了,而数值一个都没动**,"
                               f"没有任何东西会报错。"
                               f"真要换单位:新建一个项 + 把历史数据换算迁过去")
        with _conn() as c:
            c.execute("UPDATE measure_item SET name=?,unit=?,required=?,sort=?,note=? "
                      "WHERE code=?",(nm,unit,req,srt,d.get("note") or "",code))
        ch=[{"字段":k2,"改前":str(o[k1] or ""),"改后":str(v2)}
            for k1,k2,v2 in (("name","名称",nm),("unit","单位",unit),
                             ("required","必填",req),("sort","排序",srt),
                             ("note","说明",d.get("note") or ""))
            if str(o[k1] or "")!=str(v2)]
        log_edit(actor,d.get("actor_no"),"测量项",code,"编辑测量项",ch,
                 d.get("source") or "后台")
        多 = ""
        if not o["required"] and req:
            缺=rows("SELECT COUNT(DISTINCT wearer_id) c FROM measure_rec WHERE wearer_id "
                    "NOT IN (SELECT wearer_id FROM measure_rec WHERE item=?)",code)[0]["c"]
            多=(f"。⚠️ 改成必填之后,**{缺} 个着装人会立刻缺这一项** —— "
                f"他们不是数据错了,是从来没量过")
        return dict(ok=True,code="UPDATE",
                    reason=f"测量项 {code} 已更新({imp['模版']} 个模版引用着它,"
                           f"{imp['量体记录']} 条量体记录){多}")
    n=rows("SELECT COUNT(*) c FROM measure_item")[0]["c"]+1
    code=f"MI{n:02d}"
    while rows("SELECT 1 FROM measure_item WHERE code=?",code):
        n+=1; code=f"MI{n:02d}"
    with _conn() as c:
        c.execute("INSERT INTO measure_item(code,name,unit,required,sort,status,note) VALUES(?,?,?,?,?,'启用',?)",
                  (code,nm,unit,req,srt,d.get("note") or ""))
    log_edit(actor,d.get("actor_no"),"测量项",code,"创建测量项",
             [{"字段":"名称","改前":"","改后":nm},{"字段":"单位","改前":"","改后":unit}],
             d.get("source") or "后台")
    log_op(actor,"measure_item",code,"—","新建",True,"CREATE",f"{nm} · {unit}",{})
    return dict(ok=True,code="CREATE",
                reason=f"测量项 {code} 已创建。**它还没被任何模版引用** —— "
                       f"要真的用上,去量体模版里把它加进去")

# ── 顾问名字:**工号是引用,名字现取** ──────────────────────────────────
#
# 那几张表的 `advisor` 列存的是「A04 陆微」这样的名字,而名字是 `staff` 的副本。
# **一个被钉住的缓存和一个自由漂移的副本,在表上长得一模一样** ——
# 这就是 `intent/advisor-columns.md` 要删掉它们的理由。
#
# 删列之前先把读的一侧收拢到这里:页面不再读那一列,而是**拿工号去员工表取**。
# 这样列删掉之后页面一个字都不用改 —— 而在这个函数之前,
# 删列的后果是**页面静默显示空名字**,没有人看得见。
#
# ⚠️ **只有一个来源。** 原来这件事散在 7 个页面函数的 SQL 里,
# 而散着的口径必然漂。
#
# 显示格式是「A04 陆微」—— 短号在 `staff.adv_code`。
# ⚠️ 38 个员工里 **29 个没有短号**(只有顾问角色才有),这时候**只显示名字**,
# **不许自己拼一个短号出来** —— 拼出来的编号会被当成真的拿去对人。
_号名 = {}


def _花名册():
    if not _号名:
        for r in rows("SELECT no,name,adv_code FROM staff"):
            _号名[r["no"]] = (r["name"], r["adv_code"])
    return _号名


def 顾问工号(显示串):
    """「A04 陆微」/「陆微」→ 工号。**认不出返回 None,不猜。**

    页面表单里填的是显示串,而库里要存的是工号 ——
    **名字是 `staff` 的副本,工号才是引用**。
    认不出来时返回 None 而不是挑一个最像的:
    **挑错的话这条客户会挂到另一个顾问名下,而页面上完全正常。**
    """
    v = (显示串 or "").strip()
    if not v: return None
    for no, (名, 短) in _花名册().items():
        if v == 名 or (短 and v == f"{短} {名}") or (短 and v == 短):
            return no
    return None


def 填顾问名(rs):
    """把每一行的顾问名字**按工号现取**填上。原地改,返回原列表。

    ⚠️ **取不到就保留原值,不写空。** 取不到有两种可能:工号是空的(老数据),
    或者这个人已经不在员工表里 —— **两种都不该让页面上那一栏变成空白**,
    那会让人以为「这单没有顾问」。而真正的信息是「查不到这个工号对应的人」,
    `advisor_name_check` 会把它抓出来。
    """
    nm = _花名册()
    for r in rs:
        try: 有 = set(r.keys())
        except Exception: continue
        for 名列, 号列 in (("advisor", "advisor_no"), ("measured_by", "measured_by_no")):
            # ⚠️ **名字列 2026-09-16 全库删除,所以这里要「造」出这个字段,不是「改写」它。**
            #
            # 原来的条件是「名字列和工号列都在才填」—— 那是列还没删时的写法。
            # 列删掉之后 `advisor` 这个 key 根本不存在,于是这段直接跳过,
            # **页面上那一栏整个消失** —— 而页面照常打开、表格照常有行。
            #
            # 这正是 `intent/advisor-columns.md` 警告的那句
            # 「删了页面会静默显示空名字」。**是 `advisor_name_check` 抓住的。**
            if 号列 not in 有:
                continue
            got = nm.get(r.get(号列))
            if not got:
                continue          # **保留原值** —— 见上面那段
            名, 短 = got
            r[名列] = f"{短} {名}" if 短 else 名
    return rs

def _simple(table,q,key,sortable,facet_cols,order=None,本店=None,只留=None):
    kw=(q.get("q") or [""])[0].strip()
    # 按门店划范围(用户 10-23 拍;11-11 补齐):带了 `本店` 就只取这家店的行(表要有 shop 列),
    # facets 里的 shop 下拉也只给本店。不带(None)和原来一样 —— 别的列表页不受影响
    片, 参 = _店片(本店)
    # **统一在这里填顾问名** —— `_simple` 是七八个列表页的共同入口,
    # 在这儿填一次,比每个页面各填一次少七处漏掉的机会。
    rs=填顾问名(rows(f"SELECT * FROM {table} WHERE {片}" + (f" ORDER BY {order}" if order else ""),*参))
    if 只留: rs=[r for r in rs if 只留(r)]   # 表上没有 shop 列的(审批单)由调用方按行判本店
    for col in facet_cols:
        v=(q.get(col) or [""])[0]
        if v: rs=[r for r in rs if str(r.get(col))==v]
    if kw: rs=[r for r in rs if any(kw in str(r.get(k) or "") for k in key)]
    rs=_sort(rs,q,sortable)
    d=_page(rs,q)
    d["facets"]={col:[r["v"] for r in rows(f"SELECT DISTINCT {col} v FROM {table} WHERE {片} ORDER BY v",*参)]
                 for col in facet_cols}
    return d

def activity_list(q):
    d=_simple("activity",q,["code","name"],{"code","name","start_d","budget","signup","orders"},
              ["kind","status"],"start_d DESC")
    for r in d["rows"]:
        cs=rows("SELECT SUM(amount) s,COUNT(*) n FROM activity_cost WHERE activity=?",r["code"])[0]
        r["cost"]=cs["s"] or 0; r["cost_n"]=cs["n"]
        r["rate"]=round(r["cost"]/r["budget"]*100,1) if r["budget"] else 0
        r["codes"]=rows("SELECT COUNT(*) c FROM invite_code WHERE activity=?",r["code"])[0]["c"]
    return d

def activity_detail(code):
    r=rows("SELECT * FROM activity WHERE code=?",code)
    if not r: return {"error":"活动不存在"}
    a=r[0]
    a["costs"]=rows("SELECT * FROM activity_cost WHERE activity=? ORDER BY id",code)
    a["cost_total"]=sum(x["amount"] for x in a["costs"])
    a["rate"]=round(a["cost_total"]/a["budget"]*100,1) if a["budget"] else 0
    a["codes"]=rows("""SELECT batch,status,COUNT(*) n FROM invite_code WHERE activity=?
                       GROUP BY batch,status ORDER BY batch""",code)
    a["orders_l"]=rows("SELECT id,status,amount,created FROM ordr WHERE activity=? ORDER BY created DESC LIMIT 8",a["name"])
    a["logs"]=rows("SELECT * FROM op_log WHERE target=? ORDER BY id DESC LIMIT 10",code)
    return a

def invite_list(q):
    d=_simple("invite_code",q,["code","used_by"],{"code","batch","created"},["batch","status","activity"],"code")
    names={r["code"]:r["name"] for r in rows("SELECT code,name FROM activity")}
    for r in d["rows"]: r["act_name"]=names.get(r["activity"],r["activity"])
    d["batches"]=rows("""SELECT batch, activity, COUNT(*) n,
      SUM(status='已使用') used, SUM(status='未使用') unused, SUM(status='已作废') void
      FROM invite_code GROUP BY batch,activity ORDER BY batch""")
    for b in d["batches"]:
        b["act_name"]=names.get(b["activity"],b["activity"])
        # 核销率 = 已使用 ÷(总数 − 已作废)—— 作废的码没发到客户手里(业务 2026-09-22 确认,附录 A-184)
        发出 = b["n"] - (b["void"] or 0)
        b["rate"] = round((b["used"] or 0) / 发出 * 100) if 发出 else None
    return d

def page_list(q):
    d=_simple("page",q,["code","name"],{"code","name","updated"},["channel","status"],"code")
    for r in d["rows"]:
        r["blocks"]=rows("SELECT COUNT(*) c FROM page_block WHERE page=?",r["code"])[0]["c"]
    return d

def page_detail(code):
    r=rows("SELECT * FROM page WHERE code=?",code)
    if not r: return {"error":"页面不存在"}
    p=r[0]; p["blocks"]=rows("SELECT * FROM page_block WHERE page=? ORDER BY sort",code)
    return p

def syscode_list(q):
    return _simple("sys_code",q,["code","name","val"],{"code","sort"},["category","status"],"category,sort")

def download_list(q):
    return _simple("download_task",q,["id","kind"],{"id","created"},["kind","status"],"created DESC")

def create_download(kind,filters,actor):
    # 11-24(体检高危第 1 条):这是演示期的假流程 —— 点一下就「已完成」、创建人写死工号、不生成文件,页面却写着要审批加水印。
    # 不再新建;下载中心只读留历史记录。真导出走 /api/export/<对象>(店长以上,进操作日志)。拒绝也留痕。
    log_op(actor,"download","—","—","新建",False,"DEMO_RETIRED",f"下载中心不再新建导出任务({kind});真导出走各张表的「导出」按钮",{})
    return dict(ok=False,code="DEMO_RETIRED",
      reason="下载中心是演示期留下的占位,11-24 起只读:要导数据用各张表上的「导出」按钮(店长以上,每次进操作日志)")

# ── 四个写接口:路由一直挂着,函数从来没写过 ─────────────────────
# 发现方式:另一个会话用 AST 把 do_POST / do_GET 里被调用的裸函数名和模块里
# 定义过的名字对了一遍,四个对不上。实证 `GET /api/export/customers` → **HTTP 000**
# (handler 抛 NameError,连响应都没发出去,连接直接断)。
#
# 这类洞的可怕之处:**它不在任何检查的视野里**。ui_audit 查的是页面控件有没有绑定,
# 不解析 POST handler 的名字;页面上按钮好好的,后端一调就断。
# 所以这一轮同时加了结构检查 route_check.py:**路由调的函数必须真的存在**。
#
# 校验一律走 backend/rules.py —— 那是产品真实在用的规则,不在这儿另写一遍。

def _insert(table, vals, required):
    """按列名写一行。**必填列对不上就当场炸,不静默丢。**

    这个函数是补票买的。原来两个 create 里写的是:

        use = [k for k in cols if k in vals]      # 只写表里真有的列

    本意是「列名对不上也不炸」,实际效果是**把崩溃换成了静默丢数据**——
    create_appointment 的 vals 写了 `appt_at`,而表里是 `start_ts`/`end_ts`,
    于是**时间被严格校验了(补录权限那条就是它),然后没有被存下来**;
    create_followup 同样丢了 `ts`。建出来的记录一片 NULL,而接口返回 ok:true。

    **崩溃是好事,静默丢数据不是。** 现在必填列不在表里就直接抛,
    在开发期第一次调用就会炸出来,而不是在某天有人问「这条预约几点」时才发现。
    """
    with _conn() as c:
        cols = {x[1] for x in c.execute(f"PRAGMA table_info({table})")}
        miss = [k for k in required if k not in cols]
        if miss:
            raise RuntimeError(f"{table} 表没有这些列:{miss} —— 代码和库结构对不上,"
                               f"现有列:{sorted(cols)}")
        use = [k for k in vals if k in cols]
        dropped = [k for k in vals if k not in cols]
        if dropped:
            # ⚠️ **2026-10-24 从「打一行 stderr」改成抛。**
            # 原来这儿的理由是「非必填的对不上也要出声,别让它悄悄消失」——
            # 而**一行 stderr 不是出声**:它混在成百上千行门禁输出里,没有任何检查看它,
            # 于是 `advisor` 写成这样在两个写口上躺了很久:
            # **从页面建的每一条预约和跟进,顾问都是空的,而接口返回 ok:true。**
            # 库里现有的都带着顾问 —— 那是 seed 直接写进去的,所以一直没人发现。
            #
            # > 一条「顾问没填」的跟进和一条「顾问丢了」的跟进,在那条记录上长得一模一样。
            #
            # 这正是这个函数文件头自己写着的那句话,只是上次只对**必填**列兑现了:
            # **崩溃是好事,静默丢数据不是。** 现在对所有列都兑现。
            # ⚠️ 要真想「传了不写」,那就别传 —— 调用处少写一个键,比在这儿留个后门好。
            raise RuntimeError(
                f"{table} 表没有这些列:{dropped} —— 代码和库结构对不上。"
                f"现有列:{sorted(cols)}。"
                f"**这以前只打一行 stderr 就丢掉**,结果是接口返回 ok 而那几栏是空的")
        c.execute(f"INSERT INTO {table}({','.join(use)}) VALUES({','.join('?' * len(use))})",
                  [vals[k] for k in use])


def resolve_combo(d, actor, _role=None):
    """**核实回填** —— 工艺负责人打样确认之后,把结论写回相容矩阵。

    这是待核实队列的另一半。队列只说「谁被问了」,答案要人去打样;
    打完样由这里写回去,那一格的依据就从「没有」变成「人工确认」,
    从此 kb_combo 会直接给结论,也不再进队列。

    **写在后台,不在工具层** —— 模型能看队列,不能回填。
    ⚠️ 原来这儿写的理由是「『工具层一个写接口都没有』那条保证不能破」,
    而**那句话早就不是真的了**(2026-09-10 起有写工具,现在 28 个)。
    现在的理由是别的、而且仍然成立:**回填是把「没有依据」覆盖成「验证过」**,
    它要的是打样看到了什么 —— 那是人在工位上做完事之后的登记,
    不是模型在对话里该替人做的判断。写错格子等于给没人验过的组合发合格证。
    """
    # **名字和编码都收,而且回显名字。**
    # 演示时当场栽了一次:我手输编码 KF11 × MT44,以为那是「平绣×棉麻」,
    # 而它是另一个组合。旧版只检查「这一格存在」,不检查「是不是你要的那一格」——
    # 于是它老老实实给另一个组合盖了「人工确认」的章,还返回成功。
    #
    # **回填是把「没有依据」覆盖成「验证过」,写错格子等于给没人验过的组合发合格证。**
    # 现在走和 kb_combo 同一套名字解析(_resolve),而且返回里回显**名字**,
    # 让人一眼看得出自己填的是哪一格。
    _ck, _e1 = backend._resolve(d.get("craft"), "工艺")
    _mk, _e2 = backend._resolve(d.get("material"), "材质")
    if _e1: return dict(ok=False, code="BAD_CRAFT", reason=_e1)
    if _e2: return dict(ok=False, code="BAD_MATERIAL", reason=_e2)
    ck, mk = _ck["code"], _mk["code"]
    cname, mname = _ck["name"], _mk["name"]
    v = (d.get("verdict") or "").strip()
    role = _role or "顾问"
    if v not in ("可", "不可", "需评估"):
        return dict(ok=False, code="BAD_VERDICT",
                    reason="结论只能是「可 / 不可 / 需评估」三选一")
    if role not in ("工艺负责人", "店长", "总部运营"):
        return dict(ok=False, code="WRONG_ROLE",
                    reason=f"核实回填须由工艺负责人及以上操作,当前角色:{role}")
    if not (d.get("reason") or "").strip():
        return dict(ok=False, code="NEED_REASON",
                    reason="必须写明**打样看到了什么** —— 没有理由的结论和默认放行没区别")
    cur = rows("SELECT verdict,rule FROM craft_combo WHERE craft=? AND material=?", ck, mk)
    if not cur: return dict(ok=False, code="NO_CELL", reason=f"矩阵里没有 {ck} × {mk} 这一格")
    old = cur[0]
    # ⚠️⚠️ **写两处,而且归档文件那一处是主的。**
    #
    # 2026-10-23(业务需求池 P3)查出来:原来只写库,而那 16 格「人工确认」
    # **写死在 `knowledge/derive_combo.py` 的 OVERRIDE 字典里**。
    # 于是「人确认过的事实」有两个家,**而只有一个家被推导当真** ——
    # 回填一格之后,落库对账报「落库漂移,md 改过但没重新 seed」:
    # **那是个错的诊断**(md 一个字没改),而照着它去跑 `seed.py` 会把那格
    # 人工确认**抹掉** —— 那一格回到待核实队列,**而人已经打过样了**。
    # > 它红了,所以不是静默的 —— 比静默好得多。
    # > 但**红错理由比不红更费事**,而这一条更糟:**照着它去做会造成损失。**
    #
    # 所以现在:**先写归档文件**(手写源,进版本库,推导从它读),再写库(推导的产物)。
    # 顺序是有意的 —— 文件写失败就整个拒,**不留下一个「库里有、文件里没有」的格子**,
    # 那正是上面那个错诊断的来源。
    import combo_manual as _CM
    import worldclock as _wc2
    try:
        动作, _ = _CM.记一格(ck, mk, v, d["reason"],
                             核的人=f"{actor}({role})",
                             核的日期=_wc2.今天().isoformat())
    except Exception as e:
        return dict(ok=False, code="ARCHIVE_FAIL",
                    reason=f"写不进归档文件({_CM.档}):{type(e).__name__}: {e}。"
                           f"**整个回填没做** —— 只写库的话,下次推导会把这一格抹掉,"
                           f"而报错理由会指向「md 改过但没重新 seed」,照着它做会丢掉你刚打的样")
    with _conn() as c:
        c.execute("UPDATE craft_combo SET verdict=?,reason=?,rule='人工确认',src_type='demo' "
                  "WHERE craft=? AND material=?", (v, d["reason"], ck, mk))
    log_op(actor, "combo", f"{cname}×{mname}", old["verdict"], v, True, "RESOLVE",
           f"核实回填 {ck}×{mk}:{old['rule'] or '无依据'} → 人工确认;{d['reason'][:50]}",
           {"role": role})
    return dict(ok=True, code="RESOLVE", 组合=f"{cname} × {mname}", 编码=f"{ck} × {mk}",
                归档=f"{_CM.档}({动作})",
                reason=f"**{cname} × {mname}**({ck} × {mk})已回填为「{v}」,"
                       f"依据等级升为「人工确认」,这一格从待核实队列里消失。"
                       f"原来是「{old['verdict']} / {old['rule'] or '无依据'}」。"
                       f"⚠️ **结论同时写进了归档文件**(`knowledge/相容矩阵-人工确认.json`,"
                       f"{动作})—— 那是推导读的那一份,**记得把它提交进版本库**,"
                       f"否则重建一次库这一格就回到「没有依据」,而你已经打过样了")


# 排任务的全部逻辑搬进 backend/tasks.py —— **HTTP 入口和智能体工具共用同一份**。
# 抄两份的话,「顾问不能替别人点完成」这条会有一份先被改松,
# 而松掉的那一份不会报错,只会悄悄多出一批别人代点的完结记录。
from tasks import (MANAGER_ROLES, my_staff, assign_task, dispatch, reassign,   # noqa: E402
                   my_tasks, finish_task, visible_scope)


def create_customer(d, actor, _role=None):
    """新建客户档案。PRD 6.2:姓名必填、手机号唯一、疑似重复要提示。"""
    import datetime
    # role 由调用方(路由)从**会话**取好传进来;d 里的 role 一律忽略。
    role = _role or "顾问"
    ex = rows("SELECT id,name,phone,shop,birthday,addr FROM customer")
    # validate_customer 返回的是 **4 个值**:(ok, code, reason, suspects)。
    # 第一版只解了 3 个,直接 ValueError —— 而且 suspects 是有业务含义的:
    # NEED_REVIEW 那条规则(姓名相似 + 尾号门店相同 → 转店长确认)
    # 要把疑似的那几条**带给人看**,不然店长凭什么确认。
    ok, code, why, suspects = rules.validate_customer(d, ex, actor_role=role)
    if ok:
        import shop_key as _SK0
        with _conn() as _c0:
            _停 = _SK0.停业理由(_c0, d.get("shop"))
        if _停:
            ok, code, why, suspects = False, "SHOP_INACTIVE", _停, []
    if not ok:
        log_op(actor, "customer", "-", "—", "新建", False, code, why,
               {"role": role, "suspects": [x["id"] for x in (suspects or [])]})
        return dict(ok=False, code=code, reason=why,
                    疑似重复=[dict(id=x["id"], name=x["name"], shop=x.get("shop"))
                              for x in (suspects or [])])
    # 来源渠道(用户 11-13 拍「加,选填」):不填也能建;和预约渠道同一个口径 —— 页面给下拉,后端只限长度,先存不分析
    import booking as _bk
    来源 = (d.get("source_channel") or "").strip() or None
    if 来源 and len(来源) > _bk.渠道最长:
        why = f"来源渠道太长了(最多 {_bk.渠道最长} 个字)"
        log_op(actor, "customer", "-", "—", "新建", False, "BAD_SOURCE_CHANNEL", why, {"role": role})
        return dict(ok=False, code="BAD_SOURCE_CHANNEL", reason=why, 疑似重复=[])
    ph = rules.norm_phone(d.get("phone"))
    n = rows("SELECT COUNT(*) c FROM customer")[0]["c"]
    cid = f"C{10000 + n + 1}"
    with _conn() as c:
        # ⚠️ **工号也要写。** 表单里填的是显示串,而库里要存的是引用。
        # 认不出来时 `顾问工号` 返回 None —— **不挑一个最像的**:
        # 挑错的话这条客户会挂到另一个顾问名下,而页面上完全正常。
        import shop_key as _SK          # 门店码的唯一入口
        c.execute("""INSERT INTO customer(id,name,phone,phone_tail,shop,shop_code,advisor_no,
                     lifecycle,
                     level,created,order_cnt,paid_amount,addr,birthday,archived,idle_days,source_channel)
                     VALUES(?,?,?,?,?,?,?,'潜在','普通',?,0,0,?,?,0,0,?)""",
                  (cid, d.get("name"), ph, (ph or "")[-4:], d.get("shop"),
                   _SK.码(c, d.get("shop")),
                   顾问工号(d.get("advisor")),
                   _wtoday(), d.get("addr"), d.get("birthday"), 来源))
    log_op(actor, "customer", cid, "—", "潜在", True, "CREATE",
           f"新建客户 {d.get('name')};生命周期初始为「潜在」(无完成订单)", {"role": role})
    return dict(ok=True, code="CREATE", id=cid,
                reason=f"已建档 {cid}。**生命周期初始是「潜在」** —— 它由每日重算决定,不接受手工流转")


预约可改的状态 = ("待确认", "已预约")
预约字段名 = {"start_ts": "开始时间", "end_ts": "结束时间", "advisor_no": "顾问"}

def edit_appointment(d, me):
    """编辑预约:改时间、换顾问(11-14,台账第四十八条「和新建预约同一套权限」)。
    11-25 起逻辑在 backend/appt_write.编辑 —— 聊天工具 reschedule_appointment 调的是同一个函数;这里只把页面字段名对过去,
    edit_log 仍用本文件的 log_edit 记(来源「后台」)。"""
    import appt_write as _AW
    def _记(me_, aid, 改了):
        log_edit((me_ or {}).get("name") or "?", (me_ or {}).get("no"), "预约", aid, f"编辑预约 {aid}", 改了)
    return _AW.编辑({"预约号": d.get("id"), "开始": d.get("start"), "结束": d.get("end"), "顾问": d.get("advisor"), "方式": d.get("way")}, me, 记编辑=_记)


def create_appointment(d, actor, _role=None, me=None):
    """新建预约。11-25 起逻辑在 backend/appt_write.新建(聊天工具 book_appointment 调的同一个函数):
    时间规则 rules.validate_appointment、停业门店、点名校验、只约本店、台账,都在那边。`me` 不传时用 actor + _role 拼一个
    (老调用方);页面那条路传登录人。"""
    import appt_write as _AW
    身份 = dict(me) if me else {"name": actor, "role": _role or "顾问", "no": (me or {}).get("no") or actor, "shop": d.get("shop")}
    return _AW.新建({"客户": d.get("customer_id"), "开始": d.get("start"), "结束": d.get("end"), "方式": d.get("way"),
                     "顾问": d.get("advisor"), "点名三态": d.get("named_state"), "点名工号": d.get("named_advisor_no"),
                     "渠道": d.get("channel")}, 身份)


def create_followup(d, actor, ctx=None):
    """新建跟进记录。跟进是**只增不改**的流水 —— 改跟进等于改历史。

    `ctx` 进台账(2026-10-24):AI 管理后台的工作流来写时带着幂等键,
    `workflow_bridge.写跟进` 写之前按它查台账 —— 重试不写第二条。"""
    import datetime
    if not (d.get("customer_id") and (d.get("content") or d.get("note"))):
        return dict(ok=False, code="MISSING", reason="客户号和跟进内容都必填")
    if not rows("SELECT id FROM customer WHERE id=?", d["customer_id"]):
        return dict(ok=False, code="NO_CUSTOMER", reason=f"客户 {d['customer_id']} 不存在")
    n = rows("SELECT COUNT(*) c FROM followup")[0]["c"]
    fid = f"FU{_wnow():%y%m%d}{n + 1:04d}"
    # followup 的列是 id / customer_id / appt_id / ts / channel / content / advisor
    _insert("followup",
            {"id": fid, "customer_id": d["customer_id"],
             "appt_id": d.get("appt_id"),
             "ts": _wnow().strftime("%Y-%m-%d %H:%M"),
             "channel": d.get("channel") or "电话",
             "content": d.get("content") or d.get("note"),
             # ⚠️ 列叫 advisor_no(2026-10-24 数据工厂看出来的):原来这里写 "advisor",
             # _insert 对不认识的非必填列只打一行 stderr 就丢 —— 从页面 / 接口新建的跟进**顾问一直是空的**,
             # 而库里那 8801 条是 seed 直接写的、都有,所以没人发现。老调用方传 advisor 的照收
             "advisor_no": d.get("advisor_no") or d.get("advisor")},
            required=["id", "customer_id", "ts", "content"])
    log_op(actor, "followup", fid, "—", "已记录", True, "CREATE",
           f"跟进 {d['customer_id']}:{(d.get('content') or d.get('note'))[:40]}", ctx or {})
    return dict(ok=True, code="CREATE", id=fid, reason=f"已记录跟进 {fid}")


# CSV 导出。**不做全表 SELECT *** —— 手机号、地址这些字段导出去就脱离系统了,
# 只导页面上已经展示的那几列,而且沿用页面的脱敏。
_EXPORT = {
    # ⚠️ 名字列 2026-09-16 全库删除,这里漏改了 —— 整个导出功能报
    # `no such column: advisor`,而**没有任何检查调用过导出**(route_check 只静态查存在)。
    # 改成 join 员工表按工号取名,**同时保留工号**:取不到名字时那一栏不至于空白,
    # 空白会让人以为「这个客户没有顾问」,而真实信息是「查不到这个工号对应的人」。
    "customers": ("客户档案", "SELECT c.id 客户号,c.name 姓名,c.phone_tail 手机尾号,c.shop 门店,"
                  "c.advisor_no 顾问工号,s.name 顾问,c.lifecycle 生命周期,c.level 等级,"
                  "c.order_cnt 订单数,c.paid_amount 实付,c.created 建档日 "
                  "FROM customer c LEFT JOIN staff s ON s.no=c.advisor_no WHERE {店} ORDER BY c.id"),
    "orders":    ("订单", "SELECT o.id 订单号,o.customer_id 客户号,o.status 状态,o.amount 金额,"
                  "o.created 下单时间 FROM ordr o WHERE {店} ORDER BY o.id"),
    # 工单按它挂的那张订单归店(workorder.ref = 订单号)
    "workorders":("在制工单", "SELECT w.id 工单号,w.artisan 师傅,w.craft 工艺,w.status 状态,"
                  "w.start_date 开工,w.due_date 交期 FROM workorder w LEFT JOIN ordr o ON o.id=w.ref "
                  "WHERE {店} ORDER BY w.due_date"),
    # ⚠️ 这条按的是**早就不存在的老 schema**(obj / obj_id / detail),
    # 实际列是 machine / target / reason。整条导出一跑就 `no such column: obj` ——
    # **说明它从来没被跑过一次**。和上面那条一样,是这次冒烟检查揪出来的。
    "oplog":     ("操作日志", "SELECT ts 时间,actor 操作人,machine 对象,target 编号,"
                  "code 结果码,allowed 是否放行,reason 说明 FROM op_log WHERE {日志} "
                  "ORDER BY ts DESC LIMIT 5000"),
    # 11-17(执行手册 W25,拍板 16):预约 / 员工 / 商品三种原来只有浏览器里拼当前页勾选的「导出所选」,
    # 服务端这边补上「导出全部」—— 店长以上、手机号不出门(预约不带顾客姓名和号码,员工不带口令相关列)、每次进操作日志。
    # 任务(task)没补:它按门店划范围靠的是 ops.看得到的工单(Python 里算),不是一个 WHERE 片段,页面那条「导出所选」照旧
    "appointments": ("客户预约", "SELECT a.id 预约号,a.customer_id 客户号,a.shop 门店,s.name 顾问,a.start_ts 时间,"
                     "a.end_ts 结束,a.status 状态,a.channel 渠道 FROM appointment a LEFT JOIN staff s ON s.no=a.advisor_no "
                     "WHERE {店} ORDER BY a.start_ts DESC"),
    "staff":        ("员工", "SELECT no 工号,name 姓名,role 角色,shop 归属,status 状态,hired_at 入职,last_login 最近登录 "
                     "FROM staff WHERE {店} ORDER BY no"),
    "products":     ("商品库", "SELECT spu SPU,name 名称,kind 类型,category 类目,base_price 基础价,status 状态,on_shelf_at 上架时间 "
                     "FROM product ORDER BY spu"),
}
# 每种导出的 {店} 片段挂在哪个表别名上(没列的 = 不带别名;SQL 里没有 {店} 的不筛门店,也不带参数)
_EXPORT_别名 = {"customers": "c", "orders": "o", "workorders": "o", "appointments": "a"}

def export_csv(kind, q=None, actor="未登录", 本店=None):
    """导出 CSV。kind 见 _EXPORT;未知 kind 返回可选清单,不静默给空文件。"""
    import csv, io
    if kind not in _EXPORT:
        return "错误\n" + f"没有「{kind}」这种导出,可选:{'、'.join(_EXPORT)}\n"
    name, sql = _EXPORT[kind]
    # 按门店划范围(用户 10-23 拍;11-11 补齐):店里的人只导得出本店的行(None = 跨店,导全部)。
    # 客户按客户的店、订单 / 工单按订单的店、操作日志按「谁做的」—— 和各自列表页同一条口径
    if "{日志}" in sql:
        片, 参 = _日志片(本店); sql = sql.replace("{日志}", 片)
    elif "{店}" in sql:
        片, 参 = _店片(本店, _EXPORT_别名.get(kind, "")); sql = sql.replace("{店}", 片)
    else:
        参 = []          # 商品这类没有门店的表:不筛、也不能把门店参数塞进去(参数数对不上会崩)
    rs = rows(sql, *参)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(rs[0].keys() if rs else ["(无数据)"])
    for r in rs: w.writerow([r[k] for k in r.keys()])
    log_op(actor, "download", kind, "—", "已导出", True, "EXPORT",
           f"{name} 导出 {len(rs)} 行", {})
    return buf.getvalue()


def update_customer(cid,d,actor,role="顾问"):
    r=rows("SELECT * FROM customer WHERE id=?",cid)
    if not r: return {"error":"客户不存在"}
    old=r[0]
    ph=rules.norm_phone(d.get("phone") or old["phone"])
    # 11-08 UI 检查:编辑弹窗原来预填「脱敏号去星号」(7 位),这里不查位数就写库 —— 改个地址就把手机号写坏。
    # 弹窗已改成留空 = 不改;这里再兜一道:**给了新号就必须是 11 位手机号**,不合格拒绝并说清楚,不写库
    import re as _re
    if d.get("phone") and not _re.fullmatch(r"1\d{10}", ph):
        log_op(actor,"customer",cid,"编辑","编辑",False,"BAD_PHONE",f"手机号格式不对:{len(ph)} 位",{})
        return dict(ok=False,code="BAD_PHONE",reason=f"手机号要是 11 位、1 开头的数字,现在填的是 {len(ph)} 位 —— 不改手机号就把那一栏留空")
    if ph!=rules.norm_phone(old["phone"]):
        ex=[c for c in rows("SELECT id,name,phone,shop FROM customer") if c["id"]!=cid]
        same=[c for c in ex if rules.norm_phone(c["phone"])==ph]
        if same:
            log_op(actor,"customer",cid,"编辑","编辑",False,"DUP_PHONE",
                   f"手机号与 {same[0]['id']} 重复",d)
            return dict(ok=False,code="DUP_PHONE",
                reason=f"手机号与客户 {same[0]['id']}({same[0]['name']})重复,按 PRD 6.2 不可修改为该号")
    diff=[f"{k}: {old.get(k)} → {v}" for k,v in
          dict(name=d.get("name"),phone=ph,shop=d.get("shop"),advisor_no=顾问工号(d.get("advisor")),
               addr=d.get("addr"),birthday=d.get("birthday")).items()
          if v and str(old.get(k))!=str(v)]
    if not diff: return dict(ok=True,code="NOCHANGE",reason="没有字段发生变化")
    with _conn() as c:
        c.execute("""UPDATE customer SET name=COALESCE(?,name),phone=?,phone_tail=?,
                     shop=COALESCE(?,shop),advisor_no=COALESCE(?,advisor_no),
                     addr=COALESCE(?,addr),birthday=COALESCE(?,birthday) WHERE id=?""",
                  (d.get("name"),ph,ph[-4:],d.get("shop"),顾问工号(d.get("advisor")),
                   d.get("addr"),d.get("birthday"),cid))
    log_op(actor,"customer",cid,"编辑","编辑",True,"UPDATE","; ".join(diff),{"role":role})
    # 资料编辑日志(执行手册 W43 ②,2026-11-17):客户资料原来只进 op_log(「编辑 → 编辑」不是状态流转,
    # 改了哪几个字段只能从 reason 那一串里猜)。和商品 / 店铺 / 员工 / 预约一样进 edit_log,「谁把地址从哪改成哪」查得到
    _客户字段名 = {"name": "姓名", "phone": "手机号", "shop": "门店", "advisor_no": "顾问", "addr": "地址", "birthday": "生日"}
    log_edit(actor, d.get("actor_no"), "客户", cid, f"编辑客户 {cid}",
             [{"字段": _客户字段名.get(k, k), "改前": old.get(k), "改后": v} for k, v in
              dict(name=d.get("name"),phone=ph,shop=d.get("shop"),advisor_no=顾问工号(d.get("advisor")),
                   addr=d.get("addr"),birthday=d.get("birthday")).items() if v and str(old.get(k))!=str(v)])
    return dict(ok=True,code="UPDATE",reason=f"已更新 {len(diff)} 个字段:"+"; ".join(diff[:3]))

def import_customers(text,actor,role="顾问",dry=True):
    """批量导入。后台 PRD 6.2:结构错误整批拒绝;行级错误部分成功;重复跳过;疑似重复进人工确认。"""
    import csv, io, datetime
    if role not in ("店长","总部运营"):
        log_op(actor,"import","-","—","导入",False,"WRONG_ROLE",
               f"批量导入客户须由店长及以上操作,当前角色:{role}",{})
        return dict(ok=False,code="WRONG_ROLE",reason=f"批量导入客户须由店长及以上操作,当前角色:{role}")
    try: rd=list(csv.DictReader(io.StringIO((text or "").strip())))
    except Exception as e: return dict(ok=False,code="BAD_FILE",reason=f"文件解析失败:{e}")
    if not rd: return dict(ok=False,code="EMPTY",reason="文件为空或没有数据行")
    ok,code,why=rules.validate_import_header(list(rd[0].keys()))
    if not ok:
        log_op(actor,"import","-","—","导入",False,code,why,{})
        return dict(ok=False,code=code,reason=why)
    ex=rows("SELECT id,name,phone,shop FROM customer")
    good,skip,err,review,fatal=rules.validate_import_rows(rd,ex)
    if fatal:
        log_op(actor,"import","-","—","导入",False,fatal[0],fatal[1],{})
        return dict(ok=False,code=fatal[0],reason=fatal[1])
    # 无效店铺不接新客户(用户 11-14 夜拍板)—— 导入也是新建,逐行拦,进「错误」列给人看
    import shop_key as _SK0
    with _conn() as _c0:
        _留 = []
        for ln, d in good:
            _停 = _SK0.停业理由(_c0, d.get("shop"))
            if _停: err.append((ln, d.get("name"), f"[SHOP_INACTIVE] {_停}"))
            else: _留.append((ln, d))
        good = _留
    # 真实时钟:导入批次号,记的是真实世界里这次导入发生在哪一秒
    batch=f"IMP{datetime.datetime.now():%y%m%d%H%M%S}"
    if not dry:
        n=rows("SELECT COUNT(*) c FROM customer")[0]["c"]
        with _conn() as c:
            for j,(ln,d) in enumerate(good):
                nid=f"C{40000+n+j}"
                import shop_key as _SK  # 门店码的唯一入口
                c.execute("""INSERT INTO customer(id,name,phone,phone_tail,shop,shop_code,
                  advisor_no,lifecycle,
                  level,created,order_cnt,paid_amount,last_interact,addr,birthday,archived,
                  first_order,orders_12m,quarters_12m,amount_12m,idle_days,matched,manual_lc,manual_at)
                  VALUES(?,?,?,?,?,?,?,'潜在','普通',wtoday(),0,0,wtoday(),
                  '','',0,NULL,0,0,0,0,'潜在',NULL,NULL)""",
                  (nid,d["name"],d["phone"],d["phone"][-4:],d["shop"],
                   _SK.码(c, d["shop"]),
                   顾问工号(d["advisor"])))
        # 疑似重复进人工确认队列
        with _conn() as c:
            for ln,nm,why2 in review:
                c.execute("INSERT OR IGNORE INTO task(id,type,ref_id,status,created,summary) VALUES(?,?,?,?,?,?)",
                  (f"TIMP-{batch}-{ln}","客户合并确认",f"导入第 {ln} 行|{nm}","待处理",
                   _wnow().strftime("%Y-%m-%d %H:%M"),why2))
    log_op(actor,"import",batch,"—","导入",True,"IMPORT",
      f"批次 {batch}:成功 {len(good)}、跳过 {len(skip)}、错误 {len(err)}、待人工确认 {len(review)}"
      + ("(试算,未写入)" if dry else ""),{"role":role})
    return dict(ok=True,code="IMPORT",batch=batch,dry=dry,
      counts=dict(total=len(rd),ok=len(good),skip=len(skip),err=len(err),review=len(review)),
      detail=dict(skip=[[a,b,c2] for a,b,c2 in skip[:20]],
                  err=[[a,b,c2] for a,b,c2 in err[:20]],
                  review=[[a,b,c2] for a,b,c2 in review[:20]]),
      reason=(f"试算完成,批次 {batch}:可导入 {len(good)} 行,跳过 {len(skip)},错误 {len(err)},待确认 {len(review)}"
              if dry else
              f"导入完成,批次 {batch}:新增 {len(good)} 人,跳过 {len(skip)},错误 {len(err)},"
              f"{len(review)} 条进入人工确认队列"))

import json as _j
def apply_approval(kind,target,payload,note,actor,role="顾问"):
    """发起高风险操作审批(PRD 第 8 章:等级调整/积分调整/客户批量转移)"""
    if role not in ("店长","总部运营"):
        log_op(actor,"approval",target,"—","申请",False,"WRONG_ROLE",
               f"{kind}须由店长及以上发起,当前角色:{role}",{})
        return dict(ok=False,code="WRONG_ROLE",reason=f"{kind}须由店长及以上发起,当前角色:{role}")
    if not (note or "").strip():
        return dict(ok=False,code="NEED_REASON",
                    reason=f"{kind}必须填写原因(PRD 6.1:须填写原因并记录日志)")
    pre={"等级调整":"AP-LV","积分调整":"AP-PT","客户转移":"AP-TR"}.get(kind,"AP-XX")
    n=rows("SELECT COUNT(*) c FROM approval WHERE kind=?",kind)[0]["c"]+1
    aid=f"{pre}-{n:03d}"
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO approval(id,kind,target,payload,status,applied_by,applied_at,decided_by,decided_at,note) VALUES(?,?,?,?,?,?,wnow(),NULL,NULL,?)",
                  (aid,kind,target,_j.dumps(payload,ensure_ascii=False),"待审批",actor,note))
    log_op(actor,"bk-approval",aid,"—","待审批",True,"APPLY",f"{kind} · {target} · {note}",{"role":role})
    return dict(ok=True,code="APPLY",id=aid,
      reason=f"{kind}申请 {aid} 已提交,等待总部运营审批")

def decide_approval(aid,to,note,actor,role="顾问",me=None):
    r=rows("SELECT * FROM approval WHERE id=?",aid)
    if not r: return {"error":"审批单不存在"}
    a=r[0]; cur=a["status"]
    # 能不能批、批了改什么,和智能体那条路(api.decide_approval)**同一份**:api.审批上下文 / api.审批生效。
    # 原来这里只按角色判、自己写一段转移 —— 两个入口各写一份,10-25 发现一个批了转、一个批了不转。
    ctx=backend.审批上下文(me or {"role":role},a)
    ok,code,why=fsm.check("bk-approval",cur,to,ctx)
    log_op(actor,"bk-approval",aid,cur,to,ok,code,why or (note or ""),{"role":role})
    if not ok: return dict(ok=False,code=code,reason=why)
    applied=""
    with _conn() as c:
        if to=="已通过":
            applied=backend.审批生效(c,a)
        c.execute("UPDATE approval SET status=?,decided_by=?,decided_at=wnow(),note=? WHERE id=?",
                  (to,(me or {}).get("no") or actor,(a["note"] or "")+" | 审批:"+(note or ""),aid))
    if applied:
        log_op(actor,a["kind"],a["target"],"审批通过","已执行",True,"APPLIED",applied,{})
    return dict(ok=True,code=to,reason=f"审批单 {aid} {to}"+(";"+applied if applied else ""))

def approval_detail(aid,me):
    """聊天卡片的「看详情」弹窗 / 审批中心定位用:一张审批单的全部事实 + **登录的这个人能不能批**。

    看得到的范围:总部运营看全部;店长只看客户都在他店里的那几张。**别人的单和不存在的单对外是同一句话** ——
    否则这个接口本身就成了「这张单存不存在」的探测器。"""
    看不到=dict(看不到=True,为什么="这张审批单不在你能看的范围里(或者不存在)")
    if not me: return 看不到        # 没登录在取数之前就回(11-12:原来先查了单再判)
    r=rows("SELECT * FROM approval WHERE id=?",aid)
    if not r: return 看不到
    a=r[0]
    try: pl=_j.loads(a["payload"] or "{}")
    except Exception: pl={}
    核=backend.转移核对(a["target"],pl) if a["kind"]=="客户转移" else None
    if me.get("role")!="总部运营":
        范=backend.本店范围(me)
        if 范 is not None:
            with _conn() as c: 我店=backend._SK.码(c,范) if 范 else None
            店们={x["店码"] for x in (核 or {}).get("客户们") or []} if 核 else {None}
            if not 我店 or 店们!={我店}: return 看不到
    if a["status"]!="待审批":
        能,为何=False,f"这张单已经{a['status']}了"
    elif 核 is not None:
        能,为何=backend.能批转移吗(me,核)
    else:
        能,为何=(me.get("role")=="总部运营"),("总部运营可以批" if me.get("role")=="总部运营" else "这一类只有总部运营能批")
    申请人=rows("SELECT name,role FROM staff WHERE no=? OR name=?",a["applied_by"] or "",a["applied_by"] or "")
    return dict(单号=a["id"],类型=a["kind"],状态=a["status"],对象=a["target"],要改成什么=pl,
                理由=pl.get("reason") or a["note"],申请人=(f"{申请人[0]['name']}({申请人[0]['role']})" if 申请人 else a["applied_by"]),
                申请时间=a["applied_at"],审批人=a["decided_by"],审批时间=a["decided_at"],批注=a["note"],
                客户们=(核 or {}).get("客户们"),转给=(backend._员工称呼(核["接手"]["no"]) if 核 and 核.get("接手") else pl.get("to_advisor")),
                核对问题=(核 or {}).get("问题") or None,我能批=能,为什么=为何,
                说明="批准即生效:客户归属改过去、未完成的预约一起迁;驳回什么都不改。批注必填。")

def _审批看得到(本店):
    """按门店划范围(用户 10-23 拍;11-11 补齐):审批单的 target 是「客户号|客户号…」,
    **全部是本店客户**才看得到 —— 和合并确认同一条(有一位是别家店的,就漏了别家店的客户)。
    → None 表示不限,否则是看得到的审批单号集合。"""
    if 本店 is None: return None
    片, 参 = _店片(本店)
    本店客 = {r["id"] for r in rows(f"SELECT id FROM customer WHERE {片}", *参)}
    return {r["id"] for r in rows("SELECT id, target FROM approval")
            if (lambda xs: xs and all(x in 本店客 for x in xs))(
                [x for x in (r["target"] or "").split("|") if x.strip()])}

def approval_list(q, 本店=None):
    _看=_审批看得到(本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐)
    d=_simple("approval",q,["id","target"],{"id","applied_at"},["kind","status"],"applied_at DESC",
              只留=None if _看 is None else (lambda r: r["id"] in _看))
    for r in d["rows"]:
        try: r["pl"]=_j.loads(r["payload"] or "{}")
        except Exception: r["pl"]={}
        nm=rows("SELECT name FROM customer WHERE id=?",(r["target"] or "").split("|")[0])
        r["target_name"]=nm[0]["name"] if nm else ""
    return d

def approvals(me=None, 本店=None):
    """审批中心:待总部运营审批的事项(后台 PRD 6.2 / 8.1)。高风险那几张带「我能批」—— 本店的客户转移店长也能批(10-25)"""
    import ops as _ops
    _看工单=_ops.看得到的工单(本店); _看审批=_审批看得到(本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐)
    merge=rows("SELECT * FROM task WHERE type='客户合并确认' AND status='待总部审批' ORDER BY id")
    if _看工单 is not None: merge=[m for m in merge if m["id"] in _看工单]
    for m in merge:
        a,b=(m["ref_id"] or "|").split("|")[:2]
        ra=rows("SELECT id,name,created FROM customer WHERE id=?",a)
        rb=rows("SELECT id,name,created FROM customer WHERE id=?",b)
        m["a"]=ra[0] if ra else None; m["b"]=rb[0] if rb else None
    exp=rows("SELECT * FROM download_task WHERE status='生成中' ORDER BY created DESC")
    risky=rows("SELECT * FROM approval WHERE status='待审批' ORDER BY applied_at DESC")
    if 本店 is not None:   # 按门店划范围(用户 10-23 拍;11-11 补齐):导出任务按发起人归店
        _片, _参 = _店片(本店)
        _本店人 = {r["no"] for r in rows(f"SELECT no FROM staff WHERE {_片}", *_参)}
        exp=[x for x in exp if x.get("created_by") in _本店人]
        risky=[r for r in risky if r["id"] in _看审批]
    for r in risky:
        try: r["pl"]=_j.loads(r["payload"] or "{}")
        except Exception: r["pl"]={}
        nm=rows("SELECT name FROM customer WHERE id=?",(r["target"] or "").split("|")[0])
        r["target_name"]=nm[0]["name"] if nm else ""
        # 给人看的三栏(10-26 用户截图):理由在 payload.reason 里,原来那栏读的是审批批注(待审批时恒空);
        # 申请人只给工号;调整内容把 to_advisor_no / reason 这些内部键原样摊出来
        pl=r["pl"] if isinstance(r["pl"],dict) else {}
        r["原因"]=pl.get("reason") or r.get("note") or ""
        r["申请人名"]=backend._员工称呼(r["applied_by"]) or r["applied_by"]
        if r["kind"]=="客户转移":
            n=len([x for x in (r["target"] or "").split("|") if x.strip()])
            r["内容"]=f"转给 {backend._员工称呼(pl.get('to_advisor_no')) or pl.get('to_advisor') or '?'}"+(f" · 共 {n} 位" if n>1 else "")
        elif "from" in pl or "to" in pl:
            r["内容"]=f"{pl.get('from','?')} → {pl.get('to','?')}"
        elif "delta" in pl:
            r["内容"]=f"积分 {'+' if str(pl['delta'])[:1] not in '+-' else ''}{pl['delta']}"
        else:
            r["内容"]=" · ".join(f"{k}={v}" for k,v in pl.items() if k!="reason")
        # 这个登录的人能不能批这一张 —— 页面照这个显示按钮;**真判在 decide_approval 的 fsm.check**,这里只是同一份预判
        d=approval_detail(r["id"],me) if me else {"看不到":True}
        r["我能批"]=bool(d.get("我能批")); r["为什么"]=d.get("为什么") or ("没登录" if not me else "")
    return dict(merge=merge, export=exp, risky=risky,
      rules=[["客户合并","由店长发起、总部运营审批;保留最早客户编号;订单积分只建立关联不重复累计","后台 PRD 6.2"],
             ["批量导出","不走审批(用户 11-12 拍,台账第十六条):限店长以上,每次导出进操作日志,手机号只给尾号","台账 11-12"],
             ["客户转移","同店转移自动迁移未完成跟进任务和未来预约;跨店转移保留已确认预约。本店的转移那家店的店长也能批(2026-10-25 业务拍),批准即生效","后台 PRD 6.2"],
             ["等级与积分调整","总部运营可人工调整,但须填写原因并记录日志","后台 PRD 6.1"]],
      todo=len(merge)+len(exp)+len(risky))

def aftersale_list(q, 本店=None):
    d=_simple("aftersale",q,["id","order_id","customer_id"],
              {"id","created","amount"},["kind","status","shop"],"created DESC",本店=本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐)
    for r in d["rows"]:
        nm=rows("SELECT name FROM customer WHERE id=?",r["customer_id"])
        r["cname"]=nm[0]["name"] if nm else ""
    d["chain"]=dict(仅退款=["待确认","审批同意","审批失败","退款失败","待结算","已完成"],
                    退货退款=["提交申请","审批同意","审批拒绝","商品寄回","已入库","退款成功","退款失败","已完成"])
    d["readonly"]=True
    return d

def maintain_list(q, 本店=None):
    d=_simple("maintain",q,["id","order_id","customer_id","item"],
              {"id","created"},["status","shop"],"created DESC",本店=本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐)
    for r in d["rows"]:
        nm=rows("SELECT name FROM customer WHERE id=?",r["customer_id"])
        r["cname"]=nm[0]["name"] if nm else ""
    d["chain"]=["待确认","待入库","待处理","处理中","待签收","已完成"]
    d["readonly"]=True
    return d

def factory_rollback(body, me):
    """店长人工回退(发错件 / 到店发现要返工,业务 09-23)。
    **me 由路由从登录态取**(`_me(self)`),不读请求体里的 role —— 也是为了能在库副本上跑冒烟。"""
    import factory_inbox as _fi
    if not me:
        return dict(ok=False, code="NO_LOGIN", reason="请先登录 —— 回退要记是谁点的")
    # ⚠️ **db=DB**:跟着 server 自己的库走。不传的话写口认它自己的默认路径 ——
    # 写冒烟在库副本上跑时,这两个接口会**写进真库**(2026-09-24 当场撞上:真库里多了一条回退)。
    return _fi.人工回退((body.get("order_id") or "").strip(), (body.get("cause") or "").strip(),
                      (body.get("note") or "").strip(), me, db=DB)


def delay_told(body, me):
    """顾问点「已通知顾客」(业务 09-23)。不点的话这份清单只进不出,两天后就没人看了。"""
    import factory_inbox as _fi
    if not me:
        return dict(ok=False, code="NO_LOGIN", reason="请先登录 —— 要记下是谁通知的")
    try:
        did = int(body.get("delay_id"))
    except (TypeError, ValueError):
        return dict(ok=False, code="BAD_ID", reason="没说是哪一条延期记录")
    return _fi.标记已通知(did, me, db=DB)      # db=DB 同上:别写进真库


def order_log_page(oid):
    """一张单的日志(业务 09-23:每个订单一条独立日志)。
    状态变化、每条工厂回传(含被拒和作废的)、人工回退、延期、签收侧的事件,按时间排成一条。"""
    import factory_inbox as _fi
    _fi.ensure()
    o = rows("SELECT id, customer_id, kind, status, prd_status, shop, advisor_no, created, amount FROM ordr "
             "WHERE id=?", (oid or "").strip())
    if not o:
        return {"error": f"没有订单 {oid}"}
    o = o[0]
    cu = rows("SELECT name FROM customer WHERE id=?", o["customer_id"])
    items = rows("SELECT id, name, qty, wearer_id FROM ordr_item WHERE order_id=? ORDER BY id", o["id"])
    return dict(order=o, 客户=(cu[0]["name"] if cu else o["customer_id"]), 订单行=items,
                日志=_fi.订单日志(o["id"]), 包裹=_fi.包裹们(o["id"]),
                note="被拒收、被作废的回传也在里面 —— 只留成功的,出了事最想知道的那几条恰好都不在。")


def 自有工坊待报工(me):
    """这个人现在能报哪几件(业务 2026-09-25)。

    ⚠️ **只列自有工坊的单。** 外发工厂的单谁都不许替它报 —— 那条规矩在
    knowledge/factory_feed.能不能报工() 里判,而这里**连列都不列** ——
    列出来再拒,等于让人点了才知道不行;不列,人一眼就知道这不是他的活。
    (两种都不会出错,但一种让人白点一次。)

    工匠只看自己名下的在制件,店长看本店,总部运营看全部。
    """
    import factory_inbox as _fi
    from seed import TODAY
    _fi.ensure()
    角色 = (me or {}).get("role")
    if 角色 not in ("工匠", "店长", "总部运营"):
        return dict(rows=[], today=TODAY, 说明="只有工匠和店长能报工 —— 报工的是做这件活的人",
                    能报=False)
    条, 参 = [], []
    if 角色 == "工匠":
        条.append("w.artisan=?"); 参.append((me or {}).get("no"))
    elif 角色 == "店长":
        条.append("o.shop=?"); 参.append((me or {}).get("shop"))
    where = (" AND " + " AND ".join(条)) if 条 else ""
    rs = rows(f"""SELECT o.id, o.shop, o.status, o.prd_status, w.id wo, w.artisan, w.craft,
                         w.due_date, f.promise_date
                  FROM ordr o
                  JOIN factory_msg f ON f.order_id=o.id AND f.event='接单' AND f.result='收下'
                                    AND f.factory='自有工坊'
                  LEFT JOIN workorder w ON w.ref=o.id AND w.status='在制'
                  WHERE o.kind='定制品订单'
                    AND o.status IN ('生产中','已生产','待发货'){where}
                  ORDER BY f.promise_date LIMIT 60""", *参)
    # ⚠️ 上面是 `*参` 不是 `tuple(参)`:`rows(sql, *a)` 收的是**散开的参数**,
    # 传元组会被当成**一个**参数绑进去(ProgrammingError: type 'tuple' is not supported)。
    # 而注释也不能写在那段三引号 SQL 里面 —— SQLite 会把 `#` 当成非法记号。
    # 下一步该报什么 —— 按订单现在这一档现算,**不让人猜**
    下一步 = {"生产中": "完工", "已生产": "质检通过", "待发货": "发出"}
    for r in rs:
        r["下一步"] = 下一步.get(r["status"])
        r["要单号"] = r["下一步"] == "发出"
    return dict(rows=rs, today=TODAY, 能报=True, 角色=角色,
                说明=("只列**自有工坊**的单 —— 外发工厂的单只能工厂自己回传,"
                      "这里连列都不列;工匠只看自己名下的在制件。"))


def 工坊报工(body, me):
    import factory_inbox as _fi
    from seed import TODAY
    oid = (body.get("order_id") or "").strip()
    事 = (body.get("event") or "").strip()
    if 事 not in ("完工", "质检通过", "发出"):
        return dict(ok=False, reason="event 只能是 完工 / 质检通过 / 发出")
    r = _fi.报工(oid, 事, me, 件=body.get("item"),
                 物流单号=body.get("tracking_no"), db=DB, 今天=TODAY)
    return dict(ok=(r["结论"] == "收下"), 结论=r["结论"], reason=r["理由"], 效果=r.get("效果"))


def factory_feed_page(q, me=None, 范围=None):
    """工厂回传页(业务 09-22:生产和发货只认工厂回传)。该催清单 + 收件箱里要人看的那几条。
    「今天」按演示世界的今天(seed.TODAY),不按机器时钟 —— 和造数据、判超期用的是同一天。"""
    import factory_inbox as _fi, alert_dispatch as _ad
    from seed import TODAY
    _fi.ensure()
    # 按门店划范围(用户 10-23 拍;11-11 补齐):`范围` 由路由按登录身份给(None = 跨店看全部),
    # 下面每一块都按订单的门店收。原来只给「这行能不能派」打标,别家店的单照样全列
    片, 参 = _店片(范围, "o")
    chase = _fi.该催清单(TODAY, shop=范围)
    跟 = _ad.跟进情况("工厂催办", [x["订单"] for x in chase])
    本店 = None if (me or {}).get("role") == "总部运营" else (me or {}).get("shop")
    for x in chase:
        接 = rows("SELECT factory FROM factory_msg WHERE order_id=? AND event='接单' AND result='收下' LIMIT 1", x["订单"])
        x["生产方"] = 接[0]["factory"] if 接 else None
        # 已跟进:最近一条从这行派出的任务(谁 / 哪条 / 办完没有 / 那次是哪个超期日)
        if x["订单"] in 跟: x["跟进"] = 跟[x["订单"]]
        # 这行能不能派:店长只派本店的单(和写口 alert_dispatch.工厂催办项 同一个范围)
        x["本店"] = 本店 is None or x.get("门店") == 本店
    stat = {r["result"]: r["n"] for r in rows(
        f"SELECT f.result, COUNT(*) n FROM factory_msg f LEFT JOIN ordr o ON o.id=f.order_id WHERE {片} GROUP BY f.result", *参)}
    look = rows("SELECT f.order_id, f.event, f.factory, f.at, f.result, f.reason FROM factory_msg f "
                f"LEFT JOIN ordr o ON o.id=f.order_id WHERE f.result IN ('挂异常','拒收','暂存') AND {片} "
                "ORDER BY f.at DESC LIMIT 200", *参)
    # 延期待通知(业务 09-23:顾问通知完点「已通知」,不点的话这份清单只进不出)
    told = rows(f"""SELECT d.id, d.order_id, d.old_promise, d.new_promise, d.reason, d.at, o.shop, o.advisor_no
                   FROM factory_delay d JOIN ordr o ON o.id=d.order_id
                   WHERE d.told_at IS NULL AND o.status NOT IN ('取消','完成') AND {片} ORDER BY d.at DESC LIMIT 100""", *参)
    # 人工回退(发错件 / 到店返工)—— **一直留着**,页面上看得到这张单倒退过
    back = rows(f"""SELECT r.order_id, r.at, r.cause, r.note, r.frm, r.too, r.freight, s.name by_name
                   FROM order_rollback r LEFT JOIN staff s ON s.no=r.by_no LEFT JOIN ordr o ON o.id=r.order_id
                   WHERE {片} ORDER BY r.at DESC LIMIT 100""", *参)
    # 包裹:在途和到店的(已签收的在签收那一侧看)
    pkgs = rows(f"""SELECT p.pkg_id, p.order_id, p.tracking_no, p.shipped_at, p.arrived_at, p.status,
                          (SELECT COUNT(*) FROM pkg_item i WHERE i.pkg_id=p.pkg_id) n, o.shop
                   FROM pkg p JOIN ordr o ON o.id=p.order_id
                   WHERE p.void_at IS NULL AND p.status IN ('在途','到店') AND {片} ORDER BY p.shipped_at DESC LIMIT 100""", *参)
    分批 = rows("SELECT COUNT(*) n FROM (SELECT p.order_id FROM pkg p LEFT JOIN ordr o ON o.id=p.order_id "
               f"WHERE p.void_at IS NULL AND {片} GROUP BY p.order_id HAVING COUNT(*)>1)", *参)[0]["n"]
    return dict(today=TODAY, chase=chase, stat=stat, look=look, told=told, back=back, pkgs=pkgs, 分批=分批,
                派单=_预警派单(me, "订单跟踪"),
                note="生产和发货是工厂回传的事实,门店和后台不能手动推(订单状态机只认收下了的回传)。"
                     "生产方有自有工坊和外发工厂两种,谁接的单谁报,不许转厂;别家报、车间工单还在制却报完工,都挂异常等人核。"
                     "可以分批发货,每个包裹独立;发错件 / 到店发现要返工由店长人工回退,运费公司承担;"
                     "工厂延期后按新的完工日判超期,但原承诺日和延期次数一直留着。"
                     "现在没接真的供应链系统,回传由模拟工厂发出。")


def guide_perf(q, 本店=None):
    """导购业绩:按顾问聚合。原设计稿无此页面,按后台 PRD 第 9 章数据指标口径实现。"""
    片, 参 = _店片(本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐):只列本店顾问
    advs=rows(f"SELECT no,name,role,shop FROM staff WHERE role='顾问' AND {片} ORDER BY no",*参)
    out=[]
    for a in advs:
        # ⚠️ **按工号数,不按名字 LIKE。**
        # 原来是 `WHERE advisor LIKE '%林岚%'` —— 名字一改,这几个统计**当场归零**,
        # 而归零在页面上就是「这个顾问没有客户、没有订单」,
        # **看不出是坏了**。而且 LIKE 还会把「林岚岚」这样的名字一起数进来。
        no=a["no"]
        cust_n=rows(f"SELECT COUNT(*) c FROM customer WHERE advisor_no=? AND {_人头()}",no)[0]["c"]   # 按人
        # ⚠️ **业绩 = 已付款、没关闭的单,按实收加总**(后台 PRD 第 9 章口径,也是零售业通行的「净实收」)。
        #    原来写的是 `status IN ('已完成','待收货','待发货')` —— 那是 **PRD 口径的名字**,
        #    而 status 列存的是**设计稿口径**(完成 / 已发货 / 待完成……,见上面 TAB_MAP),
        #    三个名字只对上一个「待发货」:全库 130 单、48.8 万,真实该算的约 2.5 万单、1.45 亿。
        #    **名字对不上时 IN 不报错,只是悄悄少数** —— 页面上看就是「这个顾问业绩很少」。
        #    所以按 prd_status 排除「待付款 / 已关闭」,而不是列举该算的:新增一个状态时宁可多算被看见,
        #    也别漏算没人发现。钱用 received(实收),不用 amount(订单金额)—— 定金、部分付款时两者不同。
        od=rows("""SELECT COUNT(*) n, COALESCE(SUM(received),0) amt FROM ordr
                   WHERE advisor_no=? AND prd_status NOT IN ('待付款','已关闭')""",no)[0]
        # 其中已交付完成 —— 不少门店的提成要等交付完成才结算(业务 2026-09-22 要加这一列)。
        # 是上面那个数的**子集**,不是另一套业绩:同样按实收、同样排除待付款 / 已关闭。
        dn=rows("""SELECT COUNT(*) n, COALESCE(SUM(received),0) amt FROM ordr
                   WHERE advisor_no=? AND prd_status='已完成'""",no)[0]
        # 到店率的分母:**已经到时间、没被取消**的预约(业务 2026-09-22 确认,附录 A-183)。
        # 原来是全部预约 —— 取消的、还没确认的都算进去,9 个顾问全部标黄,标了等于没标。
        # 已过期 = 客户一直没确认、系统到点作废的,不是顾问没请来人,也不算。
        from seed import TODAY as _T
        apt=rows("""SELECT COUNT(*) c FROM appointment WHERE advisor_no=?
                    AND (status IN ('已到店','已完成','爽约') OR (status='已预约' AND start_ts<?))""",no,_T)[0]["c"]
        arr=rows("SELECT COUNT(*) c FROM appointment WHERE advisor_no=? AND status IN ('已到店','已完成')",no)[0]["c"]
        fu=rows("SELECT COUNT(*) c FROM followup WHERE advisor_no=?",no)[0]["c"]
        sc=rows("SELECT COUNT(*) c FROM schedule WHERE advisor_no=?",no)[0]["c"]
        scd=rows("SELECT COUNT(*) c FROM schedule WHERE advisor_no=? AND status='完结'",no)[0]["c"]
        out.append(dict(no=a["no"],name=a["name"],shop=a["shop"],cust=cust_n,
          orders=od["n"],amount=od["amt"],done_orders=dn["n"],done_amount=dn["amt"],appt=apt,arrived=arr,
          arrive_rate=round(arr/apt*100) if apt else None,     # 没有预约不给率,页面不标色
          followup=fu,task=sc,task_done=scd,
          task_rate=round(scd/sc*100) if sc else 0,
          avg=round(od["amt"]/od["n"],2) if od["n"] else 0))
    key=(q.get("sort") or ["amount"])[0]
    out.sort(key=lambda r:r.get(key,0) or 0,reverse=(q.get("dir") or ["desc"])[0]!="asc")
    return dict(rows=out,total=len(out),
      note="原设计稿无导购业绩页面,本页按后台 PRD 第 9 章「数据指标口径」实现;销售额口径为实付金额,只算已付款的单,不含待付款和已关闭订单;「其中已交付完成」是它的一部分,只算订单已完成的,供按交付结算提成时参考。")

def stock_log_list(q):
    d=_simple("stock_log",q,["sku","spu","ref","operator"],{"id","ts","delta"},
              ["kind","operator"],"ts DESC")
    names={r["spu"]:r["name"] for r in rows("SELECT spu,name FROM product")}
    for r in d["rows"]: r["pname"]=names.get(r["spu"],"")
    d["stat"]=rows("""SELECT kind, COUNT(*) n, SUM(delta) sum_d FROM stock_log
                      GROUP BY kind ORDER BY n DESC""")
    return d

def aftersale_detail(aid):
    r=rows("SELECT * FROM aftersale WHERE id=?",aid)
    if not r: return {"error":"售后单不存在"}
    a=r[0]
    o=rows("SELECT * FROM ordr WHERE id=?",a["order_id"])
    a["order"]=o[0] if o else None
    a["items"]=rows("SELECT * FROM ordr_item WHERE order_id=?",a["order_id"])
    # 名字列 2026-09-16 已删,这里改取工号,名字交给 填顾问名() 现造
    cn=rows("SELECT id,name,phone,shop,advisor_no,level FROM customer WHERE id=?",a["customer_id"])
    填顾问名(cn)
    if cn:
        import mask as _mk
        c0=_mk.给人看行(cn[0])      # 手机前三后四、固话前三后三(清单)
        a["customer"]=c0
    CHAIN=dict(仅退款=["待确认","审批同意","审批失败","退款失败","待结算","已完成"],
               退货退款=["提交申请","审批同意","审批拒绝","商品寄回","已入库","退款成功","退款失败","已完成"])
    a["chain"]=CHAIN.get(a["kind"],[])
    a["idx"]=a["chain"].index(a["status"]) if a["status"] in a["chain"] else -1
    return a

def maintain_detail(mid):
    r=rows("SELECT * FROM maintain WHERE id=?",mid)
    if not r: return {"error":"维保单不存在"}
    m=r[0]
    # 同上:按工号取,名字现造
    cn=rows("SELECT id,name,phone,shop,advisor_no FROM customer WHERE id=?",m["customer_id"])
    填顾问名(cn)
    if cn:
        import mask as _mk
        c0=_mk.给人看行(cn[0])      # 手机前三后四、固话前三后三(清单)
        m["customer"]=c0
    o=rows("SELECT id,status,amount,created FROM ordr WHERE id=?",m["order_id"])
    m["order"]=o[0] if o else None
    m["chain"]=["待确认","待入库","待处理","处理中","待签收","已完成"]
    m["idx"]=m["chain"].index(m["status"]) if m["status"] in m["chain"] else -1
    return m

def save_product(d,actor,role="顾问"):
    """新建或编辑商品。下架不影响历史订单(见 bk-product 状态机 notes)。

    ⚠️ **只有总部运营。** 原来是「店长及以上」,那是个漏洞:

    商品是**全国一份的主数据** —— 它挂的版型决定用料基准、工期、
    能做哪些尺码、量体量哪些项。店长能改的话,同一个 SPU 在静安店挂 PT55、
    在徐汇店挂 PT57,于是:

      · 同一件衣服在两家店**报出不同的价**(用料基准 4.4 米 vs 3.78 米)
      · 量体模板也不同 → 两家店量的项目不一样
      · 而**报表上完全正常**,没有任何地方会报错

    判据和「等级调整 / 积分调整 / 客户转移 要总部运营审批」是同一条:
    **它绕过了一条本该全局统一的规则。**

    门店该定的是**这一单用哪个变体**(标准 / 加长 / 改良通勤)——
    客户身高体型不同,那是门店的判断;而「形制 + 性别」由总部定死。

    和 `save_syscode`(系统编码)同级,不和 `import_customers`(客户导入)同级 ——
    客户是门店的,商品和编码是全国的。
    """
    if role != "总部运营":
        return dict(ok=False,code="WRONG_ROLE",
                    reason=f"商品维护须由**总部运营**操作,当前角色:{role}。"
                           f"商品是全国一份的主数据 —— 它挂的版型决定用料、工期和量体项,"
                           f"门店各改一份会让同一件衣服在两家店报出不同的价。"
                           f"门店该定的是这一单用哪个变体(标准/加长/改良通勤)")
    spu=(d.get("spu") or "").strip()
    name=(d.get("name") or "").strip()
    if not name: return dict(ok=False,code="NEED_NAME",reason="商品名称必填")
    try: price=float(d.get("base_price") or 0)
    except Exception: return dict(ok=False,code="BAD_PRICE",reason="基础价必须是数字")
    if price<=0: return dict(ok=False,code="BAD_PRICE",reason="基础价必须大于 0")
    cat=d.get("category") or ""
    if cat and not rows("SELECT 1 FROM category WHERE code=?",cat):
        return dict(ok=False,code="BAD_CATEGORY",reason=f"品类 {cat} 不存在")
    kind=d.get("kind") or "标品"
    tpl=d.get("template") or None
    if kind=="定制品" and not tpl:
        return dict(ok=False,code="NEED_TEMPLATE",reason="定制品必须关联量体模版")
    if tpl:
        code=tpl.split(" ")[0]
        t=rows("SELECT status FROM measure_tpl WHERE code=?",code)
        if not t: return dict(ok=False,code="BAD_TEMPLATE",reason=f"量体模版 {code} 不存在")
        if t[0]["status"]!="启用":
            return dict(ok=False,code="TPL_DISABLED",reason=f"量体模版 {code} 已停用,不可关联")
    # ── 设计稿基本信息块有 12 项,而编辑表单原来只写 5 个 ──────────────
    # 吊牌价 / 计量单位 / 性别 / 佣金方式 / 佣金比例 / 备注 / 主图
    # **只有新建时写一次,之后永远改不了** —— 而页面上照样显示它们,
    # 所以表现出来只是「点编辑,看到的字段比详情页少」,不报错。
    def _num(k, lo=None):
        v = d.get(k)
        if v in (None, ""): return None, None
        try: v = float(v)
        except Exception: return None, f"{商品字段名.get(k,k)}必须是数字"
        if lo is not None and v < lo: return None, f"{商品字段名.get(k,k)}不能小于 {lo}"
        return v, None
    tagp, e1 = _num("tag_price", 0)
    comv, e2 = _num("commission_val", 0)
    pts,  e3 = _num("points", 0)
    for e in (e1, e2, e3):
        if e: return dict(ok=False, code="BAD_NUMBER", reason=e)
    # **吊牌价低于销售价是错的** —— 吊牌价是划线价,低了页面上会出现
    # 「原价 ¥80 现价 ¥100」这种自相矛盾的展示,而它不会报错。
    if tagp is not None and tagp < price:
        return dict(ok=False, code="BAD_TAGPRICE",
                    reason=f"吊牌价 ¥{tagp:.0f} 低于销售价 ¥{price:.0f} —— "
                           f"吊牌价是划线价,低了页面上会出现「原价比现价还低」")
    ct = d.get("commission_type")
    if ct and ct not in ("按比例", "按金额"):
        return dict(ok=False, code="BAD_COMMISSION", reason="佣金分配方式只能是「按比例」或「按金额」")
    if ct == "按比例" and comv is not None and comv > 100:
        return dict(ok=False, code="BAD_COMMISSION", reason="按比例时佣金不能超过 100%")
    gd = d.get("gender")
    if gd and gd not in ("女", "男", "童", "通用"):
        return dict(ok=False, code="BAD_GENDER", reason="性别只能是 女 / 男 / 童 / 通用")

    new = not spu
    if new:
        n=rows("SELECT COUNT(*) c FROM product")[0]["c"]
        spu=f"lxys_{900000000+n*7919:09d}"[:14]
    old=rows("SELECT * FROM product WHERE spu=?",spu)
    with _conn() as c:
        if old:
            # **这条 SET 子句和下面的「写入覆盖的字段」必须一模一样**,
            # `edit_log_check` 第一条盯着 —— 不一样的话日志就会撒谎。
            c.execute("""UPDATE product SET name=?,category=?,kind=?,base_price=?,template=?,
                         tag_price=COALESCE(?,tag_price),unit=COALESCE(?,unit),
                         gender=COALESCE(?,gender),points=COALESCE(?,points),
                         commission_type=COALESCE(?,commission_type),
                         commission_val=COALESCE(?,commission_val),
                         remark=COALESCE(?,remark),img_main=COALESCE(?,img_main),
                         updated=wnow() WHERE spu=?""",
                      (name,cat,kind,price,tpl,tagp,d.get("unit") or None,gd,
                       int(pts) if pts is not None else None,ct,comv,
                       d.get("remark"),d.get("img_main") or None,spu))
        else:
            # 具名列 —— product 表已按设计稿扩到 21 列,位置参数插入会静默错位
            c.execute("""INSERT INTO product
                (spu,name,category,kind,status,base_price,template,created,updated,cover,
                 tag_price,unit,gender,points,commission_type,commission_val,remark,
                 img_main,img_detail,img_intro)
                VALUES(?,?,?,?,'下架',?,?,wnow(),
                       wnow(),?,?,?,?,?,?,?,?,?,?,?)""",
                      (spu,name,cat,kind,price,tpl,name[:2],
                       round(price*1.12,2),d.get("unit") or "件",d.get("gender") or "女",
                       int(price*100),d.get("commission_type") or "按比例",
                       float(d.get("commission_val") or 10),d.get("remark"),
                       f"/img/{spu}-main.svg",
                       json.dumps({"小程序":[f"/img/{spu}-d{k}.svg" for k in (1,2,3)],
                                   "ipad":[]}, ensure_ascii=False),
                       json.dumps([{"组名":"商品信息","图":[f"/img/{spu}-intro.svg"]}],
                                  ensure_ascii=False)))
            c.execute("""INSERT INTO sku(code,spu,spec,color,size,price,stock,locked,status,
                         spec_code,points,img)
                         VALUES(?,?,?,?,?,?,0,0,'启用',?,?,?)""",
                      (f"{spu}-01",spu,"默认/均码","默认","均码",price,
                       f"GG{spu[-5:]}01",int(price*100),f"/img/{spu}-sku1.svg"))
    # ⚠️ `op_log` 这一条**保留**,但它记的是「这次操作允不允许」那一层
    # (frm='编辑'、too='已保存' 其实不是状态流转,是历史包袱,先不动它);
    # **「改了什么」要落在 edit_log**,见那张表上方的说明。
    log_op(actor,"product",spu,"新建" if new else "编辑","已保存",True,
           "CREATE" if new else "UPDATE",f"{name} · {kind} · ¥{price}",{"role":role})
    # ⚠️ **只 diff「写入真的覆盖了的字段」。**
    # 第一版把表单没提交的字段也算进来,于是日志写出「吊牌价 20160 → 空」
    # 「主图 → 空」—— **而那几个字段根本没被改动**(UPDATE 只写下面这五个)。
    # **一条撒谎的日志比没有日志糟**:查账的人会照着它去追一个从没发生过的改动。
    # 这个列表要和上面那条 UPDATE 的 SET 子句**一模一样**,`edit_log_check` 盯着。
    写入覆盖的字段 = ("name", "category", "kind", "base_price", "template",
                      "tag_price", "unit", "gender", "points",
                      "commission_type", "commission_val", "remark", "img_main")
    新值 = dict(name=name, category=cat, kind=kind, base_price=price, template=tpl)
    # COALESCE 的语义是「没传就保持原值」,所以**没传的字段要拿旧值填进 新值**,
    # 否则 diff 会把它算成「改成空」——**日志又会撒谎**(第一版就是栽在这儿)。
    if old:
        for k, v in (("tag_price", tagp), ("unit", d.get("unit") or None),
                     ("gender", gd), ("points", int(pts) if pts is not None else None),
                     ("commission_type", ct), ("commission_val", comv),
                     ("remark", d.get("remark")), ("img_main", d.get("img_main") or None)):
            新值[k] = dict(old[0]).get(k) if v is None else v
    if new:
        # 创建时**把落库的初值记全** —— 一条只写「创建商品」的日志,
        # 回答不了「这个商品一开始是什么样」,而那正是查改动史的起点。
        # 创建时**把落库的初值记全**(不止上面五个 —— 新建那条 INSERT 写了更多列)。
        # 一条只写「创建商品」的日志,回答不了「这个商品一开始是什么样」,
        # 而那正是查改动史的起点。
        初值 = dict(新值, unit=d.get("unit") or "件", gender=d.get("gender") or "女",
                    tag_price=round(price * 1.12, 2), points=int(price * 100),
                    commission_type=d.get("commission_type") or "按比例",
                    commission_val=float(d.get("commission_val") or 10),
                    remark=d.get("remark"), status="下架")
        log_edit(actor, d.get("actor_no"), "商品", spu, "创建商品",
                 [{"字段": 商品字段名.get(k, k), "改前": "", "改后": str(v)}
                  for k, v in 初值.items() if v not in (None, "")],
                 d.get("source") or "后台")
    else:
        log_edit(actor, d.get("actor_no"), "商品", spu, "编辑商品资料",
                 diff_fields({k: dict(old[0]).get(k) for k in 写入覆盖的字段},
                             新值, 商品字段名),
                 d.get("source") or "后台")
    return dict(ok=True,code="CREATE" if new else "UPDATE",spu=spu,
      reason=(f"商品 {spu} 已创建,默认状态为「下架」,补齐 SKU 与库存后再上架" if new
              else f"商品 {spu} 已更新"))

def save_block(d,actor):
    """页面区块增删改与排序"""
    act=d.get("act"); page=d.get("page")
    if not rows("SELECT 1 FROM page WHERE code=?",page): return {"error":"页面不存在"}
    bs=rows("SELECT * FROM page_block WHERE page=? ORDER BY sort",page)
    with _conn() as c:
        if act=="add":
            if len(bs)>=10: return dict(ok=False,code="TOO_MANY",reason="单页最多 10 个内容区块")
            c.execute("INSERT INTO page_block(page,sort,kind,title,cfg) VALUES(?,?,?,?,?)",
                      (page,len(bs)+1,d.get("kind"),d.get("title") or d.get("kind"),d.get("cfg") or ""))
            msg=f"新增「{d.get('kind')}」区块"
        elif act=="del":
            c.execute("DELETE FROM page_block WHERE id=?",(d.get("id"),))
            for i,b in enumerate([x for x in bs if str(x["id"])!=str(d.get("id"))],1):
                c.execute("UPDATE page_block SET sort=? WHERE id=?",(i,b["id"]))
            msg=f"删除区块 {d.get('id')} 并重排序号"
        elif act=="edit":
            c.execute("UPDATE page_block SET title=?,cfg=? WHERE id=?",
                      (d.get("title"),d.get("cfg"),d.get("id")))
            msg=f"编辑区块 {d.get('id')}"
        elif act=="move":
            ids=[b["id"] for b in bs]; i=ids.index(int(d.get("id")))
            j=i+(1 if d.get("dir")=="down" else -1)
            if j<0 or j>=len(ids): return dict(ok=False,code="EDGE",reason="已在首位或末位")
            ids[i],ids[j]=ids[j],ids[i]
            for k,bid in enumerate(ids,1): c.execute("UPDATE page_block SET sort=? WHERE id=?",(k,bid))
            msg=f"区块 {d.get('id')} {'下移' if d.get('dir')=='down' else '上移'}"
        else: return dict(ok=False,code="BAD_ACT",reason="未知操作")
        c.execute("UPDATE page SET updated=wnow(),status='草稿' WHERE code=? AND status='已发布'",(page,))
    log_op(actor,"page_block",page,"—",act,True,"BLOCK",msg,{})
    return dict(ok=True,code="BLOCK",reason=msg+";页面已回到草稿状态,需重新发布")

def tpl_impact(code):
    """**改这个模版会影响谁。** 改之前先算出来,别改完再说。"""
    return dict(
        商品=rows("SELECT COUNT(*) c FROM product WHERE template LIKE ?",f"{code}%")[0]["c"],
        量体人次=rows("SELECT COUNT(DISTINCT wearer_id) c FROM measure_rec WHERE tpl=?",
                      code)[0]["c"],
        量体记录=rows("SELECT COUNT(*) c FROM measure_rec WHERE tpl=?",code)[0]["c"])


def save_template(d,actor,role="顾问"):
    """新建或编辑量体模版。

    ⚠️ **编辑一个已经被引用的模版是这块最危险的动作。**
    模版被 N 个商品挂着、被 M 条量体记录用过。从模版里**移掉一个测量项**,
    那些历史记录就指向一个模版已经不包含的项 ——
    **既不算错也不算对,而报表上完全正常**。

    所以移除测量项时:**已经量过的那一项不许移**。
    不是「提示一下还是让你移」—— 移了之后那批记录就悬空了,
    而悬空的数据**没有任何检查会报**(它不违反任何外键)。
    要停用整个模版走「停用」,那是可逆的;移一项是不可逆的。
    """
    if role not in ("总部运营","店长"):
        return dict(ok=False,code="WRONG_ROLE",
                    reason=f"量体模版维护须由总部运营或店长操作,当前角色:{role}")
    code=(d.get("code") or "").strip()
    nm=(d.get("name") or "").strip()
    items=[x.strip() for x in (d.get("items") or "").split(",") if x.strip()]
    if not nm: return dict(ok=False,code="NEED_NAME",reason="模版名称必填")
    if not items: return dict(ok=False,code="NEED_ITEMS",reason="至少选择一个测量项")
    bad=[i for i in items if not rows("SELECT 1 FROM measure_item WHERE code=? AND status='启用'",i)]
    if bad: return dict(ok=False,code="BAD_ITEM",reason=f"测量项不存在或已停用:{'、'.join(bad)}")
    old=rows("SELECT * FROM measure_tpl WHERE code=?",code) if code else []
    if code and not old:
        return dict(ok=False,code="NOT_FOUND",reason=f"量体模版 {code} 不存在")

    if old:
        旧项=[r["item"] for r in rows("SELECT item FROM tpl_item WHERE tpl=? ORDER BY sort",code)]
        移掉=[i for i in 旧项 if i not in items]
        # **已经量过的那一项不许移** —— 移了那批记录就悬空,而悬空不违反任何外键,
        # 没有检查会报。要整个停用走「停用」,那是可逆的。
        挡=[]
        for i in 移掉:
            n=rows("SELECT COUNT(*) c FROM measure_rec WHERE tpl=? AND item=?",code,i)[0]["c"]
            if n:
                nmi=(rows("SELECT name FROM measure_item WHERE code=?",i) or [{"name":i}])[0]["name"]
                挡.append(f"{nmi}({i})已有 {n} 条量体记录")
        if 挡:
            return dict(ok=False,code="ITEM_IN_USE",
                        reason="这几项不能从模版里移掉:"+"；".join(挡)+
                               "。**移掉之后那批记录会指向一个模版不再包含的项** —— "
                               "既不算错也不算对,而报表上完全正常。"
                               "要停用整个模版请走「停用」(可逆),移项不可逆")
        with _conn() as c:
            c.execute("UPDATE measure_tpl SET name=?,descr=?,"
                      "updated=wnow() WHERE code=?",
                      (nm,d.get("descr") or "",code))
            c.execute("DELETE FROM tpl_item WHERE tpl=?",(code,))
            for j,it in enumerate(items,1):
                c.execute("INSERT INTO tpl_item(tpl,item,sort) VALUES(?,?,?)",(code,it,j))
        ch=[]
        if old[0]["name"]!=nm: ch.append({"字段":"模版名称","改前":old[0]["name"],"改后":nm})
        if (old[0]["descr"] or "")!=(d.get("descr") or ""):
            ch.append({"字段":"描述","改前":old[0]["descr"] or "","改后":d.get("descr") or ""})
        if 旧项!=items:
            ch.append({"字段":"测量项","改前":"、".join(旧项),"改后":"、".join(items)})
        log_edit(actor,d.get("actor_no"),"量体模板",code,"编辑量体模板",ch,
                 d.get("source") or "后台")
        log_op(actor,"measure_tpl",code,"—","编辑",True,"UPDATE",
               f"{nm} · {len(items)} 个测量项",{})
        imp=tpl_impact(code)
        return dict(ok=True,code="UPDATE",
                    reason=f"量体模版 {code} 已更新,含 {len(items)} 个测量项。"
                           f"**影响面**:{imp['商品']} 个商品挂着它,"
                           f"已有 {imp['量体人次']} 人 / {imp['量体记录']} 条量体记录用过")

    n=rows("SELECT COUNT(*) c FROM measure_tpl")[0]["c"]+1
    code=f"MT{n:02d}"
    with _conn() as c:
        c.execute("INSERT INTO measure_tpl(code,name,descr,status,updated_by,updated) VALUES(?,?,?,'启用','60000008',wnow())",
                  (code,nm,d.get("descr") or ""))
        for j,it in enumerate(items,1):
            c.execute("INSERT INTO tpl_item(tpl,item,sort) VALUES(?,?,?)",(code,it,j))
    log_edit(actor,d.get("actor_no"),"量体模板",code,"创建量体模板",
             [{"字段":"模版名称","改前":"","改后":nm},
              {"字段":"测量项","改前":"","改后":"、".join(items)}],
             d.get("source") or "后台")
    log_op(actor,"measure_tpl",code,"—","新建",True,"CREATE",f"{nm} · {len(items)} 个测量项",{})
    return dict(ok=True,code="CREATE",reason=f"量体模版 {code} 已创建,含 {len(items)} 个测量项")


def del_template(d,actor,role="顾问"):
    """删模版 —— **被引用就不许删**,而且要说清被谁引用。

    「删不了」这三个字没用:看的人还要自己去翻是哪几个商品挂着它。
    """
    if role not in ("总部运营","店长"):
        return dict(ok=False,code="WRONG_ROLE",reason=f"量体模版维护须由总部运营或店长操作,当前角色:{role}")
    code=(d.get("code") or "").strip()
    if not rows("SELECT 1 FROM measure_tpl WHERE code=?",code):
        return dict(ok=False,code="NOT_FOUND",reason=f"量体模版 {code} 不存在")
    imp=tpl_impact(code)
    if imp["商品"] or imp["量体记录"]:
        ps=[r["name"] for r in rows("SELECT name FROM product WHERE template LIKE ? LIMIT 3",f"{code}%")]
        return dict(ok=False,code="IN_USE",
                    reason=f"删不了:{imp['商品']} 个商品挂着它"
                           + (f"(例如 {'、'.join(ps)})" if ps else "")
                           + f",已有 {imp['量体记录']} 条量体记录用过。"
                             f"**要停用请走「停用」** —— 停用是可逆的,删是不可逆的")
    with _conn() as c:
        c.execute("DELETE FROM tpl_item WHERE tpl=?",(code,))
        c.execute("DELETE FROM measure_tpl WHERE code=?",(code,))
    log_edit(actor,d.get("actor_no"),"量体模板",code,"删除量体模板",
             [{"字段":"整条","改前":code,"改后":"(已删除)"}],d.get("source") or "后台")
    # 11-08 UI 检查:弹窗里要求写的删除原因原来根本没传过来;现在记进操作日志(删除不可逆,事后要查得到为什么删)
    why=(d.get("why") or "").strip()
    log_op(actor,"measure_tpl",code,"—","删除",True,"DELETE","没有任何引用"+(f";原因:{why}" if why else ""),{})
    return dict(ok=True,code="DELETE",reason=f"量体模版 {code} 已删除(它没有被任何商品或量体记录引用)")

def save_syscode(d,actor,role="顾问"):
    if role!="总部运营":
        return dict(ok=False,code="WRONG_ROLE",reason=f"系统编码维护须由总部运营操作,当前角色:{role}")
    for k in ("category","name","val"):
        if not (d.get(k) or "").strip():
            return dict(ok=False,code="NEED_FIELD",reason="分类、名称、值均为必填")
    dup=rows("SELECT code FROM sys_code WHERE category=? AND val=?",d["category"],d["val"])
    if dup: return dict(ok=False,code="DUP_VALUE",
        reason=f"同一分类下值「{d['val']}」已存在(编码 {dup[0]['code']})")
    pre={"订单来源":"SC-ORD","配送方式":"SC-DLV","预约方式":"SC-APT","退款失败码":"SC-REF"}.get(d["category"],"SC-OTH")
    n=rows("SELECT COUNT(*) c FROM sys_code WHERE category=?",d["category"])[0]["c"]+1
    code=f"{pre}-{n:02d}"
    with _conn() as c:
        c.execute("INSERT INTO sys_code(code,category,name,val,sort,status,note) VALUES(?,?,?,?,?,'启用',?)",
                  (code,d["category"],d["name"],d["val"],n,d.get("note") or ""))
    log_op(actor,"sys_code",code,"—","新建",True,"CREATE",f"{d['category']} · {d['name']}={d['val']}",{"role":role})
    return dict(ok=True,code="CREATE",reason=f"系统编码 {code} 已创建")

# ── 内容 / 活动 / 品类 / 页面(11-14,台账第四十五条:「本期未实现」按钮第二组)────────────
# 规矩和第一组(save_shop)一样:**只总部运营**,身份只从会话取(me),被拒也进 op_log,
# 改了什么进 edit_log(只记真改了的字段)。新建出来的东西一律先是「不对外」的状态
# (内容 / 页面草稿、活动未开始),要发布 / 启动走状态机 —— 那几台的角色闸在 fsm.主数据岗。
内容类型 = ("品牌故事", "穿搭指南", "工艺科普", "活动预告")
内容渠道 = ("小程序首页", "会员中心", "门店Pad", "公众号")
内容字段名 = {"title": "标题", "kind": "内容类型", "channel": "投放渠道"}
活动类型 = ("线上", "门店", "联名")
活动字段名 = {"name": "活动名称", "kind": "活动类型", "start_d": "开始日期", "end_d": "结束日期",
              "shop": "投放范围", "budget": "预算"}
页面渠道 = ("小程序", "门店Pad")
费用开票 = ("待开票", "已开票")
品类字段名 = {"name": "品类名称", "sort": "排序", "status": "状态"}

def _主数据闸(me, 机, 目标, 动作):
    """→ (谁, 拒) 。拒(码, 为何) 会留一条被拒的 op_log 再返回结果。"""
    角色 = (me or {}).get("role"); 谁 = (me or {}).get("name") or "?"
    def 拒(码, 为何):
        log_op(谁, 机, 目标, 动作, "拒绝", False, 码, 为何, {"role": 角色})
        return dict(ok=False, code=码, reason=为何)
    return 谁, 拒, 角色 == "总部运营", 角色

def _下一个码(表, 前缀, 宽):
    """表里「前缀 + 宽位数字」的最大号 + 1。**不用 COUNT 推号** —— 删过一行就会撞上已有的码。"""
    已 = [r["code"] for r in rows(f"SELECT code FROM {表} WHERE code LIKE ?", 前缀 + "%")]
    号 = [int(c[len(前缀):]) for c in 已 if c[len(前缀):].isdigit() and len(c) == len(前缀) + 宽]
    return f"{前缀}{(max(号) + 1 if 号 else 1):0{宽}d}"

def save_content(d, me):
    """新建 / 编辑内容。**原来**:谁登录都能建,作者一栏写死成 60000009,编码按 COUNT 推。"""
    code = str(d.get("code") or "").strip()
    谁, 拒, 准, 角色 = _主数据闸(me, "content", code or "(新内容)", "编辑" if code else "新建")
    if not 准: return 拒("WRONG_ROLE", f"内容只有总部运营能建 / 改,当前角色:{角色 or '未知'}")
    ti = str(d.get("title") or "").strip()
    kind = d.get("kind") or "品牌故事"; ch = d.get("channel") or "小程序首页"
    if not ti: return 拒("NEED_TITLE", "标题必填")
    if len(ti) > 40: return 拒("TOO_LONG", "标题最多 40 个字")
    if kind not in 内容类型: return 拒("BAD_KIND", f"内容类型只能是 {' / '.join(内容类型)}")
    if ch not in 内容渠道: return 拒("BAD_CHANNEL", f"投放渠道只能是 {' / '.join(内容渠道)}")
    if not code:
        code = _下一个码("content", "CT", 3)
        with _conn() as c:
            c.execute("INSERT INTO content(code,title,kind,status,channel,author,published,views)"
                      " VALUES(?,?,?,'草稿',?,?,NULL,0)", (code, ti, kind, ch, (me or {}).get("no")))
        log_op(谁, "content", code, "—", "草稿", True, "CREATE", ti, {"role": 角色})
        log_edit(谁, (me or {}).get("no"), "内容", code, f"新建内容 {code}",
                 [{"字段": cn, "改前": "", "改后": v} for cn, v in (("标题", ti), ("内容类型", kind), ("投放渠道", ch))])
        return dict(ok=True, code="CREATE", id=code, reason=f"内容 {code} 已创建,状态为草稿 —— 在列表里点「发布」才对外")
    old = rows("SELECT * FROM content WHERE code=?", code)
    if not old: return 拒("NO_CONTENT", f"没有内容 {code}")
    新值 = dict(title=ti, kind=kind, channel=ch)
    with _conn() as c:
        # ⚠️ SET 的字段 = 内容字段名(日志只 diff 这几个)
        c.execute("UPDATE content SET title=?,kind=?,channel=? WHERE code=?", (ti, kind, ch, code))
    改了 = diff_fields(dict(old[0]), 新值, 内容字段名)
    log_op(谁, "content", code, "编辑", "已保存", True, "UPDATE", "、".join(x["字段"] for x in 改了) or "无改动", {"role": 角色})
    log_edit(谁, (me or {}).get("no"), "内容", code, f"编辑内容 {code}", 改了)
    return dict(ok=True, code="UPDATE", id=code, reason=f"已保存:{'、'.join(x['字段'] for x in 改了)}" if 改了 else "没有改动(也留了一条记录)")

def save_activity(d, me):
    """新建营销活动。**新活动一律「未开始」**,启动走状态机(只总部运营)。
    投放范围只能是一家门店的显示串或「全渠道」—— 门店码走 shop_key.码,不自己拆串。"""
    谁, 拒, 准, 角色 = _主数据闸(me, "bk-activity", "(新活动)", "新建")
    if not 准: return 拒("WRONG_ROLE", f"营销活动只有总部运营能建,当前角色:{角色 or '未知'}")
    name = str(d.get("name") or "").strip(); kind = d.get("kind") or ""
    sd = str(d.get("start_d") or "").strip(); ed = str(d.get("end_d") or "").strip()
    shop = str(d.get("shop") or "").strip() or "全渠道"
    if not name: return 拒("NEED_NAME", "活动名称必填")
    if len(name) > 30: return 拒("TOO_LONG", "活动名称最多 30 个字")
    if kind not in 活动类型: return 拒("BAD_KIND", f"活动类型只能是 {' / '.join(活动类型)}")
    import datetime as _dt, shop_key as _SK
    try:
        a = _dt.date.fromisoformat(sd); b = _dt.date.fromisoformat(ed)
    except ValueError:
        return 拒("BAD_DATE", "起止日期要写成 2026-12-01 这样")
    if b < a: return 拒("BAD_DATE", "结束日期不能早于开始日期")
    try: budget = float(d.get("budget") or 0)
    except (TypeError, ValueError): return 拒("BAD_BUDGET", "预算必须是数字")
    if budget < 0: return 拒("BAD_BUDGET", "预算不能是负数")
    with _conn() as _c:
        码 = _SK.码(_c, shop)
    if shop != _SK.全渠道 and not 码:
        return 拒("BAD_SHOP", f"投放范围只能是一家门店(写成「SH001 静安旗舰店」这样)或「{_SK.全渠道}」")
    code = _下一个码("activity", "AC" + sd[2:4], 2)
    with _conn() as c:
        c.execute("INSERT INTO activity(code,name,kind,status,start_d,end_d,shop,budget,signup,orders,created,shop_code)"
                  " VALUES(?,?,?,'未开始',?,?,?,?,0,0,wnow(),?)", (code, name, kind, sd, ed, shop, budget, 码))
    log_op(谁, "bk-activity", code, "—", "未开始", True, "CREATE", f"{name} · {shop} · ¥{budget:.0f}", {"role": 角色})
    log_edit(谁, (me or {}).get("no"), "活动", code, f"新建活动 {code}",
             [{"字段": 活动字段名[k], "改前": "", "改后": str(v)} for k, v in
              (("name", name), ("kind", kind), ("start_d", sd), ("end_d", ed), ("shop", shop), ("budget", budget))])
    return dict(ok=True, code="CREATE", id=code, reason=f"活动 {code} 已创建,状态「未开始」—— 到详情页点「启动活动」才开始")

def add_activity_cost(d, me):
    """给活动添一笔费用。金额必须大于 0;开票状态只认两种。录入人记工号(和存量那批一样)。"""
    act = str(d.get("activity") or "").strip()
    谁, 拒, 准, 角色 = _主数据闸(me, "bk-activity", act or "?", "加费用")
    if not 准: return 拒("WRONG_ROLE", f"活动费用只有总部运营能录,当前角色:{角色 or '未知'}")
    if not rows("SELECT 1 FROM activity WHERE code=?", act): return 拒("NO_ACTIVITY", f"没有活动 {act}")
    item = str(d.get("item") or "").strip(); note = d.get("note") or "待开票"
    if not item: return 拒("NEED_ITEM", "费用项必填")
    if len(item) > 20: return 拒("TOO_LONG", "费用项最多 20 个字")
    try: amt = round(float(d.get("amount")), 2)
    except (TypeError, ValueError): return 拒("BAD_AMOUNT", "金额必须是数字")
    if amt <= 0: return 拒("BAD_AMOUNT", "金额要大于 0")
    if note not in 费用开票: return 拒("BAD_NOTE", f"开票状态只能是 {' / '.join(费用开票)}")
    with _conn() as c:
        c.execute("INSERT INTO activity_cost(activity,item,amount,note,created_by,created) VALUES(?,?,?,?,?,wnow())",
                  (act, item, amt, note, (me or {}).get("no")))
    log_op(谁, "bk-activity", act, "加费用", "已保存", True, "COST", f"{item} ¥{amt:.2f} · {note}", {"role": 角色})
    log_edit(谁, (me or {}).get("no"), "活动", act, f"添加费用 {item}",
             [{"字段": "费用", "改前": "", "改后": f"{item} ¥{amt:.2f}({note})"}])
    return dict(ok=True, code="COST", id=act, reason=f"已记一笔 {item} ¥{amt:.2f}")

def save_page(d, me):
    """新增页面(只建页,区块在页面配置里加)。新页一律「草稿」,发布走状态机。"""
    谁, 拒, 准, 角色 = _主数据闸(me, "bk-page", "(新页面)", "新建")
    if not 准: return 拒("WRONG_ROLE", f"页面只有总部运营能建,当前角色:{角色 or '未知'}")
    name = str(d.get("name") or "").strip(); ch = d.get("channel") or ""
    if not name: return 拒("NEED_NAME", "页面名称必填")
    if len(name) > 20: return 拒("TOO_LONG", "页面名称最多 20 个字")
    if ch not in 页面渠道: return 拒("BAD_CHANNEL", f"投放渠道只能是 {' / '.join(页面渠道)}")
    if rows("SELECT 1 FROM page WHERE name=? AND channel=?", name, ch):
        return 拒("DUP_NAME", f"{ch} 已经有一个叫「{name}」的页面")
    code = _下一个码("page", "PG", 2)
    with _conn() as c:
        c.execute("INSERT INTO page(code,name,channel,status,updated_by,updated) VALUES(?,?,?,'草稿',?,wnow())",
                  (code, name, ch, (me or {}).get("no")))
    log_op(谁, "bk-page", code, "—", "草稿", True, "CREATE", f"{name} · {ch}", {"role": 角色})
    log_edit(谁, (me or {}).get("no"), "页面", code, f"新增页面 {code}",
             [{"字段": "页面名称", "改前": "", "改后": name}, {"字段": "投放渠道", "改前": "", "改后": ch}])
    return dict(ok=True, code="CREATE", id=code, reason=f"页面 {code} 已创建(草稿),到「配置」里加区块后再发布")

def save_category(d, me):
    """新建 / 编辑品类。品类是三级树(女装 → 上装 → 襦 / 衫),商品挂在没有下级的那一层。

    三道闸,都是为了「商品挂的品类不会悄悄变成一个不该挂商品的地方」:
      · 最多三级;**已经直接挂着商品的品类下面不许再建下级**(建了它就不再是末级,
        商品表单只列末级 —— 那几件商品再编辑时品类会选不回来)
      · 停用前**它和下级都不能还有上架商品**
      · 上级停用着,下级不能启用
    """
    code = str(d.get("code") or "").strip()
    谁, 拒, 准, 角色 = _主数据闸(me, "category", code or "(新品类)", "编辑" if code else "新建")
    if not 准: return 拒("WRONG_ROLE", f"品类只有总部运营能建 / 改,当前角色:{角色 or '未知'}")
    name = str(d.get("name") or "").strip()
    if not name: return 拒("NEED_NAME", "品类名称必填")
    if len(name) > 12: return 拒("TOO_LONG", "品类名称最多 12 个字")
    def 子树(c0):
        out, 待 = [c0], [c0]
        while 待:
            x = 待.pop()
            for r in rows("SELECT code FROM category WHERE parent=?", x):
                out.append(r["code"]); 待.append(r["code"])
        return out
    if not code:
        parent = str(d.get("parent") or "").strip() or None
        if parent:
            p = rows("SELECT * FROM category WHERE code=?", parent)
            if not p: return 拒("NO_PARENT", f"没有上级品类 {parent}")
            if len(parent) >= 7: return 拒("TOO_DEEP", "品类最多三级,三级下面不能再建")
            if rows("SELECT 1 FROM product WHERE category=?", parent):
                return 拒("PARENT_HAS_PRODUCTS", f"{p[0]['name']} 下面直接挂着商品 —— 再建下级,那几件商品就挂在了非末级品类上")
            if p[0]["status"] != "启用": return 拒("PARENT_OFF", f"上级 {p[0]['name']} 停用着,先启用上级")
        if rows("SELECT 1 FROM category WHERE name=? AND COALESCE(parent,'')=COALESCE(?,'')", name, parent):
            return 拒("DUP_NAME", f"同一层已经有「{name}」了")
        code = _下一个码("category", parent or "C", 2)
        sort = (rows("SELECT MAX(sort) m FROM category WHERE COALESCE(parent,'')=COALESCE(?,'')", parent)[0]["m"] or 0) + 1
        with _conn() as c:
            c.execute("INSERT INTO category(code,name,parent,sort,status) VALUES(?,?,?,?,'启用')", (code, name, parent, sort))
        log_op(谁, "category", code, "—", "启用", True, "CREATE", f"{name}(上级 {parent or '无'})", {"role": 角色})
        log_edit(谁, (me or {}).get("no"), "品类", code, f"新建品类 {code}",
                 [{"字段": "品类名称", "改前": "", "改后": name}, {"字段": "上级", "改前": "", "改后": parent or "(一级)"}])
        return dict(ok=True, code="CREATE", id=code, reason=f"品类 {code} {name} 已创建")
    old = rows("SELECT * FROM category WHERE code=?", code)
    if not old: return 拒("NO_CATEGORY", f"没有品类 {code}")
    old = dict(old[0])
    status = d.get("status") or old["status"]
    if status not in ("启用", "停用"): return 拒("BAD_STATUS", "状态只能是 启用 / 停用")
    try: sort = int(d.get("sort") if d.get("sort") not in (None, "") else old["sort"])
    except (TypeError, ValueError): return 拒("BAD_SORT", "排序必须是整数")
    if rows("SELECT 1 FROM category WHERE name=? AND COALESCE(parent,'')=COALESCE(?,'') AND code<>?", name, old["parent"], code):
        return 拒("DUP_NAME", f"同一层已经有「{name}」了")
    if status == "停用" and old["status"] != "停用":
        树 = 子树(code); q = ",".join("?" * len(树))
        n = rows(f"SELECT COUNT(*) n FROM product WHERE status='上架' AND category IN ({q})", *树)[0]["n"]
        if n: return 拒("HAS_ON_SHELF", f"{old['name']} 和它的下级还有 {n} 件上架商品 —— 先下架或改挂别的品类再停用")
    if status == "启用" and old["parent"]:
        p = rows("SELECT name,status FROM category WHERE code=?", old["parent"])
        if p and p[0]["status"] != "启用": return 拒("PARENT_OFF", f"上级 {p[0]['name']} 停用着,先启用上级")
    新值 = dict(name=name, sort=sort, status=status)
    with _conn() as c:
        # ⚠️ SET 的字段 = 品类字段名
        c.execute("UPDATE category SET name=?,sort=?,status=? WHERE code=?", (name, sort, status, code))
    改了 = diff_fields(old, 新值, 品类字段名)
    log_op(谁, "category", code, "编辑", "已保存", True, "UPDATE", "、".join(x["字段"] for x in 改了) or "无改动", {"role": 角色})
    log_edit(谁, (me or {}).get("no"), "品类", code, f"编辑品类 {code}", 改了)
    return dict(ok=True, code="UPDATE", id=code, reason=f"已保存:{'、'.join(x['字段'] for x in 改了)}" if 改了 else "没有改动(也留了一条记录)")

def kb_search(q):
    """领域知识检索 —— 这是 Agent 的 kb_search 工具,当前由页面直接调用"""
    kw=(q.get("q") or [""])[0].strip()
    cat=(q.get("cat") or [""])[0]
    src=(q.get("src") or [""])[0]          # public / scale / biz / demo
    rs=rows("SELECT * FROM craft ORDER BY code")
    if cat: rs=[r for r in rs if r["cat"]==cat]
    # 按来源过滤 —— 顾问要对客户说话之前,先筛出「能说的那部分」
    if src: rs=[r for r in rs if r["src_type"]==src]
    if kw:
        rs=[r for r in rs if any(kw in str(r.get(k) or "")
            for k in ("name","alias","brief","detail","fit"))]
    for r in rs:
        if r["cat"]=="工艺":
            r["combo"]=rows("""SELECT c.material, c.verdict, c.reason, m.name mname
                               FROM craft_combo c LEFT JOIN craft m ON c.material=m.code
                               WHERE c.craft=?""",r["code"])
        elif r["cat"]=="材质":
            r["combo"]=rows("""SELECT c.craft material, c.verdict, c.reason, k.name mname
                               FROM craft_combo c LEFT JOIN craft k ON c.craft=k.code
                               WHERE c.material=?""",r["code"])
        else: r["combo"]=[]
    return dict(rows=rs,total=len(rs),
        cats=[r["v"] for r in rows("SELECT DISTINCT cat v FROM craft ORDER BY v")],
        srcs=[r["v"] for r in rows("SELECT DISTINCT src_type v FROM craft ORDER BY v")],
        # ⚠️ **从 README 那张档位表现读,不在这里抄第二份。**
        # 原来这里手抄着三档的说明;2026-10-25 立 `biz` 时,它会是
        # 「库里筛得出这一档、而 UI 上这一档没有任何说明」—— 而那不报错。
        src_note={k: v[0].replace("**", "") for k, v in _src.档位().items()})

def combo_matrix():
    crafts=rows("SELECT code,name FROM craft WHERE cat='工艺' ORDER BY code")
    mats=rows("SELECT code,name FROM craft WHERE cat='材质' ORDER BY code")
    cell={(r["craft"],r["material"]):r for r in rows("SELECT * FROM craft_combo")}
    grid=[]
    for k in crafts:
        row=dict(code=k["code"],name=k["name"],cells=[])
        for m in mats:
            c=cell.get((k["code"],m["code"]))
            row["cells"].append(dict(mat=m["name"],mcode=m["code"],
                verdict=c["verdict"] if c else "未定义",
                reason=c["reason"] if c else "该组合在知识库中未定义,须人工评估"))
        grid.append(row)
    undef=sum(1 for r in grid for c in r["cells"] if c["verdict"]=="未定义")
    return dict(crafts=crafts,mats=mats,grid=grid,undef=undef,
      note="组合约束属企业 know-how,无公开来源,全部为演示数据;真实项目须由工艺负责人确认。")

def op_logs(n=200, 本店=None):
    片, 参 = _日志片(本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐):只看本店员工留下的
    return rows(f"SELECT * FROM op_log WHERE {片} ORDER BY id DESC LIMIT ?",*参,n)

def _页参(q):
    """页号 / 每页条数 / 偏移 —— 页 ≥1,每页 5–100,默认 10。`_page`(内存切页)和 SQL 分页的入口都从这里取,口径只写一次。"""
    page=max(1,int(q.get("page",[1])[0])); per=min(100,max(5,int(q.get("per",[10])[0])))
    return page, per, (page-1)*per

def _页(这一页, total, page, per):
    """把 SQL 已经 LIMIT/OFFSET 过的那一页包成和 `_page` 一样的形状(rows/total/page/per/pages)—— 前端 pagerC 读 total / page,形状不变。"""
    return dict(rows=这一页, total=total, page=page, per=per, pages=max(1,(total+per-1)//per))

def _page(all_rows, q):
    """内存切页:小表(实测 _simple 那几张表一次 ≤ 11 ms)照旧整表读进来再切。大表(客户 8 千 / 订单 2.6 万)走 SQL 分页,见 customer_list / order_list。"""
    page, per, st = _页参(q)
    return _页(all_rows[st:st+per], len(all_rows), page, per)

def _sort(rs,q,allow):
    k=(q.get("sort") or [None])[0]
    if k not in allow: return rs
    d=(q.get("dir") or ["asc"])[0]=="desc"
    return sorted(rs,key=lambda r:(r.get(k) is None, r.get(k)),reverse=d)

def task_list(q, 本店=None):
    typ=(q.get("type") or ["财务人工任务"])[0]
    kw=(q.get("q") or [""])[0].strip()
    stt=(q.get("status") or [""])[0]
    rs=rows("SELECT * FROM task WHERE type=?",typ)
    # 按门店划范围(用户 10-23 拍;11-11 补齐):工单挂的单据归哪家店,口径在 ops.看得到的工单
    import ops as _ops
    _看=_ops.看得到的工单(本店)
    if _看 is not None: rs=[r for r in rs if r["id"] in _看]
    if kw: rs=[r for r in rs if kw in r["id"] or kw in (r["ref_id"] or "")]
    if stt: rs=[r for r in rs if r["status"]==stt]
    rs=_sort(rs,q,{"id","ref_id","created","status"})
    return _page(rs,q)

def _人头(别名=""):
    """数人头的 WHERE 片段:只数主档(用户 10-14 拍:一律按人,归主档所在店)。
    ⚠️ 只给统计出口用;**编号生成那两处(COUNT(*) FROM customer 定下一个号)不能用** —— 一过滤就撞号。"""
    import merge as _mg
    with _conn() as c:
        return _mg.人头条件(c, 别名)


# 「销售顾问」筛选里的一项:**没有导购的客户 = 本店公海**(长期没接触释放、导购离职重分前,11-12 台账第十四条)。
# 店长筛出来、勾选、走现有的「转移客户顾问归属」审批指派 —— 不另起一页,也不另写一条改导购的路
公海标签 = "公海(没有导购)"


def customer_list(q):
    kw=(q.get("q") or [""])[0].strip()
    f={k:(q.get(k) or [""])[0] for k in ("lifecycle","shop","advisor","level")}
    # ⚠️ **要把 advisor_no 一起取出来** —— 名字由 `填顾问名()` 现取,
    # 而它认的是工号。不取的话删列之后这一栏会静默变空。
    import merge as _mg
    _mg.确保列()
    # 11-17(执行手册 W45 分页那半):筛、排、翻页都在 SQL 里做,只把这一页取进内存(原来 8 千行全读、Python 筛、再切页,实测 61 ms)。
    # 「销售顾问」下拉里是显示串(「A04 陆微」/「陆微」),库里存的是工号 —— 反查花名册拿工号去筛,认不出就一户都不给(不猜);
    # 「公海」= 没有导购(advisor_no 空)。排序:选了列就按那列(空值靠后、倒序时靠前,和原来 _sort 一样),再按 rowid 兜底,翻页才稳定
    条, 参数 = ["1=1"], []
    if kw: 条.append("(instr(id, ?) > 0 OR instr(COALESCE(name, ''), ?) > 0 OR instr(COALESCE(phone, ''), ?) > 0)"); 参数 += [kw, kw, kw]
    for k,v in f.items():
        if not v: continue
        if k=="advisor":
            if v==公海标签:
                条.append("(advisor_no IS NULL OR advisor_no='')"); continue
            工号们=[no for no,(名,短) in _花名册().items() if (f"{短} {名}" if 短 else 名)==v]
            条.append(f"advisor_no IN ({','.join('?'*len(工号们))})" if 工号们 else "0=1"); 参数 += 工号们; continue
        条.append(f"{k}=?"); 参数.append(v)
    排=(q.get("sort") or [None])[0]
    if 排 in {"id","name","paid_amount","order_cnt","idle_days","last_interact"}:
        向="DESC" if (q.get("dir") or ["asc"])[0]=="desc" else "ASC"
        按=f"({排} IS NULL) {向}, {排} {向}, rowid"
    else:
        按="rowid"
    哪些=" AND ".join(条)
    page, per, st = _页参(q)
    total = rows(f"SELECT COUNT(*) c FROM customer WHERE {哪些}", *参数)[0]["c"]
    rs=rows(f"""SELECT id,name,phone,lifecycle,shop,advisor_no,level,order_cnt,
               paid_amount,last_interact,idle_days,amount_12m,archived,merged_into FROM customer
               WHERE {哪些} ORDER BY {按} LIMIT ? OFFSET ?""", *参数, per, st)
    # 软合并(10-14):已并入别人的档案**照样列、标上并入了谁** —— 不隐去。
    # 用户 10-14 拍「新记录还记在本店那份档案上」:各店照旧给本店的档案开单量体,
    # 列表把本店那份藏起来,本店的人就找不到自己的顾客了(第 1 批是隐去的,按这个拍板改回)。
    for c in rs:
        if c.get("merged_into"):
            c["已并入"] = _mg.主档(c["id"])
            c["并入说明"] = f"已并入 {c['已并入']}(同一个人;各店照旧在自己这份上开单,查的时候两份一起看)"
    填顾问名(rs)
    import mask as _mk
    for c in rs:
        c["phone_mask"]=_mk.手机(c["phone"] or "")
    d=_页(rs, total, page, per)
    for c in d["rows"]:
        c.pop("phone",None)
        _mk.给人看行(c, 跳过=("phone_mask",))     # 列表整行 SELECT *:地址只到区、微信前两位+***+后两位(用户 11-17 拍的清单)
    d["facets"]=dict(
      lifecycle=[r["v"] for r in rows("SELECT DISTINCT lifecycle v FROM customer ORDER BY v")],
      shop=[r["v"] for r in rows("SELECT DISTINCT shop v FROM customer WHERE shop!='' ORDER BY v")],   # 门店串:下拉选项要的就是显示名
      # ⚠️ **筛选项也要从员工表来,不能读那一列。**
      # 实测:把名字列抹空之后这个下拉**直接变空**,而页面照常打开、
      # 表格照常有行 —— 少一个筛选框没有人会去跑测试。
      # 只列**真的有客户挂着的**顾问,不是全部员工 ——
      # 一个筛出 0 条的选项比没有这个选项更糟。
      advisor=[x for x in (
          (lambda nm: [f"{nm[no][1]} {nm[no][0]}" if nm[no][1] else nm[no][0]
                       for no in [r["v"] for r in rows(
                           "SELECT DISTINCT advisor_no v FROM customer "
                           "WHERE advisor_no IS NOT NULL AND advisor_no!='' ORDER BY v")]
                       if no in nm])(_花名册())) if x]
      + ([公海标签] if rows("SELECT 1 FROM customer WHERE advisor_no IS NULL OR advisor_no='' LIMIT 1") else []),
      level=[r["v"] for r in rows("SELECT DISTINCT level v FROM customer ORDER BY v")])
    return d

def appt_list_q(q, 本店=None):
    kw=(q.get("q") or [""])[0].strip(); stt=(q.get("status") or [""])[0]; sh=(q.get("shop") or [""])[0]
    片, 参 = _店片(本店, "a")   # 按门店划范围(用户 10-23 拍;11-11 补齐):传了别家店的 shop 也只在本店里筛
    访, 访参 = _到访片(本店, "a.status", "c", 预约状态_进行中)   # 跨店到访(用户 11-11 拍)
    rs=填顾问名(rows(f"""SELECT a.*, c.name cname FROM appointment a
               LEFT JOIN customer c ON a.customer_id=c.id WHERE {片} AND {访}""",*参,*访参))
    if kw: rs=[r for r in rs if kw in r["id"] or kw in (r["cname"] or "") or kw in (r["customer_id"] or "")]
    if stt: rs=[r for r in rs if r["status"]==stt]
    if sh:  rs=[r for r in rs if r["shop"]==sh]
    rs=_sort(rs,q,{"id","start_ts","status","shop"}) or rs
    d=_page(sorted(rs,key=lambda r:r["start_ts"],reverse=True) if not (q.get("sort")) else rs,q)
    d["facets"]=dict(status=["已预约","已到店","已完成","已取消","已过期","爽约"],
                     shop=([本店] if 本店 is not None else   # 按门店划范围(11-11):下拉只给本店
                           [r["v"] for r in rows("SELECT DISTINCT shop v FROM appointment ORDER BY v")]))
    return d

def customer_detail(cid):
    r=rows("SELECT * FROM customer WHERE id=?",cid)
    if not r: return {"error":"客户不存在"}
    import mask as _mk
    c=r[0]; p=c.get("phone") or ""
    c["phone_mask"]=_mk.手机(p); c.pop("phone",None)
    # 11-17 用户拍的八项「给人看怎么打码」:地址只到区、微信前两位+***+后两位;姓名 / 生日原样(清单管哪些字段,mask 管怎么打)
    _mk.给人看行(c, 跳过=("phone_mask",))
    c["matched_list"]=[x for x in (c.get("matched") or "").split("/") if x]
    appts=rows("SELECT * FROM appointment WHERE customer_id=? ORDER BY start_ts DESC",cid)
    fus=rows("SELECT * FROM followup WHERE customer_id=? ORDER BY ts DESC",cid)
    # 顾问名字按工号现取(10-19 外部复审 3.3):库里只存工号,这里原来原样返回客户行和跟进行 ——
    # 列表页过了 填顾问名、详情页没过,于是同一个客户在列表有顾问、详情「销售顾问」是空的
    填顾问名([c]); 填顾问名(fus)
    deps=rows("""SELECT d.* FROM deposit d WHERE d.customer_id=? ORDER BY d.updated DESC""",cid)
    logs=rows("SELECT * FROM op_log WHERE target=? OR target LIKE ? ORDER BY id DESC LIMIT 50",
              cid,f"%{cid}%")
    binds=rows("SELECT kind,target_id,target_name,ts FROM member_bind WHERE customer_id=? ORDER BY kind",cid)
    plog=rows("""SELECT behavior,delta,balance,reason,actor,ts FROM points_log
                 WHERE customer_id=? ORDER BY id DESC LIMIT 20""",cid)
    lv=rows("SELECT * FROM level_cfg WHERE name=?",c.get("level"))
    try:
        calls=calls_of(cid)
    except Exception:
        calls=[]          # 老库还没有录音表
    # 软合并(10-14):这条并入了别人 → 告诉页面主档是谁(页面引过去);
    # 它是主档 → 列出关联档案,**各列各的订单 / 积分,不相加**(产品文档:只关联不累计)
    import merge as _mg
    _主 = _mg.主档(cid)
    # 业务摘要(复审第 4 节 A,用户 10-23 拍):只读拼现有数据,取数口径全在 customer_summary.py,路由里不写
    import customer_summary as _cs, worldclock as _wc
    _sc = _conn()
    try:
        _摘 = _cs.摘要(_sc, cid, _wc.今天().isoformat())
    finally:
        _sc.close()
    return dict(customer=c,业务摘要=_摘,appts=appts,followups=fus,deposits=deps,logs=logs,calls=calls,
                measures=measure_of(cid),binds=binds,points_log=plog,
                level_cfg=lv[0] if lv else None,
                # 日历的「今天」用世界的今天(10-19 外部复审 3.3):页面原来写死 2026-08-31,数据每天平移、日历停在 8 月
                今天=__import__("worldclock").今天().isoformat(),
                已并入=(_主 if _主 and _主 != cid else None),
                关联档案=(_mg.关联档摘要(cid) if _主 == cid else []))

# ── 通话录音:上传 → 排队转写 → 分说话人 → 挂到客户名下(10-03,用户选的入口:客户详情页)──
录音目录 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "录音")
录音上限字节 = 60 * 1024 * 1024        # base64 之前 60MB:十分钟双声道 wav 约 38MB,再大多半是传错了文件
沟通方式 = ("电话", "上门", "到店")     # 业务 D7:算沟通的三种(没接通的不算沟通,不收录音)
_转写队列 = None


def _转写工人():
    """**一次只转一通** —— whisper 吃满 CPU,并发只会让每通都更慢。进程起来时把没转完的重新排上。"""
    global _转写队列
    import queue, threading, asr
    if _转写队列 is not None:
        return _转写队列
    _转写队列 = queue.Queue()
    def 干():
        while True:
            aid = _转写队列.get()
            try:
                ok, _ = asr.处理(aid)
                if ok:
                    录音接着走(aid)
            except Exception:
                pass          # 处理() / 录音接着走() 自己会把失败落库;这里只保证工人不死
    threading.Thread(target=干, daemon=True).start()
    # 上次进程退出时还在「排队 / 转写中」的 —— 不重排的话它们会永远停在那儿,看着像还在转
    for r in rows("SELECT id FROM call_audio WHERE status IN ('排队','转写中') ORDER BY created"):
        _转写队列.put(r["id"])
    return _转写队列


def call_upload(me, body, 入队=True):
    """收一通录音。返回 (dict, http 状态码)。**只收、只排队,不在请求里转写**(转写要几十秒到几分钟)。"""
    import base64, asr, datetime as _d
    if not me:
        return {"error": "请先登录", "code": "NO_AUTH"}, 401
    cid = (body.get("customer_id") or "").strip()
    方式 = body.get("channel")
    cu = rows("SELECT id, shop FROM customer WHERE id=?", cid)
    if not cu:
        return {"error": f"客户 {cid} 不存在"}, 404
    # 范围:总部看全部;其余只能给**本店**客户传(上门 / 到店可能不是自己名下的客户,所以按店不按人)
    if me.get("role") != "总部运营" and me.get("shop") != cu[0]["shop"]:
        return {"error": "只能给本店客户上传录音", "code": "NOT_YOUR_SHOP"}, 403
    if 方式 not in 沟通方式:
        return {"error": f"沟通方式要选 {' / '.join(沟通方式)} 之一(没接通的电话不算沟通,不收录音)"}, 400
    接着 = body.get("then") or None
    if 接着 not in (None,) + tuple(录音后续):
        return {"error": f"传完之后只能接着走 {' / '.join(录音后续)}"}, 400
    任务号 = (body.get("task_id") or "").strip() or None
    if 任务号:
        # 挂到哪条任务上:任务要在,而且是这个客户的(挂错了,这通录音就成了别人那条任务的记录)
        任 = rows("SELECT customer_id FROM schedule WHERE id=?", 任务号)
        if not 任:
            return {"error": f"没有任务 {任务号}"}, 404
        if 任[0]["customer_id"] and 任[0]["customer_id"] != cid:
            return {"error": f"任务 {任务号} 不是客户 {cid} 的,录音不能挂上去"}, 400
    try:
        数据 = base64.b64decode(body.get("data") or "", validate=True)
    except Exception:
        return {"error": "文件内容读不出来(不是 base64)"}, 400
    if not 数据:
        return {"error": "文件是空的"}, 400
    if len(数据) > 录音上限字节:
        return {"error": f"文件太大(超过 {录音上限字节 // 1024 // 1024}MB)—— 是不是传错了文件?"}, 413
    os.makedirs(录音目录, exist_ok=True)
    # 真实时钟:录音文件编号(真实上传的那一秒),只用来起不重复的名字
    now = _d.datetime.now()
    aid = f"CA-{now:%Y%m%d%H%M%S}-{len(rows('SELECT id FROM call_audio WHERE id LIKE ?', f'CA-{now:%Y%m%d}%')) + 1:03d}"
    后缀 = os.path.splitext(body.get("filename") or "")[1].lower()[:6] or ".bin"
    原件 = os.path.join(录音目录, aid + ".原件" + 后缀)     # 别和转出来的 aid.wav 同名(传的就是 wav 时会原地覆盖)
    with open(原件, "wb") as f:
        f.write(数据)
    try:
        wav, 秒 = asr.规整(原件, os.path.join(录音目录, aid + ".wav"))
    except Exception as e:
        os.remove(原件)
        return {"error": str(e)[:200]}, 400
    if 秒 > asr.单次音频上限秒:
        for f in (原件, wav):
            os.path.exists(f) and os.remove(f)
        return {"error": f"录音有 {秒 / 60:.0f} 分钟,超过一小时 —— 多半是录音没停,请剪一下再传"}, 413
    import terms_store
    with _conn() as c:
        asr.建表(c); terms_store.建表(c)
        # 同意依据**上传那一刻定下来**(业务 D9:不能撤回、默认同意 —— 不拦,只记依据是哪一种)
        依据 = terms_store.依据(c, cid)
        c.execute("INSERT INTO call_audio(id, customer_id, ref_kind, ref_id, path, seconds, source, created,"
                  " channel, status, uploaded_by, consent_basis, then_flow) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, cid, "schedule" if 任务号 else None, 任务号, wav, round(秒, 1), "真实录音", _now(), 方式,
                   "排队", me.get("no"), 依据, 接着))
    if 入队:
        _转写工人().put(aid)
    return {"ok": True, "id": aid, "seconds": round(秒, 1), "status": "排队", "同意依据": 依据,
            "接着走": 接着,
            "说明": "已排队转写。一次只转一通,几分钟后刷新这一页看结果。"
                    + (f"转完会自动发起「{接着}」,整理出的跟进要人核对通过才写进系统。" if 接着 else "")}, 200


# 传录音时可以要求「转完接着走什么」→ 管理后台里接管它的技能(用户 11-03 拍「聊天里传录音 → 自动走录音跟进」)
录音后续 = {"录音跟进": "call-notes"}


def 录音接着走(aid, 发起=None, 接管中=None):
    """转写完成后,按上传时记下的 then_flow 去管理后台发起那条工作流;**结果一定落 then_result**。

    发起人是**上传录音的那个人**(不是系统):管理后台按他的工号再判一次权限和绑定,这里不判第二份。
    幂等键只由录音编号定 —— 工人重启后重跑同一通,拿回的还是同一条运行,不会排出第二条。
    `发起` / `接管中` 可注入(检查里用假的,不打管理后台)。"""
    import json as _j, uuid, hashlib, takeover_client as _tc
    没配 = 发起 is None and not _tc.配置()     # 真打管理后台时才查配置;检查里注入假的就不查
    发起 = 发起 or _tc.发起
    接管中 = 接管中 or _tc.接管中
    r = rows("SELECT customer_id, uploaded_by, then_flow, then_result FROM call_audio WHERE id=?", aid)
    if not r or not r[0]["then_flow"] or r[0]["then_result"]:
        return None                       # 没要求接着走,或者已经走过(重跑不再发)
    r = r[0]
    技能 = 录音后续.get(r["then_flow"])
    def 记(d):
        with _conn() as c:
            c.execute("UPDATE call_audio SET then_result=? WHERE id=?", (_j.dumps(d, ensure_ascii=False), aid))
        return d
    if not 技能:
        return 记({"发起了": False, "为什么": f"不认识要接着走的「{r['then_flow']}」"})
    if 没配:
        # 不查这一句的话,没配地址时清单拉不到 → 会落成「没开接管」—— 一个配置错和一个业务开关,长得一模一样
        return 记({"发起了": False, "为什么": "后台服务没配管理后台地址(LANXIU_USAGE_URL 等三项),发起不了 —— "
                                             "这是配置问题,不是没开接管;录音和文字稿已经存好"})
    try:
        if not 接管中(技能):
            return 记({"发起了": False, "为什么": f"管理后台还没把「{r['then_flow']}」交给工作流(没开接管),"
                                                 "录音和文字稿已经存好,可以在聊天里说「整理一下这通电话」"})
        键 = str(uuid.UUID(hashlib.sha256(f"录音接着走:{aid}".encode()).hexdigest()[:32]))
        ok, 回 = 发起(技能, r["uploaded_by"], {"call_id": aid, "customer_id": r["customer_id"]}, 键)
    except Exception as e:
        return 记({"发起了": False, "为什么": f"发起时出错:{type(e).__name__}: {e}"[:300]})
    if ok:
        return 记({"发起了": True, "运行号": 回.get("运行号"), "工作流": 回.get("工作流"),
                   "核对入口": 回.get("核对入口"), "说明": 回.get("说明")})
    return 记({"发起了": False, "为什么": 回.get("error") or "管理后台没接这一单"})


def call_status(me, aid):
    """聊天里那张录音卡片问进度用:转到哪了、转完接着走的那条工作流发起了没有。只看得到本店客户的。"""
    import json as _j, asr
    if not me:
        return {"error": "请先登录", "code": "NO_AUTH"}, 401
    with _conn() as c:
        asr.建表(c)
    r = rows("SELECT a.id, a.status, a.fail_reason, a.seconds, a.then_flow, a.then_result, a.customer_id, cu.shop"
             " FROM call_audio a JOIN customer cu ON cu.id=a.customer_id WHERE a.id=?", aid)
    if not r:
        return {"error": f"没有录音 {aid}"}, 404
    r = r[0]
    if me.get("role") != "总部运营" and me.get("shop") != r["shop"]:
        return {"error": "只能看本店客户的录音", "code": "NOT_YOUR_SHOP"}, 403
    try:
        后 = _j.loads(r["then_result"]) if r["then_result"] else None
    except ValueError:
        后 = {"发起了": False, "为什么": r["then_result"]}
    return {"id": r["id"], "status": r["status"], "fail_reason": r["fail_reason"], "seconds": r["seconds"],
            "客户": r["customer_id"], "接着走": r["then_flow"], "接着走结果": 后}, 200


def call_fix(me, body):
    """顾问处理一条「模型建议改写」/ 恢复原稿;店长以上可以把词对标成「已核验,以后自动改」。返回 (dict, 状态码)。"""
    import asr
    if not me:
        return {"error": "请先登录", "code": "NO_AUTH"}, 401
    aid = (body.get("audio_id") or "").strip()
    r = rows("SELECT a.customer_id, cu.shop FROM call_audio a JOIN customer cu ON cu.id=a.customer_id WHERE a.id=?", aid)
    if not r:
        return {"error": f"没有录音 {aid}"}, 404
    if me.get("role") != "总部运营" and me.get("shop") != r[0]["shop"]:
        return {"error": "只能处理本店客户的录音", "code": "NOT_YOUR_SHOP"}, 403
    动作 = body.get("action")
    with _conn() as c:
        asr.建表(c)
        if 动作 == "恢复原稿":
            ok, 话 = asr.恢复原稿(c, aid, me.get("no"))
        elif 动作 in ("采纳", "不采纳"):
            ok, 话 = asr.处理建议(c, aid, int(body.get("idx", -1)), 动作, me.get("no"))
            if ok and 动作 == "采纳" and body.get("以后自动改"):
                # **核验词对要店长以上** —— 它会让以后每一通录音都自动改,不是只改这一处
                if me.get("role") not in ("店长", "总部运营"):
                    return {"ok": True, "说明": 话 + ";「以后自动改」要店长确认,这次只改了这一处"}, 200
                import json as _js
                x = (_js.loads(c.execute("SELECT fixes FROM call_transcript WHERE audio_id=?", (aid,)).fetchone()[0])
                     .get("建议") or [])[int(body.get("idx"))]
                ok2, 话2 = asr.核验词对(c, x["原"], x["改"], me.get("no"), f"{aid} 第 {x['位置']} 字采纳时核验")
                话 += ";" + 话2
        else:
            return {"error": "action 只能是 采纳 / 不采纳 / 恢复原稿"}, 400
    return ({"ok": True, "说明": 话}, 200) if ok else ({"error": 话}, 409)


def calls_of(cid):
    """客户名下的通话:状态、怎么分的说话人、逐字稿。"""
    return rows("""SELECT a.id, a.channel, a.seconds, a.source, a.status, a.fail_reason, a.created, a.consent_basis,
                          a.uploaded_by, t.text, t.speaker_src, t.trad, t.raw_text, t.fixes
                   FROM call_audio a LEFT JOIN call_transcript t ON t.audio_id=a.id
                   WHERE a.customer_id=? ORDER BY a.created DESC, a.id DESC""", cid)


def lifecycle_page(sel=None, 本店=None):
    types=["潜在","新客","活跃","高价值","忠诚","休眠","潜在流失","流失"]  # 展示顺序,不是优先级
    片, 参 = _店片(本店)   # 按门店划范围(用户 10-23 拍;11-11 补齐):计数和名单都只算本店
    cnt={r["lifecycle"]:r["n"] for r in rows(f"SELECT lifecycle,COUNT(*) n FROM customer WHERE {_人头()} AND {片} GROUP BY lifecycle",*参)}   # 按人
    cur=sel or types[0]
    cs=rows(f"""SELECT id,name,phone,lifecycle,shop,advisor_no,level,order_cnt,
               paid_amount,last_interact,
               idle_days,amount_12m,orders_12m,quarters_12m,matched,manual_lc,manual_at
               FROM customer WHERE lifecycle=? AND {片} ORDER BY (manual_lc IS NULL), id LIMIT 60""",cur,*参)
    填顾问名(cs)
    for c in cs:
        p=c["phone"] or ""; c["phone"]=p[:3]+"****"+p[-4:] if len(p)>=11 else p
    # 判定规则和优先级都来自 knowledge/lifecycle.py —— 这里原来是第二份手抄件。
    # 页面写「优先级 3」而实际按第 4 位算,这种漂不会报错,只会让运营看不懂。
    RULE, PRI = _lc.RULES, _lc.PRIORITY
    for c in cs:
        c["matched_list"]=[x for x in (c.get("matched") or "").split("/") if x]
        c["conflict"]=len(c["matched_list"])>1
        c["overridden"]=bool(c.get("manual_lc"))
    return dict(types=[dict(l=t,n=cnt.get(t,0),rule=RULE[t],pri=PRI.index(t)+1) for t in types],
                cur=cur, rule=RULE[cur], pri=PRI.index(cur)+1, customers=cs,
                priority=PRI, rules=RULE,
                conflicts=sum(1 for c in cs if c["conflict"]),
                overrides=sum(1 for c in cs if c["overridden"]),
                recalc="系统每日重算单一主状态;人工调整 30 天内优先并记录原因")

def appt_list(本店=None):
    片, 参 = _店片(本店, "a")   # 按门店划范围(用户 10-23 拍;11-11 补齐)
    访, 访参 = _到访片(本店, "a.status", "c", 预约状态_进行中)   # 跨店到访(用户 11-11 拍)
    a=rows(f"""SELECT a.*, c.name cname FROM appointment a
              LEFT JOIN customer c ON a.customer_id=c.id WHERE {片} AND {访} ORDER BY a.start_ts DESC""",*参,*访参)
    return a

def appt_detail(aid):
    r=rows("""SELECT a.*, c.name cname, c.phone cphone FROM appointment a
              LEFT JOIN customer c ON a.customer_id=c.id WHERE a.id=?""",aid)
    if not r: return {"error":"预约不存在"}
    a=r[0]
    p=a.get("cphone") or ""; a["cphone"]=p[:3]+"****"+p[-4:] if len(p)>=11 else p
    dep=rows("SELECT * FROM deposit WHERE id=?",a["deposit_id"])[0] if a.get("deposit_id") else None
    fu=rows("SELECT * FROM followup WHERE appt_id=? ORDER BY ts",aid)
    # ⚠️ 这里和上面两处不同:SQL 写的是 a.*,**不会报 no such column**,
    # 要等取值时才抛 KeyError —— 同一个根因,两种长相。
    填顾问名([a])
    logs=[dict(ts=a["start_ts"],who=a.get("advisor") or a.get("advisor_no") or "系统",
               title="新建预约",src="后台")]
    if dep: logs.append(dict(ts=a["start_ts"],who=a["cname"],title="支付押金",src="小程序"))
    if a.get("checkin_ts"): logs.append(dict(ts=a["checkin_ts"],who=a["advisor"],title="到店签到",src="Pad"))
    if a["status"]=="已取消" and dep: logs.append(dict(ts=dep["updated"],who="客服",title="申请退押金",src="后台"))
    return dict(appt=a,deposit=dep,followups=fu,logs=logs)

def _u(x):
    """BaseHTTPRequestHandler 把 path 按 latin-1 解码,中文要转回 UTF-8。"""
    try: return x.encode("latin-1").decode("utf-8")
    except Exception: return x

# 图名解析:`{spu}-{图位}`,而 spu 是 `lxys_<数字>`(346 款实测没有一个含连字符)。
# 图位可以是一段(`main` / `sku2`)也可以是两段(`sku2-main` —— 第 2 个 SKU 那一套的主图)。
_re_img = __import__("re").compile(r"^(lxys_\d+)-(.+)$")

# ── do_POST 入口身份闸(W01,2026-11-12)──────────────────────────────────
# 原来 do_POST 没有统一的闸:每个 `if p==` 分支自己决定取不取身份,于是三种写口并存 ——
# 从会话取并拒匿名的(对的)、`_role_of` 兜底成「顾问」的(匿名能建客户 / 建预约)、
# 什么都不取 actor 写死「魏欣新」的(匿名能停用任意员工、改方案状态、伪造研判)。
# 还有三处 role 直接读请求体(量体模版 / 量体项)—— 浏览器说自己是店长就是店长。
#
# > **「每个分支都记得取身份」是约定;「没登录走不到任何分支」才是结构。**
# > 一个新加的写口忘了取身份,前者下静默放行,后者下它根本收不到请求。
#
# 所以改成**默认要登录**,例外只有下面两张表,每条带理由(authgate_check 会验理由不为空,
# 并逐条打一遍:不在表里的路径不带 cookie 必须 401)。
POST_匿名放行 = {
    "/api/login":  "登录口本身 —— 登录之前当然没有会话",
    "/api/logout": "退出口 —— 会话可能已经过期,退出不该被拦;它只作废请求自己 cookie 里的那个 token,碰不到别人",
    "/api/book":   "顾客手机端自助预约 —— 顾客没有员工账号,要他先注册等于不让约;"
                   "敞开的代价由 booking.book() 自己的三道闸兜(格式 / 频次 / 派给谁不由请求决定)",
    # 顾客一次性链接(11-14,台账第四十四条):顾客没有账号,**身份就是链接里那个令牌**。
    # 敞开的代价由 customer_link 自己兜:令牌 32 字节随机、库里只存哈希;只能用一次、7 天过期、重发即作废;
    # 只能办链接上写明的那一件事;令牌不对 / 过期 / 用过对外一律同一句话
    "/api/c/look": "顾客点开一次性链接:只回「这条链接是干什么的」,不改任何东西",
    "/api/c/use":  "顾客在一次性链接页上办那一件事(签收确认 / 追评)—— 身份是令牌,见 customer_link.用",
}
POST_内部口 = {
    "/api/triage-run-worker": "智能运维平台(8770)研判执行线程领活 / 心跳 / 收尾 —— 服务端线程调用,没有浏览器 cookie;"
                              "改认本机令牌头(internal_token),不带或带错一律 401",
    "/api/ops-triage":        "智能运维平台跑完一条研判,把结果寄存回后台 —— 服务端线程调用,没有浏览器 cookie;"
                              "改认本机令牌头(internal_token),不带或带错一律 401",
}


def _新请求号():
    """请求编号:时分秒 + 4 位随机,够人念给运维、够日志里 grep。不用 uuid —— 太长,店员念不清。"""
    import time as _t, secrets as _se
    return _t.strftime("%H%M%S") + "-" + _se.token_hex(2)


def _兜底(h, 真):
    """do_GET / do_POST 的总兜底(11-25 用户拍「失败提示全站统一」)。
    原来没预料到的异常直接炸在 socketserver 里:浏览器那头连接断掉,页面只能显示「连不上 / 不是数据」,
    而真因只在服务端 stderr 里 —— 两边对不上号。现在:同一个请求编号,给页面一份(人话 + 编号 + 怎么办 + detail),
    给 stderr 一份(编号 + 原文),排障的人拿编号就能对上。⚠️ `真` 以普通函数方式调(H._GET真(h)),
    delivery_check_col_check 等检查造的假 handler 不是 H 的实例,照旧能打到路由那一段。"""
    h._rid = _新请求号()
    try:
        return 真(h)
    except Exception as e:  # noqa: BLE001 —— 总兜底就是要接住一切
        import traceback as _tb
        print(f"[{h._rid}] {h.command} {h.path} 没做成:{type(e).__name__}: {e}\n{_tb.format_exc()}", file=sys.stderr, flush=True)
        try:
            h._send({"error": "后台这一步出错了,没有做成", "code": "INTERNAL", "编号": h._rid,
                     "怎么办": "可以再试一次;还不行把编号给运维,他们能在日志里定位",
                     "detail": f"{type(e).__name__}: {e}"[:200]}, 500)
        except Exception:  # noqa: BLE001 —— 连错误都发不出去(连接已断)就只留日志
            pass


class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def _send(self,obj,code=200):
        # 11-25 用户拍「失败提示全站统一 + 旧后台一起加请求编号」:每个响应带 X-Request-Id;
        # 出错的体(有 error 没 编号)顺手把编号写进去 —— 页面显示「一句人话 + 编号 + 能做什么」,排障的人拿编号到日志里找
        rid = getattr(self, "_rid", None) or _新请求号()
        if isinstance(obj, dict) and obj.get("error") and "编号" not in obj:
            obj = dict(obj, 编号=rid)
        b=json.dumps(obj,ensure_ascii=False).encode()
        self.send_response(code); self.send_header("content-type","application/json; charset=utf-8")
        self.send_header("X-Request-Id", rid)
        if self.path.split("?",1)[0]=="/api/visit-profile":self.send_header("Cache-Control","no-store")
        self.send_header("content-length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        p=_u(unquote(urlparse(self.path).path))
        if _u(unquote(urlparse(self.path).path)) == "/api/me":
            u = _me(self)
            return self._send(u or {"error": "没登录"}, 200 if u else 401)
        # 带客户信息的读接口一律要登录(用户 10-23 拍,见 intent/read-login.md)。
        # **点名,不一刀切** —— 但 2026-10-25 起**没有例外了**:原来唯一那个例外
        # (研判队列,因为运维平台服务端不带 cookie 来取)已经收进清单,
        # 服务端那头改成直接调 `ops.队列载荷()`。
        # ⚠️ 留一个「为了别处能跑」的例外,代价是它**不会再被审一次** ——
        # 那条例外在 10-23 的提交说明里写得清清楚楚,而两天里没人发现它漏着 40 位客户的
        # 姓名生日地址。例外写进注释不等于例外被记住。
        # 新加一个会带出客户姓名 / 电话 / 地址的读接口,要加进 `要登录的读`。
        if _要登录(p) and not _me(self):
            return self._send({"error": "请先登录 —— 这一页带着客户信息", "code": "NO_AUTH"}, 401)
        # 首登改密(W19,2026-11-17):拿临时口令登录的人,改密之前只能看 /api/me(上面已回)—— 带客户信息的读一律 403
        if _要登录(p) and (_me(self) or {}).get("must_change_pwd"):
            return self._send({"error": "先改密再用 —— 这是用临时口令登录的", "code": "MUST_CHANGE_PWD"}, 403)
        # 存过的经营报告(用户 10-10:确认后要给个链接能直达)—— 身份只从 Cookie 换,
        # 范围规则和 chat 里 list_reports 是**同一个函数**(report_doc.列 / 取),页面不另写一套
        if p.startswith("/api/contract/"):
            # 订单确认书(业务 10-10)—— 范围:本店 / 总部,规则在 order_contract._能看
            import order_contract as _ocs
            u = _me(self)
            if not u: return self._send({"error": "没登录"}, 401)
            r = _ocs.取(u, p.split("/api/contract/", 1)[1], db=backend.DB)
            return self._send(r, 404 if "error" in r else 200)
        if p in ("/api/pieces", "/api/pattern-rules"):
            # 裁片用料维护页(11-14,台账第五十一条)。要登录;改占比走 POST /api/piece-ratio(只版师)
            if not _me(self): return self._send({"error": "没登录"}, 401)
            if p == "/api/pieces":
                from urllib.parse import parse_qs as _pq
                pt = (_pq(urlparse(self.path).query).get("pattern") or [""])[0]
                型 = rows("SELECT code, name, fabric_base FROM pattern ORDER BY code")
                片 = rows("SELECT name, qty, ratio, ratio_src, ratio_by, ratio_at, ratio_why FROM pattern_piece "
                          "WHERE pattern=? ORDER BY ratio DESC", pt) if pt else []
                return self._send(dict(版型=型, 裁片=片, 当前=pt))
            # 三张口径表**只读**(用户 11-14 拍:照生命周期 —— 留在 knowledge 口径里,改要走评审)
            import grading as _gr, fitting as _ft      # knowledge/ 已在 sys.path(文件头)
            return self._send(dict(
                说明="行业规范推算 —— 业务 2026-11-14 定为正式口径使用,未经版师核;要改走评审、改知识库口径并重新对账,不在页面上改",
                童装档差=dict(来源=_gr.童装来源, 基码身高=_gr.童装基码身高, 每10cm=_gr._童10, 每5cm=_gr._童5, 一四零跨段=_gr._童140),
                门幅=rows("SELECT code, name, cat, width_cm, spec FROM material WHERE cat IN ('里料','衬料') ORDER BY cat, code"),
                特体修版量=_ft.特体修版量))
        if p.startswith("/api/customer-tags/"):
            # 这位客户打了哪些标签 + 标签字典(11-14)。要登录;本店范围和写口同一条(tag_level_write.bind_tags)
            import tag_level_write as _tl, sqlite3 as _sq3, contextlib as _ctl
            u = _me(self)
            if not u: return self._send({"error": "没登录"}, 401)
            cid = p.split("/api/customer-tags/", 1)[1]
            with _ctl.closing(_sq3.connect(_tl.DB)) as _c:
                有表 = _c.execute("SELECT 1 FROM sqlite_master WHERE name='customer_tag'").fetchone()
                打了 = [r[0] for r in _c.execute("SELECT tag_code FROM customer_tag WHERE customer_id=?", (cid,))] if 有表 else []
                字典 = [dict(code=r[0], name=r[1], grp=r[2], status=r[3]) for r in _c.execute("SELECT code,name,grp,status FROM tag ORDER BY grp, code")]
            return self._send(dict(打了=打了, 字典=字典))
        if p == "/api/arrival-calendar":
            # 新品上市日历(工作台)—— 商品排期不分门店,登录了就能看
            import arrival_card as _ac
            if not _me(self): return self._send({"error": "没登录"}, 401)
            from urllib.parse import parse_qs as _pq
            m = (_pq(urlparse(self.path).query).get("month") or [None])[0]
            try:
                return self._send(_ac.日历(m, db=backend.DB))
            except ValueError:
                return self._send({"error": f"月份写成 YYYY-MM:{m}"}, 400)
        if p == "/api/browse-intent-effect":
            # 工作台「浏览意向效果」卡(用户 12-01 拍):近 4 周想看率按顾问 + 30 天对照比较;顾问看自己 / 店长本店 / 总部全部
            import opportunity_store as _os, worldclock as _wc, datetime as _d, sqlite3 as _sq3, contextlib as _ctl
            u = _me(self)
            if not u: return self._send({"error": "没登录"}, 401)
            今 = _wc.今天()
            with _ctl.closing(_sq3.connect(backend.DB)) as _c:
                _os.建表(_c); _c.executescript(_os.DDL)
                顾问们 = _os.可见顾问(_c, u)
                效 = _os.浏览意向效果(_c, 今 - _d.timedelta(days=27), 今, 顾问们)
                比 = _os.浏览意向对照比较(_c, 今, 顾问们)
                漏 = _os.浏览意向漏斗(_c, 今, 顾问们)     # 12-02 用户拍「商机实验补漏斗」
                名 = dict(_c.execute("SELECT no, name FROM staff"))
            return self._send(dict(范围=("全部门店" if 顾问们 is None else u.get("shop") if u.get("role") == "店长" else "我名下"),
                                   起=(今 - _d.timedelta(days=27)).isoformat(), 止=今.isoformat(),
                                   按顾问=[dict(工号=a, 姓名=名.get(a, a), **x) for a, x in 效["按顾问"].items()],
                                   合计=效["合计"], 对照组=效["对照组"], 想看率口径=效["口径"], 对照比较=比, 漏斗=漏))
        if p == "/api/arrival-cards":
            # 上新待办卡片(用户 10-10:导购每次登录 chat 都直接弹)—— 范围规则在 arrival_card._可见
            import arrival_card as _ac
            u = _me(self)
            if not u: return self._send({"error": "没登录"}, 401)
            return self._send(_ac.卡片(u, db=backend.DB))
        if p == "/api/reports" or p.startswith("/api/report/"):
            import report_doc as _rd
            u = _me(self)
            if not u: return self._send({"error": "没登录"}, 401)
            if p == "/api/reports":
                from urllib.parse import parse_qs as _pq
                k = (_pq(urlparse(self.path).query).get("kind") or [None])[0]
                return self._send(_rd.列(u, kind=_u(unquote(k)) if k else None, limit=100, db=backend.DB))
            r = _rd.取(u, p.split("/api/report/", 1)[1], db=backend.DB)
            return self._send(r, 404 if "error" in r else 200)
        # 四个智能体页面已迁到独立站点(agentsite/,端口 8770)。
        # 后台只留一个入口链接,接口仍对外提供 —— 新站的 /api/* 反代过来。
        if p.startswith("/c/") and len(p) > 3:
            # 顾客一次性链接的落地页(11-14,台账第四十四条)。**页面本身不带任何顾客信息** ——
            # 它只是一个壳,打开后拿路径里的令牌去 POST /api/c/look;令牌不对,页面上什么都没有。
            # no-store:令牌在地址里,别留在缓存;no-referrer:顾客点页面上任何外链都不把带令牌的地址带出去
            b=open(os.path.join(HERE,"web","c.html"),"rb").read()
            self.send_response(200); self.send_header("content-type","text/html; charset=utf-8")
            self.send_header("cache-control","no-store"); self.send_header("referrer-policy","no-referrer")
            self.send_header("content-length",str(len(b))); self.end_headers(); self.wfile.write(b); return
        if p in ("/","/index.html"):
            b=open(os.path.join(HERE,"web","index.html"),"rb").read()
            self.send_response(200); self.send_header("content-type","text/html; charset=utf-8")
            self.send_header("content-length",str(len(b))); self.end_headers(); self.wfile.write(b); return
        if p.startswith("/img/") and p.endswith(".svg"):
            import img as _img
            stem=p[len("/img/"):-4]
            # ⚠️⚠️ **原来这里是 `stem.rpartition("-")`,而它在两段式图位上切错。**
            # 2026-10-13 用户拍「按颜色换整套图」,于是多了 `{spu}-sku2-main` 这种名字 ——
            # `rpartition` 会把 spu 切成 `lxys_x-sku2`、variant 切成 `main`,
            # **于是现画时查不到这款商品,画出一个兜底色的图,而页面上看不出来**。
            # > 一个「这款没有这张图」和一个「文件名解析错了所以查不到这款」,
            # > **在页面上都是一张示意图** —— 而后者是个 bug。
            # 改成**认编号格式**:346 款全是 `lxys_<数字>`、一个连字符都没有(实测),
            # 所以第一个 `-` 之前是 spu、之后整段都是图位。
            _m=_re_img.match(stem); spu,variant=(_m.group(1),_m.group(2)) if _m else ("","")
            if not _m:
                # 认不出来**不猜** —— 退回旧切法会悄悄画出一张兜底色的图。
                b=f"认不出这个图名:{stem}".encode("utf-8")
                self.send_response(404)
                self.send_header("content-type","text/plain; charset=utf-8")
                self.send_header("content-length",str(len(b)))
                self.end_headers(); self.wfile.write(b); return
            # **有出好的真图就用真图,没有才现画示意图。**
            # 出图是一批一批来的,所以这一层必须按「这一张有没有」判,不能按「这个功能开没开」——
            # 按开关判的话,开了之后没出图的商品会开天窗,而页面不会报错,只是空着。
            _gen=os.path.join(HERE,"static","img")
            for _ext,_ct in ((".png","image/png"),(".jpg","image/jpeg"),
                             (".jpeg","image/jpeg"),(".webp","image/webp")):
                _f=os.path.join(_gen,stem+_ext)
                if os.path.isfile(_f):
                    b=open(_f,"rb").read()
                    self.send_response(200)
                    # ⚠️ 地址结尾是 .svg 而发出去的是 png —— **看 content-type 的是浏览器,不是后缀**。
                    # 这么做是为了不动库里已经存着的那几千条图片地址(product.img_main 等)。
                    self.send_header("content-type",_ct)
                    self.send_header("cache-control","max-age=3600")
                    self.send_header("content-length",str(len(b))); self.end_headers(); self.wfile.write(b); return
            b=_img.render(spu,variant).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type","image/svg+xml; charset=utf-8")
            self.send_header("cache-control","max-age=3600")
            self.send_header("content-length",str(len(b))); self.end_headers(); self.wfile.write(b); return
        # 打版图:现画不存盘 —— 版型和号型一改,图必须跟着改。
        # 存成文件的话,库里改了尺寸而图还是旧的,**而旧图和新图长得一模一样**,
        # 车间照着旧图裁布才发现。/pattern/PT04-M.svg,也收款号(/pattern/lxys_xxx-M.svg)。
        if p.startswith("/pattern/") and p.endswith(".svg"):
            import sys as _sys
            _sys.path.insert(0, os.path.join(HERE,"..","tools","patterndraw"))
            import draft as _draft
            stem=p[len("/pattern/"):-4]; key,_,size=stem.rpartition("-")
            try:
                svg,_nm,_warn=_draft.render(key,size or "M")
            except Exception as e:
                b=str(e).encode("utf-8")
                self.send_response(404); self.send_header("content-type","text/plain; charset=utf-8")
                self.send_header("content-length",str(len(b))); self.end_headers(); self.wfile.write(b); return
            b=svg.encode("utf-8")
            self.send_response(200)
            self.send_header("content-type","image/svg+xml; charset=utf-8")
            # 警告也带在响应头里 —— 只画在图上的话,调接口的人看不到
            if _warn:
                self.send_header("x-draft-warnings",str(len(_warn)))
            self.send_header("content-length",str(len(b))); self.end_headers(); self.wfile.write(b); return
        # ── 按门店划范围(用户 10-23 拍;11-11 补齐)── 下面这批读接口的门店范围一律从登录身份来:
        # 读跨店角色(总部运营 / 售后 / 财务)= None 看全部;其余只看本店(没挂门店的看不到任何店的数)
        if p=="/api/workbench": return self._send(workbench(_店范围(self)))
        if p.startswith("/api/task/"):
            _tid = p.split("/api/task/")[1]; _本店 = _店范围(self)
            import ops as _ops
            _看 = _ops.看得到的工单(_本店)
            if _看 is not None and _tid not in _看 and rows("SELECT 1 FROM task WHERE id=?", _tid):
                return self._send(_不是本店(_本店, "这条工单"), 403)
            return self._send(task_detail(_tid))
        if p=="/api/lifecycle": 
            from urllib.parse import parse_qs
            q=parse_qs(urlparse(self.path).query)
            t=(q.get("t") or [None])[0]
            return self._send(lifecycle_page(_u(unquote(t)) if t else None, _店范围(self)))
        from urllib.parse import parse_qs
        Q={k:[_u(unquote(x)) for x in v] for k,v in parse_qs(urlparse(self.path).query).items()}
        # 这两条必须放在 Q 赋值**之后**。第一版插在 do_GET 开头,
        # 报的是 `UnboundLocalError: Q`,而不是「路由写错了」——
        # **错误信息指向的是症状发生的地方,不是原因所在的地方。**
        if p == "/api/time-log":
            # 人工计时登记(复审 V3 · 5.2 基线,用户 12-03 拍「两种都给」):人人看自己的,店长本店,总部全部
            # 自己再兜一道 401(不只靠开头那道登录闸):闸被改坏时这里不能抛 PermissionError 把请求打崩
            me = _me(self)
            if not me:
                return self._send({"ok": False, "code": "NO_LOGIN", "error": "要登录"}, 401)
            import time_log as _tl
            return self._send(_tl.列表(me, _店范围(self)))
        if p == "/api/my-todo":
            # 我的待办(复审 V3 · 5.5,用户 12-02 拍「按人 + 按岗位」):只读汇总,范围沿用各来源自己的那一套
            import my_todo as _mt
            return self._send(_mt.汇总(_me(self), _店范围(self), _wtoday()))
        if p == "/api/my-tasks":
            return self._send(my_tasks(_me(self), (Q.get("status") or [None])[0]))
        if p == "/api/my-staff":
            return self._send({"rows": my_staff(_me(self))})
        if p == "/api/task-types":
            # 类型清单**由后端出**。界面自己写一份的话,加一个类型就要改两处,
            # 而漏改的那一处不会报错,只会少一个选项。
            import tasktypes as _tt
            return self._send({"rows": _tt.catalog()})
        if p == "/api/task-ref":
            # 填完单号立刻回一句「这是谁的单」。**让人在提交前就看见带出来的客户** ——
            # 提交后才发现挂错单,任务已经派下去了。
            import tasktypes as _tt
            _k = _tt.ref_of((Q.get("type") or [""])[0])
            _ok, _cid, _sh, _dsc = _tt.resolve_ref(_k, (Q.get("id") or [""])[0], rows)
            # 登录闸在 `要登录的读`(11-12 补:原来匿名就能拿客户号换客户姓名);
            # 别家店的单 / 客户 → 403(说明里带着客户姓名)。挂不到门店的(SKU 等)照旧给
            _本店 = _店范围(self)
            if _sh and not _是本店(_本店, _sh):
                return self._send(_不是本店(_本店, "这张单据"), 403)
            return self._send(dict(ok=_ok, customer_id=_cid, shop=_sh, desc=_dsc))
        if p == "/api/activities":
            return self._send({"rows": rows(
                "SELECT code,name,kind,status,shop FROM activity "
                "WHERE status='进行中' ORDER BY code")})
        if p.startswith("/api/task-file/"):
            # 取图。**权限跟着任务走** —— 能看这条任务的人才能看它的图。
            _u4 = _me(self)
            if not _u4: return self._send({"error": "请先登录"}, 401)
            try: _fid = int(p.rsplit("/", 1)[1])
            except ValueError: return self._send({"error": "文件号不对"}, 400)
            import files as _f
            _own = rows("SELECT s.assignee_no,s.shop FROM schedule_file f "
                        "JOIN schedule s ON s.id=f.schedule_id WHERE f.id=?", _fid)
            if not _own: return self._send({"error": "没有这个附件"}, 404)
            _o = _own[0]
            if not (_o["assignee_no"] == _u4["no"] or
                    (_u4.get("role") in MANAGER_ROLES and
                     (_u4["role"] == "总部运营" or _o["shop"] == _u4.get("shop")))):
                return self._send({"error": "这个附件不归你"}, 403)
            b4 = _f.blob(_fid)
            if not b4: return self._send({"error": "附件文件丢了"}, 404)
            self.send_response(200)
            self.send_header("content-type", b4[0])
            self.send_header("cache-control", "max-age=86400")
            self.send_header("content-length", str(len(b4[1])))
            self.end_headers(); self.wfile.write(b4[1]); return
        if p == "/api/unassigned":
            # 待分配池。顾问看不到 —— 他不负责分活,给他看只会让他以为该自己认领。
            _u2 = _me(self)
            if not _u2: return self._send({"error": "请先登录"}, 401)
            if _u2.get("role") not in MANAGER_ROLES:
                return self._send({"rows": [], "note": "待分配由店长处理"})
            import booking as _bk
            return self._send({"rows": _bk.unassigned(
                None if _u2["role"] == "总部运营" else _u2.get("shop"))})
        if p=="/api/refund-state":
            # ⚠️ 别挪进下面 `/api/ops-` 那一段 —— 第一版就放在那里,路径不是 ops- 开头永远进不来,弹窗只显示 not found
            # (函数层的检查全绿,真库端到端走一遍才看见,10-15)。
            # 研判弹窗「退款处理」那一块(10-15):押金单状态 + 退款轨迹。要登录;能不能改在写口里判
            import refund_write as _rw
            if not _me(self): return self._send({"error":"请先登录"},401)
            _r=_rw.看((Q.get("deposit") or [""])[0])
            return self._send(_r, 404 if "error" in _r else 200)
        if p=="/api/triage-compare":
            # 版本对比(隔离试运行的结果 vs 现在那条研判;用户 10-19 拍)。给批次号看那一批,不给就列批次。
            # 范围同看板:总部运营 / 店长能看(试跑是总部的动作,店长看了也只是对比,不涉及门店数据的差异)
            import triage_trial as _tt, triage_board as _tb
            u = _me(self)
            if not u: return self._send({"error":"请先登录"},401)
            if u.get("role") not in _tb.全部可见 + _tb.本店可见:
                return self._send({"error": f"版本对比给总部运营和店长看,你是「{u.get('role')}」"}, 403)
            b = (Q.get("batch") or [""])[0]
            return self._send(_tt.对比(b) if b else dict(批次们=_tt.批次们()))
        if p=="/api/triage-board":
            # 研判质量看板(用户 10-19 拍:总部看全部、店长看本店)。范围在 triage_board 里按登录的人判,不收前端传的门店
            import triage_board as _tb
            u = _me(self)
            if not u: return self._send({"error":"请先登录"},401)
            try: return self._send(_tb.看板(u))
            except PermissionError as e: return self._send({"error": str(e)[:200]}, 403)
        if p=="/api/triage-config":
            # 研判设置(用户 10-19 拍):现在生效什么、历史与草稿、可选的提示词版本。要登录;能不能改在写的那头判
            import triage_config as _tc
            if not _me(self): return self._send({"error":"请先登录"},401)
            return self._send(_tc.概览())
        if p=="/api/mcp" or p=="/api/mcp-health":
            # MCP 服务与工具管理(用户 10-23 拍「做,带配置」):总览 / 体检。要登录;能不能改在写的那头判
            import mcp_registry as _mr
            if not _me(self): return self._send({"error":"请先登录"},401)
            if p=="/api/mcp-health": return self._send({"rows": _mr.体检()})
            return self._send(dict(_mr.总览(), 改动=_mr.改动记录(), 超时范围=list(_mr.超时范围), 限流范围=list(_mr.限流范围)))
        if p=="/api/kb-issues" or p.startswith("/api/kb-issue/"):
            # 知识问题(外部复审第 4 节 E):门店检索记录 + 问题类型 / 维护人 / 处理状态 / 复验。
            # 要登录;非总部运营只看得到自己问的(在 kb_issue 里按登录的人判,不收前端传的人)
            import kb_issue as _ki
            u = _me(self)
            if not u: return self._send({"error":"请先登录"},401)
            if p=="/api/kb-issues":
                g = lambda k: (Q.get(k) or [""])[0] or None
                r = _ki.清单(u, 状态=g("status"), 类型=g("type"), 范围=g("scope") or "有问题")
            else:
                r = _ki.详情(p.split("/api/kb-issue/",1)[1], u)
            return self._send(r, 403 if r.get("error") and "不是你问的" in r["error"] else 404 if r.get("error") else 200)
        if p=="/api/skills" or p.startswith("/api/skill/"):
            # Skill 管理(用户 10-23 拍「做完整配置页」):状态 / 配置 / 依赖就绪 / 使用。要登录;能不能改在写的那头判
            import skill_registry as _sr
            if not _me(self): return self._send({"error":"请先登录"},401)
            if p=="/api/skills": return self._send({"rows": _sr.清单(), "状态们": list(_sr.状态们),
                                                    "分类们": [x for x in _sr.分类们 if x]})
            r = _sr.详情(p.split("/api/skill/",1)[1])
            return self._send(r, 404 if "error" in r else 200)
        if p=="/api/report-templates" or p.startswith("/api/report-template/"):
            # 报告模板(复审第 4 节 C,用户 10-23 拍):列表 / 一个模板的当前内容与版本记录 / 已登记指标。
            # 要登录;能不能改在写的那头判(report_template.保存)
            import report_template as _rtp
            if not _me(self): return self._send({"error":"请先登录"},401)
            if p=="/api/report-templates": return self._send(_rtp.概览(db=backend.DB))
            r = _rtp.详情(p.split("/api/report-template/",1)[1], db=backend.DB)
            return self._send(r, 404 if "error" in r else 200)
        if p=="/api/triage-run":
            # 研判运行进度(用户 10-18 拍「自建运行记录」):按批次号或运行号查,读之前先收一遍中断。
            # ⚠️ 放在 `/api/ops-` 那层外面 —— 路径不带 ops- 前缀,放里面永远进不去(fetch_route_check 当场逮到过)
            import triage_run as _tr
            if not _me(self): return self._send({"error":"请先登录"},401)
            if Q.get("batch"): return self._send(_tr.查(Q["batch"][0]))
            return self._send(_tr.查运行((Q.get("ids") or [""])[0].split(",")))
        if p.startswith("/api/ops-"):
            # 智能运维平台的读接口。队列/积压/健康度都在 ops.py 里算,
            # 这里只负责转发 —— 路由层不放业务规则,SLA 改了不用翻两个文件。
            import ops as _ops
            if p=="/api/ops-queue":
                # 登录闸在上面那份 `要登录的读` 里(2026-10-25 加),**这里不再写第二道** ——
                # 档位 / 名单类的东西在这个项目里已经有四份各自维护的先例,每多一份就多一次
                # 「改了一处漏了另一处,而漏的那一处不报错」。口径(筛档 + 计数)在 `ops.队列载荷()`。
                # 按门店划范围(用户 10-23 拍;11-11 补齐):门店从登录身份给,口径在 ops.看得到的工单
                return self._send(_ops.队列载荷((Q.get("state") or [None])[0], 本店=_店范围(self)))
            if p=="/api/ops-manual":
                # 值班台「差评待店长确认」(用户 10-15 拍)—— 和研判队列同一份 queue() 分出来,不另算
                # 登录闸在 `要登录的读_前缀` 的 /api/ops-(11-12 补);门店范围和研判队列同一个口径(ops.看得到的工单)
                _看 = _ops.看得到的工单(_店范围(self))
                if _看 is None: return self._send(_ops.待店长确认())
                return self._send(_ops.待店长确认([x for x in _ops.queue() if x["task_id"] in _看]))
            if p=="/api/ops-backlog": return self._send(_ops.backlog())
            if p=="/api/ops-health":  return self._send(_ops.health())
            if p=="/api/ops-detail":
                d=_ops.get_triage((Q.get("id") or [None])[0])
                # 门店范围(11-12 补):研判全行里有客户姓名生日地址,别家店的工单 → 403(口径同研判队列)
                if d:
                    _看 = _ops.看得到的工单(_店范围(self))
                    if _看 is not None and d.get("task_id") not in _看:
                        return self._send(_不是本店(_店范围(self), "这条研判"), 403)
                # 改判下拉框的选项(10-16 用户拍「选择就行了」):这一类断点预存的根因 + 标准处理
                if d: d=dict(d, 改判选项=_ops.改判选项(d.get("breakpoint")))
                # 升级的接收岗位 / 期限 / 谁接了(用户 10-17 拍「升级 = 正式转交」)—— 页面照着它画接单 / 退回
                if d:
                    import escalation as _esc
                    _e=_esc.当前(d.get("id"))
                    d=dict(d, 升级=(_esc.摘要(_e) if (_e or d.get("status")=="已升级") else None),
                           升级去向=_esc.去向((_ops._rows("SELECT type FROM task WHERE id=?", d.get("task_id")) or [{}])[0].get("type"),
                                              (_me(self) or {}).get("role"))[0])
                # 办结那一块:认什么单、单号、够不够、谁办 —— 页面照着画,不自己按类型猜
                if d: d=dict(d, 办结=_ops.办结预检(d.get("id")))
                return self._send(d or dict(error="没有这条研判"), 200 if d else 404)
            return self._send(dict(error="no ops route"),404)
        # ── 用户生命周期 ────────────────────────────────────────────
        # 注意别和上面的 /api/lifecycle 混了:那个是**会员**生命周期(新客/沉默/流失),
        # 这个是**着装人**的身体生命周期(长个儿、该复量、场景倒推)。
        # 两个都叫「生命周期」是业务里的真实歧义,所以路径分开写清楚。
        # ── 面料库 ──────────────────────────────────────────────────
        # 45 条材质 + 135 条物料 + 相容矩阵,原来一个页面都没展示 ——
        # **定制业务里客户第一个摸的是布,而系统里它一直只是个下拉选项。**
        if p=="/api/fabrics":
            import api as _api
            mats=_api._rows("""SELECT code,name,alias,brief,detail,fit,src_type
                               FROM craft WHERE cat='材质' ORDER BY code""")
            out=[]
            for m in mats:
                phy=_api._rows("""SELECT width_cm,price,loss_rate,lead_days,stock_qty,unit
                                  FROM material WHERE name=? OR name LIKE ?
                                  ORDER BY code LIMIT 1""", m["name"], f"%{m['name']}%")
                cb=_api._rows("""SELECT verdict,count(*) n FROM craft_combo
                                 WHERE material=? GROUP BY verdict""", m["code"])
                v={r["verdict"]:r["n"] for r in cb}
                d=dict(m); d.pop("detail",None)
                d.update(工艺=dict(可=v.get("可",0),需评估=v.get("需评估",0),
                                  不可=v.get("不可",0),未定义=v.get("未定义",0)),
                         规格=(dict(幅宽=phy[0]["width_cm"],单价=phy[0]["price"],
                                   损耗=phy[0]["loss_rate"],备料天=phy[0]["lead_days"],
                                   库存=phy[0]["stock_qty"],单位=phy[0]["unit"])
                              if phy else None),
                         # 按「 / 」(前后带空格)拆 —— 原来按裸「/」拆,出处里的网址被切成好几截
                         # (https: / www.xxx.com / zgxd / …,用户 10-14 截图);「FZ/T 43009」这种也被切开。
                         # 只剩「标签:」没有内容的那条不给(资料本身空着,如香云纱「不适合:」—— 不替它编)
                         细节=[x.strip() for x in __import__("re").split(r"\s+/\s+", m["detail"] or "")
                               if x.strip() and not __import__("re").fullmatch(r"[^:：]{1,8}[:：]\s*", x.strip())])
                out.append(d)
            return self._send(dict(rows=out,
                # ⚠️ 这一句是**给人读的用法说明**,和 README 那张表(定义)不是一份东西,
                # 所以这里是手抄的 —— **新立一档就要来补这一句**,
                # 否则顾问看到的是「这一档没写怎么用」。2026-10-25 加 biz 时补的。
                说明="来源等级 public 可直接对客户说;scale 要注明「行业参考」;"
                     "biz 是业务负责人拍板的口径,**要说明「这是我们家的口径」、"
                     "不得说成国家标准或公开资料**;"
                     "demo 是内部演示数据,**不可作为对客户的承诺**。"
                     "「备料天」是下单到面料到位的天数,现货为 1–3 天。"))
        if p=="/api/wearers":
            # **分页,该复量的排最前**(用户 2026-10-15 拍)。原来对全部着装人逐个调 get_wearer ——
            # 10-15 量过:12340 人 × 约 9 毫秒 = **90 秒一次**,而后台是单线程,
            # 这 90 秒里全站每个请求都在排队(那天早上 8760 两次被它拖到连接都建不上)。
            # 现在只给**本页**的人算档案;顶部统计照旧按**全部人**算(一条查询就够,不逐个调)。
            import api as _api, ops as _o, growth as _g
            rl=_o.recheck_list()
            # 按门店划范围(用户 10-23 拍;11-11 补齐):着装人按他挂的客户档案归店
            _本店=_店范围(self); _片, _参=_店片(_本店, "c")
            全=_api._rows(f"SELECT w.id,w.name,w.birthday FROM wearer w LEFT JOIN customer c ON c.id=w.customer_id "
                          f"WHERE {_片} ORDER BY w.customer_id,w.id", *_参)
            if _本店 is not None:
                _有={w["id"] for w in 全}
                rl=dict(rl, 该复量=[x for x in rl["该复量"] if x["id"] in _有],
                        需人工确认=[x for x in rl["需人工确认"] if x.get("id") in _有])
            due={x["id"]:x for x in rl["该复量"]}
            超=lambda i: due[i]["已过"]-due[i]["上限"]
            今=_api._wc.今天()
            序=sorted([w["id"] for w in 全 if w["id"] in due], key=超, reverse=True) + \
               [w["id"] for w in 全 if w["id"] not in due]
            # 11-09 UI 检查:「场景倒推」的下拉只列当前这一页的孩子,第 2 页以后的选不到 → 给 q(按姓名搜全部着装人);不带 q 行为不变
            from urllib.parse import parse_qs as _pq2
            _词=(_pq2(urlparse(self.path).query).get("q") or [""])[0].strip()
            if _词:
                _中=_词.lower(); _名={w["id"]:(w["name"] or "") for w in 全}
                序=[i for i in 序 if _中 in _名.get(i,"").lower()]
            每页=100
            总页=max(1,-(-len(序)//每页))
            try: 页=min(max(1,int((Q.get("page") or ["1"])[0])),总页)
            except ValueError: 页=1
            _out=[]   # 别叫 rows —— 模块级已经有个 rows() 函数,遮蔽了后面就调不到
            for i in 序[(页-1)*每页:页*每页]:
                d=_api.get_wearer(wearer_id=i)["着装人"][0]
                d["该复量"]=i in due
                d["超期天数"]=超(i) if i in due else None
                _out.append(d)
            # 未成年口径和页面原来一致:年龄保留一位小数后 < 18
            未成年=sum(1 for w in 全 if w["birthday"] and round(_g.age_at(w["birthday"],今),1)<18)
            return self._send(dict(rows=_out, 页=页, 总页数=总页, 每页=每页,
                                   统计=dict(着装人=len(全), 未成年=未成年, 该复量=len(due)),
                                   需人工确认=rl["需人工确认"], 说明=rl["说明"]))
        if p=="/api/wearer-plan":
            import api as _api
            from urllib.parse import parse_qs as _pq
            q={k:[_u(unquote(x)) for x in v] for k,v in _pq(urlparse(self.path).query).items()}
            g=lambda k,d=None:(q.get(k) or [d])[0]
            cs=[x for x in (g("c") or "").split(",") if x]
            if not g("w"):
                return self._send({"error": "要给着装人(w=着装人编号)和用件日期(d=YYYY-MM-DD)"}, 400)
            # 按门店划范围(用户 10-23 拍;11-11 补齐):别家店客户名下的着装人 → 403
            _本店=_店范围(self)
            if _本店 is not None:
                _店=_api._rows("SELECT c.shop FROM wearer w LEFT JOIN customer c ON c.id=w.customer_id WHERE w.id=?", g("w"))
                if _店 and not _是本店(_本店, _店[0]["shop"]):
                    return self._send(_不是本店(_本店, "这位着装人"), 403)
            return self._send(_api.plan_for_event(g("w"), g("d"), g("p","PT04"),
                                                  g("m","云锦"), cs, g("s","局部")))
        if p=="/api/fit-customers": return self._send(backend.fit_customers(_店范围(self)))   # 按门店划范围(用户 10-23 拍;11-11 补齐)
        # 方案页:客户改成输入搜索、选定后列着装人(复审第 4 节 B,用户 10-23 拍)。
        # 登录闸在上面 `要登录的读`;范围(只搜本店)由 `backend.本店范围` 定,和客户读接口同一个函数
        if p=="/api/scheme-customers":
            return self._send(backend.search_fit_customers((Q.get("q") or [""])[0], _me(self), 页=(Q.get("page") or ["1"])[0]))
        if p=="/api/scheme-wearers":
            _r = backend.scheme_wearers((Q.get("customer") or [""])[0], _me(self))
            return self._send(_r, {"NO_CUSTOMER": 404, "OTHER_SHOP": 403}.get(_r.get("code"), 200))
        if p=="/api/agent-run":
            import time as _t
            tid=(Q.get("task") or [None])[0]
            t=backend.find_task(tid)      # 不许手写 —— 见 api.find_task 的注释
            if not t: return self._send(dict(error="任务不存在"),404)
            t=t[0]
            _v1=_agent()
            if t["type"]=="财务人工任务":
                prompt=_v1.BP01.format(ref=t["ref_id"]); case=t["ref_id"]; bp="BP-01"
            else:
                a,b=t["ref_id"].split("|"); prompt=_v1.BP02.format(a=a,b=b); case=t["id"][1:]; bp="BP-02"
            try:
                pv=_v1.provider(); r=_v1.run_case(pv,prompt); r["model"]=pv["model"]
            except Exception as e:
                return self._send(dict(error=str(e)[:300], case=case, task_id=tid))
            # 判分在服务端做,**回包只给「判对没有」,不给答案原文、也不给判分说明**
            # (用户 11-13 拍「收:接口不再返回答案」—— truth 是评测答案,红线是不许经任何接口漏出去;
            #  判分说明会复述真值根因,一样算漏)。要对答案去看离线评测报告。
            _ev=_eval(); tr=_truths().get(case,{})
            _txt=json.dumps(r.get("finding"),ensure_ascii=False) if r.get("finding") else ""
            ok,_why=_ev.hit(_txt,tr.get("root_cause",""),case) if r.get("finding") else (False,"未提交")
            r.update(task_id=tid, case=case, bp=bp, prompt=prompt, passed=ok)
            return self._send(研判回包(r, tr))
        if p=="/api/scheme-options":
            import scheme as _sch
            return self._send(_sch.options())
        if p=="/api/schemes":
            return self._send(scheme_list(_店范围(self)))   # 按门店划范围(用户 10-23 拍;11-11 补齐)
        if p.startswith("/api/export/"):
            kind=p.split("/api/export/")[1]
            # 导出限店长以上(用户 11-12 拍,台账第十六条):不走审批,但每次进操作日志、手机号只给尾号(_EXPORT 里本来就只取尾号)。
            # 判在入口:一份带全店客户的表格出了门就收不回来 —— 顾问要用,找店长导
            _ue = _me(self)
            if not _ue or _ue.get("role") not in MANAGER_ROLES:
                log_op(_actor_of(self), "download", kind, "—", "—", False, "EXPORT_ROLE",
                       f"「{(_ue or {}).get('role')}」导出被拒(店长以上才能导)", {})
                return self._send({"error": "导出要店长或总部运营来做 —— 表格出了门就收不回来", "code": "EXPORT_ROLE"}, 403)
            # 按门店划范围(用户 10-23 拍;11-11 补齐):店里的人只导得出本店;台账记真实导出人(原来恒记「魏欣新」)
            data=export_csv(kind,Q,actor=_actor_of(self),本店=_店范围(self)).encode("utf-8-sig")
            self.send_response(200)
            self.send_header("content-type","text/csv; charset=utf-8")
            self.send_header("content-disposition",f'attachment; filename="{kind}.csv"')
            self.send_header("content-length",str(len(data))); self.end_headers()
            self.wfile.write(data); return
        # 按门店划范围(用户 10-23 拍;11-11 补齐)
        if p=="/api/oplog": return self._send(op_logs(本店=_店范围(self)))
        if p=="/api/tasks": return self._send(task_list(Q, _店范围(self)))
        # ── 客户的读接口要登录,而且按门店划范围(用户 2026-10-23 拍「必须登录」)──
        # 原来写的只要登录、读不要 —— 为了「不登录也能演示」留的口子。而客户详情里有手机号(打了码)、
        # 地址、消费额、预约,**谁都能翻全公司 5 千多位客户**。
        # 范围沿用本文件 bad_ratings 那条隔离口径:总部运营 / 售后跨店,其余只看本店 ——
        # **同一个「本店」,两处各写一套,迟早对不上**。
        if p=="/api/customers2" or p=="/api/customers" or p.startswith("/api/customer/"):
            _uc = _me(self)
            if not _uc:
                return self._send({"error": "请先登录 —— 客户资料要登录才能看", "code": "NO_AUTH"}, 401)
            # 11-11 起和这批读接口用同一个 `_店范围`:财务看全部(用户 11-11 拍);版师 / 工匠没挂门店 → 一个都看不到
            # (用户 11-11:「可以,他们不用看客户资料」)。原来走 api.本店范围,没挂门店返回空串、
            # 而这里 `if _本店:` 把空串当成「不加条件」—— **版师、工匠能翻全公司客户**(fail-open)
            _本店 = _店范围(self)
            if p=="/api/customers2":
                if _本店: Q = dict(Q, shop=[_本店])   # 自己传了别的店也不认 —— 范围跟登录走,不跟参数走
                _d = customer_list(Q)
                if _本店 and isinstance(_d.get("facets"), dict):
                    # 筛选下拉也只给本店(11-11 shop_scope_check 抓到:列表已按店筛,下拉还列着三家店和别店导购)
                    import shop_key as _SK2
                    with _conn() as _c2:
                        _片2, _参2 = _SK2.门店条件(_c2, _本店)      # 按门店码筛(店改名不筛空),不按门店串
                    _本店导购 = {r["name"] for r in rows(f"SELECT name FROM staff WHERE {_片2}", *_参2)}
                    _d["facets"]["shop"] = [_本店]
                    if "advisor" in _d["facets"]:
                        _d["facets"]["advisor"] = [x for x in _d["facets"]["advisor"]
                                                   if x == 公海标签 or str(x).split(" ")[-1] in _本店导购]   # 公海那一项留着(行已按本店筛)
                return self._send(_d)
            if p=="/api/customers":
                # 按门店码收范围 —— 店长改过名之后按串筛会**一个客户都看不到**(不报错)
                import shop_key as _SK
                with _conn() as _c:
                    _片, _参 = _SK.门店条件(_c, _本店)
                return self._send(填顾问名(rows(
                    "SELECT id,name,phone,shop,advisor_no,lifecycle,level,order_cnt,"
                    "paid_amount FROM customer"
                    + (f" WHERE {_片}" if _片 else "") + " ORDER BY id LIMIT 200",
                    *_参)))
            _cid = p.split("/api/customer/")[1]
            if _本店:
                _店 = rows("SELECT shop FROM customer WHERE id=?", _cid)
                if _店 and _店[0]["shop"] != _本店:
                    return self._send({"error": f"这位客户不是本店的(你是 {_本店}),看不了",
                                       "code": "NOT_YOUR_SHOP"}, 403)
            return self._send(customer_detail(_cid))
        if p=="/api/appts2": return self._send(appt_list_q(Q, _店范围(self)))   # 按门店划范围(用户 10-23 拍;11-11 补齐)
        if p=="/api/shops": return self._send(shop_list(Q))
        if p.startswith("/api/shop/"):
            # 登录闸在 `要登录的读_前缀`(11-12 补);别家店的详情(员工花名册 + 操作日志)→ 403
            _code = p.split("/api/shop/")[1]; _本店 = _店范围(self)
            if _本店 is not None:
                # 这里拿到的是门店**码**(SH001),`_是本店` 比的是显示串 —— 先把本店换成码再比
                import shop_key as _SK3
                with _conn() as _c3: _我码 = _SK3.码(_c3, _本店)
                if not _我码 or _code != _我码:
                    return self._send(_不是本店(_本店, "这家店"), 403)
            return self._send(shop_detail(_code))
        # 按门店划范围(用户 10-23 拍;11-11 补齐)
        if p=="/api/staff": return self._send(staff_list(Q, _店范围(self)))
        if p=="/api/schedule": return self._send(schedule_list(Q, _店范围(self)))
        if p=="/api/roster":
            # 店长排班(用户 11-11 夜拍):本店一周;店长额外带发布预览(违规 / 受影响的单)。范围只从登录身份来
            import roster_write as _rw
            _排班人 = _me(self)
            if not _排班人: return self._send({"error": "请先登录", "code": "NO_AUTH"}, 401)
            _周 = (Q.get("week") or [_wtoday()])[0] or _wtoday()
            _r = _rw.周表(_排班人["no"], _周, db=backend.DB)
            if _r.get("能排吗"):
                _r["预览"] = _rw.发布预览(_排班人["no"], _周, db=backend.DB)
            return self._send(_r, 400 if "error" in _r else 200)
        if p=="/api/orders": return self._send(order_list(Q, _店范围(self)))
        # ⚠️ 聊天里点开卡片用的那条 —— **它带身份**,而 `/api/orders` 不带
        #    (那条是后台列表页在用的,返回全部订单)。两条路名字只差一点,
        #    **而一条带权限一条不带** —— 所以这里不复用那个函数。
        if p.startswith("/api/chat-order/"):
            # 范围在 chat_order_detail 里按登录身份判(knowledge/order_scope);看不到回 403(按门店划范围,11-11)。
            # 「不存在」和「不在你范围」形状相同、码也相同 —— 不让这个口变成「这单存不存在」的探测器
            _r = chat_order_detail(p.split("/api/chat-order/")[1], self)
            return self._send(_r, 403 if _r.get("看不到") else 200)
        if p=="/api/products": return self._send(product_list(Q))
        if p.startswith("/api/product/"): return self._send(product_detail(p.split("/api/product/")[1]))
        if p.startswith("/api/rush-compare/"):
            # 交期方案比较(复审 V3 · 5.4):和工艺文档同一个门店范围;登录闸在 要登录的读_前缀
            _oid = p.split("/api/rush-compare/")[1]; _本店 = _店范围(self)
            _店 = rows("SELECT shop FROM ordr WHERE id=?", (_oid or "").strip())
            if _店 and not _是本店(_本店, _店[0]["shop"]):
                return self._send(_不是本店(_本店, "这张订单"), 403)
            return self._send(rush_compare(_oid, (Q.get("need") or [""])[0]))
        if p.startswith("/api/craft-doc/"):
            # 登录闸在 `要登录的读_前缀`(11-12 补);别家店的订单 → 403(工艺文档带着着装人姓名生日和量体数据)
            _oid = p.split("/api/craft-doc/")[1]; _本店 = _店范围(self)
            _店 = rows("SELECT shop FROM ordr WHERE id=?", (_oid or "").strip())
            if _店 and not _是本店(_本店, _店[0]["shop"]):
                return self._send(_不是本店(_本店, "这张订单"), 403)
            return self._send(craft_doc(_oid))
        if p=="/api/categories": return self._send(category_tree())
        if p=="/api/stock": return self._send(stock_list(Q, _me(self)))
        if p=="/api/measure-items": return self._send(measure_items(Q))
        if p=="/api/measure-tpls": return self._send(measure_tpls(Q))
        if p=="/api/freight-zones": return self._send(freight_zones(Q))
        if p=="/api/contents": return self._send(content_list(Q))
        if p=="/api/activities": return self._send(activity_list(Q))
        if p.startswith("/api/activity/"): return self._send(activity_detail(p.split("/api/activity/")[1]))
        if p=="/api/invites": return self._send(invite_list(Q))
        if p=="/api/pages": return self._send(page_list(Q))
        if p.startswith("/api/page/"): return self._send(page_detail(p.split("/api/page/")[1]))
        if p=="/api/syscodes": return self._send(syscode_list(Q))
        if p=="/api/downloads": return self._send(download_list(Q))
        if p=="/api/approvals": return self._send(approvals(_me(self), _店范围(self)))   # 按门店划范围(用户 10-23 拍;11-11 补齐)
        if p.startswith("/api/approval/"):
            return self._send(approval_detail(unquote(p.split("/api/approval/")[1]),_me(self)))
        if p.startswith("/api/call-status/"):
            out, code = call_status(_me(self), unquote(p.split("/api/call-status/")[1]))
            return self._send(out, code)
        # 按门店划范围(用户 10-23 拍;11-11 补齐)
        if p=="/api/approval-list": return self._send(approval_list(Q, _店范围(self)))
        if p=="/api/aftersales": return self._send(aftersale_list(Q, _店范围(self)))
        if p=="/api/maintains": return self._send(maintain_list(Q, _店范围(self)))
        if p=="/api/guide-perf": return self._send(guide_perf(Q, _店范围(self)))
        if p=="/api/factory-feed": return self._send(factory_feed_page(Q, _me(self), _店范围(self)))
        if p=="/api/workshop-todo": return self._send(自有工坊待报工(_me(self)))
        if p.startswith("/api/order-log/"):
            _oid = p.split("/api/order-log/")[1]; _本店 = _店范围(self)   # 按门店划范围(用户 10-23 拍;11-11 补齐)
            _店 = rows("SELECT shop FROM ordr WHERE id=?", (_oid or "").strip())
            if _店 and not _是本店(_本店, _店[0]["shop"]):
                return self._send(_不是本店(_本店, "这张订单"), 403)
            return self._send(order_log_page(_oid))
        if p=="/api/stock-log": return self._send(stock_log_list(Q))
        if p=="/api/kb": return self._send(kb_search(Q))
        if p=="/api/kb-matrix": return self._send(combo_matrix())
        # 按门店划范围(用户 10-23 拍;11-11 补齐):别家店的售后 / 维保单 → 403
        if p.startswith("/api/aftersale/"):
            _id = p.split("/api/aftersale/")[1]; _本店 = _店范围(self)
            _店 = rows("SELECT shop FROM aftersale WHERE id=?", _id)
            if _店 and not _是本店(_本店, _店[0]["shop"]):
                return self._send(_不是本店(_本店, "这张售后单"), 403)
            return self._send(aftersale_detail(_id))
        if p.startswith("/api/maintain/"):
            _id = p.split("/api/maintain/")[1]; _本店 = _店范围(self)
            _店 = rows("SELECT shop FROM maintain WHERE id=?", _id)
            if _店 and not _是本店(_本店, _店[0]["shop"]):
                return self._send(_不是本店(_本店, "这张维保单"), 403)
            return self._send(maintain_detail(_id))
        if p=="/api/levels": return self._send(dict(rows=rows("SELECT * FROM level_cfg ORDER BY sort"),
            dist={r["level"]:r["n"] for r in rows(f"SELECT level,COUNT(*) n FROM customer WHERE {_人头()} GROUP BY level")}))   # 按人
        if p=="/api/tags": return self._send(_simple("tag",Q,["code","name"],{"code","n","updated"},["grp","status"],"code"))
        # 按门店划范围(用户 10-23 拍;11-11 补齐)
        if p=="/api/appts": return self._send(appt_list(_店范围(self)))
        if p.startswith("/api/appt/"):
            _id = p.split("/api/appt/")[1]; _本店 = _店范围(self)
            _店 = rows("SELECT a.shop, a.status, c.shop cshop FROM appointment a "
                       "LEFT JOIN customer c ON c.id=a.customer_id WHERE a.id=?", _id)
            if _店 and not _是本店(_本店, _店[0]["shop"]):
                return self._send(_不是本店(_本店, "这条预约"), 403)
            # 跨店到访(用户 11-11 拍):客户档案在别家店、这次预约已经结束 → 本店不再看
            if (_店 and _本店 is not None and not _是本店(_本店, _店[0]["cshop"])
                    and _店[0]["status"] not in 预约状态_进行中):
                return self._send({"error": f"这位客户的档案在 {_店[0]['cshop'] or '别家店'},"
                                   f"这次预约已经{_店[0]['status']} —— 跨店到访只在预约进行中时本店可看",
                                   "code": "NOT_YOUR_SHOP"}, 403)
            return self._send(appt_detail(_id))
        self._send({"error":"not found"},404)
    def do_POST(self):
        p=_u(unquote(urlparse(self.path).path))
        n=int(self.headers.get("content-length") or 0)
        body=json.loads(self.rfile.read(n) or "{}") if n else {}
        # ── 入口身份闸(W01):默认要登录;例外只有 POST_匿名放行 / POST_内部口 两张表 ──
        # ⚠️ 局部名别用 _u / _b / _r / me 这类短名:这个文件里 _u 是全局函数,
        #    一赋值整个 do_POST 都当它局部(10-15 栽过,11-11 又栽一次,所有请求挂掉)
        登录人 = None
        if p in POST_内部口:
            if not _内部令牌.对得上(self.headers.get(_内部令牌.请求头.lower())
                                    or self.headers.get(_内部令牌.请求头)):
                return self._send({"error": "没登录", "code": "NO_LOGIN", "reason": "内部口只认本机令牌头"}, 401)
        elif p not in POST_匿名放行:
            登录人 = _me(self)
            if not 登录人:
                return self._send({"error": "没登录", "code": "NO_LOGIN",
                                   "reason": "请先登录 —— 写操作要记下是谁做的,不替任何人署名"}, 401)
            # 首登改密(W19,2026-11-17):带着「必须改密」标记的会话,写口只放改密和退出 —— 临时口令是总部运营发的、
            # 可能经过聊天 / 纸条,拿它干的任何事都不该算在这个人头上
            if 登录人 and 登录人.get("must_change_pwd") and p not in ("/api/change-password", "/api/logout"):
                return self._send({"error": "先改密再用 —— 这是用临时口令登录的", "code": "MUST_CHANGE_PWD",
                                   "reason": "总部运营给你重置了口令,先改成自己的再操作"}, 403)
        if p=="/api/visit-profile":
            import visit_profile
            from contextlib import closing
            if self.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":
                return self._send({"error":"仅接收 JSON 请求"},415)
            try:
                with closing(_conn()) as db:
                    db.row_factory=sqlite3.Row
                    result=visit_profile.execute(db,登录人,body,_wnow())
                return self._send(result)
            except PermissionError as e:
                return self._send({"error":str(e)},403)
            except ValueError as e:
                return self._send({"error":str(e)},400)
            except sqlite3.Error:
                return self._send({"error":"接待明细尚未就绪，请核对服务和数据表"},503)
        if p == "/api/export-selected":
            # 页面上「导出所选」(11-09 拍「没有单条写接口的先做导出所选」)是**浏览器里**拼 CSV 的,
            # 绕过了上面 GET /api/export/ 那道「店长以上 + 进操作日志」(用户 11-12 拍,台账第十六条)。
            # 11-16 接上:页面先来这里报备,这里判角色、记一笔,**被拒就不生成文件**。
            # ⚠️ 这是**约定级**的闸:数据本来就在这个人屏幕上(已按门店划范围、手机号已打码),
            # 想绕过页面另存它拦不住 —— 它管的是「顺手一点就带走一张表、事后查不到谁导的」。
            _导出人 = 登录人 or {}
            _文件名 = str(body.get("file") or "")[:40] or "导出所选"
            _行号们 = [str(x)[:40] for x in (body.get("ids") or [])][:500]
            if _导出人.get("role") not in MANAGER_ROLES:
                log_op(_actor_of(self), "download", _文件名, "—", "—", False, "EXPORT_ROLE",
                       f"「{_导出人.get('role')}」导出所选被拒(店长以上才能导)", {"行数": len(_行号们)})
                return self._send({"error": "导出要店长或总部运营来做 —— 表格出了门就收不回来",
                                   "code": "EXPORT_ROLE"}, 403)
            log_op(_actor_of(self), "download", _文件名, "—", "—", True, "EXPORT_SELECTED",
                   f"导出所选 {len(_行号们)} 行(当前页勾选的,在浏览器里生成)", {"ids": _行号们})
            return self._send({"ok": True, "行数": len(_行号们)})
        if p == "/api/reveal-contact":
            # 卡片上点「看完整号码」—— 身份只从 Cookie 换;每点一次进操作台账(用户 10-10 定)
            import arrival_card as _ac
            u = _me(self)
            if not u: return self._send({"error": "没登录"}, 401)
            r = _ac.看完整联系方式(u, str(body.get("task") or ""), db=backend.DB)
            return self._send(r, 403 if "error" in r else 200)
        if p=="/api/transit":
            # ⚠️ **2026-09-20 修**:这个入口原来直接把请求体喂给 `transit()`,
            # **没有取任何身份** —— 而 `transit()` 的 `actor` 默认是「魏欣新」。
            # 后果:**一个没有 Cookie 的请求就能改商品状态,而审计记在一个真实员工头上。**
            # (外部审阅在隔离环境里复现过:identity_checks=0、状态真的变了、
            #  audit_actor='魏欣新'。)
            #
            # **「他真做了」和「没人登录但系统记成他」在审计日志里长得一模一样** ——
            # 这正是这个项目反复栽的那个形状,而这次它落在了写入口上。
            #
            # 这里只修**身份**:没登录一律拒绝,操作人取自会话,不信任请求体。
            # ⚠️ **权限(谁能走哪条边)还没做** —— 见下面那行注释,
            # 「状态机允许这条边」不等于「当前这个人可以走它」。
            _ut = _me(self)
            if not _ut:
                return self._send({"error": "请先登录", "code": "NO_AUTH"}, 401)
            return self._send(transit(body.get("machine"),body.get("target"),
                                      body.get("to"),body.get("ctx") or {},
                                      actor=_ut.get("name") or "?", me=_ut))
        if p in ("/api/roster/draft", "/api/roster/publish"):
            # 店长排班写入口(用户 11-11 夜拍):身份只从 Cookie 换;权限(只有店长)在 roster_write 里判,和聊天工具同一份
            import roster_write as _rw
            _排班人 = _me(self)
            if not _排班人: return self._send({"error": "请先登录", "code": "NO_AUTH"}, 401)
            if p == "/api/roster/draft":
                _r = _rw.写草稿(_排班人["no"], body.get("items") or [], _wtoday(), db=backend.DB)
            else:
                _r = _rw.发布(_排班人["no"], body.get("week") or _wtoday(), _wtoday(),
                             确认受影响=bool(body.get("confirm")), db=backend.DB)
            return self._send(_r, 200 if _r.get("ok") or _r.get("需要确认") else 400)
        if p=="/api/call-fix":
            out, code = call_fix(_me(self), body)
            return self._send(out, code)
        if p=="/api/call-upload":
            out, code = call_upload(_me(self), body)
            return self._send(out, code)
        if p=="/api/scheme-check":
            # 只校验不落库,给页面做即时提示用。前端拿它染色,但它不是闸门。
            import scheme as _sch
            ok,iss=_sch.validate(xz=body.get("xz"),mt=body.get("mt"),
                                 kf=body.get("kf") or [],ps=body.get("ps") or [],color=body.get("color"),
                                 pattern=body.get("pt"),size=body.get("size"),
                                 need_date=body.get("need_date"),
                                 scope=body.get("scope") or "局部",
                                 workers=int(body.get("workers") or 2))
            return self._send(dict(can_save=ok,issues=iss))
        if p=="/api/scheme-save":
            # 这里才是闸门。前端 disabled 只是体验 —— 绕过前端直接调这个接口,一样拦。
            r=scheme_save(body, me=_me(self))
            return self._send(r, 200 if r.get("ok") else 409)
        if p=="/api/scheme-transit":
            if scheme_status(body.get("id")) is None:
                return self._send(dict(ok=False,reason="方案不存在"),404)
            # 操作人和角色从会话取(W01):原来不传 me,ctx 整个是请求体 —— 角色写在请求体里谁都能报
            return self._send(transit("fe-scheme",body.get("id"),body.get("to"),body,
                                      actor=登录人.get("name") or "?", me=登录人))
        if p=="/api/ops-triage":
            # 智能体站跑完一条,把研判结果寄存到后台。**数据的家在后台**,
            # 站上不复制一份库 —— 否则两边一定会漂。
            import ops as _ops
            try:
                tid=_ops.save_triage(body.get("task_id"), body.get("bp"), body.get("case"),
                                     body.get("text") or "", body.get("trajectory") or [],
                                     cost=body.get("cost"), latency_ms=body.get("latency_ms"),
                                     model=body.get("model"), usage=body.get("usage"),
                                     guard_blocked=body.get("guard_blocked"),
                                     guard_violations=body.get("guard_violations"),
                                     answer_turns=body.get("answer_turns") or 1,
                                     trace_id=body.get("trace_id"),
                                     # 这条是哪版提示词跑的(研判队列未做项第 5 项第一步,10-19)—— 原来这里没往下传,
                                     # 库里那一列从来是空的:换了提示词之后,新旧研判混在一起分不开
                                     prompt_ver=body.get("prompt_ver"),
                                     # 这条研判**最终有没有交付出去**(2026-10-26 补)。
                                     # ⚠️ 这个字段请求体里**一直都有**(`agentsite/app.py` 的
                                     # `_triage_one` 明确传了 `交付检查=r.get("交付检查")`),
                                     # 而这一跳**一个字都没读过** —— 和同一个函数上 `trace_id`
                                     # 那次(09-28)是同一个形状,这次更隐蔽:发送方传了,
                                     # 读调用方的人会以为它存下去了,**而两边都不报错**。
                                     # 后果:库里只有 `guard_blocked`(曾被打回过),
                                     # 于是分不开「被闸扣下」和「打回一次之后通过了」。
                                     delivery_check=body.get("交付检查"),
                                     # 被扣下的**草稿原文**(2026-10-26 用户拍「做一个草稿箱」)。
                                     # ⚠️ 和上面那个字段一样,请求体里**一直都有**
                                     # (`app.py` 传了 `未通过草稿=r.get("未通过草稿")`),
                                     # 而这一跳从来没读它 —— 这是同一条缝里漏下去的第二个字段。
                                     # 查缝的时候要把那一跳的**每一个字段**都对一遍,
                                     # 别只补被点名的那一个。
                                     withheld_draft=body.get("未通过草稿"))
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]),400)
            return self._send(dict(ok=True, triage_id=tid, row=_ops.get_triage(tid)))
        if p in ("/api/refund-retry","/api/refund-done","/api/refund-fail","/api/refund-approve"):
            # ⚠️ 局部名别用 _u / _b / _r:这个文件里 _u 是全局函数,一赋值整个 do_POST 都当它局部(10-15 栽过,身份闸全红)
            # 退款处理(用户 10-15 拍):**身份只从会话取**,请求体里的角色一概不看。只有财务能过(在 refund_write 里判)
            import refund_write as _rw
            退人 = _me(self)
            if not 退人: return self._send({"error":"请先登录","code":"NO_AUTH"},401)
            退体 = body or {}
            if p=="/api/refund-retry": 退果=_rw.重新发起(退体.get("deposit"), 退人, 退体.get("上次"), 退体.get("渠道") or "微信支付")
            elif p=="/api/refund-done": 退果=_rw.登记已退(退体.get("deposit"), 退人, 退体.get("退款流水号"), 退体.get("方式"), 退体.get("备注") or "")
            elif p=="/api/refund-approve": 退果=_rw.复核(退体.get("deposit"), 退人, 退体.get("意见") or "", 退体.get("结论") or "通过")
            else: 退果=_rw.登记仍失败(退体.get("deposit"), 退人, 退体.get("原因"))
            return self._send(退果, 200 if 退果.get("ok") else 400)
        if p=="/api/ops-resolve":
            # 值班同学销账。改判先进候选、总部运营审核、换考卷时并入评测集(10-19)—— 这是整套东西唯一的自我改进通路。
            # ⚠️ 2026-10-12 前这里不查登录、销账人读请求体里的 handler(默认「值班同学」)。
            # **身份只从登录态取**,请求体里的 handler 一律不读 —— 那是自称(用户拍「修」)
            import ops as _ops
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 销账要登录,署名用登录的人"), 401)
            try:
                return self._send(_ops.resolve(
                    body.get("triage_id"), body.get("decision"), u,
                    root_cause=body.get("root_cause"), action=body.get("action"),
                    note=body.get("note"), 来源="页面"))
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]),400)
        if p=="/api/time-log":
            # 人工计时登记的写:开始 / 结束 / 补填 / 作废。身份只从登录态取,只能动自己的记录(在 time_log 里判)
            import time_log as _tl
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 计时要登录,记在登录的人名下", code="NO_LOGIN"), 401)
            try:
                a = body.get("action")
                if a == "开始":
                    r = _tl.开始(u, body.get("task"), body.get("ref"))
                elif a == "结束":
                    r = _tl.结束(u, body.get("id"))
                elif a == "补填":
                    r = _tl.补填(u, body.get("task"), body.get("minutes"), body.get("date"), body.get("ref"), body.get("note"))
                elif a == "作废":
                    r = _tl.作废(u, body.get("id"), body.get("reason"))
                else:
                    return self._send(dict(error="action 只能是 开始 / 结束 / 补填 / 作废"), 400)
                return self._send(r, 200 if r.get("ok") else 400)
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]),400)
        if p=="/api/ops-escalation":
            # 升级的接单 / 退回(用户 10-17 拍)。身份只从登录态取;是不是接收岗位在 escalation 里判
            import escalation as _esc
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 接单 / 退回要登录,署名用登录的人"), 401)
            try:
                if body.get("action") == "接单":
                    r = _esc.接单(body.get("esc_id"), u)
                elif body.get("action") == "退回":
                    r = _esc.退回(body.get("esc_id"), u, body.get("note"))
                else:
                    return self._send(dict(error="action 只能是 接单 / 退回"), 400)
                return self._send(r, 200 if r.get("ok") else 400)
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]),400)
        if p in ("/api/triage-run-submit", "/api/triage-run-handoff"):
            # 提交研判 / 转人工 —— 身份只从登录态取(提交记下是谁点的,转人工记下是谁接手的)
            import triage_run as _tr
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 研判要登录,记下是谁点的"), 401)
            try:
                if p.endswith("submit"):
                    return self._send(_tr.提交(body.get("task_ids") or [], u))
                r = _tr.转人工(int(body.get("run_id") or 0), u)
                return self._send(r, 200 if r.get("ok") else 400)
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]), 400)
        if p=="/api/triage-run-worker":
            # 智能运维平台的执行线程用(同 /api/ops-triage:站上不留库,进度写回后台)
            # 内部口:入口身份闸只认本机令牌头(POST_内部口),不认 cookie —— 调它的是服务端线程
            import triage_run as _tr
            op = body.get("op")
            try:
                if op == "beat":    _tr.心跳(body.get("pid")); return self._send(dict(ok=True))
                if op == "recover": return self._send(dict(ok=True, n=_tr.收中断(原因=body.get("reason") or "执行线程重启 —— 上一个进程跑到一半的这一条没有结果")))
                if op == "claim":   return self._send(dict(ok=True, run=_tr.领一条()))
                if op == "stage":   _tr.标阶段(body.get("run_id"), body.get("stage")); return self._send(dict(ok=True))
                if op == "finish":  return self._send(dict(ok=True, n=_tr.收尾(body.get("run_id"), body.get("result"),
                                                   body.get("triage_id"), body.get("cost"), body.get("error"))))
                if op == "handed":  return self._send(dict(ok=True, ids=sorted(_tr.转人工的工单())))
                return self._send(dict(error=f"不认识的 op:{op}"), 400)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]), 400)
        if p=="/api/mcp-tool-save":
            # MCP 工具的三个开关(停用 / 超时 / 限流)。身份只从登录会话取;只有总部运营、要写理由 —— 判在 mcp_registry
            import mcp_registry as _mr
            u = _me(self)
            if not u:
                return self._send(dict(ok=False, reason="没登录 —— 改工具配置要登录,署名用登录的人"), 401)
            r = _mr.改工具(str(body.get("name") or ""), body.get("enabled", True), body.get("timeout"),
                          body.get("rate"), body.get("why"), u)
            log_op(u["name"], "mcp-tool", str(body.get("name") or "-"), "-", "save", bool(r.get("ok")),
                   "" if r.get("ok") else "MCP_CFG", (r.get("reason") or "")[:200], {})
            return self._send(r, 200 if r.get("ok") else 400)
        if p in ("/api/kb-rag-record","/api/kb-issue-type","/api/kb-issue-check","/api/kb-issue-assign","/api/kb-issue-status"):
            # 知识问题的写口(外部复审第 4 节 E)。身份只从登录会话取(请求体里自报的不认);
            # 提问题类型只认提问人本人或总部运营,指定维护人 / 改状态只认总部运营、都要理由 —— 判在 kb_issue 里
            import kb_issue as _ki
            u = _me(self)
            if not u:
                return self._send(dict(ok=False, reason="没登录 —— 要登录,署名用登录的人"), 401)
            if not isinstance(body, dict):
                return self._send(dict(ok=False, reason="请提交知识问题对象"), 400)
            rid = str(body.get("试跑id") or "").strip()
            if p=="/api/kb-rag-record":
                r = (_ki.记评分(rid, body.get("评分"), u) if body.get("op")=="评分"
                     else _ki.记检索(body.get("记录们") or [], u))
            elif p=="/api/kb-issue-check":
                # 说明不得出现在查询串，核对不经过写入口。
                r = _ki.核对上报(rid, body.get("类型"), body.get("说明"), u)
                return self._send(r, 200 if r.get("ok") else 403)
            elif p=="/api/kb-issue-type":
                仅新增 = body.get("仅新增", False)
                if not isinstance(仅新增, bool):
                    return self._send(dict(ok=False, reason="请核实提交方式"), 400)
                r = _ki.提类型(rid, str(body.get("类型") or ""), body.get("说明"), u, 仅新增=仅新增)
                if r.get("ok"):
                    r["试跑id"] = rid
            elif p=="/api/kb-issue-assign":
                r = _ki.指定维护人(rid, str(body.get("维护人工号") or ""), body.get("理由"), u)
            else:
                r = _ki.改状态(rid, str(body.get("到") or ""), body.get("理由"), u,
                              修订版本=body.get("修订版本"), 修订说明=body.get("修订说明"))
            if p!="/api/kb-rag-record":
                log_op(u["name"], "kb_issue", rid or "-", "-", p.rsplit("-",1)[-1], bool(r.get("ok")),
                       "" if r.get("ok") else "KB_ISSUE", (r.get("reason") or "")[:200], {})
            return self._send(r, 200 if r.get("ok") else 409 if r.get("conflict") else 400)
        if p=="/api/skill-save" or p=="/api/skill-status":
            # Skill 管理的两个写口。身份只从登录会话取(请求体里自报的不认);只有总部运营能改、要写理由、
            # 依赖没就绪的进不了试运行 / 已发布 —— 都在 skill_registry 里判,页面不另判一遍
            import skill_registry as _sr
            u = _me(self)
            if not u:
                return self._send(dict(ok=False, reason="没登录 —— 改技能配置要登录,署名用登录的人"), 401)
            if p=="/api/skill-save":
                r = _sr.保存配置(str(body.get("name") or ""), body.get("fields") or {}, u)
            else:
                r = _sr.改状态(str(body.get("name") or ""), str(body.get("to") or ""), body.get("why"), u)
            log_op(u["name"], "skill", str(body.get("name") or "-"), "-", p.rsplit("-",1)[-1], bool(r.get("ok")),
                   "" if r.get("ok") else "SKILL_CFG", (r.get("reason") or "")[:200], {})
            return self._send(r, 200 if r.get("ok") else 400)
        if p=="/api/report-template-save":
            # 报告模板的写口:身份只从登录会话取(请求体里自报的不认);只有总部运营能改、要写理由、
            # 清单外的指标名拒存、锁定必选项取消不了 —— 都在 report_template.保存 里判,页面不另判一遍
            import report_template as _rtp
            u = _me(self)
            if not u:
                return self._send(dict(ok=False, reason="没登录 —— 改报告模板要登录,署名用登录的人"), 401)
            r = _rtp.保存(str(body.get("name") or ""), body.get("payload") or {}, body.get("why"), u, db=backend.DB)
            return self._send(r, 200 if r.get("ok") else (403 if r.get("code") == "FORBIDDEN" else 400))
        if p=="/api/report-template-copy":
            # 把某一版另存成新草稿(用户 10-23 拍:撤下的试运行不重试,另存新版本)。身份只从会话取
            import report_template as _rtp
            u = _me(self)
            if not u:
                return self._send(dict(ok=False, reason="没登录 —— 复制报告模板要登录,署名用登录的人"), 401)
            r = _rtp.复制为草稿(str(body.get("name") or ""), body.get("version"), body.get("why"), u, db=backend.DB)
            return self._send(r, 200 if r.get("ok") else (403 if r.get("code") == "FORBIDDEN" else 400))
        if p=="/api/report-template-status":
            # 报告模板一版的状态(用户 10-23 选「草稿 → 试运行 → 发布」):身份只从登录会话取;
            # 只有总部运营、要写理由、不许跳、试点门店必须是真门店 —— 都在 report_template.改状态 里判
            import report_template as _rtp
            u = _me(self)
            if not u:
                return self._send(dict(ok=False, reason="没登录 —— 改报告模板状态要登录,署名用登录的人"), 401)
            r = _rtp.改状态(str(body.get("name") or ""), body.get("version"), str(body.get("to") or ""), body.get("why"), u,
                          试点门店=body.get("shops") or [], db=backend.DB)
            return self._send(r, 200 if r.get("ok") else (403 if r.get("code") == "FORBIDDEN" else 400))
        if p=="/api/triage-config":
            # 研判设置:总部运营存草稿 / 试运行。**发布和退回不在这里** —— 只有开发能做(tools/triage_config.py)
            import triage_config as _tc
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 改设置要登录,署名用登录的人"), 401)
            try:
                if body.get("action") == "草拟":
                    r = _tc.草拟(body.get("payload") or {}, u, body.get("note"))
                elif body.get("action") == "试运行":
                    r = _tc.试运行(int(body.get("id") or 0), u)
                else:
                    return self._send(dict(error="action 只能是 草拟 / 试运行 —— 发布和退回只有开发能做"), 400)
                return self._send(r, 200 if r.get("ok") else 400)
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]), 400)
        if p=="/api/ops-reopen":
            # 重开 / 开更正工单(用户 10-19 拍:复核那一岗或总部运营;已办结的不重开、开更正工单)。身份只从登录态取
            import ops as _ops
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 重开要登录,署名用登录的人"), 401)
            try:
                if body.get("action") == "重开":
                    r = _ops.重开(body.get("triage_id"), u, body.get("reason"))
                elif body.get("action") == "更正":
                    r = _ops.开更正工单(body.get("triage_id"), u, body.get("reason"))
                else:
                    return self._send(dict(error="action 只能是 重开 / 更正"), 400)
                return self._send(r, 200 if r.get("ok") else 400)
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]), 400)
        if p=="/api/ops-relabel-review":
            # 改判审核(用户 10-19 拍:总部运营审,不能是改判人自己)。身份只从登录态取
            import relabel as _rl
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 审核要登录,署名用登录的人"), 401)
            try:
                if body.get("action") not in ("采用", "驳回"):
                    return self._send(dict(error="action 只能是 采用 / 驳回"), 400)
                r = _rl.审核(body.get("triage_id"), u, body.get("action") == "采用", body.get("note"))
                return self._send(r, 200 if r.get("ok") else 400)
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]), 400)
        if p=="/api/ops-wait":
            # 标 / 取消「在等顾客」(用户 10-13 拍:不停表,超时率另报剔除它的数)。身份只从登录态取
            import ops as _ops
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 标在等顾客要登录,署名用登录的人"), 401)
            try:
                return self._send(_ops.标等顾客(body.get("task_id"), body.get("reason"), u,
                                               取消=bool(body.get("clear")), 来源="页面"))
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]),400)
        if p=="/api/ops-close":
            # 已办结:凭回执单号(用户 10-13 拍「按类型各认一种系统单号」)。身份同销账,只从登录态取
            import ops as _ops
            u = _me(self)
            if not u:
                return self._send(dict(error="没登录 —— 办结要登录,署名用登录的人"), 401)
            try:
                return self._send(_ops.办结(body.get("triage_id"), body.get("receipt"), u, 来源="页面"))
            except PermissionError as e:
                return self._send(dict(error=str(e)[:200]), 403)
            except Exception as e:
                return self._send(dict(error=f"{type(e).__name__}: {e}"[:200]),400)
        if p=="/api/fit":
            # 着装人一起传 —— 尺码按顾问在方案页点选的那个人出(复审第 4 节 B);不在这位客户名下的 kb_fit 会拒
            return self._send(backend.kb_fit(body.get("customer"),body.get("pattern"),
                                             wearer=body.get("wearer") or None))
        if p=="/api/scheme-lead":
            import scheme as _sc
            return self._send(_sc.lead(body.get("xz"),body.get("mt"),body.get("kf"),
                                       body.get("pt"),body.get("size"),
                                       body.get("scope") or "局部",
                                       int(body.get("workers") or 2),
                                       body.get("need_date")))
        if p=="/api/scheme-cost":
            import scheme as _sc
            return self._send(_sc.estimate(body.get("xz"),body.get("mt"),body.get("kf"),
                                           body.get("pt"),body.get("size")))
        if p=="/api/chat":
            sys.path.insert(0, os.path.join(HERE,"..","agent"))
            import chat as _chat
            q=(body.get("q") or "").strip()
            if not q: return self._send(dict(error="问题是空的"),400)
            # 历史带上工具调用和结果(附录 A-238);裁剪交给 chat._trim_history —— 按条数硬切会把
            # 工具调用和它的结果切开,API 会拒。这里只限总量,防有人塞一大包进来。
            hist=[(m["role"],m["content"]) for m in (body.get("history") or [])
                  if m.get("role") in ("user","assistant") and isinstance(m.get("content"),(str,list))][-40:]
            try: return self._send(_chat.ask(q, hist))
            except Exception as e: return self._send(dict(error=str(e)[:300]),500)
        if p=="/api/login":
            tok, r = auth.login(body.get("login_name"), body.get("password"))
            if not tok:
                # **登录失败不写日志正文**(别把口令或工号猜测留在台账里),只记一条计数
                return self._send(dict(ok=False, reason=r), 401)
            log_op(r["name"], "staff", r["no"], "—", "已登录", True, "LOGIN",
                   f"{r['name']}({r['role']} · {r['shop']})登录", {})
            # HttpOnly:JS 读不到这个 cookie,XSS 也偷不走
            self.send_response(200)
            self.send_header("content-type", "application/json; charset=utf-8")
            self.send_header("set-cookie",
                             f"lx_token={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={12*3600}")
            data = _j.dumps(dict(ok=True, **r), ensure_ascii=False).encode()
            self.send_header("content-length", str(len(data))); self.end_headers()
            self.wfile.write(data); return
        if p=="/api/logout":
            ck = self.headers.get("cookie") or ""
            for part in ck.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "lx_token": auth.logout(v)
            self.send_response(200)
            self.send_header("content-type", "application/json; charset=utf-8")
            self.send_header("set-cookie", "lx_token=; Path=/; HttpOnly; Max-Age=0")
            data = b'{"ok":true}'
            self.send_header("content-length", str(len(data))); self.end_headers()
            self.wfile.write(data); return
        if p=="/api/combo-resolve":
            return self._send(resolve_combo(body, 登录人["name"], 登录人.get("role")))
        if p=="/api/task-assign": return self._send(assign_task(body, _me(self)))
        # 从预警那一行派单(复审第 4 节 D):身份只认会话;超期日期 / 档位由服务端现算,请求体里的不收
        if p=="/api/alert-dispatch":
            import alert_dispatch as _ad
            return self._send(_ad.派(body, _me(self)))
        if p=="/api/task-finish": return self._send(finish_task(body, _me(self)))
        if p=="/api/task-dispatch": return self._send(dispatch(body, _me(self)))
        if p=="/api/task-reassign": return self._send(reassign(body, _me(self)))
        if p=="/api/task-file":
            # 单独补传附件(派单后想起来还有张图)。只有**看得见这条任务的人**能传:
            # 派给他的顾问,或者本店店长。
            _u3 = _me(self)
            if not _u3: return self._send(dict(ok=False, reason="请先登录"), 401)
            import files as _f
            _t3 = rows("SELECT * FROM schedule WHERE id=?", body.get("id") or "")
            if not _t3: return self._send(dict(ok=False, reason="没有这条任务"))
            _t3 = _t3[0]
            _mine = _t3.get("assignee_no") == _u3["no"]
            _boss = (_u3.get("role") in MANAGER_ROLES and
                     (_u3["role"] == "总部运营" or _t3.get("shop") == _u3.get("shop")))
            if not (_mine or _boss):
                return self._send(dict(ok=False, reason="这条任务不归你"), 403)
            ok4, why4 = _f.save(_t3["id"], body.get("kind") or "派单",
                                body.get("name"), body.get("data"), _u3["name"])
            return self._send(dict(ok=ok4, reason=why4))
        if p=="/api/book":
            # **唯一一个不要登录的写接口。** 客户没有员工账号,
            # 要求他登录等于要求他先注册,人不会为了约个量体去注册。
            # 敞开的代价由 booking.book() 自己的三道闸兜(格式/频次/派给谁不由请求决定)。
            import booking as _bk
            return self._send(_bk.book(body))
        if p=="/api/freight-save":
            return self._send(save_freight(body, 登录人["name"], 登录人.get("role")))
        if p=="/api/customer-create":
            return self._send(create_customer(body, 登录人["name"], 登录人.get("role")))
        if p.startswith("/api/customer-update/"):
            return self._send(update_customer(p.split("/api/customer-update/")[1],body,
                                              登录人["name"], role=登录人.get("role")))
        if p=="/api/approval-apply":
            return self._send(apply_approval(body.get("kind"),body.get("target"),
                body.get("payload") or {},body.get("note"),登录人["name"],role=登录人.get("role")))
        if p=="/api/approval-decide":
            # 批注必填(和智能体那条路一样):同意不写理由,出事之后没人说得清当时看了什么
            if len((body.get("note") or "").strip())<4:
                return self._send(dict(ok=False,code="NEED_NOTE",reason="批注必填,至少 4 个字"))
            return self._send(decide_approval(body.get("id"),body.get("to"),body.get("note"),
                                              actor=登录人["name"],role=登录人.get("role"),me=登录人))
        if p=="/api/import":
            return self._send(import_customers(body.get("text"),登录人["name"],role=登录人.get("role"),
                                               dry=bool(body.get("dry",True))))
        if p=="/api/piece-ratio":
            # 改一片的用料占比:只版师、why 必填、同版型没核过的片按比例归一 —— 规则全在 api.set_piece_ratio,
            # 身份从会话塞进工具层的上下文(它不收身份参数,和聊天里那条写工具同一个函数)
            with backend.as_user(登录人):
                r = backend.set_piece_ratio(body.get("pattern"), body.get("piece"), body.get("ratio"), body.get("why") or "")
            if "error" in r:
                log_op(登录人.get("name") or "?", "pattern_piece", f"{body.get('pattern')}·{body.get('piece')}", "改占比", "拒绝",
                       False, "REJECT", r["error"][:120], {"role": 登录人.get("role")})
                return self._send(dict(ok=False, code="REJECT", reason=r["error"]))
            log_op(登录人.get("name") or "?", "pattern_piece", f"{body.get('pattern')}·{body.get('piece')}", str(r.get("改前")),
                   str(r.get("改后")), True, "RATIO", (body.get("why") or "")[:120], {"role": 登录人.get("role")})
            return self._send(dict(r, ok=True, code="RATIO", reason=f"已改:{r.get('折合米数')}(同版型没核过的片已重新归一)"))
        if p in ("/api/tag-save", "/api/customer-tags", "/api/level-save", "/api/merge-manual"):
            import tag_level_write as _tl
            fn = {"/api/tag-save": _tl.save_tag, "/api/customer-tags": _tl.bind_tags,
                  "/api/level-save": _tl.save_level, "/api/merge-manual": _tl.manual_merge}[p]
            return self._send(fn(body, 登录人))
        if p=="/api/customer-link":
            import customer_link as _cl
            return self._send(_cl.发(body, 登录人))
        if p=="/api/c/look":
            import customer_link as _cl
            return self._send(_cl.看(str(body.get("token") or "")))
        if p=="/api/c/use":
            import customer_link as _cl
            return self._send(_cl.用(str(body.get("token") or ""), body))
        if p=="/api/staff-perm":
            return self._send(save_staff_perm(body, 登录人))
        if p=="/api/change-password":
            # 自己给自己改(W19)。旧口令要对;身份只从会话取;改完别的会话下线、当前这枚保留(auth.change_password)
            _tok = ""
            for part in (self.headers.get("cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "lx_token": _tok = v
            ok, 说 = auth.change_password(_tok, body.get("old"), body.get("new"))
            log_op(登录人["name"], "staff", 登录人["no"], "—", "改密", bool(ok), "PWD_CHANGED" if ok else "PWD_REJECT", 说, {})
            return self._send(dict(ok=bool(ok), code="PWD_CHANGED" if ok else "PWD_REJECT", reason=说), 200 if ok else 400)
        if p=="/api/staff-reset-pwd":
            return self._send(reset_staff_pwd(body.get("no"), 登录人))
        if p=="/api/appt-edit":
            return self._send(edit_appointment(body, 登录人))
        if p=="/api/targeted-ops":
            import targeted_ops as _to
            return self._send(_to.发起(body, 登录人))
        if p=="/api/appt-create":
            return self._send(create_appointment(body, 登录人["name"], 登录人.get("role"), me=登录人))
        if p=="/api/followup-create":
            return self._send(create_followup(body, 登录人["name"]))
        if p=="/api/factory-rollback": return self._send(factory_rollback(body, _me(self)))
        if p=="/api/workshop-report": return self._send(工坊报工(body, _me(self)))
        if p=="/api/delay-told":       return self._send(delay_told(body, _me(self)))
        if p=="/api/download-create":
            return self._send(create_download(body.get("kind"),body.get("filters"),登录人["name"]))
        if p=="/api/shop-save":
            return self._send(save_shop(body, 登录人))
        # 店名整库改名(11-14 夜拍板第五十八条):先预览、再带着预览合计真改、能撤销;只总部(闸在 shop_rename 里)
        if p in ("/api/shop-rename-preview", "/api/shop-rename", "/api/shop-rename-undo"):
            import shop_rename as _SR
            f = {"/api/shop-rename-preview": _SR.预览, "/api/shop-rename": _SR.改名, "/api/shop-rename-undo": _SR.撤销}[p]
            return self._send(f(body, 登录人))
        if p=="/api/product-save":
            return self._send(save_product(body,登录人["name"],role=登录人.get("role")))
        if p=="/api/block-save": return self._send(save_block(body,登录人["name"]))
        # 角色只从会话取(W01):这三处原来读请求体里的 role —— 浏览器说自己是店长就是店长
        if p=="/api/template-save": return self._send(save_template(body,登录人["name"],role=登录人.get("role")))
        if p=="/api/template-del": return self._send(del_template(body,登录人["name"],role=登录人.get("role")))
        if p=="/api/mitem-save": return self._send(save_measure_item(body,登录人["name"],role=登录人.get("role")))
        if p=="/api/syscode-save":
            return self._send(save_syscode(body,登录人["name"],role=登录人.get("role")))
        if p=="/api/content-save": return self._send(save_content(body, 登录人))
        if p=="/api/activity-save": return self._send(save_activity(body, 登录人))
        if p=="/api/activity-cost-add": return self._send(add_activity_cost(body, 登录人))
        if p=="/api/page-save": return self._send(save_page(body, 登录人))
        if p=="/api/category-save": return self._send(save_category(body, 登录人))
        if p=="/api/toggle":
            # 表 / 键只认 TOGGLE_ALLOW 那四对(在 toggle 里判);列不收请求体的,固定 status
            return self._send(toggle(body.get("table"),body.get("key"),body.get("val"),actor=登录人["name"],role=登录人.get("role")))
        if p=="/api/transfer":
            ids=body.get("ids") or []; adv=body.get("advisor"); role=登录人.get("role")
            if role not in ("店长","总部运营"):
                log_op(登录人["name"],"customer","|".join(ids[:3]),"—","转移",False,"WRONG_ROLE",
                       f"客户转移须由店长及以上操作,当前角色:{role}",{})
                return self._send(dict(ok=False,code="WRONG_ROLE",
                    reason=f"客户转移须由店长及以上操作,当前角色:{role}"))
            with _conn() as c:
                _adv_no = 顾问工号(adv)
                # 整户转(10-26):同一账户下的档案一起走。顺手修:预约原来写的是显示串 adv,不是工号
                import account_owner as _AO
                ids = _AO.改导购(c, ids, _adv_no)
            log_op(登录人["name"],"customer","|".join(ids[:5]),"—","转移",True,"TRANSFER",
                   f"{len(ids)} 人转至 {adv};同店转移已迁移未完成预约。{body.get('note','')}",{})
            return self._send(dict(ok=True,code="TRANSFER",
                reason=f"{len(ids)} 位客户已转至 {adv},未完成预约同步迁移"))
        if p=="/api/task-note":
            tid=body.get("id"); nt=body.get("note") or ""
            # 11-24:任务(差评 / 财务 / 合并确认 / 判责)是后台的活,版师 / 工匠没有这一页也不该能改备注;其余角色照旧(原来谁登录都能改)
            if 登录人.get("role") in ("版师","工匠"):
                log_op(登录人["name"],"task",tid,"—","备注",False,"WRONG_ROLE",f"{登录人.get('role')} 不改任务备注",{})
                return self._send(dict(ok=False,code="WRONG_ROLE",reason="版师 / 工匠不处理后台任务,备注改不了"),403)
            with _conn() as c:
                c.execute("UPDATE task SET summary=? WHERE id=?",(nt,tid))
            log_op(登录人["name"],"task",tid,"—","备注",True,"NOTE",nt[:80],{})
            return self._send(dict(ok=True,code="NOTE",reason="备注已保存"))
        if p=="/api/task-close":
            return self._send(close_task(body.get("id"),body.get("result"),body.get("note"),登录人["name"]))
        if p=="/api/merge":
            # 身份只从登录态取(10-14);没登录的 11-12 起在入口身份闸就 401 了,走不到这里
            return self._send(merge_transit(body.get("id"),body.get("to"),
                                            body.get("note"),me=登录人))
        if p=="/api/customer-unmerge":
            return self._send(customer_unmerge(body.get("id"),body.get("note"),me=登录人))
        if p=="/api/lifecycle-adjust":
            return self._send(adjust_lifecycle(body.get("id"),body.get("to"),body.get("reason"),登录人["name"],me=登录人))
        # /api/draft/ 与 /api/draft-status/(第一代草稿卡)11-24 删了:研判只走 8770 研判队列那一套
        self._send({"error":"not found"},404)

# ── 总兜底接在类外面(11-25):**不改 do_GET / do_POST 的定义**,十来条检查(authgate / read_route_registry / page_smoke /
# write_smoke / fetch_route / boundary_audit …)是拿 ast 读 `def do_GET` / `def do_POST` 的函数体抽路由、抽可达函数的 ——
# 改名它们就全瞎(11-25 重放时 9 个脚本一起红,就是这个)。真处理函数原样留在类里,这里只把名字换成包了一层的版本;
# delivery_check_col_check 那类假 handler 调 `server.H.do_POST(h)` 照样走到路由。
H._GET真, H._POST真 = H.do_GET, H.do_POST
H.do_GET = lambda self: _兜底(self, H._GET真)
H.do_POST = lambda self: _兜底(self, H._POST真)


if __name__=="__main__":
    port=int(os.environ.get("PORT","8760"))
    print(f"澜绣云裳管理后台 → http://127.0.0.1:{port}")
    _转写工人()          # 起转写工人,并把上次没转完的重新排上
    HTTPServer(("127.0.0.1",port),H).serve_forever()
