#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""写接口冒烟 —— **每个 POST 能走到的写函数,都拿真参数真跑一遍,并确认库里真的变了。**

## 为什么要有这个

2026-09-17 补了只读入口的冒烟(`page_smoke_check.py`),起因是六个读接口
坏在库里而 99 步门禁一项没红。那次补的是**读的那一半**,
写的那一半一直欠着:44 个 POST 路径,真正被往返验证过的只有 5 条。

而写接口坏起来比读接口更隐蔽:读接口坏了,页面当场空白;
**写接口坏了,按钮照样变绿,数据没进去** —— 要等下一个人来查账才发现。

> 这一天里同一个形状撞了四次:
> 飞书画板「接口返回成功但箭头没画出来」、
> `get_order` 「字段挂上了但 return 重新拼了个 dict」、
> 咬合「红了但红的不是那一条」、
> 售后规则「表里没有商品字段,于是零违规打绿勾」。
> **「我写了」和「它生效了」是两个独立的事实,而失败的那一半通常不出声。**

## 判据比只读那边多一条:**得真的写进去**

对每个写入口:

  1. 不抛异常
  2. 返回的不是 `{"error": ...}`
  3. **调用前后,库里那张表真的变了** ← 只读冒烟没有这一条

第 3 条是这套检查的全部价值。只验前两条的话,一个「什么都没做但返回 ok」的
写接口会稳稳地通过 —— 而那正是最该抓的一类。

## 在**副本**上跑,不碰共享库

写冒烟跑一次脏一次,而脏了之后别的检查会红,红的原因却和真问题无关。
所以每次把 `lanxiu.db` 拷到 `$TMPDIR`,把 `server.DB` / `api.DB` 指过去,
跑完删掉。**主库一个字节都不动** —— 这也让它在有别的会话正在重建数据时仍然能跑。

## 用例表是手写的,所以它自己要被查

第一条检查是「**`do_POST` 能走到的写函数,要么在用例表里,要么在豁免表里**」。
这是**黑名单**:新加一个写接口而忘了加用例,这里立刻红,
而不是悄悄少验一个入口 —— 少验一个和全部通过在输出上长得一模一样。
"""
import ast
import os
import shutil
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys_db
if HERE not in _sys_db.path: _sys_db.path.append(HERE)
from dbpath import 路径 as _库路径   # 11-29 库路径单源第 29 批:源库走 backend/dbpath(不设 LANXIU_DB 时仍是真库)
sys.path.insert(0, HERE)

FAIL = []
DONE = []

# 还没有冒烟用例的写接口数。**只许降不许涨** —— 补一个改一次这个数。
# 定在当前值而不是 0:一次补 17 个不现实,而「等补完再进门禁」的下场是永远补不完。
欠账上限 = 0    # 11-15 夜补到底:系统编码 / 测量项 / 审批驳回 / 模版新建 / 模版删除 / 页面区块 / 新建商品 / 通用流转八条 + 草稿状态改豁免(写文件不写库),9 → 0。**以后新加写口必须自带冒烟用例**


def ck(name, ok, n, msg=""):
    DONE.append(name)
    print(f"  {'✅' if ok else '❌'} {name}(验了 {n} 个){'  ' + msg if msg else ''}")
    if not ok:
        FAIL.append(name)
    if n == 0:
        print("     ⚠️ 样本量 0 —— **这不叫通过,这叫没扫到东西**")
        FAIL.append(name + "(样本量 0)")


def 可达的写函数():
    """从 `do_POST` 的函数体里,现推它能调到哪些模块级函数。

    **不手写清单** —— 手写的会漂:加一个写接口而忘了往清单里加,
    这道检查就少验一个,且照样全绿。
    """
    src = open(os.path.join(HERE, "server.py"), encoding="utf-8").read()
    t = ast.parse(src)
    顶层 = {n.name for n in t.body if isinstance(n, ast.FunctionDef)}
    post = next((n for n in ast.walk(t)
                 if isinstance(n, ast.FunctionDef) and n.name == "do_POST"), None)
    if post is None:
        raise RuntimeError("server.py 里找不到 do_POST —— 这道检查已经失明")
    调 = set()
    for n in ast.walk(post):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            调.add(n.func.id)
    return 调 & 顶层


# ── 豁免:`do_POST` 走得到,但不该进写冒烟的 ──────────────────────────
# 每条都要写清为什么。**「先不测」不算理由** —— 那是欠账,该写进 intent。
豁免 = {
    # 2026-09-26:`server.py` 里 33 处 `sqlite3.connect(DB)` 换成了 `_conn()` ——
    # 它连库并注册 `wnow()` / `wtoday()` 两个**世界时钟**的 SQL 函数
    # (原来 16 处把 `datetime('now','localtime')` 写在 SQL 字符串里,那是机器时钟)。
    # **它自己一个字都不写库**,只是返回连接;被这道检查算进来是因为
    # 判据找的是「do_POST 可达的顶层函数」,而它现在确实可达。
    "_conn": "连库并注册世界时钟的 SQL 函数,自己不写库(纯工厂)",
    "_actor_of": "取当前操作人,纯读",
    "_me": "取当前登录者,纯读",
    "_role_of": "取角色,纯读",
    "_now": "取当前时间,纯函数",
    "_wnow": "只读世界时钟日期时间，接待写入与权限另由 tests/store/test_journey.py、test_bridge.py 实测",
    "_wtoday": "取世界的今天,纯函数,不写库;排班写口 /api/roster/draft、/publish 调的是 roster_write(模块属性,不算顶层函数),在库副本上由 roster_write_check 真写真发布",
    "_u": "URL / 参数解析,纯函数",
    "_eval": "评测入口,要调模型、要花钱 —— 门禁不跑花钱的东西",
    "_truths": "读真值表,纯读",
    "rows": "通用查询,纯读",
    "顾问工号": "按显示串反查工号,纯读",
    "resolve_combo": "相容矩阵试算,**不写库**(实测:调用前后 0 行变化)",
    "create_download": "11-24 起不再建导出任务:直接回 DEMO_RETIRED 并往 op_log 记一条拒绝(演示期假流程退役,下载中心只读)",
    "scheme_status": "方案状态流转,**待补**(等数据重建落地)",
    "merge_transit": "客户合并,**待补** —— 合并用例是 truth 夹具,冒烟会动到它们",
    # gen_draft / set_draft_status(第一代草稿卡,写 backend/drafts.json 文件)11-24 连路由一起删了,不再是可达的写函数
}


def 跑一个(名, 调用, 看表):
    """调一次写函数,返回 (出错原因 or None, 库里变了几行)。"""
    import server
    前 = 计数(看表)
    try:
        r = 调用(server)
    except Exception as e:
        return f"抛异常 {type(e).__name__}: {e}", 0
    if isinstance(r, dict) and r.get("error"):
        return f"返回 error:{str(r['error'])[:60]}", 0
    # **「接口说它什么都没做」和「接口该做却没做」要分开报。**
    # 前者是用例失效(给的值不会造成变化),后者才是接口坏了 ——
    # 而它们在「行数没变」这一个信号上长得一模一样。
    if isinstance(r, dict) and r.get("code") in ("NOCHANGE", "NO_CHANGE"):
        return ("**用例失效**:接口明说「没有字段发生变化」,"
                "说明这个用例给的值已经不会造成写入了 —— 坏的是用例,不是接口"), 0
    # ⚠️ 11-15 夜补:**返回「拒绝」也算没写成。** 原来只认 `error`,而多数写口拒绝时回的是
    # `ok=False + code`,并且**拒绝也留痕**(往 op_log 记一条 allowed=0)——
    # 于是一条看 op_log 的用例(审批驳回 / 延期已通知 / 操作日志类),**被拒了照样「行数多了一行」、照样绿**。
    # > 一个「真的写进去了」和一个「被拒了、只留了一行拒绝痕迹」,在 op_log 的行数上长得一模一样。
    if isinstance(r, dict) and r.get("ok") is False:
        return f"返回拒绝 {r.get('code')}:{str(r.get('reason') or '')[:80]}", 0
    后 = 计数(看表)
    return None, 后 - 前


def 计数(表):
    c = sqlite3.connect(副本)
    try:
        return c.execute(f"SELECT count(*) FROM {表}").fetchone()[0]
    finally:
        c.close()


def 取(sql, *a):
    c = sqlite3.connect(副本)
    c.row_factory = sqlite3.Row
    try:
        r = c.execute(sql, a).fetchone()
        return dict(r) if r else None
    finally:
        c.close()


def 取多(sql, *a):
    c = sqlite3.connect(副本)
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute(sql, a).fetchall()]
    finally:
        c.close()


副本 = None


def 用例表():
    """(写函数名, 怎么调, 该往哪张表写)。参数**从副本里现取**,不写死 id ——
    写死的 id 会被一次合理的数据变更打断,而打断时这里只会说「参数不存在」。"""
    客 = 取("SELECT id,name,phone FROM customer WHERE archived IS NULL OR archived=0 LIMIT 1")
    员 = 取("SELECT no FROM staff WHERE role='顾问' LIMIT 1")
    单 = 取("SELECT id,customer_id FROM ordr LIMIT 1")
    任 = 取("SELECT id FROM task WHERE status<>'已完成' LIMIT 1") if 有表("task") else None

    # 工厂回传那两个(业务 09-23):回退只有店长能点、延期通知要顾问点「已通知」。
    # **参数现取**:一张有在途 / 到店包裹的已发货定制单、它所在门店的店长;取不到就不造这两条用例。
    回 = 取("""SELECT o.id, o.shop FROM ordr o JOIN pkg p ON p.order_id=o.id
               WHERE o.kind='定制品订单' AND o.status='已发货' AND p.void_at IS NULL LIMIT 1""") \
        if 有表("pkg") else None
    延 = 取("SELECT id FROM factory_delay WHERE told_at IS NULL LIMIT 1") if 有表("factory_delay") else None

    出 = []
    # 自有工坊报工(2026-09-25):**它推订单状态,是写。**
    # 判据看 factory_msg 多没多一条 —— 报工成功必然落一条回传。
    工坊 = 取("""SELECT o.id, o.shop FROM ordr o
                 JOIN factory_msg f ON f.order_id=o.id AND f.event='接单'
                                   AND f.result='收下' AND f.factory='自有工坊'
                 WHERE o.kind='定制品订单' AND o.status='生产中' LIMIT 1""")
    if 工坊:
        坊店长 = 取("SELECT no,name,role,shop FROM staff WHERE role='店长' AND status='启用' "
                    "AND shop=? LIMIT 1", 工坊["shop"])
        if 坊店长:
            出.append(("工坊报工",
                       lambda s, _o=工坊, _m=dict(坊店长): s.工坊报工(
                           {"order_id": _o["id"], "event": "完工"}, _m),
                       "factory_msg"))
    if 回:
        店长 = 取("SELECT no,name,role,shop FROM staff WHERE role='店长' AND status='启用' AND shop=? LIMIT 1",
                 回["shop"])
        if 店长:
            出.append(("factory_rollback",
                       lambda s, _o=回, _m=dict(店长): s.factory_rollback(
                           {"order_id": _o["id"], "cause": "发错件", "note": "冒烟:发来的不是这一单的衣服"},
                           _m),
                       "order_rollback"))
    if 延:
        顾问 = 取("""SELECT s.no,s.name,s.role,s.shop FROM staff s JOIN ordr o ON o.shop=s.shop
                     JOIN factory_delay d ON d.order_id=o.id
                     WHERE d.id=? AND s.role='顾问' AND s.status='启用' LIMIT 1""", 延["id"])
        if 顾问:
            出.append(("delay_told",
                       lambda s, _d=延, _m=dict(顾问): s.delay_told({"delay_id": _d["id"]}, _m),
                       # 「已通知」是**改**已有那条(told_at),不是加一行 —— 这里看它往操作日志里记没记
                       "op_log"))
    # 运费表(2026-10-12):save_freight(d, actor, role) —— 往 freight_zone 加一个区。
    #
    # ⚠️ **用「加」不用「改」。** 第一版写的是改一个区的运费,检查当场红:
    # 「返回成功,但 `freight_zone` 一行没多」—— 而那条判据是对的,
    # 它数的是**行数变没变**,而「改」在实现上是删+插,行数不动。
    # > 一个「真的写进去了」和一个「返回了 ok」,在返回值上长得一模一样 ——
    # > 所以这个检查只认行数,而用例要配合它:**加一行,才看得见。**
    #
    # ⚠️ 省份用一个**库里不存在的名字**,不用真实省份:
    # 用真实省份(比如广东)会在副本里改掉那 500 位客户的运费档,
    # 而后面别的用例可能正好读到它 —— **副本里的连带影响也是影响**。
    if 有表("freight_zone"):
        出.append(("save_freight",
                   lambda s: s.save_freight(
                       {"action": "加", "zone": "冒烟区" + str(id(s))[-5:],
                        "provinces": "冒烟省", "fee": 33, "sort": 60,
                        "is_fallback": False},
                       "冒烟", "总部运营"),
                   "freight_zone"))

    if 客:
        # create_followup(d, actor) —— d 里要 customer_id + content
        出.append(("create_followup",
                   lambda s: s.create_followup(
                       {"customer_id": 客["id"], "content": "冒烟:回访一次",
                        "channel": "电话",
                        "advisor": 员["no"] if 员 else None},
                       员["no"] if 员 else "魏欣新"),
                   "followup"))
        # adjust_lifecycle(cid, to, reason, actor) —— 写 customer 并记 oplog
        出.append(("adjust_lifecycle",
                   lambda s: s.adjust_lifecycle(客["id"], "活跃", "冒烟调整",
                                                员["no"] if 员 else "魏欣新"),
                   "op_log"))
        # update_customer(cid, d, actor, role)
        出.append(("update_customer",
                   # ⚠️ 用 `addr`,**不要用 `remark`** —— update_customer 根本不处理 remark,
                   # 传它会走到「没有字段发生变化」那条路,返回 ok 但什么都不写。
                   # 第一版就是这么写的,于是检查报「返回成功但库里没变」——
                   # 说得没错,但**坏的是用例不是接口**。
                   lambda s: s.update_customer(
                       客["id"], {"addr": "冒烟地址 " + str(id(s))[-6:]},
                       员["no"] if 员 else "魏欣新", "总部运营"),
                   "op_log"))
    # ── 2026-09-19 补的五条 ──────────────────────────────────────
    # 挑的是**真会改业务状态**的那几个:审批、任务、预约、建档、开关。
    # 都**带够前置条件**:角色不对、原因没填、状态不对都会被正当拒绝,
    # 而那种拒绝会被这道检查读成「接口坏了」—— 那是用例的错,不是接口的错。
    import datetime
    今 = datetime.datetime.now()

    # apply_approval(kind, target, payload, note, actor, role)
    # ⚠️ role 必须是店长及以上,note 必须非空 —— 两个都是接口明写的前置
    if 客:
        出.append(("apply_approval",
                   lambda s: s.apply_approval(
                       "等级调整", 客["id"], {"to": "金卡"}, "冒烟:测试审批发起",
                       员["no"] if 员 else "魏欣新", "店长"),
                   "approval"))

    # create_customer(d, actor, _role) —— 手机号必须唯一,所以现造一个没人用的
    未用手机 = _没被占用的手机号()
    if 未用手机:
        出.append(("create_customer",
                   lambda s: s.create_customer(
                       {"name": "冒烟客户" + 今.strftime("%H%M%S"),
                        "phone": 未用手机, "shop": (客 or {}).get("shop")},
                       员["no"] if 员 else "魏欣新", "店长"),
                   "customer"))

    # import_customers(text, actor, role, dry) —— 真导入(dry=False)一行「疑似重复」:
    # 它不建客户,而是往 task 进一条「客户合并确认」。**这条路径 11-14 夜之前一直是坏的**:
    # INSERT 按位置给了 6 个值,而 task 有 7 列 —— 导入只要碰上疑似重复就整批报错,
    # 门禁只跑过试算(dry=True 不走这段),所以一直没人发现。
    def _导入(s):
        r = s.rows("SELECT name, phone, shop FROM customer WHERE archived=0 AND length(phone)=11 "
                   "AND shop LIKE 'SH%' ORDER BY id LIMIT 1")[0]
        尾 = r["phone"][-4:]
        for 中 in range(1000, 10000):
            ph = r["phone"][:3] + str(中) + 尾
            if not s.rows("SELECT 1 FROM customer WHERE phone=?", ph): break
        return s.import_customers(f"姓名,手机号,归属店铺,销售顾问\n{r['name']},{ph},{r['shop']},",
                                  员["no"] if 员 else "魏欣新", role="店长", dry=False)
    出.append(("import_customers", _导入, "task"))

    # create_appointment(d, actor, _role)
    # ⚠️ **时间要往后排** —— 早于当前时间的补录只有店长及以上能做,
    #    用未来时间就绕开了那条规则,测的才是「建得出来」本身。
    if 客 and 员:
        # 11-26:建预约改走 appt_write 之后会查营业时间(10:00–21:00)—— 「现在 + 3 天」晚上九点后跑就落在打烊后,
        # 门禁第四十七轮 22:1x 红在这里(下午的本地重放是绿的)。固定在三天后下午两点。
        将来 = (今 + datetime.timedelta(days=3)).replace(hour=14, minute=0, second=0, microsecond=0)
        # ⚠️ 字段名是 `start` / `end` / `way`,**不是** `start_ts` / `type`。
        #    第一版写错了,接口正当地返回 BAD_TIME,而这道检查把它读成
        #    「返回成功但库里没多」—— **坏的是用例,不是接口**。
        #    这正是这道检查里那条「接口明说没做」和「该做没做」要分开报的理由:
        #    前者是用例失效,后者才是缺陷,而它们在「行数没变」上长得一样。
        出.append(("create_appointment",
                   lambda s: s.create_appointment(
                       {"customer_id": 客["id"], "way": "到店量体",
                        "start": 将来.strftime("%Y-%m-%d %H:%M"),
                        "end": (将来 + datetime.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M"),
                        "advisor_no": 员["no"], "shop": 客.get("shop")},
                       员["no"], "店长"),
                   "appointment"))

    # close_task(tid, result, note, actor) —— 只有「待处理」的才关得掉
    待 = 取("SELECT id FROM task WHERE status='待处理' LIMIT 1") if 有表("task") else None
    if 待:
        出.append(("close_task",
                   lambda s: s.close_task(待["id"], "已完成", "冒烟:关闭任务",
                                          员["no"] if 员 else "魏欣新"),
                   "op_log"))

    # customer_unmerge(cid, note, me) —— 客户详情页撤销合并(10-20)。
    # ⚠️ 准备那一步(先并一对)**必须放在调用里**:用例表在「指到副本」之前生成,放在这里会写进真库。
    # 被拒也会留痕(op_log 照样多一行),所以另外直接看那条档案是不是真的恢复独立了,不只看行数
    if 有表("customer"):
        对 = [r["id"] for r in (取("SELECT id FROM customer WHERE COALESCE(merged_into,'')='' ORDER BY id LIMIT 1 OFFSET 0"),
                                 取("SELECT id FROM customer WHERE COALESCE(merged_into,'')='' ORDER BY id LIMIT 1 OFFSET 1")) if r]
        if len(对) == 2:
            def _撤(s, 对=对):
                import merge as _mg
                if _mg.DB != s.DB:
                    return {"error": "merge 没指到副本 —— 拒绝往下跑"}
                总部 = {"no": "冒烟", "name": "冒烟", "role": "总部运营"}
                # 合并执行处核「同一账户下、同名」(11-14)—— 准备时在副本里把这一对造成该合并的那种
                import sqlite3 as _sq3
                from contextlib import closing as _cls3
                with _cls3(_sq3.connect(s.DB)) as _cx, _cx:
                    _cx.execute("UPDATE customer SET name=(SELECT name FROM customer WHERE id=?), "
                                "account_id=(SELECT account_id FROM customer WHERE id=?) WHERE id=?", (对[0], 对[0], 对[1]))
                并 = _mg.并入(对[0], 对[1], 总部, 来源="冒烟准备")
                r = s.customer_unmerge(并.get("副档"), "冒烟:撤销合并", me=总部)
                if not r.get("ok") or _mg.主档(并.get("副档")) != 并.get("副档"):
                    return {"error": f"没撤成:{r.get('reason')}"}
                return r
            出.append(("customer_unmerge", _撤, "op_log"))

    # scheme_save(body, me) —— 定制方案保存(10-20 外部复审 3.1 抽出来的)。组合是知识库推导的固定编号;
    # 客户从库里取第一位 —— 验的是「存得进、库里多一行」,客户和版型存没存对归 scheme_save_check
    客0 = 取("SELECT id FROM customer ORDER BY id LIMIT 1") if 有表("scheme") else None
    if 客0:
        出.append(("scheme_save",
                   lambda s: s.scheme_save(dict(xz="XZ04", mt="MT02", kf=["KF02", "KF03"], color="胭脂",
                                                ps=["云肩", "腰封"], name="冒烟方案", cust=客0["id"], pt="PT06"),
                                           me={"no": "冒烟", "name": "冒烟", "role": "顾问"}),
                   "scheme"))

    # toggle(table, key, val, col, on, off, actor) —— 启停一个系统编码
    码 = 取("SELECT code FROM sys_code LIMIT 1") if 有表("sys_code") else None
    if 码:
        # ⚠️ 11-15 夜补 role:11-12 给通用开关加了「店长以上才能切」之后,这条一直是**被拒**的
        # (没传角色 = 「你是 None」),而拒绝也往 op_log 记一行,于是它**绿了三天、一次都没真切过**。
        # 跑一个() 现在把「返回拒绝」算没写成,这条当场红出来才看见。
        出.append(("toggle",
                   lambda s: s.toggle("sys_code", "code", 码["code"],
                                      actor=员["no"] if 员 else "魏欣新", role="总部运营"),
                   "op_log"))

    # 通话录音上传(10-03):管理后台客户页。**不入队**(冒烟不该真去转写),
    # 格式转换换成假的(CI 上没有 afconvert,而这里验的是「收下 + 落库」,不是系统工具),录音落临时目录
    店客 = 取("SELECT id, shop FROM customer WHERE shop IS NOT NULL LIMIT 1")
    if 店客:
        def _传(s):
            import asr, base64, tempfile, wave
            s.录音目录 = tempfile.mkdtemp()
            def 假规整(src, dst):
                with wave.open(dst, "w") as w:
                    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\0\0" * 160)
                return dst, 0.01
            真, asr.规整 = asr.规整, 假规整
            try:
                return s.call_upload(dict(no=员["no"] if 员 else "T", name="冒烟", role="顾问", shop=店客["shop"]),
                                     dict(customer_id=店客["id"], channel="电话", filename="冒烟.wav",
                                          data=base64.b64encode(b"x").decode()), 入队=False)[0]
            finally:
                asr.规整 = 真
        出.append(("call_upload", _传, "call_audio"))

        # 处理一条「模型建议改写」(10-04):店长「采纳并以后自动改」→ 核验词对表多一行。
        # 先在副本里造一通带建议的逐字稿(演示数据里没有真转写的录音)
        def _纠(s):
            import asr, json as _js, sqlite3 as _sq
            with _sq.connect(副本) as c:
                asr.建表(c)
                原 = "客户:我想要克斯的。"
                c.execute("INSERT OR REPLACE INTO call_audio(id, customer_id, path, source, created, channel, status)"
                          " VALUES('CA-SMOKE', ?, 'x.wav', '真实录音', '2026-01-01', '电话', '完成')", (店客["id"],))
                c.execute("INSERT OR REPLACE INTO call_transcript(audio_id, text, engine, model, created, raw_text, fixes)"
                          " VALUES('CA-SMOKE', ?, 'whisper.cpp', 'x', '2026-01-01', ?, ?)",
                          (原, 原, _js.dumps({"改": [], "建议": [{"原": "克斯", "改": "缂丝", "位置": 6, "上下文": 原}],
                                              "原稿指纹": asr.指纹(原)}, ensure_ascii=False)))
                c.execute("DELETE FROM asr_verified_pair WHERE src='克斯' AND dst='缂丝'")
            店长 = 取("SELECT no FROM staff WHERE role='店长' AND shop=? LIMIT 1", 店客["shop"])
            return s.call_fix(dict(no=(店长 or {}).get("no", "T"), name="冒烟", role="店长", shop=店客["shop"]),
                              dict(audio_id="CA-SMOKE", idx=0, action="采纳", 以后自动改=True))[0]
        出.append(("call_fix", _纠, "asr_verified_pair"))

    # ── 11-14「本期未实现」按钮四组(台账第四十五到四十八条):都只认会话里的总部运营 ──
    # 改已有行的那两个(编辑预约 / 改权限)行数不动 —— 判据数 edit_log:每次保存都留一条(没改动也记「无改动」)
    部 = 取("SELECT no,name,role,shop FROM staff WHERE role='总部运营' AND status='启用' LIMIT 1")
    if 部:
        _部 = dict(部)
        出.append(("save_shop", lambda s, _m=_部: s.save_shop(
            {"new": 1, "code": "SH9" + str(id(s))[-2:], "name": "冒烟店" + str(id(s))[-4:]}, _m), "shop"))
        出.append(("save_content", lambda s, _m=_部: s.save_content({"title": "冒烟内容"}, _m), "content"))
        出.append(("save_page", lambda s, _m=_部: s.save_page(
            {"name": "冒烟页" + str(id(s))[-4:], "channel": "小程序"}, _m), "page"))
        出.append(("save_category", lambda s, _m=_部: s.save_category({"name": "冒烟品类" + str(id(s))[-3:]}, _m), "category"))
        # 11-15 夜补三条(欠账 9 → 6):系统编码 / 测量项都是**新建**(行数变得看得见),
        # 审批走**驳回** —— 「通过」会执行审批内容(改归属、退款…),副本里的连带影响也是影响
        出.append(("save_syscode", lambda s, _m=_部: s.save_syscode(
            {"category": "订单来源", "name": "冒烟渠道", "val": "冒烟" + str(id(s))[-5:]},
            _m["name"], _m["role"]), "sys_code"))
        出.append(("save_measure_item", lambda s, _m=_部: s.save_measure_item(
            {"name": "冒烟测量项" + str(id(s))[-5:], "unit": "cm", "required": 0, "sort": 99},
            _m["name"], _m["role"]), "measure_item"))
        _批 = 取("SELECT id FROM approval WHERE status='待审批' LIMIT 1") if 有表("approval") else None
        if _批:
            出.append(("decide_approval", lambda s, _m=_部, _a=_批["id"]: s.decide_approval(
                _a, "已驳回", "冒烟:驳回一次", _m["name"], _m["role"], me=_m),
                # 驳回是**改**那张审批单的状态,不加行 —— 看它往操作日志里记没记(同 delay_told)
                "op_log"))
        _项 = [r["code"] for r in 取多("SELECT code FROM measure_item WHERE status='启用' ORDER BY code LIMIT 2")]
        if len(_项) == 2:
            出.append(("save_template", lambda s, _m=_部, _i=",".join(_项): s.save_template(
                {"name": "冒烟模版" + str(id(s))[-5:], "items": _i}, _m["name"], _m["role"]), "measure_tpl"))
            # 删模版要一个**没被引用**的 —— 当场新建一个再删。看操作日志(删是减行,行数变化看不出「真删了」,
            # 而 del_template 删成功一定记一条 DELETE);新建那一步要是没写成,下面 code 取不到、删会返回 NOT_FOUND → 当场红
            def _建了再删(s, _m=_部, _i=",".join(_项)):
                名 = "冒烟待删模版" + str(id(s))[-5:]
                s.save_template({"name": 名, "items": _i}, _m["name"], _m["role"])
                码 = (s.rows("SELECT code FROM measure_tpl WHERE name=?", 名) or [{"code": ""}])[0]["code"]
                return s.del_template({"code": 码, "why": "冒烟:建了再删"}, _m["name"], _m["role"])
            出.append(("del_template", _建了再删, "op_log"))
        _页 = 取("SELECT p.code FROM page p WHERE (SELECT COUNT(*) FROM page_block b WHERE b.page=p.code) < 10 LIMIT 1") \
            if 有表("page_block") else None
        if _页:
            出.append(("save_block", lambda s, _p=_页["code"], _m=_部: s.save_block(
                {"act": "add", "page": _p, "kind": "图文", "title": "冒烟区块"}, _m["name"]), "page_block"))
        # 新建商品:标品(定制品要挂量体模版,那是另一条路)。商品是全国一份的主数据,只总部运营
        _品类 = 取("SELECT code FROM category WHERE status='启用' ORDER BY code DESC LIMIT 1") if 有表("category") else None
        if _品类:
            出.append(("save_product", lambda s, _m=_部, _c=_品类["code"]: s.save_product(
                {"name": "冒烟商品" + str(id(s))[-5:], "base_price": 199, "category": _c, "kind": "标品"},
                _m["name"], _m["role"]), "product"))
        # 通用状态流转:挑一条草稿内容发布(没有连带动作)。transit 拒绝也留痕,
        # 所以这条只有在「返回拒绝算没写成」之后才有意义(见 跑一个())
        def _发一条草稿(s, _m=_部):
            码 = (s.rows("SELECT code FROM content WHERE status='草稿' LIMIT 1") or [{"code": ""}])[0]["code"]
            return s.transit("bk-content", 码, "已发布", {}, _m["name"], me=_m)
        出.append(("transit", _发一条草稿, "op_log"))
        出.append(("save_activity", lambda s, _m=_部: s.save_activity(
            {"name": "冒烟活动", "kind": "线上", "start_d": "2027-01-01", "end_d": "2027-01-02", "shop": "全渠道"}, _m), "activity"))
        活 = 取("SELECT code FROM activity LIMIT 1")
        if 活:
            出.append(("add_activity_cost", lambda s, _m=_部, _a=活["code"]: s.add_activity_cost(
                {"activity": _a, "item": "冒烟费用", "amount": 1}, _m), "activity_cost"))
        约 = 取("SELECT id FROM appointment WHERE status IN ('待确认','已预约') LIMIT 1")
        if 约:
            出.append(("edit_appointment", lambda s, _m=_部, _i=约["id"]: s.edit_appointment({"id": _i}, _m), "edit_log"))
        顾 = 取("SELECT no FROM staff WHERE role='顾问' AND status='启用' LIMIT 1")
        if 顾:
            出.append(("save_staff_perm", lambda s, _m=_部, _n=顾["no"]: s.save_staff_perm({"no": _n}, _m), "edit_log"))
            # 11-17 W19:总部运营给员工重置口令(临时口令只回一次、置首登改密标记)—— 在副本上真重置一位顾问的
            出.append(("reset_staff_pwd", lambda s, _m=_部, _n=顾["no"]: s.reset_staff_pwd(_n, _m), "edit_log"))

    return [x for x in 出 if 有表(x[2])]


def _没被占用的手机号():
    """现找一个库里没人用的号。**不写死** —— 写死的号迟早撞上一条真数据,
    而那时接口会正当地报「手机号重复」,这道检查会把它读成「接口坏了」。"""
    c = sqlite3.connect(副本)
    try:
        用过 = {r[0] for r in c.execute("SELECT phone FROM customer WHERE phone IS NOT NULL")}
    finally:
        c.close()
    for i in range(9000, 9999):
        号 = f"138{i:04d}0000"[:11]
        if 号 not in 用过:
            return 号
    return None


def 有表(t):
    c = sqlite3.connect(副本)
    try:
        return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                              (t,)).fetchone())
    finally:
        c.close()


def 指到副本():
    """把**所有**指着真库的模块级 DB 常量改到副本上,返回改了几个。

    逐个点名(`server.DB = 副本; api.DB = 副本`)是行不通的:
    全仓 23 个模块各带一份 `DB`,今天点全了,明天加一个模块又漏。
    这里按**性质**改:凡是模块里有个叫 DB 的字符串、且它指向 lanxiu.db,就改掉。
    """
    import importlib
    # 先把写路径上会用到的模块都 import 进来,否则 sys.modules 里没有就扫不到
    # ⚠️ **用到时才 import 的模块必须先在这里点名。** 扫的是 sys.modules,没加载过就扫不到,
    #    而扫不到的那个会**写进真库**:2026-09-24 factory_inbox 就是这么漏的(真库里多了一条人工回退)。
    #    凡是带自己的 DB 常量的写口,都加进来。
    for m in ("server", "api", "oplog", "ops", "tasks", "auth", "files",
              "booking", "img", "appt_expire",
              "factory_inbox", "order_write", "measure_write", "fitting_write",
              "pickup_write", "repair_write", "asr", "merge"):
        try:
            importlib.import_module(m)
        except Exception:
            pass
    n = 0
    for name, mod in list(sys.modules.items()):
        d = getattr(mod, "DB", None)
        if isinstance(d, str) and d.endswith("lanxiu.db") and d != 副本:
            setattr(mod, "DB", 副本)
            n += 1
    return n


def main():
    global 副本
    主库 = _库路径()
    if not os.path.exists(主库):
        print("❌ 找不到库")
        return 1

    # ── ① 覆盖校验:每个写函数要么有用例,要么明说豁免 ────────────────
    可达 = 可达的写函数()
    有用例 = {x[0] for x in []}          # 先占位,下面算完再补
    副本 = os.path.join(tempfile.mkdtemp(prefix="wsmoke-"), "lanxiu.db")
    shutil.copy(主库, 副本)
    try:
        用例 = 用例表()
        有用例 = {x[0] for x in 用例}
        没覆盖 = sorted(可达 - 有用例 - set(豁免))
        # **欠账上限:只许降不许涨。**
        # 一次把 17 个写接口全补上不现实,而「先不进门禁,等补完再说」的下场是
        # 永远补不完 —— 这个项目在咬合欠账上走过同一条路(78 → 0,靠的就是这个上限)。
        # 所以现在就进门禁,卡住**当前值**:补一个就把这个数减一,
        # 新加一个没覆盖的写接口会立刻红。
        ck(f"① 没覆盖的写接口不超过 {欠账上限} 个(只许降不许涨)",
           len(没覆盖) <= 欠账上限, len(可达),
           f"现在 {len(没覆盖)} 个 —— **涨了,新加的写接口没带冒烟用例**:{没覆盖[:5]}"
           if len(没覆盖) > 欠账上限 else
           f"用例 {len(有用例)} / 豁免 {len(可达 & set(豁免))} / 欠着 {len(没覆盖)}"
           f" —— 欠着的:{没覆盖[:6]}{' …' if len(没覆盖) > 6 else ''}")
        if len(没覆盖) < 欠账上限:
            print(f"     ℹ️ 欠账从 {欠账上限} 降到 {len(没覆盖)} 了,"
                  f"**把文件里的「欠账上限」改成 {len(没覆盖)}**,否则降下来的又能涨回去")

        # ── ② 每个用例:不抛、不 error、**库里真的变了** ────────────
        import server
        import api
        # ⚠️ **不是只改 server.DB 和 api.DB。**
        # 第一版就是那么写的,结果 `oplog.py` **有它自己的 `DB` 常量**,
        # 于是 log_op 绕过沙箱,**往真库里写进了 3 行 op_log** ——
        # 而整个过程一声不响:检查照跑,输出照出,只有事后去查才发现。
        # 全仓一共 23 个模块各带一个 DB 常量,**手工点名迟早漏一个**,
        # 所以改成:扫一遍已加载的模块,谁有 DB 指着这个库就把谁改掉。
        改了 = 指到副本()
        if 改了 < 3:
            # 至少 server / api / oplog 三个。少于这个数说明扫描没生效,
            # **而那时冒烟会安静地往真库里写** —— 这比漏测严重得多。
            raise RuntimeError(f"只把 {改了} 个模块指到副本,少于预期 —— "
                               f"沙箱没建起来,拒绝往下跑")
        坏 = []
        for 名, 调, 表 in 用例:
            错, 变 = 跑一个(名, 调, 表)
            if 错:
                坏.append(f"{名}:{错}")
            elif 变 <= 0:
                # **这一条是这套检查的全部价值。**
                坏.append(f"{名}:**返回成功,但 `{表}` 一行没多** —— "
                          f"「我写了」和「它生效了」是两件事")
        ck("② 写接口真跑,且库里真的变了", not 坏, len(用例),
           f"坏的 {坏[:3]}" if 坏 else
           "判的是**调用前后行数真的变了**,不只是「没报错」")
    finally:
        shutil.rmtree(os.path.dirname(副本), ignore_errors=True)

    print("=" * 80)
    if FAIL:
        print(f"❌ {len(FAIL)} 条没过:{FAIL}")
        return 1
    print(f"✅ 写接口冒烟 {len(DONE)} 条全过")
    return 0


咬合 = [
    ('把用例表里的函数名写错一个字(create_followup → create_followupX),欠账涨一个',
     '没覆盖的写接口不超过'),
    ('让 create_followup 只返回 ok 不写库(把 _insert 那一句吞掉)',
     '写接口真跑,且库里真的变了'),
    # 11-15 夜:被拒也往 op_log 记一行 —— 拿掉开关用例的角色,它被拒、只留一行拒绝痕迹,必须红
    ('拿掉通用开关用例的角色(被拒了,只在 op_log 留一行拒绝痕迹)',
     '写接口真跑,且库里真的变了'),
]
# ⚠️ 第一条的破坏点换过一次:原来写的是「把那一行整个删掉」,
# 结果改出来是 SyntaxError,脚本红在语法上而不是红在判据上 ——
# **咬合的第三关正是为了抓这个:红了,但红的不是那一条。**

if __name__ == "__main__":
    print("写接口冒烟 · 在库的副本上跑")
    print("=" * 80)
    sys.exit(main())
