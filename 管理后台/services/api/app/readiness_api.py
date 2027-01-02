"""运行就绪页(12-03,复审 V3 5.8「业务运行就绪页」,试点准备)—— 取数在这里,口径在 readiness_flow.py。

  GET  /readiness           日报 / 派单 / 商机三个场景各一行(+ 全项目的费用一行),每行若干项:可用 / 受限 / 未验证 + 去哪处理
  POST /readiness/waivers   给没通过的一项放行(总部管理员或店长,理由必填),记进上线验收的时间线

**只读**:不发真实业务请求、不探测连接(probe 真发请求、可能花钱)、不跑测试 —— 每一项都只读已有记录。
「开始试点」= 上线验收页设真数据导入日(acceptance_api.设试点起算日):从「未开始」设成一个日子时,
先按这里算一遍,**有没放行的受限 / 未验证就拒**(用户 12-03 拍「两种都挡」)。

判定都复用发生产那几道闸的同一份函数,不另写一套:
  发布前检查(审核 / 连接探过 / 这一版跑通过 / 停用的连接)= apps_api.发布前检查,和 _切指针 同一处;
  这一版的验证记录 = workflows_api._验证记录;定时下次 = workflows_api._定时出;费用 = acceptance_flow.判_费用(上线验收页那一项)。
"""
import datetime as _dt
import json as _json

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from db import 连接, 事务
from deps import 身份, 取身份, _错
from contract import perms as PM
import readiness_flow as R

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"
# 谁能放行 / 开始试点(用户 12-03 拍「总部管理员和店长」):管理后台没有「店长」角色 ——
# 店长签字用的是「审批工具动作」(审核发布者默认有),管理员默认有「生产审核/发布/回滚」。有其一即可。
放行能力 = ("审批工具动作", "生产审核/发布/回滚")
理由最长 = 500


def 能放行吗(me):
    return any(me.能(x)[0] for x in 放行能力)


def 要能放行():
    async def _(me: 身份 = Depends(取身份)):
        if not 能放行吗(me):
            raise _错(403, "FORBIDDEN", "放行要总部管理员或店长",
                      f"要有「{'」或「'.join(放行能力)}」其中一条;找管理员在「成员与权限」里授权")
        return me
    return _


def _要能看():
    async def _(me: 身份 = Depends(取身份)):
        行, 为什么 = me.能("查看有权配置")
        if not 行:
            raise _错(403, "FORBIDDEN", "你的角色不能看运行就绪", 为什么)
        return me
    return _


def _现在():
    return _dt.datetime.now(_dt.timezone.utc)


# ── 取数 ─────────────────────────────────────────────────────────────
def _节点工具名(c, project_id, 节点们):
    ids = sorted({(n.get("config") or {}).get("tool_version_id") for n in (节点们 or [])
                  if n.get("type") == "tool" and (n.get("config") or {}).get("tool_version_id")})
    if not ids:
        return set()
    rs = c.execute(text("""select d.name from tool_versions v join tool_definitions d
                             on d.project_id=v.project_id and d.id=v.tool_definition_id
                            where v.project_id=:p and v.id = any(:ids)"""), {"p": project_id, "ids": ids}).scalars()
    return set(rs)


def _各流程(c, project_id):
    """项目里每条没归档的工作流:生产版本(没有就用最新一版认场景)、节点、用到的工具名。"""
    import workflows_api as WA
    出 = []
    for w in c.execute(text("select id, name from workflows where project_id=:p and archived_at is null order by created_at"),
                       {"p": project_id}).mappings():
        生产 = WA._生产版本(c, project_id, w["id"])
        if 生产:
            v = c.execute(text("select id, logical_hash, nodes from workflow_versions where project_id=:p and id=:v"),
                          {"p": project_id, "v": 生产["版本id"]}).mappings().first()
        else:
            v = c.execute(text("""select id, logical_hash, nodes from workflow_versions where project_id=:p and workflow_id=:w
                                   order by version_no desc limit 1"""), {"p": project_id, "w": w["id"]}).mappings().first()
        节点们 = (v or {}).get("nodes") or []
        出.append({"id": w["id"], "名": w["name"], "生产": 生产, "版本": dict(v) if v else None,
                   "节点们": 节点们, "工具名": _节点工具名(c, project_id, 节点们)})
    return 出


def _审批人项(c, project_id, 节点们):
    """核对步骤的候选角色里,项目现在有没有在用的、真能批的成员(停用的不算;专项授权照算)。没有核对步骤 → None(不判)。"""
    角色们 = sorted({r for n in 节点们 if n.get("type") == "human"
                   for r in ((n.get("config") or {}).get("candidate_roles") or [])})
    if not 角色们:
        return None
    rs = c.execute(text("""select user_id, role, special_grants from memberships
                            where (project_id=:p or project_id is null) and status='active' and role = any(:r)"""),
                   {"p": project_id, "r": 角色们}).mappings().all()
    能批 = [x["user_id"] for x in rs if PM.判("审批工具动作", x["role"], x["special_grants"] or [])[0]]
    中 = "、".join(PM.角色中文.get(r, r) for r in 角色们)
    if 能批:
        return R.项("审批人在岗", "配置", R.可用, f"核对步骤由{中}批,在用的有 {len(能批)} 人")
    return R.项("审批人在岗", "配置", R.受限, f"核对步骤要{中}批,项目里一个在用、能批的都没有 —— 跑到核对就会停住",
               "「成员与权限」")


def _定时项(c, project_id, wid):
    import workflows_api as WA
    s = c.execute(text("select * from workflow_schedules where project_id=:p and workflow_id=:w"),
                  {"p": project_id, "w": wid}).mappings().first()
    定 = WA._定时出(c, project_id, s) if s else None
    if not 定 or not 定["开着"]:
        return R.项("定时已打开", "配置", R.受限, "定时没打开 —— 发布到生产后不会按时跑", "「版本与发布」页打开定时")
    在 = c.execute(text("""select 1 from memberships where user_id=:u and (project_id=:p or project_id is null)
                            and status='active' limit 1"""), {"u": 定["以谁的身份"], "p": project_id}).first()
    if not 在:
        return R.项("定时已打开", "配置", R.受限, f"定时以 {定['以谁的身份']} 的身份跑,而他已经不是在用的成员 —— 到点会被拒",
                   "「版本与发布」页换人重新打开定时")
    下 = (定.get("下次") or {}).get("时刻")
    return R.项("定时已打开", "配置", R.可用, f"下次 {下[:16].replace('T', ' ')}(UTC),以 {定['以谁的身份']} 的身份跑" if 下 else "定时开着",
               下次=下)


def _回退项(c, project_id, 生产):
    import release as RL
    rs = c.execute(text("""select id, approval, content_hash from release_manifests
                            where project_id=:p and application_id=:a and id<>:m and workflow_version_id is not null"""),
                   {"p": project_id, "a": 生产["应用id"], "m": 生产["清单id"]}).mappings().all()
    可回 = []
    for x in rs:
        审 = x["approval"] or {}
        if isinstance(审, str):
            审 = _json.loads(审)
        if RL.审核还算数吗(审核=审, 清单内容哈希=x["content_hash"] or "")[0]:
            可回.append(x["id"])
    if 可回:
        return R.项("可以回退", "配置", R.可用, f"有 {len(可回)} 份审核过的旧清单可以回滚")
    return R.项("可以回退", "配置", R.未验证, "没有审核过的上一版 —— 出了问题只能停用,回不到之前", "「版本与发布」页")


_实测范围 = """         where project_id=:p and kind='workflow' and execution_mode='live' and archived_at is null
           and definition_ref->>'kind'='workflow_version' and definition_ref->>'id'=:w
           and definition_hash<>''
           and definition_ref->>'node_id' is null and created_at<=:now
           and (definition_ref->>'跑法'='连接测试' or
                (coalesce(definition_ref->>'跑法','正常')='正常' and environment='production'))
           and (definition_ref->>'真实业务读写') is distinct from 'false'
           and (definition_ref->>'人工决定') is distinct from '合成'
           and not (definition_ref ? '合成用例')
           and definition_ref->>'回放源' is null and definition_ref->>'回放' is null
"""


def 同版实测(c, project_id, wid, v, 现在):
    """就绪与生产检查共享。仅比对元数据，保留失败、未完成及依赖失效的记录。"""
    import release as RL
    import workflows_api as WA
    nodes = v["nodes"] or []
    deps = sorted(set(WA._用的依赖(nodes)) | set(WA._Agent步骤的连接(c, project_id, nodes)))
    current = WA._依赖指纹(c, project_id, deps)
    legacy = WA._依赖指纹旧(c, project_id, [x for x in deps if x and not x.startswith("tool:")])
    params = {"p": project_id, "w": wid, "v": v["id"], "h": v["logical_hash"], "now": 现在}
    rows = c.execute(text("""
        select id, status, created_at, definition_ref->'依赖指纹' as dep, coalesce(definition_ref->>'跑法','正常') as mode
          from execution_runs
    """ + _实测范围 + """
           and definition_ref->>'version_id'=:v and definition_hash=:h
         order by created_at desc, id desc limit 500
    """), params).mappings()
    return [{"状态": r["status"] if RL.依赖没变吗(r["dep"], current, deps, 旧=legacy) else "依赖变化",
             "时间": r["created_at"].isoformat(), "种类": "整条流程", "模式": "live",
             "跑法": r["mode"], "运行": r["id"]} for r in rows]


def _多版实测通过(c, project_id, wid, 模型版, 快照):
    """只读列表，按冻结版本取最新一条，不能先过滤出成功再取最新。"""
    if not 模型版:
        return {}
    import release as RL
    import workflows_api as WA
    现在 = _现在()
    deps = {vid: sorted(set(WA._用的依赖(v["节点"])) | set(v["连接"])) for vid, v in 模型版.items()}
    # 只复用当前列表读取的连接依赖，工具沿用独立的运行时核对。
    tools = {d for ds in deps.values() for d in ds if d.startswith("tool:")}
    current = {**快照["当前"], **WA._依赖指纹(c, project_id, tools)}
    legacy = 快照["旧"]
    rows = c.execute(text("""
        select distinct on (v.key) v.key as vid, r.status, r.created_at, r.definition_ref->'依赖指纹' as dep
          from execution_runs r
          join jsonb_each_text(cast(:pairs as jsonb)) v
            on v.key=r.definition_ref->>'version_id' and v.value=r.definition_hash
    """ + _实测范围 + """
         order by v.key, r.created_at desc, r.id desc
    """), {"p": project_id, "w": wid, "now": 现在,
           "pairs": _json.dumps({k: v["哈希"] for k, v in 模型版.items()})}).mappings()
    out = dict.fromkeys(模型版, False)
    for row in rows:
        vid = row["vid"]
        out[vid] = (row["status"] == "succeeded" and R.新鲜吗(row["created_at"], 现在)
                    and RL.依赖没变吗(row["dep"], current, deps[vid], 旧=legacy))
    return out


def 同版实测通过(c, project_id, wid, v):
    现在 = _现在()
    records = 同版实测(c, project_id, wid, v, 现在)
    return bool(records and records[0]["状态"] == "succeeded"
                and R.新鲜吗(_dt.datetime.fromisoformat(records[0]["时间"]), 现在))


def _一条流程的项(c, project_id, 场景, f, 现在):
    import apps_api as AP
    import workflows_api as WA
    口 = R.场景们[场景]
    项们 = []
    生产 = f["生产"]
    if not 生产:
        项们.append(R.项("已发到生产", "配置", R.受限, "还没发布到生产 —— 定时和聊天接管只跑生产那一版", "「版本与发布」页"))
        return 项们
    _, 问 = AP.发布前检查(c, project_id, 生产["清单id"], "production")
    项们.append(R.项("生产版本还能发", "配置", R.受限 if 问 else R.可用,
                    ";".join(问) if 问 else f"生产是第 {生产['版本号']} 版,审核、连接、跑通、停用检查都过", "「版本与发布」页"))
    记录 = 同版实测(c, project_id, f["id"], f["版本"], 现在)
    连, 业务 = R.判_验证(记录, 现在)
    项们 += [连, 业务]
    # 只读本次成功验证的取数回执。窗口保留时间相同的行，任一未完成均不得算作成功。
    必需 = set(口["认"]) - {"save_report", "差评处置", "派补货跟进"}
    桥 = []
    if 连["状态"] == R.可用 and 连.get("运行") and 必需:
        桥 = c.execute(text("""
            select tool_name, status, created_at from (
              select tool_name, status, created_at,
                     rank() over (partition by tool_name order by created_at desc) as recent
                from bridge_calls
               where project_id=:p and execution_run_id=:r and archived_at is null
                 and tool_name=any(:tools) and created_at between :start and :now
            ) b where recent=1
        """), {"p": project_id, "r": 连["运行"], "tools": sorted(必需), "now": 现在,
               "start": 现在 - _dt.timedelta(days=R.验证有效天数)}).all()
    项们.append(R.判_桥(连, 必需, 桥, 现在))
    审 = _审批人项(c, project_id, f["节点们"])
    if 审:
        项们.append(审)
    if 口["要定时"]:
        项们.append(_定时项(c, project_id, f["id"]))
    if 口["要文档"]:
        d = None
        if 业务["状态"] == R.可用 and 业务.get("运行"):
            d = c.execute(text("""
                select status, created_at from workflow_documents
                 where project_id=:p and workflow_version_id=:v and execution_run_id=:r
                   and archived_at is null and created_at<=:now
                 order by created_at desc, (status='已存'), id desc limit 1
            """), {"p": project_id, "v": 生产["版本id"], "r": 业务["运行"], "now": 现在}).first()
        项们.append(R.判_文档({"状态": d[0], "时刻": d[1]} if d else None, 现在))
    项们.append(_回退项(c, project_id, 生产))
    return 项们


def _豁免们(c, project_id, 现在):
    rs = c.execute(text("""select created_by, created_at, note, change_snapshot from acceptance_events
                            where project_id=:p and action_code='就绪豁免' and created_at >= :起
                            order by created_at desc"""),
                   {"p": project_id, "起": 现在 - _dt.timedelta(days=R.验证有效天数)}).mappings().all()
    出 = []
    for x in rs:
        快 = x["change_snapshot"] or {}
        if isinstance(快, str):
            快 = _json.loads(快)
        出.append({**快, "时刻": x["created_at"], "谁": x["created_by"], "理由": x["note"]})
    return 出


def 算(c, project_id, 现在=None):
    """→ {行们, 挡住的, 豁免们}。开始试点那道闸和页面**共用这一处**。"""
    import acceptance_api as ACC
    import acceptance_flow as F
    现在 = 现在 or _现在()
    流程们 = _各流程(c, project_id)
    行们 = []
    for 场景, 口 in R.场景们.items():
        命中 = [f for f in 流程们 if f["工具名"] & set(口["认"])]
        if not 命中:
            行们.append({"场景": 场景, "说法": 口["说法"], "工作流id": None, "版本id": None, "工作流": None,
                       "项们": [R.项("有这条流程", "配置", R.受限, f"项目里还没有用到「{'/'.join(口['认'])}」的工作流",
                                    "「工作流」页从模板新建")]})
            continue
        for f in 命中:
            行们.append({"场景": 场景, "说法": 口["说法"], "工作流id": f["id"], "工作流": f["名"],
                       "版本id": (f["生产"] or {}).get("版本id"), "版本号": (f["生产"] or {}).get("版本号"),
                       "项们": _一条流程的项(c, project_id, 场景, f, 现在)})
    费用 = F.判_费用(ACC.本月费用(c, project_id, ACC._今天()))
    common = [R.判_费用项(费用)]
    if any(row.get("版本号") is not None for row in 行们):
        from bridge_readiness import readiness_item
        common.append(readiness_item(c, project_id, None))
    行们.append({"场景": "全项目", "说法": "项目预算与业务桥授权条件", "工作流id": None, "版本id": None, "工作流": None,
               "项们": common})
    豁免们 = _豁免们(c, project_id, 现在)
    挡 = R.挡住的(行们, 豁免们, 现在)
    for 行 in 行们:
        行["状态"] = R.行状态(行["项们"])
    return {"行们": 行们, "挡住的": 挡, "豁免们": 豁免们}


def _给人看豁免(h):
    return {k: (v.isoformat() if isinstance(v, _dt.datetime) else v) for k, v in h.items()}


# ── 接口 ─────────────────────────────────────────────────────────────
@router.get(前缀 + "/readiness")
def 运行就绪(project_id: str, me: 身份 = Depends(_要能看())):
    with 连接() as c:
        r = 算(c, project_id)
        from sync_status import diagnose
        summary = diagnose(c, project_id, me)
    return {"同步诊断": summary, "行们": r["行们"],
            "挡住的": [{"场景": a, "工作流id": b, "项": x, "状态": s, "说明": n} for a, b, x, s, n in r["挡住的"]],
            "能开始试点吗": not r["挡住的"],
            "豁免们": [_给人看豁免(h) for h in r["豁免们"]],
            "我能放行吗": 能放行吗(me),
            "有效天数": R.验证有效天数,
            "note": (f"只读:不探测连接、不跑测试。受限和未验证都挡「开始试点」,要修好或由总部管理员 / 店长逐项放行(理由必填,"
                     f"只管这一版这一项、{R.验证有效天数} 天内有效)。「连接测试」通过不等于业务验证过。")}


@router.post(前缀 + "/readiness/waivers", status_code=201)
async def 放行一项(project_id: str, request: Request, me: 身份 = Depends(要能放行())):
    """`{场景, 工作流id(全项目 / 没有流程的场景给 null), 项, 理由}`。只能放行此刻确实没通过、又还没放行的那一项。"""
    import acceptance_api as ACC
    try:
        体 = await request.json()
    except Exception:
        体 = None
    if not isinstance(体, dict):
        raise _错(422, "VALIDATION", "请求体要是 JSON 对象", "见接口说明")
    场景, wid, 项名 = 体.get("场景"), 体.get("工作流id") or None, (体.get("项") or "").strip()
    理由 = (体.get("理由") or "").strip()
    坏 = {}
    if not 理由:
        坏["理由"] = "要写 —— 放行就是认了这一项有风险照样开始,得说清为什么"
    elif len(理由) > 理由最长:
        坏["理由"] = f"最多 {理由最长} 字"
    if not 项名:
        坏["项"] = "要给"
    if 坏:
        raise _错(422, "VALIDATION", "放行信息不全", "见字段错误", field_errors=坏)
    with 事务() as c:
        r = 算(c, project_id)
        中 = [x for x in r["挡住的"] if x[0] == 场景 and x[1] == wid and x[2] == 项名]
        if not 中:
            raise _错(422, "NOT_BLOCKING", "这一项现在没有挡着开始试点", "刷新就绪页:它可能已经通过、已经放行过,或者场景 / 流程 / 项填错了")
        行 = next(x for x in r["行们"] if x["场景"] == 场景 and x.get("工作流id") == wid)
        _, _, _, 状态, 说明 = 中[0]
        快照 = {"场景": 场景, "工作流": wid, "版本id": 行.get("版本id"), "项": 项名, "当时状态": 状态, "当时说明": 说明}
        org = ACC._项目组织(c, project_id)
        ACC._记一步(c, org, project_id, me, None, "就绪豁免", 理由, 快照)
        ACC._审计(c, me, "readiness.waive", 快照, reason=理由)
    return {"放行了": 快照, "note": f"只管这条流程这一版的这一项,{R.验证有效天数} 天内有效;换了版本要重新看"}
