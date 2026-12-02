# -*- coding: utf-8 -*-
"""我的待办 —— 把轮到这个人的事从各处汇到一页(外部复审 V3.0 · 5.5;用户 2026-12-02 拍「按人 + 按岗位」)。

**只读**:每条写清为什么轮到我、截止哪天,点进原来的入口去办 —— 这一页不办事,办事的规矩都在原入口。

人人都有(按人,明确派给我本人的):
  · 派给我的任务(schedule,assignee 是我、还有效)—— 含逾期、商机提醒
  · 工厂延期了、我还没告诉顾客的单(归属顾问是我)
  · 我能报工的自有工坊工单(工匠本人 / 店长)
店长 / 总部再加(按岗位,轮到这个岗位的):
  · 待分配池(落了单没派出去的预约)
  · 研判队列里已经超时的
  · 我能批的审批单
  · 没发布的排班草稿(今天及以后的班)
  · 待店长判责的返修单
**确认卡不放**:30 分钟就过期,而且在聊天站里处理(用户拍)。

范围一律沿用各来源自己的那一套(tasks.visible_scope / approvals 的「我能批」/ 门店范围),这里不另立口径。
"""
import sqlite3
from contextlib import closing

管理岗 = ("店长", "总部运营")


def _条(类, 标题, 为什么, 截止=None, 逾期=False, 站="8760", 去=None):
    return {"类": 类, "标题": 标题, "为什么轮到我": 为什么, "截止": 截止, "逾期": bool(逾期), "入口": {"站": 站, "去": 去}}


def 汇总(me, 本店, 今天, db=None):
    """me = server._me 的返回;本店 = server._店范围(None = 看全部);今天 = 世界的今天。→ {条目, 计数, 岗位, 说明}"""
    import server as S
    import tasks as T
    出, 坏 = [], []
    我 = (me or {}).get("no")
    def 试(名, f):
        try:
            f()
        except Exception as e:      # noqa: BLE001 —— 一处来源挂了不拖累整页,但要写出来,不静默少一类
            坏.append(f"{名}没取到:{type(e).__name__}: {str(e)[:120]}")

    def 任务():
        r = T.my_tasks(me, "有效")
        for x in (r or {}).get("rows") or []:
            if x.get("assignee_no") != 我:
                continue
            出.append(_条("任务", f"{x.get('type') or '任务'}:{(x.get('summary') or x.get('note') or x.get('ref_id') or x.get('customer_id') or '')[:40]}",
                         f"派给你的({x.get('派任务的人') or '排班'})", (x.get("end_ts") or "")[:10] or None,
                         x.get("逾期"), "8770", "/tasks"))
    试("派给我的任务", 任务)

    def 延期():
        import factory_inbox as FI
        for x in FI.待通知清单(本店):
            if x.get("advisor_no") != 我:
                continue
            出.append(_条("延期待通知", f"订单 {x['order_id']}:工厂把交期从 {x.get('old_promise') or '?'} 改到 {x.get('new_promise') or '?'}",
                         "你是这单的归属顾问,顾客还不知道延期", None, False, "8760", "factory"))
    试("延期待通知", 延期)

    def 报工():
        r = S.自有工坊待报工(me) or {}
        rs = r.get("rows") or []
        if not r.get("能报", True) or not rs:
            return
        if (me or {}).get("role") == "工匠":       # 工匠:逐张列(都是自己的活)
            for x in rs:
                出.append(_条("待报工", f"工单 {x.get('wo') or ''} · 订单 {x.get('id')} · {x.get('craft') or ''}".strip(),
                             "自有工坊派给你的活", (x.get("due_date") or "")[:10] or None,
                             bool(x.get("due_date")) and str(x["due_date"])[:10] < 今天, "8760", "factory"))
        else:                                       # 店长:能替工匠报,但活不是他做的 —— 汇成一条,不刷屏
            出.append(_条("待报工", f"本店自有工坊有 {len(rs)} 张工单还没报完工",
                         "店长能替工匠报工(报工的应是做活的人)", None, False, "8760", "factory"))
    试("待报工", 报工)

    if (me or {}).get("role") in 管理岗:
        def 待分配():
            import booking
            for x in booking.unassigned(本店) or []:
                出.append(_条("待分配", f"{x.get('type') or '预约'}:{x.get('customer_name') or x.get('customer_id') or x.get('id') or ''}",
                             "落了单还没派人,店长派", (x.get("start_ts") or "")[:10] or None, False, "8770", "/tasks"))
        试("待分配池", 待分配)

        def 研判():
            import ops
            for x in (ops.队列载荷(None, 本店) or {}).get("rows") or []:
                if x.get("level") == "已超时" and not x.get("done"):
                    出.append(_条("研判超时", f"{x.get('type')} {x.get('ref') or x.get('task_id')}",
                                 f"已等 {round(x.get('waited_h') or 0)} 小时,时限 {x.get('sla_h')} 小时", None, True,
                                 "8770", "/queue"))
        试("研判队列", 研判)

        def 审批():
            a = S.approvals(me, 本店) or {}
            for 类 in ("risky", "merge", "export"):
                for x in a.get(类) or []:
                    if x.get("我能批"):
                        出.append(_条("审批", f"{x.get('kind') or '审批'}:{x.get('内容') or x.get('target_name') or x.get('target') or x.get('id')}",
                                     f"{x.get('申请人名') or x.get('applied_by') or '有人'}提的,你能批", None, False,
                                     "8760", f"approvals/{x.get('id')}"))
        试("审批", 审批)

        def 排班():
            片, 参 = S._店片(本店)
            for x in S.rows(f"SELECT shop, MIN(d) 起, MAX(d) 止, COUNT(*) n FROM roster WHERE status='草稿' AND d>=? AND {片} "
                            "GROUP BY shop ORDER BY 起", 今天, *参):
                出.append(_条("排班草稿", f"{x['shop']}:{x['起']} 到 {x['止']} 有 {x['n']} 个班还是草稿",
                             "排班只有店长能发布,没发布员工看不到", x["起"], False, "8760", "roster"))
        试("排班草稿", 排班)

        def 返修():
            片, 参 = S._店片(本店)
            for x in S.rows(f"SELECT id, order_id, item, created FROM maintain WHERE status='待确认' AND {片} ORDER BY created", *参):
                出.append(_条("返修待判责", f"返修单 {x['id']}:{x.get('item') or ''}(订单 {x.get('order_id') or '?'})",
                             "判责只能店长做,没判之前不许开工", None, False, "8760", f"maintain/{x['id']}"))
        试("返修判责", 返修)

    出.sort(key=lambda x: (not x["逾期"], x["截止"] or "9999", x["类"]))
    计 = {}
    for x in 出:
        计[x["类"]] = 计.get(x["类"], 0) + 1
    return {"条目": 出, "计数": 计, "合计": len(出), "岗位": (me or {}).get("role"), "今天": 今天, "没取到": 坏,
            "说明": "只读汇总:点进原入口去办;确认卡在聊天站里处理,不放这里" +
                   ("" if (me or {}).get("role") in 管理岗 else ";按岗位轮到的(审批 / 研判 / 排班 / 返修)只给店长和总部")}
