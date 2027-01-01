"""场景回放(12-04,复审 V3 第 5.7 条,试点准备)—— 取数 / 发起在这里,比较口径在 replay_flow.py,判官在 replay_judge.py。

  GET  /replays     日报 / 派单 / 商机三个场景:各有几条历史运行能回放、最近一批回放的逐条结论(一致 / 有出入 / 没法比)
  POST /replays     给一个场景发起一批回放:抽最近 N 条历史运行,用**现在的生产版本**各重跑一遍

回放怎么跑(worker `_工具` / `_回放快照`,runner 的 `回放决定`):模型**真调(花钱)**;读取类取数不发给澜绣,喂回源运行当时的返回;
写入只演练;人工核对照源运行当时的决定走。**不建新表**:一批回放就是一组普通运行,来源上记着跑法「回放」、源运行、批号;
判官的结论记成这次运行的一条事件(replay.judged)。

哪些历史运行算「能回放」:这条流程的整条运行、成功、真模型跑的、跑法是「正常」或「连接测试」、至少有一次取数回执(有快照可喂),
而且步骤输出里没有演示模型的字样(连接是演示版的那种「成功」不算样本)。派单这类没有历史的,先用「连接测试」跑几次造样本(用户 12-03 拍)。
"""
import json as _json
import uuid as _uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from db import 连接, 事务
from deps import 身份, 取身份, 要权限, _错
import replay_flow as F
import readiness_flow as R

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"
终态 = ("succeeded", "failed", "cancelled", "incomplete")
能当样本的跑法 = ("正常", "连接测试")


def _要能看():
    async def _(me: 身份 = Depends(取身份)):
        行, 为什么 = me.能("查看有权配置")
        if not 行:
            raise _错(403, "FORBIDDEN", "你的角色不能看场景回放", 为什么)
        return me
    return _


def _场景的流程(c, project_id, 点名=None):
    """→ {场景: 流程 或 None}。认法和运行就绪页同一份(readiness_api._各流程 + readiness_flow.场景们)。
    一个场景有几条流程时取有生产版本的第一条;`点名` 给了工作流 id 就只认它(它得属于那个场景,否则那个场景是 None)。"""
    import readiness_api as RD
    流程们 = RD._各流程(c, project_id)
    出 = {}
    for 场景, 口 in R.场景们.items():
        命中 = [f for f in 流程们 if f["工具名"] & set(口["认"])]
        if 点名 and any(f["id"] == 点名 for f in 命中):
            命中 = [f for f in 命中 if f["id"] == 点名]
        命中.sort(key=lambda f: 0 if f["生产"] else 1)
        出[场景] = 命中[0] if 命中 else None
    return 出


def _场景的各流程(c, project_id, 点名=None):
    """→ {场景: [流程…]},给页面列行用:**发到生产的每条流程各一行**(像运行就绪页)。
    12-04 真实项目里日报有两条发到生产的流程(1 条样本 / 13 条样本),只取第一条时另一条在页面上看不见、也发起不了。
    一条发到生产的都没有 → 给命中的第一条(行上会写「还没发布到生产」);一条都没命中 → [None]。
    `点名` 的那条即使没发生产也列出来(它得属于那个场景)。"""
    import readiness_api as RD
    流程们 = RD._各流程(c, project_id)
    出 = {}
    for 场景, 口 in R.场景们.items():
        命中 = [f for f in 流程们 if f["工具名"] & set(口["认"])]
        列 = [f for f in 命中 if f["生产"] or (点名 and f["id"] == 点名)]
        出[场景] = 列 or (命中[:1] if 命中 else [None])
    return 出


def _有东西可看的(c, project_id):
    """→ 真跑成功过、或被回放过的工作流 id 集合(一条查询)。
    只有这些流程才可能有样本或回放批次;其余的行一定是「能回放 0、没回放过」,不必逐条去算。
    12-06:演示项目里端到端测试留下 97 条发到生产的商机流程,逐条算要 15 秒,验收页一直停在「加载中」。"""
    return {r[0] for r in c.execute(text("""
        select distinct definition_ref->>'id' from execution_runs
         where project_id=:p and ((status='succeeded' and execution_mode='live') or definition_ref->>'跑法' = '回放')"""),
        {"p": project_id})}


def _各行(c, project_id, 点名=None):
    """→ (行们, {场景: 没列出的条数})。一个场景:有样本或回放过的生产流程各一行;一条都没有 → 仍给一行(点名的那条,否则第一条),
    好让页面说出「为什么不能回放」。其余发到生产、但没有任何东西可看的流程只报个数,不逐条列。"""
    流 = _场景的各流程(c, project_id, 点名)
    可看 = _有东西可看的(c, project_id)
    行们, 没列 = [], {}
    for 场景 in R.场景们:
        候 = 流[场景]
        算 = [f for f in 候 if f and (f["id"] in 可看 or f["id"] == 点名)]
        行 = [一个场景(c, project_id, 场景, f) for f in 算]
        留 = [x for x in 行 if x["能回放"] or x["批"] or x["工作流id"] == 点名]
        if not 留:
            留 = 行[:1] or [一个场景(c, project_id, 场景, 候[0])]
        行们 += 留
        没列[场景] = max(0, len([f for f in 候 if f]) - len(留))
    return 行们, 没列


def _能回放的(c, project_id, wid, 条数):
    """这条流程最近的、能当样本的历史运行(新的在前)。"""
    return [dict(x) for x in c.execute(text("""
        select x.id, x.created_at, x.input_snapshot, x.definition_ref, x.trace_id
          from execution_runs x
         where x.project_id=:p and x.definition_ref->>'id' = :w and x.status='succeeded' and x.execution_mode='live'
           and coalesce(x.definition_ref->>'跑法', '正常') = any(:法)
           and coalesce(x.definition_ref->>'kind', '') in ('graph_draft', 'workflow_version')
           and x.definition_ref->>'node_id' is null
           and exists (select 1 from bridge_calls b where b.project_id=x.project_id and b.execution_run_id=x.id and b.status='已执行')
           and not exists (select 1 from run_steps s where s.project_id=x.project_id and s.execution_run_id=x.id
                                                       and s.output_ref like '%[mock%')
         order by x.created_at desc limit :n"""), {"p": project_id, "w": wid, "法": list(能当样本的跑法), "n": 条数}).mappings()]


def _节点的写入工具(c, project_id, 节点们):
    """{node_id: 工具名} —— 只收**写入类**工具步骤(读写登记不明的按写入,和 worker 同一条)。"""
    import dsl as _DS
    ids = {n["id"]: (n.get("config") or {}).get("tool_version_id") for n in (节点们 or []) if n.get("type") == "tool"}
    if not ids:
        return {}
    rs = {x["id"]: x for x in c.execute(text("""select v.id, d.name, v.side_effect_type from tool_versions v join tool_definitions d
                                                  on d.project_id=v.project_id and d.id=v.tool_definition_id
                                                 where v.project_id=:p and v.id = any(:ids)"""),
                                        {"p": project_id, "ids": sorted({v for v in ids.values() if v})}).mappings()}
    return {n: rs[t]["name"] for n, t in ids.items() if t in rs and rs[t]["side_effect_type"] != _DS.只读}


def _读(串):
    try:
        v = _json.loads(串) if 串 else None
    except ValueError:
        v = None
    return v if isinstance(v, dict) else None


def _步们(c, project_id, run_id, 写入工具):
    出 = []
    for s in c.execute(text("""select node_id, kind, status, branch_key, input_ref, output_ref, error_code, error_detail
                                 from run_steps where project_id=:p and execution_run_id=:r
                                order by started_at nulls last, created_at, id"""), {"p": project_id, "r": run_id}).mappings():
        步 = {"node_id": s["node_id"], "kind": s["kind"], "status": s["status"], "branch_key": s["branch_key"],
              "output": _读(s["output_ref"]), "写入": None, "error_code": s["error_code"], "error_detail": s["error_detail"]}
        if s["kind"] == "tool" and s["node_id"] in 写入工具 and s["status"] == "succeeded":
            步["写入"] = (写入工具[s["node_id"]], _读(s["input_ref"]) or {})
        出.append(步)
    # 挂起再恢复的那一步会以成功再出现一次(同一步两行:waiting → succeeded),只留最后一次的终态
    末 = {}
    for i, s in enumerate(出):
        if s["status"] in ("waiting_external", "waiting_approval", "running"):
            continue
        末.setdefault(s["node_id"], []).append(i)
    留 = sorted(i for 们 in 末.values() for i in 们)
    return [出[i] for i in 留]


def _版本节点(c, project_id, 来源):
    if (来源 or {}).get("version_id"):
        return c.execute(text("select nodes from workflow_versions where project_id=:p and id=:i"),
                         {"p": project_id, "i": 来源["version_id"]}).scalar() or []
    # 草稿试运行:当时那份草稿没单独留底,拿现在的草稿认「哪几步是写入」(节点号对得上的才认得出;对不上的那一步按非写入比)
    d = c.execute(text("select definition from graph_drafts where project_id=:p and workflow_id=:i"),
                  {"p": project_id, "i": (来源 or {}).get("id")}).scalar() or {}
    return d.get("nodes") or []


def _一致依据(结):
    """只有确实逐段获得肯定判定时才展示语义核对。空值不等于模型通过。"""
    if 结.get("结论") != F.一致:
        return None
    待核 = 结["要判官的"]
    if not 待核:
        return "文字相同" if 结["文字对"] else "无文本比对"
    判定 = 结.get("判官们") or {}
    if all((判定.get(标) or (None,))[0] is True for 标 in 待核):
        return "语义一致"
    return None


def 比一对(c, project_id, 源, 新):
    """源 / 新 = execution_runs 行(id, status, definition_ref)。→ replay_flow.判一条 的结果 + {文字对: [标签], 要判官的: [标签]}。"""
    源写 = _节点的写入工具(c, project_id, _版本节点(c, project_id, 源["definition_ref"]))
    新写 = _节点的写入工具(c, project_id, _版本节点(c, project_id, 新["definition_ref"]))
    甲, 乙 = _步们(c, project_id, 源["id"], 源写), _步们(c, project_id, 新["id"], 新写)
    败 = next((s for s in reversed(乙) if s["status"] == "failed"), None)
    新运行 = {"status": 新["status"], "失败码": 败 and 败["error_code"],
              "失败说明": 败 and ((败["error_detail"] or {}).get("消息") or 败["error_code"])}
    判官们, 判过 = {}, False
    for e in c.execute(text("""select payload from run_events where project_id=:p and execution_run_id=:r and event_type='replay.judged'
                                order by seq"""), {"p": project_id, "r": 新["id"]}).scalars():
        判过 = True
        for x in (e or {}).get("判们") or []:
            判官们[x["标签"]] = (x.get("一致"), x.get("理由") or "")
    if 新["status"] not in 终态 or 新运行["失败码"] in F.没快照的码:
        return dict(F.判一条(新运行, [], [], {}), 文字对=[], 要判官的=[], 成对文字=[])
    # 回放没跑完整(失败)时,只比到它停下之前走过的步骤:源运行后面那些步骤「现在没走」本身就是出入,比动作 会列出来
    对, 比不了 = F.文字对们(甲, 乙)
    结 = F.判一条(新运行, F.比动作(甲, 乙), 对, 判官们, 比不了)
    if 判过:
        结["等判官"] = False          # 判官那一步已经过了一遍:还悬着的就是「没判出来」,不会再有新结果
    return dict(结, 文字对=[x[0] for x in 对], 要判官的=F.要判官的(对), 成对文字=对, 判官们=判官们)


def _批们(c, project_id, wid):
    """这条流程的回放运行,按批归拢(新批在前)。"""
    rs = c.execute(text("""select id, status, definition_ref, created_at, created_by, trace_id from execution_runs
                            where project_id=:p and definition_ref->>'id' = :w and definition_ref->>'跑法' = '回放'
                            order by created_at desc limit 200"""), {"p": project_id, "w": wid}).mappings().all()
    批 = {}
    for x in rs:
        批.setdefault(((x["definition_ref"] or {}).get("回放") or {}).get("批"), []).append(dict(x))
    return 批


def 一个场景(c, project_id, 场景, f):
    口 = R.场景们[场景]
    if not f:
        return {"场景": 场景, "说法": 口["说法"], "工作流id": None, "能回放": 0, "批": None,
                "不能回放的原因": f"项目里还没有用到「{'/'.join(口['认'])}」的工作流"}
    源们 = _能回放的(c, project_id, f["id"], F.每场景条数)
    出 = {"场景": 场景, "说法": 口["说法"], "工作流id": f["id"], "工作流": f["名"],
          "生产版本": (f["生产"] or {}).get("版本号"), "能回放": len(源们), "批": None, "不能回放的原因": None}
    if not f["生产"]:
        出["不能回放的原因"] = "还没发布到生产 —— 回放比的是「历史运行」和「现在的生产版本」"
    elif not 源们:
        出["不能回放的原因"] = "还没有能当样本的历史运行(要真模型跑成功、有取数记录)—— 先用「连接测试」或「正常」跑法跑几次"
    批 = _批们(c, project_id, f["id"])
    if 批:
        批号 = next(iter(批))            # _批们 按时间倒序,第一个就是最近一批
        条们 = []
        for 新 in sorted(批[批号], key=lambda x: x["created_at"]):
            源id = ((新["definition_ref"] or {}).get("回放") or {}).get("源")
            源 = c.execute(text("select id, status, definition_ref, created_at from execution_runs where project_id=:p and id=:i"),
                           {"p": project_id, "i": 源id}).mappings().first()
            if not 源:
                条们.append({"源运行": 源id, "回放运行": 新["id"], "结论": F.没法比, "原因": ["源运行找不到了"], "还在跑": False})
                continue
            结 = 比一对(c, project_id, dict(源), 新)
            条们.append({"源运行": 源id, "源运行时间": 源["created_at"].isoformat(), "回放运行": 新["id"], "回放状态": 新["status"],
                         "结论": 结["结论"], "原因": 结["原因"], "还在跑": 结["还在跑"], "等判官": bool(结.get("等判官")),
                         "比了几段文字": len(结["文字对"]), "一致依据": _一致依据(结)})
        首 = min(批[批号], key=lambda x: x["created_at"])
        出["批"] = {"批号": 批号, "发起时间": 首["created_at"].isoformat(), "发起人": 首["created_by"],
                    "回放的版本": (首["definition_ref"] or {}).get("version_no"),
                    "汇总": F.汇总(条们), "条们": 条们}
    return 出


# ── 接口 ─────────────────────────────────────────────────────────────
@router.get(前缀 + "/replays")
def 场景回放(project_id: str, 工作流id: str = None, me: 身份 = Depends(_要能看())):
    """`?工作流id=`(选填):一个场景有几条流程时,看点名的那一条(不属于任何场景的 id 不起作用)。"""
    with 连接() as c:
        场景们, 没列 = _各行(c, project_id, 工作流id)
    return {"场景们": 场景们, "没列出的流程数": 没列, "每场景条数": F.每场景条数, "我能发起吗": me.能("运行编排测试")[0],
            "note": ("回放 = 拿历史运行的输入和当时取到的数据,用现在的生产版本重跑一遍再比:先核对动作和数字。可比较的文字相同时无需调用语义评审，文字不同时还需取得相应语义结论。"
                     "需要评审但未取得结论的单列「没法比」。模型是真调的(花钱);取数用当时的快照、写入只演练、人工核对照当时的决定走。"
                     "「一致」说明的是同样的数据下这一版和当时做的一样,不说明当时做对了。"
                     "数字是逐个对账的:日报这类自由文字,换了单位、挑了不同的数来写都会显示「有出入」,不一定是内容变了 —— 看「为什么」一栏列出的数再判断。"
                     "一个场景有几条发到生产的流程时,有样本或回放过的每条各一行、各自发起;一条历史运行都没有的不逐条列,只报个数。")}


@router.post(前缀 + "/replays", status_code=202)
async def 发起回放(project_id: str, request: Request, me: 身份 = Depends(要权限("运行编排测试"))):
    """`{场景, 条数(选填,1–10,默认 10), 工作流id(选填:这个场景有几条流程时点名哪一条)}`。上一批还有没跑完的 → 409(别叠着花钱)。"""
    import workflows_api as WA
    try:
        体 = await request.json()
    except Exception:
        体 = None
    if not isinstance(体, dict):
        raise _错(422, "VALIDATION", "请求体要是 JSON 对象", "见接口说明")
    场景 = 体.get("场景")
    条数 = 体.get("条数", F.每场景条数)
    坏 = {}
    if 场景 not in R.场景们:
        坏["场景"] = " / ".join(R.场景们)
    if not isinstance(条数, int) or isinstance(条数, bool) or not (1 <= 条数 <= F.每场景条数):
        坏["条数"] = f"1 到 {F.每场景条数} 的整数"
    if 坏:
        raise _错(422, "VALIDATION", "发起回放的信息不对", "见字段错误", field_errors=坏)
    with 事务() as c:
        f = _场景的流程(c, project_id, 体.get("工作流id"))[场景]
        if 体.get("工作流id") and (not f or f["id"] != 体["工作流id"]):
            raise _错(422, "VALIDATION", "点名的工作流不属于这个场景", "场景按生产版本用到的取数工具认;不点名就用这个场景里发到生产的那一条",
                      field_errors={"工作流id": f"不是「{场景}」的流程"})
        if not f or not f["生产"]:
            raise _错(409, "REPLAY_NO_PRODUCTION", f"「{场景}」还没有发布到生产的流程,没有东西可回放",
                      "先在「版本与发布」页把这条流程发到生产")
        批 = _批们(c, project_id, f["id"])
        if 批 and any(x["status"] not in 终态 for x in 批[next(iter(批))]):
            raise _错(409, "REPLAY_RUNNING", "上一批回放还没跑完", "等它跑完再发起 —— 回放是真调模型的,叠着跑就是叠着花钱")
        源们 = _能回放的(c, project_id, f["id"], 条数)
        if not 源们:
            raise _错(409, "REPLAY_NO_SAMPLE", f"「{场景}」还没有能当样本的历史运行",
                      "先用「连接测试」或「正常」跑法把这条流程真跑成功几次(要真模型、有取数记录)")
        v = c.execute(text("select * from workflow_versions where project_id=:p and id=:i"),
                      {"p": project_id, "i": f["生产"]["版本id"]}).mappings().first()
        定义 = {"definition_schema_version": v["definition_schema_version"], "kind": "workflow", "nodes": v["nodes"], "edges": v["edges"],
                "input_schema": v["input_schema"], "output_schema": v["output_schema"]}
        批号 = "rp_" + _uuid.uuid4().hex[:12]
        运行们 = []
        for 源 in 源们:
            来源 = {"kind": "workflow_version", "id": f["id"], "version_id": v["id"], "version_no": v["version_no"],
                    "跑法": "回放", "回放源": 源["id"], "回放": {"批": 批号, "源": 源["id"], "场景": 场景}}
            受 = WA._受理运行(c, me, project_id, 定义, 来源, 源["input_snapshot"] or {}, f"{批号}:{源['id']}")
            运行们.append({"源运行": 源["id"], "回放运行": 受["resource_id"]})
    return {"批号": 批号, "场景": 场景, "工作流id": f["id"], "回放的版本": v["version_no"], "条数": len(运行们), "运行们": 运行们,
            "note": f"发起了 {len(运行们)} 条回放,模型真调(花钱)、取数用当时的快照、写入只演练。跑完后在「场景回放」里看逐条结论。"}
