"""经营报告同步专用身份只读预检。独立于通用桥的成员授权。"""
from fastapi import Request
from sqlalchemy import text
from db import 连接
from deps import _错
from fastapi import APIRouter

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"
import report_identity as RI
import perms


def check_member(c, profile):
    """仅允许本项目中明确授权的本店在职发起人。停用、移店、版本失效都不继承旧权限。"""
    member = c.execute(text("""
        select m.role, m.special_grants, b.lanxiu_staff_code
          from projects p
          join organizations o on o.id=p.organization_id and o.status='active' and o.archived_at is null
          join lateral (
              select a.* from memberships a
               where a.project_id=p.id and a.organization_id=p.organization_id and a.user_id=:principal
               order by a.updated_at desc nulls last, a.id limit 1
          ) m on m.status='active' and m.archived_at is null and upper(trim(m.store_id))=:store
          join staff_bindings b on b.project_id=p.id and b.user_id=m.user_id
             and b.archived_at is null and nullif(trim(b.lanxiu_staff_code),'') is not null
          join workflow_versions v on v.project_id=p.id and v.id=:version and v.archived_at is null
          join workflows w on w.project_id=p.id and w.id=v.workflow_id and w.archived_at is null
         where p.id=:project and p.status='active' and p.archived_at is null
    """), profile).mappings().all()
    if len(member) != 1:
        raise RI.Denied()
    row = member[0]
    grants = row['special_grants'] if row['special_grants'] is not None else []
    if (not isinstance(grants, list) or not all(isinstance(item, str) for item in grants)
            or row['role'] not in perms.角色们
            or not perms.判("运行编排测试", row["role"], grants)[0]):
        raise RI.Denied()
    return row['lanxiu_staff_code']


def restricted():
    return _错(403, "REPORT_SYNC_RESTRICTED", "无法确认经营报告同步授权",
              "请核对本机专用配置、门店、发起人绑定和工作流版本。")


@router.get(前缀 + "/store-report-sync/permission")
def report_permission(project_id: str, request: Request):
    try:
        profile = RI.authorize(project_id, request)
        with 连接() as c:
            check_member(c, profile)
        return {"scope": RI.fingerprint(profile), "format": RI.FORMAT, "ready": True}
    except RI.Denied:
        raise restricted() from None
