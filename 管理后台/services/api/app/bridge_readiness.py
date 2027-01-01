"""按当前有效成员核对业务桥的权限前提，不返回成员名册。"""
from sqlalchemy import text
import perms


def _scope(value):
    return str(value or "").strip().upper()


def _eligible(row):
    grants = row["special_grants"] or []
    if not isinstance(grants, list) or not all(isinstance(x, str) for x in grants):
        return False
    return all(perms.判(key, row["role"], grants)[0] is True
               for key in ("运行评测", "查看敏感输入/独立测试答案"))


def find_scope(c, project, *, store=None, operator=None):
    """单独指定操作者时只检查该账号。项目记录优先，停用后不得继承组织授权。"""
    if operator is not None and (not isinstance(operator, str) or not operator.strip()):
        return None
    conditions = " and m.user_id=:u " if operator is not None else ""
    params = {"p": project}
    if operator is not None:
        params["u"] = operator
    candidates = c.execute(text("""
        select a.role, a.special_grants, a.store_id
          from projects p
          join organizations o on o.id=p.organization_id and o.status='active' and o.archived_at is null
          join lateral (
            select distinct on (m.user_id) m.role, m.special_grants, m.store_id, m.status, m.archived_at
              from memberships m
             where m.organization_id=p.organization_id and (m.project_id=p.id or m.project_id is null)
        """ + conditions + """
             order by m.user_id, (m.project_id is null), m.updated_at desc nulls last, m.id
          ) a on a.status='active' and a.archived_at is null
         where p.id=:p and p.status='active' and p.archived_at is null
    """), params).mappings()
    limited = False
    for row in candidates:
        if not _eligible(row):
            continue
        code = _scope(row["store_id"])
        if not code:
            return "project"
        if not _scope(store) or code == _scope(store):
            limited = True
    return "store" if limited else None


def readiness_item(c, project, store):
    import readiness_flow as R

    scope = find_scope(c, project, store=store)
    if not scope:
        return R.项("桥同步授权", "配置", R.受限,
                    "当前范围没有同时具备运行评测和原文专项授权的有效成员，无法读取待办并签收。",
                    "核对项目成员与原文专项授权，再由同步端执行只读预检")
    desc = ("当前范围有符合条件的成员。" if store or scope == "project"
            else "仅部分门店身份具备权限，需逐店核对。")
    return R.项("桥同步授权", "配置", R.可用,
                desc + "仅确认存在候选，实际同步账号须在同步端另行预检。")
