"""问题单观察期(外部复审 V3.0 · 4.8;用户 2026-12-02 拍「7 天自动关」)

发布生效后问题单停在「观察中」。以前要人手动点「关闭」;没人点就一直挂着,复发也全靠人记得点「观察期复发」。
现在 worker 每 60 秒扫一遍(和扫孤儿、扫告警同一个循环):

- **复发**:这一轮「发布生效」之后,又有意见「关联问题」并进这张单 → 自动「观察期复发」回处理中(说明里列出是哪几条意见)。
- **满期**:发布生效满 观察天数、期间没有复发 → 自动「关闭」成已验证关闭。
  关闭的前置条件**照常查**(这一轮验证通过 + 发布已生效且没被回滚,improvements_api.前置检查)—— 不满足就不关,
  日志里说为什么,留给人处理。
- 人随时可以提前手动关、手动判复发;扫描只处理还停在「观察中」的。

**走的是 issues_api.走一步 —— 和页面按钮同一套状态机、前置条件、时间线**,不另写一份 update。
时间线上这两步的操作人记成 系统操作人,看得出是谁做的。

观察天数 7 是拍脑袋的(用户知情:没有历史数据可量);「有效样本量」这次没做 —— 系统里没有「这张单对应多少次问答」的可靠计数。
"""
from datetime import datetime, timezone

from sqlalchemy import text

观察天数 = 7                       # 用户 2026-12-02 拍(选型卡推荐项;拍脑袋的,没有历史数据)
系统操作人 = "系统·观察期扫描"


def _系统身份(org, proj):
    from deps import 身份
    return 身份(系统操作人, org, proj, "系统", [])


def 本轮生效时刻(c, proj, iid):
    """这一轮「发布生效」那一步的时刻(最近一次);没有 → None(老单子,发布记录上线前进的观察中)。"""
    return c.execute(text("""select max(created_at) from issue_events
                              where project_id=:p and issue_id=:i and action_code='发布生效'"""),
                     {"p": proj, "i": iid}).scalar()


def 期间并进的意见(c, proj, iid, 起):
    """起 之后「关联问题」并进这张单、现在还挂在这张单上的意见编号(撤出去的不算)。"""
    return [r[0] for r in c.execute(text("""select distinct o.id from opinion_events e
                                              join opinions o on o.project_id=e.project_id and o.id=e.opinion_id
                                             where e.project_id=:p and o.issue_id=:i and e.action_code='关联问题'
                                               and e.created_at > :t order by o.id"""),
                                    {"p": proj, "i": iid, "t": 起})]


def 判一张(c, x, 现在):
    """→ (动作, 请求体) 或 (None, 为什么不动)。纯判断,不写库。"""
    起 = 本轮生效时刻(c, x["project_id"], x["id"])
    if 起 is None:
        return None, "时间线里找不到这一轮的「发布生效」(老单子),留给人处理"
    并 = 期间并进的意见(c, x["project_id"], x["id"], 起)
    if 并:
        return "观察期复发", {"动作": "观察期复发",
                         "说明": f"观察期内又有 {len(并)} 条意见并进这张单({'、'.join(并[:10])}{' 等' if len(并) > 10 else ''}),"
                               f"系统自动转回处理中"}
    if (现在 - 起).total_seconds() >= 观察天数 * 86400:
        return "关闭", {"动作": "关闭",
                      "处理说明": f"观察期满 {观察天数} 天无复发,系统自动关闭",
                      "完成证据": f"发布生效于 {起.isoformat(timespec='minutes')},此后 {观察天数} 天内没有新意见并进这张单;"
                                f"这一轮验证记录通过、发布记录已生效且没被回滚(关闭前置检查照常查过)"}
    return None, None


_报过 = set()      # 「到期了但关不了」同一张单同一个版本只报一次,不每分钟刷日志


def 扫观察期(现在=None, 项目=None):
    """worker 每 60 秒调一次 → 这一遍做了什么(给日志;空 = 没动)。一张单一个事务,出错只回话、不抛。"""
    try:
        from db import 事务, 连接
        import issues_api as IA
        现在 = 现在 or datetime.now(timezone.utc)
        with 连接() as c:
            候选 = c.execute(text("select id, project_id, organization_id, revision from issues where status='观察中'"
                                + (" and project_id=:p" if 项目 else "") + " order by updated_at"),
                           {"p": 项目} if 项目 else {}).mappings().all()
        话 = []
        for x in 候选:
            try:
                with 事务() as c:
                    动作, 体 = 判一张(c, x, 现在)
                    if not 动作:
                        if 体 and (x["id"], x["revision"]) not in _报过:
                            _报过.add((x["id"], x["revision"]))
                            话.append(f"{x['id']} {体}")
                        continue
                    从, 到, _ = IA.走一步(c, x["project_id"], x["id"], 体,
                                        _系统身份(x["organization_id"], x["project_id"]), str(x["revision"]))
                话.append(f"{x['id']} {动作}:{从} → {到}")
            except Exception as e:     # noqa: BLE001 —— 一张出错不拖累别的;REVISION_CONFLICT = 刚被人改过,下一轮再看
                if (x["id"], x["revision"]) not in _报过:
                    _报过.add((x["id"], x["revision"]))
                    细 = getattr(e, "detail", None) or str(e)
                    话.append(f"⚠️ {x['id']} 观察期到了但没动成(留给人处理):{str(细)[:300]}")
        return 话
    except Exception as e:      # noqa: BLE001 —— 扫挂了不许把 worker 一起带走
        return [f"⚠️ 这一遍扫观察期出错了,下一分钟再扫:{type(e).__name__}: {str(e)[:200]}"]
