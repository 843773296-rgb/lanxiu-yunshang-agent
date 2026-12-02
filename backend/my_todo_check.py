#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""我的待办(复审 V3 · 5.5,用户 2026-12-02 拍「按人 + 按岗位」)—— 在库副本上**自己造**要验的那几种形状,走真入口 /api/my-todo。

  1. 顾问:派给自己的任务进来,派给同店别人的不进;自己名下的工厂延期待通知进来,别人名下的不进
  2. 顾问看不到按岗位的那几类(审批 / 研判超时 / 排班草稿 / 返修判责)
  3. 店长:本店的排班草稿、待判责返修进来;别家店的返修不进
  4. 每条都有「为什么轮到我」和入口;各来源都取到了(「没取到」为空 —— 一处挂了要看得见,不静默少一类)
  5. 没登录 → 401(登录闸在 要登录的读)
判据不看库里碰巧有什么:比的是「我造的那几条在不在、该不该在」,样本量 = 造的条数。
"""
import datetime as _dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "knowledge")]
import auth, server, tasks, booking, factory_inbox, ops, my_todo  # noqa: E401,F401  切库前先把会读写库的模块 import 进来
import check_copy
from read_route_registry_check import 打, 会话   # 同一个假请求夹具:走 server.H.do_GET 真入口

咬合 = [
    ("派给我的任务不按人筛(店长的待办里混进派给本店顾问的任务)", "店长看不到派给顾问本人的任务"),
    ("返修待判责的 SQL 去掉门店片段", "别家店的返修不进"),
    ("路由把门店范围传成 None", "别家店的返修不进"),
    ("按岗位那几类不看岗位,顾问也给", "顾问看不到按岗位的那几类"),
]

过, 坏 = [], []


def ck(名, ok, 细=""):
    (过 if ok else 坏).append(名)
    print(f"  {'✅' if ok else '❌'} {名}{'  ' + str(细)[:300] if 细 and not ok else ''}")


def main():
    副本 = check_copy.用副本("my-todo-")
    import sqlite3
    c = sqlite3.connect(副本)
    人 = lambda role: dict(zip(("no", "name", "role", "shop"),
                             c.execute("SELECT no,name,role,shop FROM staff WHERE role=? AND shop IS NOT NULL ORDER BY no LIMIT 1", (role,)).fetchone()))
    店长 = 人("店长")
    顾问, 同事 = [dict(zip(("no", "name", "role", "shop"), r)) for r in c.execute(
        "SELECT no,name,role,shop FROM staff WHERE role='顾问' AND shop=? ORDER BY no LIMIT 2", (店长["shop"],))]
    别店 = c.execute("SELECT shop FROM staff WHERE role='店长' AND shop<>? LIMIT 1", (店长["shop"],)).fetchone()[0]
    今 = server._wtoday()
    标 = "MYTODO-CHK"
    c.execute("INSERT INTO schedule(id,type,advisor_no,start_ts,end_ts,status,summary,shop,assignee_no,assigned_by,assigned_at) "
              "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (标 + "-1", "日常运维", 顾问["no"], 今 + " 09:00", 今 + " 18:00", "有效",
                                                 标 + " 派给我的", 顾问["shop"], 顾问["no"], 店长["no"], 今))
    c.execute("INSERT INTO schedule(id,type,advisor_no,start_ts,end_ts,status,summary,shop,assignee_no,assigned_by,assigned_at) "
              "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (标 + "-2", "日常运维", 同事["no"], 今 + " 09:00", 今 + " 18:00", "有效",
                                                 标 + " 派给同事的", 同事["shop"], 同事["no"], 店长["no"], 今))
    factory_inbox.ensure(c)
    单们 = [r[0] for r in c.execute("SELECT id FROM ordr WHERE shop=? AND status NOT IN ('取消','完成') LIMIT 2", (店长["shop"],))]
    c.execute("UPDATE ordr SET advisor_no=? WHERE id=?", (顾问["no"], 单们[0]))
    c.execute("UPDATE ordr SET advisor_no=? WHERE id=?", (同事["no"], 单们[1]))
    for 单 in 单们:
        c.execute("INSERT INTO factory_delay(order_id,old_promise,new_promise,reason,at) VALUES(?,?,?,?,?)",
                  (单, "2026-12-01", "2026-12-20", 标, 今 + " 10:00"))
    c.execute("INSERT INTO roster(staff_no,d,shift,shop,status,created_by,created) VALUES(?,?,?,?,?,?,?)",
              (顾问["no"], "2099-01-05", "早班", 店长["shop"], "草稿", 店长["no"], 今))
    for i, 店 in enumerate((店长["shop"], 别店)):
        c.execute("INSERT INTO maintain(id,order_id,customer_id,item,status,issue,shop,advisor_no,created,updated) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)", (f"{标}-M{i}", 单们[0], None, f"{标} 返修{i}", "待确认", "开线", 店, 顾问["no"], 今, 今))
    c.commit()
    c.close()

    print("▸ 顾问(按人)")
    码, d = 打("/api/my-todo", 会话(顾问))
    条 = (d or {}).get("条目") or []
    文 = lambda 类: [x["标题"] for x in 条 if x["类"] == 类]
    ck("走真入口 /api/my-todo 回 200", 码 in (None, 200) and isinstance(d, dict), (码, str(d)[:120]))
    ck("**派给自己的任务进来**", any(标 + " 派给我的" in t for t in 文("任务")), 文("任务")[:5])
    ck("**派给同店别人的任务不进**(顾问只看自己的)", not any(标 + " 派给同事的" in t for t in 文("任务")), 文("任务")[:5])
    ck("**自己名下的延期待通知进来**", any(单们[0] in t for t in 文("延期待通知")), 文("延期待通知"))
    ck("**别人名下的延期待通知不进**", not any(单们[1] in t for t in 文("延期待通知")), 文("延期待通知"))
    ck("顾问看不到按岗位的那几类(审批 / 研判超时 / 排班草稿 / 返修判责)",
       not {x["类"] for x in 条} & {"审批", "研判超时", "排班草稿", "返修待判责", "待分配"}, {x["类"] for x in 条})

    print("▸ 店长(按人 + 按岗位)")
    码, d2 = 打("/api/my-todo", 会话(店长))
    条2 = (d2 or {}).get("条目") or []
    ck("**本店没发布的排班草稿进来**", any("2099-01-05" in x["标题"] for x in 条2 if x["类"] == "排班草稿"),
       [x["标题"] for x in 条2 if x["类"] == "排班草稿"])
    ck("**本店待判责的返修进来**", any(f"{标}-M0" in x["标题"] for x in 条2 if x["类"] == "返修待判责"), "")
    ck("**别家店的返修不进**(范围沿用门店范围)", not any(f"{标}-M1" in x["标题"] for x in 条2), "")
    ck("店长看不到派给顾问本人的任务(按人那类只认派给自己的)", not any(标 in x["标题"] for x in 条2 if x["类"] == "任务"), "")

    print("▸ 每条的形状 / 来源齐不齐 / 登录闸")
    全 = 条 + 条2
    ck(f"每条都有「为什么轮到我」和入口(验了 {len(全)} 条)",
       全 and all(x.get("为什么轮到我") and (x.get("入口") or {}).get("站") in ("8760", "8770") and (x["入口"].get("去")) for x in 全),
       [x for x in 全 if not x.get("为什么轮到我")][:2])
    ck("各来源都取到了(「没取到」为空)", not (d or {}).get("没取到") and not (d2 or {}).get("没取到"),
       ((d or {}).get("没取到"), (d2 or {}).get("没取到")))
    码, d3 = 打("/api/my-todo")
    ck("没登录 → 401", 码 == 401, (码, str(d3)[:80]))
    造 = 7
    print(f"\n样本量:自己造了 {造} 条(任务 2 / 延期 2 / 排班 1 / 返修 2),顾问看到 {len(条)} 条、店长看到 {len(条2)} 条")
    if 坏:
        print(f"❌ 我的待办:{len(坏)} 条不过(验了 {len(过) + len(坏)} 条)")
        return 1
    print(f"✅ 我的待办:按人 / 按岗位 / 门店范围 / 登录闸都对(验了 {len(过)} 条)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
