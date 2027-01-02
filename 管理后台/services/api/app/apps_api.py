#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""应用与发布(规格 §17.4-9;实施必须遵守第 1、2 条)。

    GET   /applications                  应用列表(**带各环境现在指着哪一版**)
    POST  /applications                  建应用
    PATCH /applications/{id}/draft       改候选配置(乐观锁)
    POST  /applications/{id}/releases    出发布候选(**冻结依赖**)
    POST  /releases/{id}/reviews         审核发布
    POST  /releases/{id}/deploy          发布(**切环境指针**)
    POST  /applications/{id}/rollbacks   回滚到历史清单
    POST  /applications/{id}/runs        按环境绑定执行

## 这一块回答的是整条链上最后一个问题:**现在给用户用的到底是哪一版**

前面几块回答的是「有哪些版本」(Prompt 版本、索引构建、模型产物……),
而它们合起来才是一次真实调用的行为。**发布清单就是那个「合起来」**,
环境指针则回答「哪一份清单正在服务」。

没有这一块,前面所有版本管理都停在「我们存了很多版本」,
而**「上周二在跑哪一版」答不出来** —— 那正是出事时唯一要问的问题。

## ⚠️ 四条硬规矩,以及它们各自靠什么成立

| 规矩 | 靠什么 |
|---|---|
| 清单里全是确切版本,不许「用最新的那个」 | **表结构**:每项依赖都是一列版本 id,`latest` 没地方放 |
| 生产只认审核过的清单 | 判据 `release.可以发布吗`,而且判的是「审的是不是**这一份**」 |
| 指针变更原子 | **事务 + 乐观锁**,不是判据 |
| 回滚是一次新的部署动作 | 只动指针 + 新记一行,**历史清单一个字不改** |

第一条最值得说:它**已经在表结构上保证了**,所以判据只需要管「这一项填没填」。
**能用约束表达的不要用判据表达** —— 判据只在有人调用它时生效,
而一个放不下「最新」的列,任何时候都放不下。

## ⚠️ 「审过」不是一个布尔

它得说得出**谁审的、审的是哪一份**。审完之后清单再变过,那次审核就作废 ——
和人工审批那边「批准之后内容有没有再变过」是同一条判据。
只存一个 `approved=true` 的话,**改完再发**这条路就是通的,而且不报错。
"""
import hashlib
import json as _json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "contract"))

from typing import Annotated
from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy import text

from db import 连接, 事务
from deps import 身份, 要权限, _错
import release as RL
import states as ST

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"


def _新id(前缀字):
    return f"{前缀字}_{uuid.uuid4().hex[:12]}"


def _哈希(d):
    return hashlib.sha256(_json.dumps(d, ensure_ascii=False, sort_keys=True)
                          .encode()).hexdigest()[:32]


def _审计(c, me, action, target, result="ok", reason=None):
    c.execute(text("""
        insert into audit_events (id, organization_id, project_id, actor, action,
            target_ref, environment, at, result, reason, created_at, created_by)
        values (:i,:o,:p,:a,:ac,cast(:t as jsonb),:e, now(), :r, :rs, now(), :a)
    """), {"i": _新id("aud"), "o": me.org_id, "p": me.project_id, "a": me.user_id,
           "ac": action, "t": _json.dumps(target, ensure_ascii=False),
           "e": os.environ.get("APP_ENV", "development"), "r": result, "rs": reason})


def _取草稿(c, project_id, aid):
    r = c.execute(text("""select id, definition, revision from application_drafts
                         where project_id=:p and application_id=:a"""),
                  {"p": project_id, "a": aid}).mappings().first()
    return dict(r) if r else None


def _审核体(原):
    """把 `release_manifests.approval` 读成 dict(或 None)。

    ⚠️ 这个转换原来**写在发布那条接口里面**,而三条读接口也要它 ——
    各自再写一遍的话,「审核长什么样」就有了四份实现,
    而它们会在某一天不一致,**且不一致的表现是界面上少显示一句话**。
    """
    if isinstance(原, str):
        try:
            原 = _json.loads(原)
        except (TypeError, ValueError):
            return None
    return 原 if isinstance(原, dict) and 原 else None


def _指针们(c, project_id, aid):
    return {r["environment"]: dict(r) for r in c.execute(text("""
        select id, environment, release_manifest_id, revision
          from environment_bindings
         where project_id=:p and application_id=:a and archived_at is null"""),
        {"p": project_id, "a": aid}).mappings()}


# ── 应用 ────────────────────────────────────────────────────────
@router.get(前缀 + "/applications")
def 应用列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """列表。**每一行都带上各环境现在指着哪一份清单** ——

    「有哪些应用」这个问题本身没什么用,**有用的是「哪一版在给用户跑」**。
    """
    with 连接() as c:
        apps = [dict(r) for r in c.execute(text("""
            select id, name, pipeline_type, revision, created_at
              from applications where project_id=:p and archived_at is null
             order by created_at"""), {"p": project_id}).mappings()]
        出 = []
        for a in apps:
            指 = _指针们(c, project_id, a["id"])
            草 = _取草稿(c, project_id, a["id"])
            问 = RL.可以出候选吗(流水线=a["pipeline_type"],
                            草稿=(草 or {}).get("definition") or {})
            出.append({
                "id": a["id"], "名字": a["name"], "流水线": a["pipeline_type"],
                "revision": a["revision"],
                "各环境指着哪一版": {e: v["release_manifest_id"] for e, v in 指.items()} or None,
                "候选能出清单吗": not 问,
                "候选还差什么": 问 or None,
            })
    return {"条数": len(出), "应用": 出,
            "note": ("`各环境指着哪一版` 为空 = **这个应用还没有任何一版在跑** —— "
                     "和「跑的是最新的那一版」完全不是一回事")}


@router.get(前缀 + "/applications/{aid}")
def 应用详情(project_id: str, aid: str,
         me: 身份 = Depends(要权限("查看有权配置"))):
    """一个应用的详情。**各环境指针连 revision 一起给。**

    ⚠️ **revision 必须给出来,这不是顺手加的字段。**
    `POST /releases/{id}/deploy` 用它做 `If-Match`;而在这条接口之前,
    这个数**任何地方都拿不到**(`_指针们()` 读到了它,列表接口把它丢掉了)。
    拿不到就只能不带 `If-Match` 发 —— 而那正是
    「两个人同时发布不同版本、后到的悄悄覆盖先到的、**两边都收到成功**」那条路。
    """
    with 连接() as c:
        a = c.execute(text("""select id, name, pipeline_type, revision, created_at
                             from applications
                            where project_id=:p and id=:i and archived_at is null"""),
                      {"p": project_id, "i": aid}).mappings().first()
        if not a:
            raise _错(404, "NOT_FOUND", f"没有应用 {aid}", "回列表重新进入")
        a = dict(a)
        指 = _指针们(c, project_id, aid)
        草 = _取草稿(c, project_id, aid)
        定义 = (草 or {}).get("definition") or {}
        问 = RL.可以出候选吗(流水线=a["pipeline_type"], 草稿=定义)
        # 每个环境现在指着哪一份,以及**那一份是什么内容** ——
        # 规格 §13.3 要的是「左:当前生产清单 / 右:候选清单」,
        # 只给一个 id 的话左边那栏没东西可画。
        环境们 = {}
        for e, v in 指.items():
            清单 = None
            if v.get("release_manifest_id"):
                m = c.execute(text("""select * from release_manifests
                                     where project_id=:p and id=:i"""),
                              {"p": project_id,
                               "i": v["release_manifest_id"]}).mappings().first()
                if m:
                    清单 = {k: dict(m).get(k) for k, _ in RL.依赖项}
            环境们[e] = {"绑定id": v["id"], "指着哪一版": v.get("release_manifest_id"),
                       "revision": v.get("revision"),
                       "那一版的内容": 清单}
    return {
        "id": a["id"], "名字": a["name"], "流水线": a["pipeline_type"],
        "revision": a["revision"],
        "各环境": 环境们 or None,
        "候选": {k: (定义.get(k) or None) for k, _ in RL.依赖项},
        # ⚠️ **草稿有它自己的 revision,和应用的 revision 不是一个数。**
        # 改候选(`PATCH .../draft`)的 `If-Match` 认的是**这一个**。
        # 2026-09-29 写测试时当场栽了一次:拿应用的 revision 去改候选 → 409。
        # 这是和上面那个指针 revision **一模一样的洞** ——
        # 一个界面上必须有、而任何读接口都拿不到的数。
        #
        # ⚠️ **null 不是「还没有草稿」这个正常状态,是数据异常。**
        # 这条注释的第一版写的是「为 null = 还没有草稿(第一次 PATCH 不带 If-Match)」——
        # 而 `建应用` 会**同时**插入草稿行(revision 1),`PATCH draft` 又
        # **无条件要求 If-Match**(不带就 409 IF_MATCH_REQUIRED)。
        # 也就是说那个状态**根本不会出现**,而按它写出来的前端分支永远走不到。
        # > 一段描述不存在状态的说明,会让下一个人照着它写出走不到的分支 ——
        # > 而那个分支真被触发的那天,它做的事是错的。
        # 所以现在它的含义是:**草稿行丢了**(数据异常),界面该当场说出来,
        # 而不是拿它去猜一个「第一次」。
        "候选revision": (草 or {}).get("revision"),
        "候选能出清单吗": not 问,
        "候选还差什么": 问 or None,
        "note": ("**这一页有两个 revision,别混。** "
                 "`各环境[环境].revision` 作为 `If-Match`，已有绑定还需在正文带绑定id。"
                 "`候选revision` 是改候选要带的那个 —— 它们各自独立地涨。"
                 "`候选revision` 为 null = **草稿行丢了(数据异常)** —— "
                 "建应用时就会建出草稿(revision 1),而改候选**无条件要 If-Match**,"
                 "所以正常情况下它永远是个数字。"
                 "`各环境` 为空 = 这个应用**还没有任何一版在跑**,"
                 "和「跑的是最新那一版」完全不是一回事"),
    }


@router.post(前缀 + "/applications/{aid}/archive")
async def 归档应用(project_id: str, aid: str, request: Request, me: 身份 = Depends(要权限("生产审核/发布/回滚"))):
    """归档一个**不挂工作流**的应用,行不删(出过的清单、跑过的运行、调用记录都还指着它)。

    2026-11-17 加:端到端(发布流程 / 发布链页面)每跑一轮各建一个夹具应用,没有归档口就只能留着 —— 正式项目里
    堆到 1100 个,「应用与发布」页渲染超时,页面冒烟连红两页。挂着工作流的应用跟工作流一起归档(workflows_api.归档工作流),
    这里只收**没有 workflow_id** 的;挂着的请走工作流那个口,两处规则不抄两份。

    一道闸,不过就 409、什么都不改:还有**没吊销的访问密钥**绑在它上面(外面的系统还能调)。
    环境指针不拦:归档的意思正是「这个应用不再给用户跑」,指针留在行上只当历史。要写理由(进审计)。已归档再点:什么都不改,照实说。"""
    体 = await request.json() if await request.body() else {}
    理由 = (体.get("理由") or "").strip()
    if len(理由) < 2:
        raise _错(422, "VALIDATION", "要写归档理由", "比如「e2e 测试残留」「应用已停用」", field_errors={"理由": "必填"})
    with 事务() as c:
        a = c.execute(text("""select id, name, workflow_id, archived_at from applications
                               where project_id=:p and id=:i for update"""),
                      {"p": project_id, "i": aid}).mappings().first()
        if not a:
            raise _错(404, "NOT_FOUND", f"没有应用 {aid}", "回列表重新进入")
        if a["archived_at"]:
            return {"id": aid, "已归档": True, "note": "早就归档了,这次什么都没改"}
        if a["workflow_id"]:
            raise _错(409, "APPLICATION_HAS_WORKFLOW", "这个应用挂在一条工作流上,要连工作流一起归档",
                      f"走 POST /workflows/{a['workflow_id']}/archive(它会连带归档这个应用)")
        钥 = c.execute(text("""select count(*) from access_keys where project_id=:p and application_id=:i
                                and revoked_at is null and archived_at is null
                                and (expires_at is null or expires_at > now())"""),
                       {"p": project_id, "i": aid}).scalar()
        if 钥:
            raise _错(409, "APPLICATION_HAS_LIVE_KEYS", f"还有 {钥} 把访问密钥没吊销,外面的系统还能调它",
                      "先在「访问接口」里把这些密钥吊销(要写理由),再来归档")
        c.execute(text("""update applications set archived_at=now(), updated_at=now(), revision=revision+1
                           where project_id=:p and id=:i"""), {"p": project_id, "i": aid})
        _审计(c, me, "application.archive", {"application_id": aid, "name": a["name"]}, reason=理由)
    return {"id": aid, "已归档": True, "note": "不在列表里了;出过的清单、跑过的运行、调用记录照样能打开"}


@router.get(前缀 + "/applications/{aid}/releases")
def 发布清单历史(project_id: str, aid: str,
           me: 身份 = Depends(要权限("查看有权配置"))):
    """这个应用出过的发布清单,新的在前。

    ⚠️ 每一行都带 **「这次审核还算不算数」** 和 **「哪些环境现在指着它」**。

    为什么不只给 `approval` 原样:审核记的是「**审的哪一份内容**」(比内容哈希),
    界面自己去比哈希的话,那条规矩就变成了每个前端各实现一遍 ——
    **一条只写在一个地方的规矩,拦不住第二个读它的人**。
    """
    with 连接() as c:
        if not c.execute(text("""select 1 from applications
                               where project_id=:p and id=:i and archived_at is null"""),
                         {"p": project_id, "i": aid}).first():
            raise _错(404, "NOT_FOUND", f"没有应用 {aid}", "回列表重新进入")
        指反 = {}
        for e, v in _指针们(c, project_id, aid).items():
            if v.get("release_manifest_id"):
                指反.setdefault(v["release_manifest_id"], []).append(e)
        出 = []
        for m in c.execute(text("""select * from release_manifests
                                 where project_id=:p and application_id=:a
                                 order by created_at desc"""),
                           {"p": project_id, "a": aid}).mappings():
            m = dict(m)
            算数, 为什么 = RL.审核还算数吗(审核=_审核体(m.get("approval")),
                                   清单内容哈希=m.get("content_hash"))
            出.append({
                "id": m["id"], "内容哈希": m.get("content_hash"),
                "出清单时间": m.get("created_at"), "出清单的人": m.get("created_by"),
                "审核": _审核体(m.get("approval")),
                "这次审核还算数吗": 算数, "为什么": None if 算数 else 为什么,
                "哪些环境指着它": 指反.get(m["id"]) or None,
                "清单": {k: m.get(k) for k, _ in RL.依赖项},
            })
    return {"条数": len(出), "清单们": 出,
            "note": ("`哪些环境指着它` 为空 = **这一份从来没上过线**(或者已经被换下来了)。"
                     "`这次审核还算数吗` 判的是「**审的是不是这一份**」,"
                     "不是「审过没有」—— 清单是不可变的,所以一旦审过就永远算数;"
                     "而另出一份新清单要**重新审**")}


@router.get(前缀 + "/releases/{rid}")
def 发布清单详情(project_id: str, rid: str,
           me: 身份 = Depends(要权限("查看有权配置"))):
    """一份发布清单。**含审核结论,以及那次审核还算不算数。**

    ⚠️ 只把 `approval` 原样丢出去的话,界面上只能显示「审过了」——
    而「审过了」和「审的是这一份」不是一回事,
    **这两者在界面上长得一模一样,而后者才是生产能不能发的判据**。
    """
    with 连接() as c:
        m = c.execute(text("""select * from release_manifests
                             where project_id=:p and id=:i"""),
                      {"p": project_id, "i": rid}).mappings().first()
        if not m:
            raise _错(404, "NOT_FOUND", f"没有发布清单 {rid}",
                      "回应用详情重新进入")
        m = dict(m)
        审核 = _审核体(m.get("approval"))
        算数, 为什么 = RL.审核还算数吗(审核=审核, 清单内容哈希=m.get("content_hash"))
        指着它的 = [e for e, v in _指针们(c, project_id, m["application_id"]).items()
                 if v.get("release_manifest_id") == rid]
    return {
        "id": m["id"], "application_id": m["application_id"],
        "内容哈希": m.get("content_hash"),
        "出清单时间": m.get("created_at"), "出清单的人": m.get("created_by"),
        "清单": {k: m.get(k) for k, _ in RL.依赖项},
        "审核": 审核,
        "这次审核还算数吗": 算数, "为什么": None if 算数 else 为什么,
        "哪些环境指着它": 指着它的 or None,
        "note": ("**清单写下就不许改** —— 所以这一份的内容哈希永远是这个,"
                 "一旦审过就永远算数。改候选会另出一份新清单,那一份要重新审。"
                 "`这次审核还算数吗` 是 false 时,`为什么` 说清是"
                 "「还没审」「审的是驳回」还是「审的是另一份内容」"),
    }


@router.post(前缀 + "/applications", status_code=201)
async def 建应用(project_id: str, request: Request,
           me: 身份 = Depends(要权限("改 Prompt/知识候选"))):
    体 = await request.json()
    名 = (体.get("名字") or 体.get("name") or "").strip()
    流水线 = (体.get("流水线") or 体.get("pipeline_type") or "").strip()
    坏 = {}
    if not 名: 坏["名字"] = "必填"
    if 流水线 not in RL.流水线们:
        坏["流水线"] = f"只收 {list(RL.流水线们)}"
    wid = (体.get("工作流") or 体.get("workflow_id") or "").strip() or None
    if 流水线 == "workflow" and not wid:
        坏["工作流"] = "流水线是「工作流」时必填 —— 这个应用发布的是哪条工作流"
    if 流水线 != "workflow" and wid:
        坏["工作流"] = "只有流水线是「工作流」的应用才对应一条工作流"
    if 坏:
        raise _错(422, "VALIDATION", "字段不合格", "名字和流水线都要给", field_errors=坏)
    aid = _新id("app")
    with 事务() as c:
        org = c.execute(text("select organization_id from projects where id=:p"),
                        {"p": project_id}).scalar()
        if wid:
            if not c.execute(text("select 1 from workflows where project_id=:p and id=:w and archived_at is null"),
                             {"p": project_id, "w": wid}).first():
                raise _错(404, "NOT_FOUND", "这个项目里没有这条工作流", "回工作流列表重新进入")
            老 = c.execute(text("select id from applications where project_id=:p and workflow_id=:w"),
                           {"p": project_id, "w": wid}).scalar()
            if 老:
                # 一条工作流只对应一个应用(库里还有唯一约束兜底)—— 两个的话「生产在跑哪一版」有两个答案
                raise _错(409, "ALREADY_EXISTS", "这条工作流已经有对应的应用了", f"直接用那一个:{老}",
                          field_errors={"已有": 老})
        c.execute(text("""insert into applications
            (id, organization_id, project_id, name, pipeline_type, workflow_id,
             created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:n,:t,:w, now(), :by, now(), 1)"""),
                  {"i": aid, "o": org, "p": project_id, "n": 名, "t": 流水线, "w": wid,
                   "by": me.user_id})
        # 顺手建一份空候选 —— 没有它的话 PATCH 要先处理「草稿不存在」,
        # 而一个应用天然就该有一份候选(哪怕是空的)。
        c.execute(text("""insert into application_drafts
            (id, organization_id, project_id, application_id, definition,
             created_at, created_by, updated_at, revision)
            values (:i,:o,:p,:a, cast('{}' as jsonb), now(), :by, now(), 1)"""),
                  {"i": _新id("appd"), "o": org, "p": project_id, "a": aid,
                   "by": me.user_id})
        _审计(c, me, "application.create", {"application_id": aid, "name": 名})
    return {"id": aid, "名字": 名, "流水线": 流水线,
            "note": (f"候选配置已经建好(空的)。这条流水线**少不了**这几项:"
                     f"{[dict(RL.依赖项)[k] for k in RL.流水线必填[流水线]]}")}


@router.patch(前缀 + "/applications/{aid}/draft")
async def 改候选配置(project_id: str, aid: str, request: Request,
               if_match: str = Header(default=None, alias="If-Match"),
               me: 身份 = Depends(要权限("改 Prompt/知识候选"))):
    """改候选里挑的依赖版本。**要 If-Match**。

    ⚠️ **只收 `依赖项` 里登记过的键。** 收任意键的话,
    候选里会长出一些发布清单根本不认识的字段 ——
    而它们在候选上看着像配置,到出清单那一刻**一声不响地消失**。
    """
    if not if_match:
        raise _错(409, "IF_MATCH_REQUIRED", "要带 If-Match",
                  "把候选的 revision 放进 If-Match 头再提交")
    体 = await request.json()
    合法 = {k for k, _ in RL.依赖项}
    改 = {k: v for k, v in 体.items() if k in 合法}
    野 = sorted(set(体) - 合法)
    if not 改:
        raise _错(422, "VALIDATION", "没有要改的依赖项",
                  f"可改的是 {sorted(合法)}",
                  field_errors={"不认识的键": 野} if 野 else None)
    with 事务() as c:
        d = c.execute(text("""select id, definition, revision from application_drafts
                             where project_id=:p and application_id=:a for update"""),
                      {"p": project_id, "a": aid}).mappings().first()
        if not d:
            raise _错(404, "NOT_FOUND", f"没有应用 {aid} 的候选", "回列表重新进入")
        if str(d["revision"]) != str(if_match):
            raise _错(409, "REVISION_CONFLICT",
                      f"这份候选已经被改过(你拿的是 {if_match},现在是 {d['revision']})",
                      "刷新看一眼别人改了什么再合并;**不要直接覆盖**")
        新定义 = dict(d["definition"] or {})
        新定义.update({k: (str(v).strip() or None) for k, v in 改.items()})

        # ── **填的时候就查这个版本号在不在** ────────────────────────────
        # ⚠️ 不查的后果是一个 500:候选收下一个不存在的版本号(200),
        # 到 `POST .../releases` 那一刻撞外键 → `IntegrityError` → **500**,
        # 而错误体里只有「这是服务端问题,把 trace_id 给运维」——
        # **一个字都没说是哪个字段填错了**。
        # 2026-09-29 页面接线测试第一次跑就撞到:我把 **Prompt 的 id**
        # 当成 **Prompt 版本的 id** 填了进去(`GET /prompts` 返回的是 Prompt,
        # 不是版本)—— 两个前缀不同而肉眼很像。
        #
        # > 放行的话,坏东西会在**下一步**才炸,而那时错误指向别的地方。
        #
        # `latest` 这类占位不在这儿拦 —— `可以出候选吗()` 专门管它,
        # 而且那条的措辞比「不存在」有用得多(「不许出现『用最新的那个』」)。
        坏 = {}
        for k, v in 改.items():
            值 = (str(v).strip() or None) if v is not None else None
            if not 值 or 值 == "latest":
                continue
            表 = RL.依赖项所在的表.get(k)
            if not 表:
                continue
            # ⚠️ 表名来自**写死的映射**,不是请求里的字符串 —— 拼进 SQL 的东西
            # 只能是我自己写下的那几个名字。
            在 = c.execute(text(f"select 1 from {表} "
                              f"where project_id=:p and id=:i limit 1"),
                          {"p": project_id, "i": 值}).first()
            if not 在:
                坏[k] = (f"`{值}` 在 {表} 里找不到 —— "
                        f"填的是不是**别的东西的 id**?"
                        f"(比如把 Prompt 的 id 当成 Prompt 版本的 id)")
        wv = 改.get("workflow_version_id")
        if wv and "workflow_version_id" not in 坏 and str(wv).strip() != "latest":
            # 工作流应用只能钉**自己那条工作流**的版本 —— 钉了别条的,发布出去跑的是另一条流程,而清单看着正常
            应 = c.execute(text("select pipeline_type, workflow_id from applications where project_id=:p and id=:a"),
                           {"p": project_id, "a": aid}).mappings().first() or {}
            属 = c.execute(text("select workflow_id from workflow_versions where project_id=:p and id=:i"),
                           {"p": project_id, "i": str(wv).strip()}).scalar()
            if 应.get("pipeline_type") != "workflow":
                坏["workflow_version_id"] = "这个应用不是「工作流」流水线,不钉工作流版本"
            elif 属 != 应.get("workflow_id"):
                坏["workflow_version_id"] = "这一版属于别的工作流 —— 只能选这条工作流自己的版本"
        if 坏:
            raise _错(422, "DEPENDENCY_NOT_FOUND",
                      "候选里有填不存在的版本号",
                      "按下面每一条改。**在这里拦住是有意的** —— "
                      "放过去的话它会在出清单那一刻撞外键,"
                      "报成一个 500,而那时错误指向服务端而不是这个字段",
                      field_errors=坏)

        新rev = int(d["revision"]) + 1
        c.execute(text("""update application_drafts
                             set definition=cast(:d as jsonb), revision=:r,
                                 updated_at=now()
                           where project_id=:p and id=:i"""),
                  {"d": _json.dumps(新定义, ensure_ascii=False), "r": 新rev,
                   "p": project_id, "i": d["id"]})
        流水线 = c.execute(text("select pipeline_type from applications "
                             "where project_id=:p and id=:i"),
                        {"p": project_id, "i": aid}).scalar()
    问 = RL.可以出候选吗(流水线=流水线, 草稿=新定义)
    return {"application_id": aid, "revision": 新rev, "改了": sorted(改),
            "不认识的键": 野 or None,
            "现在能出清单吗": not 问, "还差什么": 问 or None,
            "note": ("**改候选不影响正在跑的那一版** —— 候选和发布清单是两张表,"
                     "要切生产得出清单、审核、再发布")}


# ── 发布清单 ────────────────────────────────────────────────────
def _清单内容(aid, 流水线, 定义):
    """读候选与创建清单使用相同的依赖集合和哈希口径。"""
    内容 = {k: (定义.get(k) or None) for k, _ in RL.依赖项}
    哈 = _哈希({"应用": aid, "流水线": 流水线, **RL.内容哈希用(内容)})
    return 内容, 哈


def _出清单(c, project_id, aid, me):
    """候选 → 发布清单(在调用方的事务里)。应用页的「出发布」和工作流页的「发布到某环境」共用这一份(10-26)。"""
    app = c.execute(text("""select id, pipeline_type, organization_id
                          from applications
                         where project_id=:p and id=:i and archived_at is null"""),
                    {"p": project_id, "i": aid}).mappings().first()
    if not app:
        raise _错(404, "NOT_FOUND", f"没有应用 {aid}", "回列表重新进入")
    草 = _取草稿(c, project_id, aid)
    定义 = (草 or {}).get("definition") or {}
    问 = RL.可以出候选吗(流水线=app["pipeline_type"], 草稿=定义)
    if 问:
        raise _错(422, "CANNOT_RELEASE", "这份候选还不能出清单",
                  "按下面每一条补齐再来", field_errors={"闸": 问})
    内容, 哈 = _清单内容(aid, app["pipeline_type"], 定义)
    rid = _新id("rel")
    # 同一项目的两个提交可能同时到达。由唯一约束仲裁，只有实际创建者写审计。
    新建 = c.execute(text("""insert into release_manifests
        (id, organization_id, project_id, application_id, prompt_version_id,
         connection_version_id, index_build_id, retrieval_config_version_id,
         model_artifact_id, evaluation_id, workflow_version_id, content_hash,
         created_at, created_by, updated_at, revision)
        values (:i,:o,:p,:a,:pv,:cv,:ib,:rc,:ma,:ev,:wv,:h, now(), :by, now(), 1)
        on conflict do nothing returning id"""),
              {"i": rid, "o": app["organization_id"], "p": project_id, "a": aid,
               "pv": 内容["prompt_version_id"], "cv": 内容["connection_version_id"],
               "ib": 内容["index_build_id"],
               "rc": 内容["retrieval_config_version_id"],
               "ma": 内容["model_artifact_id"], "ev": 内容["evaluation_id"],
               "wv": 内容["workflow_version_id"],
               "h": 哈, "by": me.user_id}).scalar()
    if not 新建:
        老 = c.execute(text("""select id from release_manifests where project_id=:p
                           and application_id=:a and content_hash=:h and archived_at is null"""),
                       {"p": project_id, "a": aid, "h": 哈}).scalar()
        if not 老:
            raise _错(409, "MANIFEST_UNAVAILABLE", "同一份清单已归档或当前不可用", "刷新候选和清单后核对")
        return {"id": 老, "新建了吗": False, "note": "依赖组合一致，已复用现有清单。"}
    _审计(c, me, "release.create", {"release_id": rid, "application_id": aid})
    return {"id": rid, "新建了吗": True, "内容哈希": 哈, "清单": 内容,
        "note": ("**写下就不许改** —— 之后改候选不会动到这一份。"
                 "要发到生产还得先审核,而审核认的是这个内容哈希")}


@router.post(前缀 + "/applications/{aid}/releases", status_code=201)
async def 出发布候选(project_id: str, aid: str,
              me: 身份 = Depends(要权限("改 Prompt/知识候选"))):
    """把候选**冻结**成一份发布清单。

    ⚠️ 冻结的意思是:清单里每一项都是**确切版本**,而且**写下就不许改**。
    之后改候选不会动到这一份 —— 这正是「上周二在跑哪一版」答得出来的原因。
    """
    with 事务() as c:
        return _出清单(c, project_id, aid, me)


@router.post(前缀 + "/releases/{rid}/reviews", status_code=201)
async def 审核发布(project_id: str, rid: str, request: Request,
             me: 身份 = Depends(要权限("生产审核/发布/回滚"))):
    """审核一份发布清单。入参 `{结论: 通过/驳回, 理由?}`。

    ⚠️ **审核记的是「审的哪一份内容」,不是一个布尔。**
    存成 `approved=true` 的话,「改完再发」这条路就是通的,而且不报错。
    """
    体 = await request.json()
    结论 = (体.get("结论") or 体.get("verdict") or "").strip()
    理由 = (体.get("理由") or 体.get("reason") or "").strip() or None
    if 结论 not in ("通过", "驳回"):
        raise _错(422, "VALIDATION", "结论只收「通过」或「驳回」",
                  "**不收任意字符串**:一个拼错的结论会自成一档",
                  field_errors={"结论": "通过 / 驳回"})
    with 事务() as c:
        r = c.execute(text("""select id, content_hash, application_id, workflow_version_id
                             from release_manifests
                            where project_id=:p and id=:i and archived_at is null for update"""),
                      {"p": project_id, "i": rid}).mappings().first()
        if not r:
            raise _错(404, "NOT_FOUND", f"没有发布清单 {rid}", "回应用详情重新进入")
        if 结论 == "通过" and r["workflow_version_id"]:
            # 列表打开后，连接、实测结果、依赖都可能改变。保留驳回入口。
            单, 问题 = 发布前检查(c, project_id, rid, RL.生产环境)
            审核问题 = RL.生产审核问题(单, _审核体(单.get("approval")))
            阻塞 = [x for x in 问题 if x != 审核问题]
            if 阻塞:
                raise _错(422, "REVIEW_NOT_READY", "这版工作流尚不符合审核通过条件",
                          "请先处理实测和发布检查问题", field_errors={"闸": 阻塞})
        审核 = {"审核人": me.user_id, "结论": 结论, "理由": 理由,
              "审的哈希": r["content_hash"]}
        c.execute(text("""update release_manifests
                             set approval=cast(:a as jsonb), updated_at=now()
                           where project_id=:p and id=:i"""),
                  {"a": _json.dumps(审核, ensure_ascii=False),
                   "p": project_id, "i": rid})
        _审计(c, me, "release.review", {"release_id": rid, "结论": 结论}, reason=理由)
    return {"id": rid, "结论": 结论, "审的哈希": r["content_hash"],
            "note": ("**记的是「审的哪一份内容」** —— 这份清单是不可变的,"
                     "所以这次审核对它永远算数;而如果有人另出一份新清单,"
                     "那一份要重新审")}


def _清单节点(c, project_id, 清单):
    """从所属应用定位冻结版本，跨流程或归档的引用不能作为本应用的发布依据。"""
    return c.execute(text("""select v.nodes from workflow_versions v
             join workflows w on w.project_id=v.project_id and w.id=v.workflow_id
             join applications a on a.project_id=w.project_id and a.workflow_id=w.id
            where v.project_id=:p and a.id=:a and v.id=:v and a.archived_at is null
              and w.archived_at is null and v.archived_at is null"""),
        {"p": project_id, "a": 清单["application_id"], "v": 清单["workflow_version_id"]}).scalar()


def _连接探测结果(c, project_id, ids):
    """缺失与尚未探测须区分，返回值仅含当前项目未归档连接的布尔值。"""
    import connections as CN
    if not ids:
        return {}
    rows = c.execute(text("""select cv.id,cv.capabilities from connection_versions cv
                           join model_connections mc on mc.project_id=cv.project_id and mc.id=cv.connection_id
                           where cv.project_id=:p and cv.id=any(:ids)
                             and cv.archived_at is null and mc.archived_at is null"""),
                     {"p": project_id, "ids": list(ids)}).mappings()
    return {x["id"]: CN.探过吗(dict(x)) for x in rows}


def 发布前检查(c, project_id, rid, 环境):
    """只读:这份清单现在能不能发到这个环境 → (清单行 或 None, 问题清单)。不写、不审计、不切指针。
    `_切指针` 和运行就绪页(12-03,试点准备)**共用这一份**,两处对「能不能上生产」不会说法不一。"""
    r = c.execute(text("""select * from release_manifests
                         where project_id=:p and id=:i"""),
                  {"p": project_id, "i": rid}).mappings().first()
    # 真实发布、回滚与单条检查始终重新查库，不使用列表上一次看到的结果。
    return _检查清单(c, project_id, dict(r) if r else None, 环境)


def _检查清单(c, project_id, r, 环境, *, 列表资料=None):
    """列表资料仅来自本次请求的同项目工作流查询。两种读法共用同一份发布判据。"""
    if r and r.get("archived_at") is not None:
        return r, ["该清单已归档，请重新选择有效清单"]
    审核 = _审核体((r or {}).get("approval"))
    # 这份清单钉的那个连接配置版本,探过 capabilities 没有。
    # 仅在清单不引用模型配置时跳过。引用失效与没有探测是两种不同的问题。
    探过 = None
    def 探测结果(ids):
        return 列表资料["探测"] if 列表资料 is not None else _连接探测结果(c, project_id, ids)

    if r and r.get("connection_version_id"):
        key = r["connection_version_id"]
        探过 = 探测结果([key]).get(key)
        if 探过 is None:
            return r, ["清单中的连接配置版本已归档或不存在"]
    if r and r.get("workflow_version_id"):
        # 工作流的模型连接钉在每一个模型步骤里(10-26)—— 同一条规矩照到每一步:
        # 有一步的连接没探过就当没探过;一步模型都没有就不判(None)
        版本id = r["workflow_version_id"]
        节点们 = 列表资料["节点"] if 列表资料 is not None else _清单节点(c, project_id, r)
        if 节点们 is None:
            return r, ["该工作流版本已归档或不存在，或不属于本应用，请重新选择同一工作流的冻结版本"]
        import workflows_api as _WA
        cvs = (列表资料["连接"] if 列表资料 is not None else
               sorted(set(_WA._用的连接(节点们) + _WA._Agent步骤的连接(c, project_id, 节点们))))
        if cvs:
            各 = 探测结果(cvs)
            if any(i not in 各 for i in cvs):
                return r, ["工作流中的连接配置版本已归档或不存在"]
            探过 = 探过 is not False and all(各[i] for i in cvs)
    跑通, 停用 = None, None
    if r and r.get("workflow_version_id") and 环境 == RL.生产环境:
        import workflows_api as _WA
        跑通 = (列表资料["跑通"] if 列表资料 is not None and "跑通" in 列表资料
              else _WA.这一版跑通过吗(c, project_id, 版本id))
        停用 = (列表资料["停用"] if 列表资料 is not None
              else _WA.这一版停用的连接(c, project_id, 版本id))
    问 = RL.可以发布吗(环境=环境, 清单=r, 审核=审核, 连接探过吗=探过, 跑通过吗=跑通, 停用的连接=停用)
    return r, 问


def _要求环境条件(预期, 绑定id):
    if 预期 is None:
        raise _错(409, "IF_MATCH_REQUIRED", "缺少环境修订号，未执行",
                  "刷新查看当前环境。首次绑定传 0，已有绑定须带绑定编号和修订号")
    if (type(预期) not in (int, str) or not str(预期).isascii() or not str(预期).isdecimal()
            or (str(预期) == "0" and 绑定id is not None)
            or (str(预期) != "0" and (type(绑定id) is not str or not 绑定id.strip()))):
        raise _错(409, "REVISION_CONFLICT", "环境绑定条件不完整或无效，未执行",
                  "刷新后核对绑定编号和修订号，再重新确认")


def _锁定环境指针(c, project_id, aid, 环境, 预期, 绑定id=None):
    # 首发尚无绑定行可锁。先串行化同一应用的写入，再用新语句读取最新绑定。
    app = c.execute(text("""select id from applications
        where project_id=:p and id=:a and archived_at is null for no key update"""),
        {"p": project_id, "a": aid}).first()
    if not app:
        raise _错(409, "REVISION_CONFLICT", "应用状态已变化", "刷新应用列表并重新确认")
    rows = c.execute(text("""select id, release_manifest_id, revision from environment_bindings
        where project_id=:p and application_id=:a and environment=:e and archived_at is null
        for update"""), {"p": project_id, "a": aid, "e": 环境}).mappings().all()
    if len(rows) > 1:
        raise _错(409, "BINDING_CONFLICT", "这个环境存在多条有效绑定", "请管理员核对绑定后再操作")
    指 = rows[0] if rows else None
    if not RL.环境修订相符(预期, 指, 绑定id):
        raise _错(409, "REVISION_CONFLICT", "环境版本已变化，本次操作未执行", "刷新后核对当前版本，再重新确认")
    return 指


def _切指针(c, project_id, rid, 环境, me, if_match=None, 绑定id=None):
    """把环境指针切到这份清单(在调用方的事务里)。→ (被拦的理由们 或 None, 从哪一份切过来)。
    应用页的「发布」和工作流页的「发布到某环境」共用这一份(10-26)—— 闸、审计、乐观锁都只写一次。"""
    从 = None
    r, 问 = 发布前检查(c, project_id, rid, 环境)
    if 问:
        _审计(c, me, "release.deploy.blocked",
              {"release_id": rid, "environment": 环境},
              result="blocked", reason="; ".join(问)[:400])
        拦了 = 问
    else:
        拦了 = None
        老 = _锁定环境指针(c, project_id, r["application_id"], 环境, if_match, 绑定id)
        if 老:
            c.execute(text("""update environment_bindings
                                 set release_manifest_id=:r, revision=revision+1,
                                     updated_at=now()
                               where project_id=:p and id=:i"""),
                      {"r": rid, "p": project_id, "i": 老["id"]})
            从 = 老["release_manifest_id"]
        else:
            c.execute(text("""insert into environment_bindings
                (id, organization_id, project_id, application_id, environment,
                 release_manifest_id, created_at, created_by, updated_at, revision)
                values (:i,:o,:p,:a,:e,:r, now(), :by, now(), 1)"""),
                      {"i": _新id("envb"), "o": r["organization_id"],
                       "p": project_id, "a": r["application_id"], "e": 环境,
                       "r": rid, "by": me.user_id})
            从 = None
        _审计(c, me, "release.deploy",
              {"release_id": rid, "environment": 环境, "从": 从})
    return 拦了, 从


@router.post(前缀 + "/releases/{rid}/deploy", status_code=202)
async def 发布(project_id: str, rid: str, request: Request,
           idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
           if_match: str = Header(default=None, alias="If-Match"),
           me: 身份 = Depends(要权限("生产审核/发布/回滚"))):
    """把环境指针切到这份清单。**指针变更原子**。

    ⚠️ 切环境须带 `If-Match`，已有绑定还须带绑定id——
    两个人同时发布不同版本时,后到的那个会**悄悄覆盖**先到的,
    而两边都收到「成功」。
    """
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key",
                  "发布是异步 + 对外的动作,超时重发是常态")
    体 = await request.json()
    环境 = (体.get("环境") or 体.get("environment") or "").strip()
    绑定id = 体.get("绑定id")
    _要求环境条件(if_match, 绑定id)
    with 事务() as c:
        拦了, 从 = _切指针(c, project_id, rid, 环境, me, if_match, 绑定id)
    if 拦了:
        raise _错(422, "CANNOT_DEPLOY", "这份清单不能发到这个环境",
                  "按下面每一条处理。**被拦这件事已经记进审计**",
                  field_errors={"闸": 拦了})
    return {"release_id": rid, "环境": 环境, "从": 从, "到": rid,
            "note": ("**指针切换在一个事务里完成** —— 半切的后果是"
                     "一部分流量拿到新版、一部分拿到旧版,而两边都不报错")}


# ── 回滚 ────────────────────────────────────────────────────────
def 回滚目标问题(c, project_id, rid, 环境):
    """先查该清单在指定环境的成功发布记录，再按当前依赖和审核状态核对。"""
    历史 = c.execute(text("""
        select 1 from audit_events
         where project_id=:p and action='release.deploy' and result='ok'
           and target_ref->>'environment'=:env and target_ref->>'release_id'=:rid
         limit 1"""), {"p": project_id, "env": 环境, "rid": rid}).first()
    if not 历史:
        return ["找不到该清单在目标环境的成功发布记录"]
    _, 问 = 发布前检查(c, project_id, rid, 环境)
    return 问


@router.post(前缀 + "/applications/{aid}/rollbacks", status_code=202)
async def 回滚(project_id: str, aid: str, request: Request,
           idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
           me: 身份 = Depends(要权限("生产审核/发布/回滚")),
           if_match: Annotated[str | None, Header(alias="If-Match")] = None):
    """回滚到一份历史清单。

    ⚠️ **回滚是一次新的部署动作,不是把历史改回去。**
    改历史的后果很具体:「上周二在跑哪一版」会变成**现在这一版** ——
    而那正是回滚之后最需要问的问题。
    """
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key",
                  "回滚是异步 + 对外的动作")
    体 = await request.json()
    目标 = (体.get("回到哪一版") or 体.get("release_manifest_id") or "").strip()
    环境 = (体.get("环境") or 体.get("environment") or "").strip()
    绑定id = 体.get("绑定id")
    _要求环境条件(if_match, 绑定id)
    with 事务() as c:
        r = c.execute(text("""select id, application_id, organization_id
                             from release_manifests
                            where project_id=:p and id=:i and application_id=:a and archived_at is null for update"""),
                      {"p": project_id, "i": 目标, "a": aid}).mappings().first()
        r = dict(r) if r else None
        指 = _锁定环境指针(c, project_id, aid, 环境, if_match, 绑定id)
        问 = RL.可以回滚吗(目标清单=r, 当前指针=指)
        if not 指:
            问.append("该环境尚未绑定版本，请先按正常发布流程操作")
        if 环境 not in RL.环境们:
            问 = [f"环境只收 {list(RL.环境们)},拿到 {环境!r}"] + 问
        if not 问:
            问 = 回滚目标问题(c, project_id, 目标, 环境)
        if 问:
            raise _错(422, "CANNOT_ROLLBACK", "回滚不了",
                      "按下面每一条处理", field_errors={"闸": 问})
        从 = 指["release_manifest_id"]
        c.execute(text("""update environment_bindings
                             set release_manifest_id=:r, revision=revision+1, updated_at=now()
                           where project_id=:p and id=:i"""),
                  {"r": 目标, "p": project_id, "i": 指["id"]})
        # **新记一行审计** —— 历史清单一个字都没动。
        _审计(c, me, "release.rollback",
              {"application_id": aid, "environment": 环境, "从": 从, "到": 目标})
    return {"application_id": aid, "环境": 环境, "从": 从, "到": 目标,
            "note": ("**这是一次新的部署动作,历史清单一个字都没改** —— "
                     "改历史的话,「上周二在跑哪一版」会变成现在这一版,"
                     "而那正是回滚之后最需要问的问题")}


# ── 按环境绑定执行 ──────────────────────────────────────────────
@router.post(前缀 + "/applications/{aid}/runs", status_code=202)
async def 按环境执行(project_id: str, aid: str, request: Request,
              idempotency_key: str = Header(default=None, alias="Idempotency-Key"),
              me: 身份 = Depends(要权限("查看有权配置"))):
    """按**环境指针**跑一次。入参 `{环境, 输入}`。

    ⚠️ **版本由环境指针解析,不收调用方传的版本号。**
    允许调用方指定版本的话,「这次跑用的是哪一版」就变成了调用方说了算,
    而线上出问题时**查到的那一版可能根本不是当时跑的那一版**。
    """
    if not idempotency_key:
        raise _错(409, "IDEMPOTENCY_KEY_REQUIRED", "要带 Idempotency-Key",
                  "执行是异步动作,超时重发是常态")
    体 = await request.json()
    环境 = (体.get("环境") or 体.get("environment") or "").strip()
    输入 = 体.get("输入") if "输入" in 体 else 体.get("input")
    野 = sorted(set(体) & {"release_manifest_id", "版本", "prompt_version_id"})
    if 野:
        raise _错(422, "VERSION_NOT_ACCEPTED",
                  f"这个接口**不收版本号**({野})",
                  "版本由环境指针解析 —— 允许调用方指定的话,"
                  "「这次跑用的是哪一版」就成了调用方说了算,"
                  "而线上出问题时查到的那一版可能不是当时跑的那一版",
                  field_errors={"不收的键": 野})
    if 环境 not in RL.环境们:
        raise _错(422, "VALIDATION", f"环境只收 {list(RL.环境们)}",
                  "**不给默认值**", field_errors={"环境": f"{list(RL.环境们)}"})
    with 事务() as c:
        老 = c.execute(text("""select id, status from execution_runs
                             where project_id=:p and idempotency_key=:k"""),
                       {"p": project_id, "k": idempotency_key}).mappings().first()
        if 老:
            return {"id": 老["id"], "status": 老["status"], "新建了吗": False,
                    "note": "**同一个幂等键 → 返回原运行,没有跑第二次**"}
        指 = _指针们(c, project_id, aid).get(环境)
        if not 指 or not 指.get("release_manifest_id"):
            # ⚠️ **不回落到「最新的那一版」。** 那正是规格第 2 条禁止的事:
            # 「不把任意模块的最新版本静默用于生产」。
            raise _错(422, "NO_BINDING",
                      f"应用 {aid} 在「{环境}」上**还没有任何一版在跑**",
                      "先发布一份清单到这个环境。"
                      "⚠️ **不会自动用最新的那一版** —— 静默用最新是规格明令禁止的:"
                      "那样「跑的是哪一版」取决于谁最后发了个新版本",
                      field_errors={"环境": 环境})
        org = c.execute(text("select organization_id from projects where id=:p"),
                        {"p": project_id}).scalar()
        起点 = ST.找("execution_run")["起点"]
        rid = _新id("run")
        c.execute(text("""insert into execution_runs
            (id, organization_id, project_id, kind, release_ref, environment,
             input_snapshot, status, principal, idempotency_key,
             created_at, created_by, updated_at, revision)
            values (:i,:o,:p,'application', cast(:rel as jsonb), :env,
                    cast(:inp as jsonb), :st, :who, :k, now(), :who, now(), 1)"""),
                  {"i": rid, "o": org, "p": project_id,
                   # ⚠️ `release_ref` 是 **JSONB**,不是 TEXT。
                   # 后缀约定 `_ref → TEXT` 在这里被**显式覆盖**成 JSONB
                   # (`fieldtypes.显式类型` 里点着名),而我没查就塞了裸串 ——
                   # **今天第六次「JSONB 塞裸串」**,而且只在这一条路径上炸。
                   # 形状跟着别处走:`workflows_api` 读的是 `definition_ref->>'id'`。
                   "rel": _json.dumps({"id": 指["release_manifest_id"],
                                       "kind": "release_manifest"},
                                      ensure_ascii=False),
                   "env": 环境,
                   "inp": _json.dumps({"输入": 输入}, ensure_ascii=False),
                   "st": 起点, "who": me.user_id, "k": idempotency_key})
        _审计(c, me, "application.run",
              {"application_id": aid, "environment": 环境,
               "release_id": 指["release_manifest_id"], "run_id": rid})
    return {"id": rid, "status": 起点, "新建了吗": True,
            "环境": 环境, "用的哪一版": 指["release_manifest_id"],
            "note": ("**用的哪一版记在这次运行上了**(`release_ref`)—— "
                     "之后指针再切,这次运行仍然说得出它当时跑的是哪一份")}
