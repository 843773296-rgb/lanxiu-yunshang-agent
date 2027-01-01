#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""聊天助手配置(用户 2026-10-28 拍「分两步」)—— 澜绣聊天站上那几个角色助手。

## 聊天站读了哪些(2026-11-02 起店长助手已切到后台生产 v2)

第 1 步做后台这一半(看 / 改 / 出版本 / 审核上生产);第 2 步(cfe1d5e7)聊天站接上:
**只读生产指针指着的那一版,而且只读开头 / 结尾 / 开着哪些工具**;草稿和没上生产的版本线上不变;
默认模型 11-02 已接(网页:后台选的模型 = 难题分流里先试的那一档;11-11 访问 API 也按它定)。
每个接口的返回都按角色写明接没接 ——
> 一个「后台改了、聊天站照着跑」的配置页,和一个「后台改了、聊天站根本没读」的,
> **在这一页上长得一模一样**。所以只能靠写明。

核对口:根目录 `tools/assistant_effect_check.py`(后台这一版 == 模型真收到的那一版)。

## 基线从哪来

v0 由 `tools/import_chat_assistant.py` 用聊天站自己的环境调 `prompts.assemble` 算出来,
POST 到 `/chat-assistants/import`。后台**不重写**那段拼提示词的代码。

## 规矩怎么挑(后台这边唯一的一段推算)

和 `prompts.assemble` 同一条挑法:候选池里按顺序,needs 全挂上、avoid 一个都没挂上的才装。
规矩正文和 needs / avoid 取后台导入的那份(一条一个 Prompt,`import_lanxiu_prompts.py`)。
**导入时拿真装配的结果对一遍**,对不上就拒导 —— 这段推算第一次跑就被真东西校准过,
后台里的规矩没跟上代码时也会在这儿当场露出来。
"""
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy import text

from db import 连接, 事务
from deps import 身份, 要权限, _错
from workflows_api import _新id, _审计

router = APIRouter()
前缀 = "/api/v1/projects/{project_id}"

# 聊天站真读后台的角色 —— 照 `agentsite/sdk.py` run() 里 `后台配置 and kind == "task"` 那一句;
# 那边多接一个角色,这里跟着加(两处不一致时,核对口 tools/assistant_effect_check.py 只验得到 task)
聊天站读的角色 = {"task"}
接上了 = ("**聊天站读的是生产指着的那一版** —— 读开头 / 结尾 / 开着哪些工具 / 默认模型(网页和访问 API 都按它定;页面手选的优先)。"
       "草稿和没上生产的版本线上都不变;上了生产,聊天站 30 秒内拉到;后台停了,它沿用最后一次拉到的那一版")
还没接 = ("**这个角色聊天站还没读这里** —— 聊天现在用的仍是代码里那一份(agentsite/sdk.py + prompts.py),"
       "这里改了、上了生产,线上都不变")


def _接线(角色):
    return (True, 接上了) if 角色 in 聊天站读的角色 else (False, 还没接)


可改的键 = ("开头", "结尾", "模型", "工具", "术语版本", "实体识别版本", "路由版本", "意图版本")


def _短名(t):
    return str(t).rsplit("__", 1)[-1]


def 挑规矩(池, 规矩们, 开着的工具, 能力标记=()):
    """→ (装上的编号[按池里的顺序], 池里有而后台没导的编号)。挑法同 `prompts.assemble`。"""
    have = {_短名(t) for t in 开着的工具} | set(能力标记)
    装, 缺 = [], []
    for i in 池:
        r = 规矩们.get(i)
        if r is None:
            缺.append(i)
            continue
        if all(n in have for n in r["needs"]) and not any(n in have for n in r["avoid"]):
            装.append(i)
    return 装, 缺


def _规矩们(c, project_id):
    """后台导入的规矩,每条取最新一版:{编号: {needs, avoid, 范围, 正文}}。只认带「铁律编号」的。"""
    rs = c.execute(text("""
        select distinct on (key) key, messages, params from prompt_versions
         where project_id=:p and params ? '铁律编号'
         order by key, version_no desc"""), {"p": project_id}).mappings().all()
    return {r["params"]["铁律编号"]: {"needs": r["params"].get("装了这些工具才发") or [],
                                    "avoid": r["params"].get("装了这些工具就不发") or [],
                                    "范围": r["params"].get("范围"),
                                    "正文": (r["messages"] or {}).get("system") or ""}
            for r in rs}


def _合并开关(目录, 新):
    """仅支持修改现有工具的开关，未传的工具沿用原值。"""
    变化 = 新.get("工具", [])
    if not isinstance(变化, list):
        raise _错(422, "VALIDATION", "工具必须是列表", "保留原开关时可省略工具字段",
                  field_errors={"工具": "格式错误"})
    清单 = {t["名"]: t for t in 目录}
    开关 = {}
    for 项 in 变化:
        if (not isinstance(项, dict) or not isinstance(项.get("名"), str)
                or not 项["名"].strip() or not isinstance(项.get("开"), bool)):
            raise _错(422, "VALIDATION", "每个工具都要有名称和布尔开关", "请使用 true 或 false",
                      field_errors={"工具": "缺少名称或开关格式错误"})
        名 = 项["名"]
        if 名 not in 清单:
            raise _错(422, "VALIDATION", f"这个助手没有工具「{名}」", "只可修改已导入工具的开关",
                      field_errors={"工具": "未知工具"})
        if 名 in 开关:
            raise _错(422, "VALIDATION", f"工具「{名}」重复", "每个工具只保留一个开关",
                      field_errors={"工具": "重复工具"})
        开关[名] = 项["开"]
    return [{**t, "开": 开关.get(n, t.get("开"))} for n, t in 清单.items()]


def _核对路由(c, project_id, 版本, 工具, 技能):
    """保存、冻结及选择生效版本时，均以该次操作的目标快照核对。"""
    if not 版本:
        return
    路 = c.execute(text("""select entries from route_versions
                            where project_id=:p and id=:i and archived_at is null"""),
                   {"p": project_id, "i": 版本}).scalar()
    if 路 is None:
        raise _错(422, "REF_NOT_FOUND", "路由版本不存在或已归档", "请重新选择本项目可用的路由版本",
                  field_errors={"路由版本": "不存在"})
    if not isinstance(路, dict) or not isinstance(路.get("规则"), list):
        raise _错(422, "VALIDATION", "无法读取路由规则", "请核对路由配置并重新出版本",
                  field_errors={"路由版本": "格式错误"})
    可调 = set(工具)
    可用 = {(k.get("名") if isinstance(k, dict) else k) for k in 技能 or []}
    缺 = []
    for r in 路["规则"]:
        if not isinstance(r, dict):
            缺.append("无效规则")
        elif r.get("去向") == "提示先调工具":
            名 = str(r.get("工具") or "").strip()
            if 名 in 可调:
                continue
            匹配 = [n for n in 可调 if _短名(n) == 名]
            if len(匹配) != 1:
                缺.append(f"工具「{名}」" + ("同名，请写全名" if 匹配 else "未开启或未导入"))
        elif r.get("去向") == "交给技能" and r.get("技能") not in 可用:
            缺.append(f"技能「{r.get('技能')}」未导入")
    if 缺:
        raise _错(422, "VALIDATION", "查询路由依赖不可用，" + "、".join(dict.fromkeys(缺)),
                  "请调整路由或核对助手的工具与技能，修改后再提交",
                  field_errors={"路由版本": "请核对路由引用的工具和技能"})



def _开着的(cfg):
    return [t["名"] for t in cfg.get("工具") or [] if t.get("开")]


def _标记(cfg):
    """能力标记:导入带来的(如「图片」)+「写」—— 开着的工具里有一个写入类就加。
    和 prompts.assemble 同一条(它拿 api.WRITE_TOOLS 现算;这里用导入时标的「写」)。
    10-29 并行会话把写纪律 TL05 改成挂「写」,导入对账当场拦下了这里没跟上的那一次。"""
    写 = any(t.get("开") and t.get("写") for t in cfg.get("工具") or [])
    return list(cfg.get("能力标记") or []) + (["写"] if 写 else [])


def 内容哈希(cfg, 规矩):
    """只算会改变模型收到什么的:开头 / 结尾 / 开着的工具 / 模型 / 装上的规矩。变更说明不进。"""
    料 = {"开头": cfg.get("开头") or "", "结尾": cfg.get("结尾") or "", "模型": cfg.get("模型"),
         "工具": sorted(_开着的(cfg)), "规矩": list(规矩),
         # 术语版本(11-06)会改变模型收到什么;**只在选了时才进哈希** —— 不选的老版本哈希不变,不凭空多出「内容一样哈希不同」的版本
         **({"术语版本": cfg["术语版本"]} if cfg.get("术语版本") else {}),
         # 实体识别版本(11-08)同理:决定哪几个字被当成名字占掉、哪几条术语不带 → 改变模型收到什么;只在选了时进哈希
         **({"实体识别版本": cfg["实体识别版本"]} if cfg.get("实体识别版本") else {}),
         **({"路由版本": cfg["路由版本"]} if cfg.get("路由版本") else {}),
         **({"意图版本": cfg["意图版本"]} if cfg.get("意图版本") else {}),       # 11-08 第二期:路由决定带哪些定义、给模型哪些提示
         # 技能清单(11-11):它不改模型收到什么(聊天站按 Skill 管理现算),但它决定**路由能点名哪些技能** ——
         # 不进哈希的话,「只同步技能」出不了版本(409 内容没变),生产版记的清单就永远追不上,--核对技能 一直红。
         # 代价:老版本存的哈希没算它,下一次从代码导入会多出一版(那一版确实变了:清单不同)。
         **({"技能": sorted((k.get("名") if isinstance(k, dict) else k) for k in cfg["技能"])} if cfg.get("技能") else {})}
    return "sha256:" + hashlib.sha256(json.dumps(料, ensure_ascii=False, sort_keys=True)
                                      .encode()).hexdigest()


def _插版本(c, me, project_id, a, cfg, 规矩, 来源, 说明, 快照=None, 来源哈希=None):
    上 = c.execute(text("""select coalesce(max(version_no), -1) from chat_assistant_versions
                         where project_id=:p and chat_assistant_id=:a"""),
                   {"p": project_id, "a": a}).scalar()
    号 = 上 + 1
    if cfg.get("术语版本") and not c.execute(text("select 1 from glossary_versions where project_id=:p and id=:i"),
                                          {"p": project_id, "i": cfg["术语版本"]}).first():
        raise _错(422, "REF_NOT_FOUND", "选的术语版本不在这个项目里", "在术语配置里冻结一版再选", field_errors={"术语版本": "不存在"})
    if cfg.get("实体识别版本") and not c.execute(text("select 1 from entity_dict_versions where project_id=:p and id=:i"),
                                          {"p": project_id, "i": cfg["实体识别版本"]}).first():
        raise _错(422, "REF_NOT_FOUND", "选的实体识别版本不在这个项目里", "在实体识别里冻结一版再选", field_errors={"实体识别版本": "不存在"})
    _核对路由(c, project_id, cfg.get("路由版本"), _开着的(cfg), cfg.get("技能"))
    if cfg.get("意图版本") and not c.execute(text("select 1 from intent_versions where project_id=:p and id=:i"),
                                          {"p": project_id, "i": cfg["意图版本"]}).first():
        raise _错(422, "REF_NOT_FOUND", "选的意图版本不在这个项目里", "在意图识别里冻结一版再选", field_errors={"意图版本": "不存在"})
    c.execute(text("""
        insert into chat_assistant_versions (id, organization_id, project_id, chat_assistant_id,
            version_no, head_template, foot_template, tools, model_name, rule_pool_ids, rule_ids,
            skill_snapshot, prompt_snapshot, source_kind, source_hash, content_hash, change_note,
            glossary_version_id, entity_version_id, route_version_id, intent_version_id, created_at, created_by)
        values (:i,:o,:p,:a,:n,:h,:f,cast(:t as jsonb),:m,cast(:rp as jsonb),cast(:r as jsonb),
                cast(:sk as jsonb),cast(:ps as jsonb),:sr,:sh,:ch,:cn,:gv,:sv,:rv,:iv, now(), :u)"""),
              {"i": _新id("cav"), "o": me.org_id, "p": project_id, "a": a, "n": 号,
               "h": cfg.get("开头") or "", "f": cfg.get("结尾"),
               "t": json.dumps(_开着的(cfg), ensure_ascii=False), "m": cfg.get("模型"),
               "rp": json.dumps(cfg.get("规矩池") or [], ensure_ascii=False),
               "r": json.dumps(list(规矩), ensure_ascii=False),
               "sk": json.dumps(cfg.get("技能") or [], ensure_ascii=False),
               "ps": json.dumps(快照, ensure_ascii=False) if 快照 else None,
               "sr": 来源, "sh": 来源哈希, "ch": 内容哈希(cfg, 规矩), "cn": 说明, "gv": cfg.get("术语版本"), "sv": cfg.get("实体识别版本"), "rv": cfg.get("路由版本"), "iv": cfg.get("意图版本"),
               "u": me.user_id})
    return 号


def _最新版(c, project_id, a):
    return c.execute(text("""select version_no, content_hash from chat_assistant_versions
                             where project_id=:p and chat_assistant_id=:a
                             order by version_no desc limit 1"""),
                     {"p": project_id, "a": a}).mappings().first()


@router.get(前缀 + "/chat-assistants")
def 聊天助手列表(project_id: str, me: 身份 = Depends(要权限("查看有权配置")),
            含测试: bool = Query(False)):
    with 连接() as c:
        rs = c.execute(text("""
            select a.id, a.role_key, a.name, a.purpose, a.production_version_no, a.updated_at, a.definition,
                   (select max(v.version_no) from chat_assistant_versions v
                     where v.project_id=a.project_id and v.chat_assistant_id=a.id) 最新版
              from chat_assistants a
             where a.project_id=:p and a.archived_at is null
               and (:t or a.role_key not like 'e2e%')
             order by a.name, a.id"""), {"p": project_id, "t": 含测试}).mappings().all()
    return {"items": [{"id": r["id"], "角色键": r["role_key"], "名称": r["name"], "用途": r["purpose"],
                       "工具数": len(_开着的(r["definition"] or {})),
                       "最新版本": (f"v{r['最新版']}" if r["最新版"] is not None else None),
                       "生产版本": (f"v{r['production_version_no']}"
                                    if r["production_version_no"] is not None else None),
                       "更新时间": r["updated_at"].isoformat() if r["updated_at"] else None,
                       "接上了吗": _接线(r["role_key"])[0]}
                      for r in rs],
            "note": f"聊天站现在读后台的角色:{'、'.join(sorted(聊天站读的角色))};别的角色在这里改了线上不变"}


@router.post(前缀 + "/chat-assistants/import", status_code=201)
async def 导入基线(project_id: str, request: Request, me: 身份 = Depends(要权限("改编排草稿"))):
    """代码里那一份 → 一个「代码导入」版本。内容没变就什么都不动(反复导不出噪音版本)。"""
    体 = await request.json()
    缺键 = [k for k in ("角色键", "名称", "开头", "工具", "模型", "规矩池", "装上的规矩", "提示词全文")
          if not 体.get(k) and 体.get(k) != []]
    if 缺键:
        raise _错(422, "VALIDATION", f"快照缺这几项:{缺键}", "用 tools/import_chat_assistant.py 生成快照",
                  field_errors={k: "必填" for k in 缺键})
    cfg = {"开头": 体["开头"], "结尾": 体.get("结尾") or "", "模型": 体["模型"],
           "工具": [{"名": t["名"], "写": bool(t.get("写")), "开": True} for t in 体["工具"]],
           "能力标记": 体.get("能力标记") or [], "规矩池": 体["规矩池"],
           "可选模型": 体.get("可选模型") or [体["模型"]], "技能": 体.get("技能") or []}
    with 事务() as c:
        装, 缺 = 挑规矩(cfg["规矩池"], _规矩们(c, project_id), _开着的(cfg), _标记(cfg))
        if 缺:
            raise _错(422, "RULES_NOT_IMPORTED", f"这几条规矩后台还没有:{缺}",
                      "先跑 tools/import_lanxiu_prompts.py 把规矩导进来 —— 否则这一页列出来的规矩是缺的")
        if 装 != list(体["装上的规矩"]):
            raise _错(422, "RULE_PICK_MISMATCH",
                      "后台按导入的规矩推算出的,和代码真装上的不一样",
                      "多半是 prompts.py 改了规矩而后台没重导 —— 先跑 lanxiu_prompt_sync_check 看哪几条",
                      field_errors={"只在后台推算里": str(sorted(set(装) - set(体["装上的规矩"]))),
                                    "只在代码装配里": str(sorted(set(体["装上的规矩"]) - set(装)))})
        a = c.execute(text("""select id, definition from chat_assistants
                             where project_id=:p and role_key=:k for update"""),
                      {"p": project_id, "k": 体["角色键"]}).mappings().first()
        if not a:
            aid = _新id("ca")
            c.execute(text("""
                insert into chat_assistants (id, organization_id, project_id, role_key, name, purpose,
                    definition, draft_revision, status, created_at, created_by, updated_at, revision)
                values (:i,:o,:p,:k,:n,:pu,cast(:d as jsonb),1,'草稿', now(), :u, now(), 1)"""),
                      {"i": aid, "o": me.org_id, "p": project_id, "k": 体["角色键"], "n": 体["名称"],
                       "pu": 体.get("用途"), "d": json.dumps(cfg, ensure_ascii=False), "u": me.user_id})
            草稿 = "新建,草稿就是这一份"
        else:
            aid = a["id"]
            上 = _最新版(c, project_id, aid)
            if 上 and 上["content_hash"] == 内容哈希(cfg, 装):
                return {"id": aid, "版本": f"v{上['version_no']}", "动了吗": False,
                        "note": "和最新一版内容一样,什么都没动。" + _接线(体["角色键"])[1]}
            # 草稿没被人改过(还等于最新一版)才跟着换;改过的不覆盖 —— 那是别人没出版本的活。
            # ⚠️ **比草稿自己的四样(开头 / 结尾 / 模型 / 开着的工具),不比「按规矩重算的哈希」**:
            # 10-29 规矩的挑法变了(TL05 改挂「写」),一份没人动过的草稿重算出来哈希也变了,
            # 被当成「有没出版本的改动」而没换 —— 规矩在它脚下变了,不等于有人改了草稿。
            旧 = a["definition"] or {}
            上行 = c.execute(text("""select head_template, foot_template, model_name, tools
                                    from chat_assistant_versions where project_id=:p and chat_assistant_id=:a
                                    order by version_no desc limit 1"""), {"p": project_id, "a": aid}).mappings().first()
            if not 上行 or ((旧.get("开头") or "") == 上行["head_template"] and (旧.get("结尾") or "") == (上行["foot_template"] or "")
                          and 旧.get("模型") == 上行["model_name"] and sorted(_开着的(旧)) == sorted(上行["tools"] or [])):
                c.execute(text("""update chat_assistants set definition=cast(:d as jsonb), updated_at=now(),
                                      draft_revision=coalesce(draft_revision,0)+1
                                  where project_id=:p and id=:i"""),
                          {"d": json.dumps(cfg, ensure_ascii=False), "p": project_id, "i": aid})
                草稿 = "草稿没被改过,换成了这一份"
            else:
                草稿 = "⚠️ 草稿有没出版本的改动,没覆盖 —— 新导入的只进了版本"
        号 = _插版本(c, me, project_id, aid, cfg, 装, "代码导入",
                   体.get("变更说明") or "从代码导入(prompts.assemble 装配的那一份)",
                   快照={"提示词全文": 体["提示词全文"], "装配": "prompts.assemble(真跑)"},
                   来源哈希="sha256:" + hashlib.sha256(体["提示词全文"].encode()).hexdigest())
    return {"id": aid, "版本": f"v{号}", "动了吗": True, "草稿": 草稿, "note": _接线(体["角色键"])[1]}


def 技能清单问题(技能):
    """→ (干净的清单, 毛病)。纯函数。技能名去空白、去重、保序;空清单不收(那等于把助手的技能全摘了)。"""
    if not isinstance(技能, list):
        return None, "「技能」要是一个列表"
    出, 见 = [], set()
    for k in 技能:
        n = str(k or "").strip()
        if not n or n in 见:
            continue
        if len(n) > 100 or "/" in n:
            return None, f"技能名不像技能名:{n[:40]}"
        见.add(n); 出.append(n)
    if not 出:
        return None, "清单是空的 —— 不收(那等于把这个助手的技能全摘了)"
    return 出, None


@router.post(前缀 + "/chat-assistants/{cid}/skills-sync")
async def 同步技能清单(project_id: str, cid: str, request: Request, me: 身份 = Depends(要权限("改编排草稿"))):
    """**只换草稿里的技能清单**,别的(开头 / 工具 / 术语 / 实体 / 路由 / 意图)一个字不碰(用户 11-11 那次撞出来的)。

    为什么不让人重跑导入:导入会把草稿整份换成代码那一份 —— 草稿上挑好的术语 / 意图 / 路由版本就丢了
    (11-10 草稿停在 v5 那次就是这个形状)。而技能清单是**导入那天拍的快照**,聊天站运行时按 Skill 管理的
    放行状态现算 —— 后来放行的技能,快照里没有,路由点名它就被「助手没有这个技能」拦下。
    清单由 tools/import_chat_assistant.py --只同步技能 从聊天站现算后推过来;**出版本、上生产照旧要人点**。"""
    体 = await request.json()
    清单, 毛病 = 技能清单问题((体 or {}).get("技能"))
    if 毛病:
        raise _错(422, "VALIDATION", 毛病, "用 tools/import_chat_assistant.py --只同步技能 生成", field_errors={"技能": 毛病})
    with 事务() as c:
        a = c.execute(text("select id, definition from chat_assistants where project_id=:p and id=:i for update"),
                      {"p": project_id, "i": cid}).mappings().first()
        if not a:
            raise _错(404, "NOT_FOUND", "没有这个聊天助手", "回列表重新进入")
        定 = dict(a["definition"] or {})
        旧 = [(k.get("名") if isinstance(k, dict) else k) for k in 定.get("技能") or []]
        if 旧 == 清单:
            return {"动了吗": False, "技能": 清单, "note": "和草稿里的一样,什么都没动"}
        定["技能"] = 清单
        c.execute(text("""update chat_assistants set definition=cast(:d as jsonb), updated_at=now(),
                              draft_revision=coalesce(draft_revision,0)+1 where project_id=:p and id=:i"""),
                  {"d": json.dumps(定, ensure_ascii=False), "p": project_id, "i": cid})
        _审计(c, me, "chat_assistant.skills_sync", {"chat_assistant": cid, "之前": 旧, "之后": 清单})
    return {"动了吗": True, "技能": 清单, "多了": [x for x in 清单 if x not in 旧], "少了": [x for x in 旧 if x not in 清单],
            "note": "**只改了草稿的技能清单**。线上不变 —— 要生效得出版本、上生产。"}


生效项 = (("术语", "glossary_version_id"), ("实体识别", "entity_version_id"), ("路由", "route_version_id"), ("意图", "intent_version_id"))


def 生效对比(目标, 实际):
    """只比较本进程回报的四个组件。不从两个空值推断加载成功。"""
    def 未知(说明, 状态="拿不到实际"):
        return [{"项": 名, "目标": 目标.get(键), "实际": None, "状态": 状态, "说明": 说明}
                for 名, 键 in 生效项]

    if not isinstance(实际, dict) or "error" in 实际:
        return 未知("未收到可核对的加载记录，请检查聊天站和内部连接")
    if 目标.get("角色键") and 目标["角色键"] != 实际.get("角色"):
        return 未知("返回角色与当前助手不符，请核对接入配置")
    if 实际.get("加载了吗") is False:
        return 未知("该进程尚未加载这个角色的配置", "聊天站还没加载")
    if 实际.get("加载了吗") is not True:
        return 未知("未收到有效的加载状态")

    行 = []
    for 名, 键 in 生效项:
        要 = 目标.get(键)
        数据 = 实际.get(名)
        if not isinstance(数据, dict):
            数据 = {}
        态, 有 = 数据.get("态"), 数据.get("版本id")
        有效 = isinstance(有, str) and bool(有.strip())
        if 键 not in 目标 or (要 is not None and (not isinstance(要, str) or not 要.strip())):
            状态, 说明 = "目标待核对", "生产配置缺少有效的组件指针"
        elif 数据.get("来源") == "缓存" and 有效:
            状态 = "使用缓存"
            说明 = ("缓存版本与目标相同" if 有 == 要 else "缓存版本与目标不同") + "，请检查同步记录"
        elif (态 == "没挂" and "版本id" in 数据 and 有 is None) or (态 == "有" and 有效):
            if 要 == 有:
                状态, 说明 = "一致", "" if 要 else "两端均明确未绑定此项"
            else:
                状态, 说明 = "不一致", "请核对绑定版本与当前进程的加载时间"
        else:
            状态 = "拿不到实际"
            说明 = {"没配": "聊天站未配置后台连接", "没配助手": "未找到该角色的助手",
                  "字段还没上": "返回缺少配置字段", "取不到": "同步失败，请检查取数连接"}.get(
                      态 if isinstance(态, str) else "", "加载记录不完整，请检查同步状态")
        行.append({"项": 名, "目标": 要, "实际": 有 if 有效 else None, "状态": 状态, "说明": 说明})
    return 行


def _问聊天站加载了什么():
    """→ dict(聊天站 /internal/loaded 的返回,或 {error})。走 curl + 内部凭证,同 open_api._问聊天站。"""
    import subprocess as _sp
    from open_api import _内部凭证, 聊天站
    凭 = _内部凭证()
    if not 凭:
        return {"error": "内部通道没开:本机没有凭证文件(~/.lanxiu/internal-call)"}
    try:
        r = _sp.run(["curl", "-sS", "-m", "8", 聊天站.rstrip("/") + "/internal/loaded", "-H", f"X-Lanxiu-Internal: {凭}",
                     "-w", "\n%{http_code}"], capture_output=True, text=True, timeout=15)
    except Exception as e:
        return {"error": f"调聊天站起不来:{type(e).__name__}"}
    体, _, 码 = r.stdout.rpartition("\n")
    if 码 != "200":
        return {"error": "聊天站响应异常"}
    try:
        return json.loads(体)
    except ValueError:
        return {"error": "聊天站回的不是 JSON"}


@router.get(前缀 + "/chat-assistants/by-role/{role}/adoption")
def 生效状态(project_id: str, role: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """「上了生产」和「聊天站用上了」并排(用户 11-11「按你的顺序做」第 ② 步)。目前只有店长助手 task 接了后台配置。"""
    pv = 生产版本(project_id, role, me)
    实际 = _问聊天站加载了什么() if role == "task" else {"error": "聊天站只有店长助手(task)读后台配置,别的角色照用代码"}
    行 = 生效对比(pv, 实际)
    return {"角色键": role, "目标版本": pv.get("版本号"), "行": 行,
            "都一致吗": pv.get("版本号") is not None and all(x["状态"] == "一致" for x in 行),
            "聊天站进程启动于": (实际 or {}).get("进程启动于") if isinstance(实际, dict) else None,
            "note": "仅核对当前进程的四个组件。历史问题请查看对应执行记录。缓存和未知状态需单独核查。"}


@router.get(前缀 + "/chat-assistants/by-role/{role}/production")
def 生产版本(project_id: str, role: str, me: 身份 = Depends(要权限("查看有权配置"))):
    """给聊天站拉:这个角色的生产指针指着哪一版、那一版的内容(第 2 步用)。

    没指定生产 → `版本号: null`,聊天站照用代码里那一份 —— 和「没配地址」「拉不到」是同一个落点,
    **不许在这里替它挑「最新那一版」**:出了版本 ≠ 上了生产,那是审核那一步的事。"""
    with 连接() as c:
        a = c.execute(text("""select id, production_version_no from chat_assistants
                             where project_id=:p and role_key=:k and archived_at is null"""),
                      {"p": project_id, "k": role}).mappings().first()
        if not a:
            raise _错(404, "NOT_FOUND", f"没有角色 {role} 的聊天助手", "先用 import_chat_assistant.py 导入")
        if a["production_version_no"] is None:
            return {"角色键": role, "版本号": None, "glossary_version_id": None, "entity_version_id": None, "route_version_id": None, "intent_version_id": None,
                    "note": "没指定生产 —— 聊天站照用代码里那一份"}
        v = c.execute(text("""select version_no, head_template, foot_template, tools, model_name, rule_ids,
                                     content_hash, source_kind, source_hash, glossary_version_id, entity_version_id, route_version_id, intent_version_id, skill_snapshot from chat_assistant_versions
                               where project_id=:p and chat_assistant_id=:a and version_no=:n"""),
                      {"p": project_id, "a": a["id"], "n": a["production_version_no"]}).mappings().first()
    if not v:      # 指针存的是版本号、库里没外键(见契约)—— 指着一个不存在的版本要明说,不当成「没指定」
        raise _错(409, "PRODUCTION_DANGLING", f"生产指着 v{a['production_version_no']},而这一版不在了",
                  "回详情重新上一次生产")
    return {"角色键": role, "版本号": v["version_no"], "开头": v["head_template"], "结尾": v["foot_template"] or "",
            "工具": v["tools"] or [], "模型": v["model_name"], "规矩": v["rule_ids"] or [],
            "内容哈希": v["content_hash"], "来源": v["source_kind"],
            # 11-11:这一版记着的技能清单(导入 / 同步时的快照)—— 给 import_chat_assistant.py --核对技能 比聊天站现算的那份
            "技能": v["skill_snapshot"] or [],
            # 术语(11-06,和并行会话对过):这一版没挂术语给**显式 null**,不许字段缺失 —— 缺失 = 老响应没这个字段,聊天站要分得开
            # 键名用 glossary_version_id(和并行会话约定的名字;聊天站客户端按这个名字认,「字段缺失」它当成契约没同步)
            "glossary_version_id": v["glossary_version_id"],
            # 实体识别(11-08):同一个三态约定 —— 显式 null = 这一版没挂实体词典;字段缺失 = 老后台,聊天站当成契约没同步
            "entity_version_id": v["entity_version_id"],
            "intent_version_id": v["intent_version_id"],    # 11-09 第三期:显式 null = 不做意图分类
            "route_version_id": v["route_version_id"],      # 11-08 第二期:同一个三态约定(显式 null = 全走默认路由)
            # 只有「代码导入」的版本存着当时真组装出的全文哈希 —— 核对口拿它逐字比;后台编辑出的没有,核对口要明说没比
            "全文哈希": v["source_hash"] if v["source_kind"] == "代码导入" else None}


def _取(c, project_id, cid, 锁=False):
    a = c.execute(text("select * from chat_assistants where project_id=:p and id=:i"
                       + (" for update" if 锁 else "")), {"p": project_id, "i": cid}).mappings().first()
    if not a:
        raise _错(404, "NOT_FOUND", "没有这个聊天助手", "回列表重新进入")
    return a


@router.get(前缀 + "/chat-assistants/{cid}")
def 聊天助手详情(project_id: str, cid: str, me: 身份 = Depends(要权限("查看有权配置"))):
    with 连接() as c:
        a = _取(c, project_id, cid)
        规矩们 = _规矩们(c, project_id)
        vs = c.execute(text("""
            select version_no, source_kind, content_hash, change_note, model_name, tools, rule_ids,
                   created_at, created_by
              from chat_assistant_versions where project_id=:p and chat_assistant_id=:a
             order by version_no desc limit 50"""), {"p": project_id, "a": cid}).mappings().all()
        import glossaries_api as _GA
        术语们 = _GA.可选术语版本(c, project_id)
        import entity_dicts_api as _SA
        实体识别们 = _SA.可选实体识别版本(c, project_id)
        import routes_api as _RA
        路由们 = _RA.可选路由版本(c, project_id)
        import intents_api as _IA
        意图们 = _IA.可选意图版本(c, project_id)
    cfg = a["definition"] or {}
    装, 缺 = 挑规矩(cfg.get("规矩池") or [], 规矩们, _开着的(cfg), _标记(cfg))
    哈希 = 内容哈希(cfg, 装)
    return {
        "id": a["id"], "角色键": a["role_key"], "名称": a["name"], "用途": a["purpose"],
        "可选术语": 术语们,       # 「这个助手用哪一版术语」的下拉框(11-06 深夜补)
        "可选实体识别": 实体识别们,
        "可选意图": 意图们,       # 「这个助手用哪一版意图识别」的下拉框(11-09 第三期)
        "可选路由": 路由们,       # 「这个助手用哪一版查询路由」的下拉框(11-08 第二期)       # 「这个助手用哪一版实体词典」的下拉框(11-08)
        "草稿": {"revision": a["draft_revision"], "配置": {k: cfg.get(k) for k in 可改的键},
                "可选模型": cfg.get("可选模型") or [], "和哪一版一样": next(
                    (f"v{v['version_no']}" for v in vs if v["content_hash"] == 哈希), None)},
        "规矩": {"说明": "按后台导入的规矩推算(和 prompts.assemble 同一条挑法:跟着开着的工具走)—— "
                       "**推算 ≠ 聊天站真装上的**,第 2 步的核对口才验得了",
                "装上": [{"编号": i, "范围": 规矩们[i]["范围"], "跟着哪些工具": 规矩们[i]["needs"],
                         "正文": 规矩们[i]["正文"]} for i in 装],
                "后台没有的": 缺},
        "技能": {"当时放行的": cfg.get("技能") or [],
                "说明": "技能被调起时**另带一份规矩**(SKILL.md 自己定的格式和段名),不在这一页里"},
        "版本们": [{"版本": f"v{v['version_no']}", "来源": v["source_kind"],
                  "内容哈希": (v["content_hash"] or "")[:19] + "…", "变更说明": v["change_note"],
                  "模型": v["model_name"], "工具数": len(v["tools"] or []), "规矩数": len(v["rule_ids"] or []),
                  "生产": v["version_no"] == a["production_version_no"],
                  "冻结于": v["created_at"].isoformat() if v["created_at"] else None,
                  "冻结人": v["created_by"]} for v in vs],
        "生产版本": (f"v{a['production_version_no']}" if a["production_version_no"] is not None else None),
        "接上了吗": _接线(a["role_key"])[0], "note": _接线(a["role_key"])[1],
    }


@router.patch(前缀 + "/chat-assistants/{cid}/draft")
async def 改聊天助手草稿(project_id: str, cid: str, request: Request,
                   if_match: str = Header(default=None, alias="If-Match"),
                   me: 身份 = Depends(要权限("改编排草稿"))):
    if not if_match:
        raise _错(409, "IF_MATCH_REQUIRED", "要带 If-Match", "把详情里草稿的 revision 放进 If-Match 头再提交")
    体 = await request.json()
    新 = 体.get("配置") if isinstance(体, dict) else None
    if not isinstance(新, dict):
        raise _错(422, "VALIDATION", "配置要是一个对象", "检查提交的 JSON 形状")
    with 事务() as c:
        a = _取(c, project_id, cid, 锁=True)
        if str(a["draft_revision"]) != str(if_match):
            raise _错(409, "REVISION_CONFLICT",
                      f"这份配置已经被改过(你拿的是 {if_match},现在是 {a['draft_revision']})",
                      "刷新看一眼别人改了什么再合并;**不要直接覆盖**",
                      field_errors={"revision": f"当前 {a['draft_revision']}"})
        cfg = dict(a["definition"] or {})
        if not isinstance(新.get("开头"), str) or not 新["开头"].strip():
            raise _错(422, "VALIDATION", "开头提示词不能空", "它是模型收到的第一段话",
                      field_errors={"开头": "必填"})
        if 新.get("模型") not in (cfg.get("可选模型") or []):
            raise _错(422, "VALIDATION", f"模型「{新.get('模型')}」不在聊天站能选的清单里",
                      "清单随导入从聊天站带过来(按有没有单价)", field_errors={"模型": "不可选"})
        # 工具只能在导入带来的那几个里开关 —— 聊天站这个角色只挂了这些,后台加不出别的
        新工具 = _合并开关(cfg.get("工具") or [], 新)
        # 术语版本(11-06):**没带这个键 = 不动**(老页面 / 老客户端提交时不会把已选的术语悄悄清掉);
        # 带了 null / 空串 = 不挂术语;带了 id 必须是这个项目里冻结过的版本 —— 选了却查不到,当场 422,不存一个悬空引用
        # 读出口(给聊天站的生产配置)用的是英文键 glossary_version_id —— 那是和聊天站约定的契约名;
        # 草稿这边和「开头 / 结尾 / 模型 / 工具」一样用中文键。两套是故意的,而照着读出口的键名来写会**静默不生效**
        # (不带「术语版本」= 不动),所以写进来的英文键当场 422 点名,不吞(并行会话 11-06 指出)
        if "glossary_version_id" in 新:
            raise _错(422, "VALIDATION", "草稿里术语版本的键名是「术语版本」", "把 glossary_version_id 改成 术语版本 再提交"
                      "(glossary_version_id 是给聊天站读的生产配置里的名字)", field_errors={"glossary_version_id": "用「术语版本」"})
        if "术语版本" in 新:
            gv = (新.get("术语版本") or "").strip() or None
            if gv and not c.execute(text("select 1 from glossary_versions where project_id=:p and id=:i"),
                                    {"p": project_id, "i": gv}).first():
                raise _错(422, "REF_NOT_FOUND", "选的术语版本不在这个项目里", "在术语配置里冻结一版再选",
                          field_errors={"术语版本": "不存在"})
            cfg["术语版本"] = gv
        # 实体识别版本(11-08):和术语版本同一套规矩 —— 没带键 = 不动;null / 空串 = 不实体识别;id 必须是这个项目里冻结过的
        if "entity_version_id" in 新:
            raise _错(422, "VALIDATION", "草稿里实体识别版本的键名是「实体识别版本」", "把 entity_version_id 改成 实体识别版本 再提交"
                      "(entity_version_id 是给聊天站读的生产配置里的名字)", field_errors={"entity_version_id": "用「实体识别版本」"})
        if "实体识别版本" in 新:
            sv = (新.get("实体识别版本") or "").strip() or None
            if sv and not c.execute(text("select 1 from entity_dict_versions where project_id=:p and id=:i"),
                                    {"p": project_id, "i": sv}).first():
                raise _错(422, "REF_NOT_FOUND", "选的实体识别版本不在这个项目里", "在实体识别里冻结一版再选",
                          field_errors={"实体识别版本": "不存在"})
            cfg["实体识别版本"] = sv
        # 意图版本(11-09 第三期):和术语版本同一套规矩
        if "intent_version_id" in 新:
            raise _错(422, "VALIDATION", "草稿里意图版本的键名是「意图版本」", "把 intent_version_id 改成 意图版本 再提交",
                      field_errors={"intent_version_id": "用「意图版本」"})
        if "意图版本" in 新:
            iv = (新.get("意图版本") or "").strip() or None
            if iv and not c.execute(text("select 1 from intent_versions where project_id=:p and id=:i"),
                                    {"p": project_id, "i": iv}).first():
                raise _错(422, "REF_NOT_FOUND", "选的意图版本不在这个项目里", "在意图识别里冻结一版再选",
                          field_errors={"意图版本": "不存在"})
            cfg["意图版本"] = iv
        # 路由版本(11-08 第二期):同一套规矩;外加**路由里点名的工具 / 技能必须是这个助手真有的** ——
        # 点名一个它没挂的工具,模型会被提示去调一个调不了的工具(和术语「取数口工具要真在」同一条理)
        if "route_version_id" in 新:
            raise _错(422, "VALIDATION", "草稿里路由版本的键名是「路由版本」", "把 route_version_id 改成 路由版本 再提交"
                      "(route_version_id 是给聊天站读的生产配置里的名字)", field_errors={"route_version_id": "用「路由版本」"})
        if "路由版本" in 新:
            rv = 新["路由版本"]
            if rv is not None and not isinstance(rv, str):
                raise _错(422, "VALIDATION", "路由版本应为版本标识", "请选择有效路由或清空选择")
            cfg["路由版本"] = (rv or "").strip() or None
        cfg.update({"开头": 新["开头"], "结尾": 新.get("结尾") or "", "模型": 新["模型"], "工具": 新工具})
        _核对路由(c, project_id, cfg.get("路由版本"), _开着的(cfg), cfg.get("技能"))
        版 = int(a["draft_revision"]) + 1
        c.execute(text("""update chat_assistants set definition=cast(:d as jsonb), draft_revision=:r,
                              updated_at=now() where project_id=:p and id=:i"""),
                  {"d": json.dumps(cfg, ensure_ascii=False), "r": 版, "p": project_id, "i": cid})
    return {"revision": 版, "note": "草稿已保存。**不影响任何版本,也不影响生产。**" + _接线(a["role_key"])[1]}


@router.post(前缀 + "/chat-assistants/{cid}/versions", status_code=201)
async def 出聊天助手版本(project_id: str, cid: str, request: Request,
                   me: 身份 = Depends(要权限("改编排草稿"))):
    说明 = ((await request.json()).get("变更说明") or "").strip()
    if not 说明:
        raise _错(422, "CHANGE_NOTE_REQUIRED", "变更说明必填", "写一句「这一版改了什么、为什么」",
                  field_errors={"变更说明": "必填"})
    with 事务() as c:
        a = _取(c, project_id, cid, 锁=True)
        cfg = a["definition"] or {}
        装, 缺 = 挑规矩(cfg.get("规矩池") or [], _规矩们(c, project_id), _开着的(cfg), _标记(cfg))
        if 缺:
            raise _错(422, "RULES_NOT_IMPORTED", f"这几条规矩后台还没有:{缺}",
                      "先跑 tools/import_lanxiu_prompts.py —— 缺着规矩出的版本,列出来的规矩是不全的")
        上 = _最新版(c, project_id, cid)
        if 上 and 上["content_hash"] == 内容哈希(cfg, 装):
            raise _错(409, "NO_SEMANTIC_CHANGE", f"和 v{上['version_no']} 的内容完全一样",
                      "改了才出版本 —— 一串内容相同的版本号会让「版本变了」失去含义")
        号 = _插版本(c, me, project_id, cid, cfg, 装, "后台编辑", 说明)
    return {"版本": f"v{号}", "note": "**出了版本,没上生产。**" + _接线(a["role_key"])[1]}


@router.post(前缀 + "/chat-assistants/{cid}/production")
async def 聊天助手上生产(project_id: str, cid: str, request: Request,
                   me: 身份 = Depends(要权限("生产审核/发布/回滚"))):
    体 = await request.json()
    号 = 体.get("版本号")
    if not isinstance(号, int) or isinstance(号, bool):
        raise _错(422, "VALIDATION", "版本号要是整数", "给要上生产的那一版的号(v3 就给 3)",
                  field_errors={"版本号": "要整数"})
    with 事务() as c:
        a = _取(c, project_id, cid, 锁=True)
        # 生产指针存的是版本号,库里没外键 —— 「指着的那一版存在」只靠这一句(见契约)
        有 = c.execute(text("""select route_version_id, tools, skill_snapshot from chat_assistant_versions
                              where project_id=:p and chat_assistant_id=:a and version_no=:n and archived_at is null"""),
                       {"p": project_id, "a": cid, "n": 号}).mappings().first()
        if not 有:
            raise _错(404, "NOT_FOUND", f"这个助手没有 v{号}", "回详情看版本列表")
        之前 = a["production_version_no"]
        if 之前 == 号:
            raise _错(409, "NO_CHANGE", f"生产已经是 v{号}", "不用再上一次")
        _核对路由(c, project_id, 有["route_version_id"], 有["tools"] or [], 有["skill_snapshot"])
        c.execute(text("""update chat_assistants set production_version_no=:n, production_set_at=now(),
                              production_set_by=:u, updated_at=now() where project_id=:p and id=:i"""),
                  {"n": 号, "u": me.user_id, "p": project_id, "i": cid})
        _审计(c, me, "chat_assistant.deploy",
              {"chat_assistant_id": cid, "角色键": a["role_key"], "名称": a["name"],
               "之前": (f"v{之前}" if 之前 is not None else None), "之后": f"v{号}"},
              (体.get("理由") or "").strip() or None)
    return {"生产版本": f"v{号}", "之前": (f"v{之前}" if 之前 is not None else None), "note": _接线(a["role_key"])[1]}
