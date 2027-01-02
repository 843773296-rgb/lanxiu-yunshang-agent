"""仅接收本机经营报告的新定时只读请求。与人工桥隔离，未配置时拒绝。"""
from datetime import date
import hashlib
import hmac
import json
import re

from fastapi import APIRouter, Request
from sqlalchemy import text

import report_identity as RI
from report_service import check_member, restricted, 前缀
from db import 连接, 事务
import run_resume as RR

router = APIRouter()
MAX_RECEIPT = 1024 * 1024

# 冻结版本、当前绑定、受理门店、发起人和本轮检查点必须同时一致。
# 不接受历史运行、评测数据、改过的输入、人工审批后变更的办事人或写入工具。
_QUERY = """
select b.id, b.execution_run_id, b.idempotency_key, b.arguments_snapshot, b.revision,
       (x.created_at at time zone 'Asia/Shanghai')::date::text business_day,
       x.definition_ref->>'统计起' period_start, x.definition_ref->>'统计止' period_stop,
       x.definition_ref->>'周期' cadence,
       x.checkpoint_seq, x.definition_hash, x.definition_ref->>'清单id' manifest
  from execution_runs x
  join bridge_calls b on b.project_id=x.project_id and b.execution_run_id=x.id and b.organization_id=x.organization_id
  join workflow_versions v on v.project_id=x.project_id and v.id=:version
     and v.archived_at is null and v.logical_hash=x.definition_hash
     and v.workflow_id=x.definition_ref->>'id'
  join release_manifests m on m.id=x.definition_ref->>'清单id' and m.project_id=x.project_id
     and m.workflow_version_id=v.id and m.archived_at is null
     and m.approval->>'结论'='通过' and m.approval->>'审的哈希'=m.content_hash
     and nullif(trim(m.content_hash),'') is not null and nullif(trim(m.approval->>'审核人'),'') is not null
  join applications a on a.id=m.application_id and a.project_id=x.project_id
     and a.workflow_id=v.workflow_id and a.archived_at is null
  join environment_bindings e on e.application_id=a.id and e.project_id=x.project_id
     and e.environment='production' and e.release_manifest_id=m.id and e.archived_at is null
 where x.project_id=:project and x.principal=:principal and x.kind='workflow'
   and x.environment='development' and x.execution_mode='live'
   and x.definition_ref->>'version_id'=:version and x.definition_ref->>'kind'='workflow_version'
   and x.definition_ref->>'发起'='定时' and x.definition_ref->>'环境'='production'
   and x.definition_ref->>'node_id' is null and coalesce(x.definition_ref->>'跑法','正常')='正常'
   and coalesce(x.definition_ref->>'真实业务读写','true')='true'
   and x.definition_ref->>'人工决定' is distinct from '合成'
   and not (x.definition_ref ? '合成用例')
   and upper(trim(x.definition_ref->>'受理门店'))=:store
   and x.created_at>=to_timestamp(:issued + 1) and x.created_at<=now()
   and x.status='waiting_external' and x.archived_at is null
   and b.status='待执行' and b.archived_at is null and b.acked_at is null
   and b.tool_name='store_report' and x.current_step_id=b.node_id and x.checkpoint_seq>0
   and b.idempotency_key=x.id || ':' || b.node_id || ':' || x.checkpoint_seq::text
   and x.resume_snapshot->>'从'=b.node_id
   and x.resume_snapshot #>> '{等待,种类}'='external' and x.resume_snapshot #>> '{等待,node_id}'=b.node_id
   and x.resume_snapshot #>> '{等待,载荷,工具}'=b.tool_name
   and jsonb_typeof(b.arguments_snapshot)='object'
   and x.resume_snapshot #> '{等待,载荷,参数}'=b.arguments_snapshot
   and not exists(select 1 from human_requests h where h.project_id=x.project_id and h.execution_run_id=x.id)
   and not exists(select 1 from workflow_documents d where d.project_id=x.project_id
          and d.execution_run_id=x.id and upper(trim(d.store_id)) is distinct from :store)
"""


def _args(value):
    if type(value) is not dict or set(value) - {"kind", "date"}:
        raise RI.Denied()
    if value.get("kind") not in ("日", "周", "月"):
        raise RI.Denied()
    day = value.get("date")
    if day is not None:
        try:
            if type(day) is not str or date.fromisoformat(day).isoformat() != day:
                raise RI.Denied()
        except ValueError:
            raise RI.Denied() from None
    return value


def _period(args, data):
    """与经营报告口径一致。显式指定的某一天落在该期内，未指定日期只收上一完整期。"""
    from datetime import timedelta
    from calendar import monthrange
    try:
        today = date.fromisoformat(data["截至"])
        kind = args["kind"]
        if args.get("date"):
            day = date.fromisoformat(args["date"])
        elif kind == "日":
            day = today - timedelta(days=1)
        elif kind == "周":
            day = today - timedelta(days=today.weekday() + 1)
        else:
            day = today.replace(day=1) - timedelta(days=1)
        if kind == "日":
            start, stop = day, day
        elif kind == "周":
            start = day - timedelta(days=day.weekday())
            stop = start + timedelta(days=6)
        else:
            start, stop = day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1])
        expected = f"{start} ~ {min(stop, today)}"
        if stop >= today:
            expected += "(这一期还没过完,截到今天)"
        return (start <= today and today.isoformat() == data["截至"]
                and data["区间"] == expected and data["种类"] == kind)
    except (KeyError, ValueError, TypeError, OverflowError):
        return False



def _next(c, profile, number=None):
    if not profile.get("shop_digest"):
        raise RI.Denied()
    staff = check_member(c, profile)
    lock = number is not None
    extra = (" and b.id=:number for update of x,b for share of v,m,a,e"
             # 新取数仅接当天受理的任务。跨日前已取到的回执仍须通过原票据与原日期校验。
             if lock else """ and x.created_at >= (date_trunc('day', statement_timestamp()
                                at time zone 'Asia/Shanghai') at time zone 'Asia/Shanghai')
                              order by b.created_at,b.id limit 1""")
    row = c.execute(text(_QUERY + extra), dict(profile, number=number)).mappings().first()
    if not row:
        return None
    args = _args(row["arguments_snapshot"])
    # 以受理当日和定时器的闭区间为准。不能让客户端自行挑选业务日或退回上一年。
    window = {"种类": row["cadence"], "截至": row["business_day"],
              "区间": f"{row['period_start']} ~ {row['period_stop']}"}
    if (not _period({"kind": args["kind"]},window) or not _period(args,window)):
        raise RI.Denied()
    raw = json.dumps([RI.fingerprint(profile), dict(row), staff], sort_keys=True, allow_nan=False)
    return {"call": row["id"], "ticket": hashlib.sha256(raw.encode()).hexdigest(),
            "staff": staff, "args": args, "run": row["execution_run_id"], "window": window}


@router.get(前缀 + "/store-report-sync/next")
def take(project_id: str, request: Request):
    try:
        scope = RI.authorize(project_id, request)
        with 连接() as c:
            item = _next(c, scope)
        reply = {"scope": RI.fingerprint(scope), "item": item}
        if item:
            reply["business_day"] = item["window"]["截至"]
            del item["run"], item["window"]
        return reply
    except RI.Denied:
        raise restricted() from None


async def _receipt(request):
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > MAX_RECEIPT:
            raise RI.Denied()
        raw.extend(part)
    try:
        msg = json.loads(raw.decode(), object_pairs_hook=RI._unique)
        if type(msg) is not dict or set(msg) != {"call", "ticket", "data"}:
            raise RI.Denied()
        if type(msg["call"]) is not str or not re.fullmatch("[A-Za-z0-9_-]{1,160}", msg["call"]):
            raise RI.Denied()
        if type(msg["ticket"]) is not str or not re.fullmatch("[a-f0-9]{64}", msg["ticket"]):
            raise RI.Denied()
        data = msg["data"]
        if (type(data) is not dict or not all(type(data.get(k)) is str and data[k].strip()
                                            for k in ("种类", "范围", "区间", "截至"))
                or data["范围"] == "全部门店" or type(data.get("期内")) is not dict
                or type(data.get("存量(截至今天)")) is not dict or "error" in data):
            raise RI.Denied()
        normalized = json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True).encode()
        if b"\\u0000" in normalized:
            raise RI.Denied()
        return msg, hashlib.sha256(normalized).hexdigest()[:16]
    except (TypeError, ValueError, RecursionError):
        raise RI.Denied() from None


@router.post(前缀 + "/store-report-sync/ack")
async def accept(project_id: str, request: Request):
    try:
        RI.authorize(project_id, request)
        msg, digest = await _receipt(request)
        with 事务() as c:
            scope = RI.authorize(project_id, request)
            item = _next(c, scope, msg["call"])
            if (not item or not hmac.compare_digest(item["ticket"], msg["ticket"])
                    or not hmac.compare_digest(RI.shop_digest(msg["data"]["范围"]),scope["shop_digest"])
                    or any(msg["data"].get(k) != v for k,v in item["window"].items())):
                raise RI.Denied()
            if scope != RI.authorize(project_id, request) or check_member(c, scope) != item["staff"]:
                raise RI.Denied()
            output = {"数据":msg["data"], "指纹":digest, "是新执行的":True, "结果":"已执行「store_report」"}
            changed = c.execute(text("""
                update bridge_calls set status='已执行', result_output=cast(:out as jsonb),
                       acked_at=now(), updated_at=now(), revision=revision+1
                 where project_id=:p and id=:i and status='待执行' and acked_at is null"""),
                dict(p=project_id, i=item["call"], out=json.dumps(output)))
            if changed.rowcount != 1:
                raise RI.Denied()
            job, _ = RR.排恢复(c, project_id=project_id, run_id=item["run"],
                             为什么="门店报告专用回执", 谁=scope["service"])
            queued = c.execute(text("select status='queued' from execution_runs where project_id=:p and id=:i"),
                               dict(p=project_id, i=item["run"])).scalar()
            if not job or queued is not True:
                raise RI.Denied()
            # 与桥签收、任务排队同一事务。只记摘要与内部关联键，不存报告原文。
            proof = _proof(msg)
            recorded = c.execute(text("""
                insert into audit_events (id,organization_id,project_id,actor,action,
                          target_ref,environment,at,result,reason,created_at,created_by)
                select :id, x.organization_id,x.project_id,:actor,'workflow.report.received',
                       cast(:ref as jsonb),x.environment,now(),'ok','报告取数已签收并安排恢复',now(),:actor
                from execution_runs x where x.project_id=:p and x.id=:run returning id
            """),dict(id="aud_"+proof,actor=scope["service"],p=project_id,run=item["run"],
                      ref=json.dumps({"scope":RI.fingerprint(scope),"call":item["call"],"job":job}))).scalar()
            if recorded != "aud_"+proof:
                raise RI.Denied()
        return {"scope":RI.fingerprint(scope), "ticket":item["ticket"], "proof":proof, "accepted":True}
    except RI.Denied:
        raise restricted() from None


def _proof(payload):
    return hashlib.sha256(json.dumps(payload,sort_keys=True,allow_nan=False).encode()).hexdigest()


@router.post(前缀 + "/store-report-sync/receipt")
async def verify_receipt(project_id: str, request: Request):
    """只读核对当前专用身份的签收。请求体仅含摘要，避免在 URL 中留下标识。"""
    try:
        RI.authorize(project_id,request)
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > 256:
                raise RI.Denied()
            raw.extend(part)
        body = json.loads(raw.decode(),object_pairs_hook=RI._unique)
        if (type(body) is not dict or set(body) != {"proof"} or type(body["proof"]) is not str
                or not re.fullmatch("[a-f0-9]{64}",body["proof"])):
            raise RI.Denied()
        scope = RI.authorize(project_id,request)
        if not scope.get("shop_digest"):
            raise RI.Denied()
        with 连接() as c:
            check_member(c,scope)
            confirmed = c.execute(text("""
                select 1 from audit_events a
                  join bridge_calls b on b.project_id=a.project_id and b.organization_id=a.organization_id
                     and b.id=a.target_ref->>'call' and b.status='已执行' and b.acked_at is not null
                     and b.tool_name='store_report' and b.archived_at is null
                 where a.project_id=:p and a.actor=:actor and a.id=:id and a.result='ok'
                   and a.action='workflow.report.received' and a.target_ref->>'scope'=:scope
            """),dict(p=project_id,actor=scope["service"],id="aud_"+body["proof"],scope=RI.fingerprint(scope))).scalar()
        return {"scope":RI.fingerprint(scope),"proof":body["proof"],"accepted":confirmed == 1}
    except (ValueError, RI.Denied):
        raise restricted() from None
