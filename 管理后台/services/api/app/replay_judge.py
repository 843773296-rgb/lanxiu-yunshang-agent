"""场景回放的模型判官(12-04,用户 12-03 夜拍「比较再加模型判官」)—— worker 每 60 秒那段调 `判一遍`。

跑完的回放运行,把「当时」和「现在」两段文字交给模型问一句:业务意思是不是一回事。结论记成这次回放运行的一条事件
(replay.judged,一次运行只记一条),页面取数时(replay_api.比一对)读它。
  · 动作或数字已经有出入的 → **不问判官**(结论不会变,不白花钱),照样记一条事件说明跳过了;
  · 两段一字不差的 → 不问(replay_flow.要判官的);
  · 评审连接 = 被回放那一版里第一个模型步骤用的连接(和它自己用的是同一个模型);没有模型步骤 / 连接停用 → 记「没判」;
  · 演示模型(mock)判的不算数 → 记「没判」(和评测评审同一条:演示模型说一致不能当真);
  · 看不懂判官的回答 → 记「没判出来」。**没判 / 没判出来在页面上都归「没法比」,不当成一致**(用户 12-04 拍);
  · 花费记进 usage_ledger,挂在回放运行的 trace 上。每条回放最多问 `每条最多几段` 段,超出的记「没判」。
"""
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime"))

from sqlalchemy import text

import replay_flow as F

每条最多几段 = 8      # 拍脑袋:三个场景的流程里模型写字的步骤都不超过 4 步
只判几天内的 = 7      # 拍脑袋:再早的回放没人看了,不为它花钱


def _新id(前缀字):
    return f"{前缀字}_{uuid.uuid4().hex[:12]}"


def _评审连接(c, project_id, 版本id):
    节点们 = c.execute(text("select nodes from workflow_versions where project_id=:p and id=:i"),
                     {"p": project_id, "i": 版本id}).scalar() or []
    for n in 节点们:
        cv = (n.get("config") or {}).get("connection_version_id")
        if n.get("type") in ("llm", "classifier", "extractor") and cv:
            return c.execute(text("""select cv.id 连接版本id, cv.endpoint, cv.secret_ref, cv.capabilities, mc.status, mc.adapter
                                       from connection_versions cv join model_connections mc
                                         on mc.project_id=cv.project_id and mc.id=cv.connection_id
                                      where cv.project_id=:p and cv.id=:i"""), {"p": project_id, "i": cv}).mappings().first()
    return None


def _记事件(c, r, 载荷):
    c.execute(text("select 1 from execution_runs where project_id=:p and id=:r for update"), {"p": r["project_id"], "r": r["id"]})
    c.execute(text("""
        insert into run_events (id, organization_id, project_id, execution_run_id, seq, event_type, payload, occurred_at, created_at, created_by)
        values (:i, :o, :p, :r, coalesce((select max(seq)+1 from run_events where project_id=:p and execution_run_id=:r), 1),
                'replay.judged', :pl, now(), now(), 'replay-judge')"""),
              {"i": _新id("re"), "o": r["organization_id"], "p": r["project_id"], "r": r["id"],
               "pl": json.dumps(载荷, ensure_ascii=False, default=str)})


def _判一条回放(c, r):
    import replay_api as RA
    import runtime_cfg
    源id = ((r["definition_ref"] or {}).get("回放") or {}).get("源")
    源 = c.execute(text("select id, status, definition_ref from execution_runs where project_id=:p and id=:i"),
                   {"p": r["project_id"], "i": 源id}).mappings().first()
    if not 源:
        _记事件(c, r, {"判们": [], "跳过": "源运行找不到了"})
        return "源运行找不到"
    结 = RA.比一对(c, r["project_id"], dict(源), r)
    if 结["结论"] == F.有出入:
        _记事件(c, r, {"判们": [], "跳过": "动作或数字已经有出入,不问判官"})
        return "已有出入,没问"
    文 = {标: (a, b) for 标, a, b in 结.get("成对文字") or []}
    要 = [x for x in 结.get("要判官的") or [] if x in 文]
    if not 要:
        _记事件(c, r, {"判们": [], "跳过": "没有要判的文字(没有模型写的字,或两边一字不差)"})
        return "没有要判的"
    连 = _评审连接(c, r["project_id"], (r["definition_ref"] or {}).get("version_id"))
    没判 = lambda 话: _记事件(c, r, {"判们": [{"标签": x, "一致": None, "理由": 话} for x in 要]})
    if not 连 or 连["status"] != "active":
        没判("没有可用的评审连接(这一版没有模型步骤,或它的连接停用了),没判")
        return "连接不可用"
    if (连["capabilities"] or {}).get("execution_mode") == "mock" or runtime_cfg.模型是mock():
        没判("演示模型判的不算数,没判(只证明这条判官的路接得通)")
        return "演示模型"
    import 真模型 as TM
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "knowledge"))
    import usage as UG
    判们, 账坏 = [], None
    for 标 in 要[:每条最多几段]:
        try:
            回 = TM.生成(连接=dict(连), 系统=F.判官系统提示, 用户=F.判官用户消息(*文[标]), 参数={"max_tokens": 400, "temperature": 0})
        except Exception as e:           # 一段判坏了不拖累别的段;记「没判出来」,不重试(避免反复花钱)
            判们.append({"标签": 标, "一致": None, "理由": f"判官出错:{type(e).__name__}:{str(e)[:160]}"})
            continue
        对, 理 = F.解析判官(回.get("text"))
        判们.append({"标签": 标, "一致": 对, "理由": 理, "模型": 回.get("actual_model")})
        try:
            UG.写进库(c, 组织=r["organization_id"], 项目=r["project_id"], 谁="replay-judge", 用量=回.get("usage") or {},
                    模型=回.get("actual_model"), 提供方={"anthropic-messages": "anthropic"}.get(连["adapter"], 连["adapter"]),
                    资源=UG.生成, 事件键=f"回放判官:{r['id']}:{标}", trace_id=r["trace_id"], 调用方="回放判官", _新id=_新id)
        except Exception as e:
            账坏 = f"{type(e).__name__}:{str(e)[:120]}"
    for 标 in 要[每条最多几段:]:
        判们.append({"标签": 标, "一致": None, "理由": f"这条回放要判的文字超过 {每条最多几段} 段,这一段没判"})
    载 = {"判们": 判们, "评审连接": 连["连接版本id"]}
    if 账坏:
        载["花费没记上"] = 账坏      # 不吞:页面和排查都看得到这次判官的钱没进账
    _记事件(c, r, 载)
    return f"判了 {min(len(要), 每条最多几段)} 段"


def 判一遍(项目=None, 每遍上限=5):
    """→ [(回放运行id, 结果一句话)]。每遍最多 每遍上限 条回放:判官是串行的真调用,一遍判太多会拖住 worker 那 60 秒里别的活。"""
    from db import 事务
    出 = []
    with 事务() as c:
        rs = c.execute(text("""
            select x.id, x.organization_id, x.project_id, x.status, x.definition_ref, x.trace_id
              from execution_runs x
             where x.definition_ref->>'跑法' = '回放' and x.status in ('succeeded', 'failed', 'cancelled', 'incomplete')
               and x.created_at > now() - make_interval(days => :天)
               and (cast(:p as text) is null or x.project_id=:p)
               and not exists (select 1 from run_events e where e.project_id=x.project_id and e.execution_run_id=x.id
                                                           and e.event_type='replay.judged')
             order by x.created_at limit :n
             for update of x skip locked"""), {"天": 只判几天内的, "p": 项目, "n": 每遍上限}).mappings().all()
        for r in rs:
            try:
                出.append((r["id"], _判一条回放(c, dict(r))))
            except Exception as e:       # 一条判坏了不拖累别的;记一条事件,下一遍不再重试同一条
                _记事件(c, dict(r), {"判们": [], "跳过": f"判官这一步出错:{type(e).__name__}:{str(e)[:200]}"})
                出.append((r["id"], "出错"))
    return 出
