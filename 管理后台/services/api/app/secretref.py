#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 `secret_ref` 这个**定位符**解析成真凭据 —— 只给探测和真调用用。

## 为什么在这之前没有这个文件,以及那意味着什么

`connections.py::检查密钥引用` 一直在验「它像不像一个定位符」,
**但全仓没有任何地方把它解析开** —— 也就是说这个后台从来没拿它调过任何东西。

而探测口(`POST /model-connections/{id}/probe`)写着 `探法: "真实端点"`,
却**全程没碰过网络**:它读适配器契约、写一行字、落库。

> **一个写着「真实端点」而从没发过一个请求的探测,和一个真探过的,
> 在 capabilities 上长得一模一样。**

这个文件是那句话的解法的一半(另一半是让探测真的发请求)。

## 三条硬规矩

**① 解析结果绝不进返回值、异常、日志、库。**
这个模块只返回**要加哪几个请求头**,而且:
  · 异常里只说「哪一种定位符解析失败」,**不带值、不带长度**
  · `遮(值)` 是唯一允许外露的形式,它只给前 0 位(= 什么都不给)
这条不是洁癖:仓库红线写着「**凭据绝不写进任何返回值或异常**」,
而 `errors.泄密检查` 会把带凭据字样的错误体整个变成 500 —— 今天已经触发过四次。

**② 只认白名单里的几种定位符,认不出就抛。**
`env://VAR` / `keychain://服务/账号`。`vault://` 和 `ref:` **明确不支持** ——
声明支持而其实没接,比不支持更坏:那会让「探过了」保一个没人接的通道。

**③ 不缓存。** 每次重新解析。缓存一个凭据意味着它在进程里多活一段时间,
而换掉一个泄露的凭据之后,缓存会让旧的继续生效。
"""
import json
import os
import re
import subprocess
import urllib.parse

_定位符 = re.compile(r"^(env|keychain)://(.+)$")


class 解析不了(Exception):
    """⚠️ 这个异常的文字里**绝不带凭据的值,也不带它的长度** —— 长度也是信息。"""


def 遮(值):
    """唯一允许外露的形式:**什么都不给**,只说有没有。"""
    return "(有值,已遮)" if 值 else "(空)"


_建议 = {
    "格式": "凭据引用格式无效，请核对本版连接配置。",
    "环境缺失": "执行进程未取得环境变量，请核对进程启动配置。",
    "组件不可用": "钥匙串读取工具不可用，请核对进程所在环境。",
    "读取超时": "钥匙串读取超时，请核对进程能否在无人值守时读取。",
    "读取未成功": "钥匙串读取未成功，请核对条目和该进程的访问权限。",
    "内容为空": "凭据内容为空，请由管理员更新。",
    "结构不符": "钥匙串内容结构不符，请核对连接类型和凭据结构。",
    "不可用值": "凭据内容无法用于请求，请核对格式。",
}


class _来源失败(解析不了):
    """跨层只传固定分类。异常正文、命令输出和定位符一律不作提示。"""

    def __init__(self, category):
        self.category = category if type(category) is str and category in _建议 else None
        super().__init__(_建议.get(self.category, "无法读取凭据。"))


def 模型凭据提示(引用, error=None):
    if type(error) is _来源失败 and type(error.category) is str and error.category in _建议:
        return "模型凭据未就绪，未发出模型请求。" + _建议[error.category]
    return _来源提示(引用)


def _来源提示(引用):
    """只根据引用类型给运维提示。禁止在运行详情和异常中拼接定位符及解析器输出。"""
    path = 引用.strip() if isinstance(引用, str) else ""
    if path.startswith("env://"):
        return "模型凭据未就绪，未发出模型请求。请管理员核对执行进程启动时的环境变量和本版连接引用。"
    if path.startswith("keychain://"):
        return "模型凭据未就绪，未发出模型请求。请管理员核对执行进程的钥匙串访问权限及本版连接引用。"
    return "模型凭据未就绪，未发出模型请求。请管理员核对本版连接的凭据来源和引用格式。"


def 解析(secret_ref):
    """定位符 → (请求头字典, 这凭据从哪来的一句人话)—— **Anthropic 那套头**(模型连接探测 / 真调用)。

    ⚠️ **返回的头字典是要直接塞进请求的,不许往任何地方记。**
    通用 HTTP 请求(三期节点)要按连接上登记的方式装头,用下面的 `凭据头`;两个口共用 `_取原值`,原值仍只在这个模块里活。
    """
    try:
        值, _, 种 = _取原值(secret_ref)
    except _来源失败 as problem:
        safe = _来源失败(problem.category)
        safe.args = (模型凭据提示(secret_ref, safe),)
        raise safe from None
    except Exception:
        raise 解析不了(模型凭据提示(secret_ref)) from None
    if (种 not in ("env", "keychain") or not isinstance(值, str)
            or not 值.strip() or not 值.isprintable()):
        failure = _来源失败("不可用值")
        failure.args = (模型凭据提示(secret_ref, failure),)
        raise failure
    来路 = 种 + "://…"
    if 种 == "env":
        return {"x-api-key": 值, "anthropic-version": "2023-06-01"}, 来路
    return ({"authorization": "Bearer " + 值, "anthropic-version": "2023-06-01",
             "anthropic-beta": "oauth-2025-04-20"}, 来路)


def 凭据头(secret_ref, 方式=None, 头名=None):
    """定位符 + 连接上登记的鉴权方式 → (请求头字典, 来路)。给 HTTP 请求节点用(11-16,设计稿 H3:密钥挂连接、发送那一刻才加头)。
      方式 = None / "无"       → 不加头(公开接口)
      方式 = "令牌"            → 标准的持有者令牌头:authorization: Bearer <值>
      方式 = "自定义头"         → <头名>: <值>(头名必填,比如 x-api-key)
    编码用中文(connections.鉴权方式们 是同一份清单):这些值会出现在 422 提示和列表里,
    而 `errors.泄密检查` 连值一起扫、见到凭据类英文词就把响应判成泄漏 —— 异常文案里同样不写那些词。
    ⚠️ 返回的头只许塞进请求;记录里要用 `遮头` 打码。"""
    if not 方式 or 方式 == "无":
        return {}, "(不带凭据)"
    值, _, 种 = _取原值(secret_ref)
    if 种 not in ("env", "keychain") or not isinstance(值, str) or not 值.strip() or not 值.isprintable():
        raise _来源失败("不可用值")
    来路 = 种 + "://…"
    if 方式 == "令牌":
        return {"authorization": "Bearer " + 值}, 来路
    if 方式 == "自定义头":
        名 = (头名 or "").strip().lower()
        if not 名 or not re.fullmatch(r"[a-z0-9][a-z0-9\-]{0,60}", 名):
            raise 解析不了("自定义请求头的名字不合法(只许小写字母数字和连字符,以字母数字开头)")
        return {名: 值}, 来路
    raise 解析不了("未知的鉴权方式，请检查连接配置")


def 路径里的凭据(secret_ref):
    """定位符 → (原值, 来路)。给**凭据在地址路径里**的那类接口用 —— 飞书群机器人 webhook 的 hook id 就是这种(11-20 人工介入飞书通知)。
    ⚠️ 返回的原值只许拼进要发的地址;记录 / 事件 / 错误里一律用 `遮`,地址也只记到 hook 那一段为止。"""
    值, 来路, _ = _取原值(secret_ref)
    return 值, 来路


_敏感头 = ("authorization", "x-api-key", "api-key", "apikey", "x-auth-token", "cookie", "proxy-authorization")


def 遮头(头, 凭头=()):
    """按本次连接实际使用的鉴权头名和常见敏感键一起遮盖，忽略大小写。"""
    names = set(_敏感头) | {"set-cookie"} | {str(k).strip().lower() for k in 凭头}
    def sensitive(key):
        k = str(key).strip().lower()
        return k in names or "secret" in k or "token" in k
    return {k: 遮(v) if sensitive(k) else v for k, v in (头 or {}).items()}


def _取原值(secret_ref):
    """定位符 → (原值, 来路人话, 种类)。**只给本模块的两个装头函数用**,别从外面调。"""
    s = secret_ref.strip() if isinstance(secret_ref, str) else ""
    m = _定位符.match(s)
    if not m:
        raise _来源失败("格式")
    种, 体 = m.group(1), m.group(2)
    if 种 == "env":
        v = os.environ.get(体)
        if not v:
            raise _来源失败("环境缺失")
        return v, f"env://{体}", "env"
    # keychain://服务/账号 —— 照 `agent/v1.py::provider()` 那条路读,
    # 它已经在这台机器上用了几个月。**这里只调它、不复制它的解析**。
    if "/" not in 体:
        raise _来源失败("格式")
    服务, 账号 = 体.split("/", 1)
    # ⚠️ **百分号解码。** 定位符不许带空白(`connections._定位符` 要 `\S+`)——
    # 那条规矩是对的:带空格的定位符在日志和请求头里会有歧义。
    # 所以服务名里的空格写成 `%20`,在这儿解开。
    # (这台机器上那条是 `keychain://Claude%20Code-credentials/用户名`。)
    服务 = urllib.parse.unquote(服务)
    账号 = urllib.parse.unquote(账号)
    if not all(v.strip() and v.isprintable() for v in (服务, 账号)):
        raise _来源失败("格式")
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", 服务, "-a", 账号, "-w"],
            capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        raise _来源失败("读取超时") from None
    except (FileNotFoundError, PermissionError):
        raise _来源失败("组件不可用") from None
    except Exception:
        raise _来源失败("读取未成功") from None
    if out.returncode != 0:
        # 非零退出无法区分条目不存在和访问受限。
        raise _来源失败("读取未成功")
    原 = (out.stdout or "").strip()
    if not 原:
        raise _来源失败("内容为空")
    # Claude Code 的那一条存的是一段 JSON,token 在 claudeAiOauth.accessToken 里
    tok = 原
    if 原.startswith("["):
        raise _来源失败("结构不符")
    if 原.startswith("{"):
        try:
            tok = (json.loads(原).get("claudeAiOauth") or {}).get("accessToken") or ""
        except Exception:
            raise _来源失败("结构不符") from None
    if not isinstance(tok, str) or not tok.strip() or not tok.isprintable():
        raise _来源失败("结构不符")
    return tok, f"keychain://{服务}/…", "keychain"


# ── 一道结构性的闸:**凭据不许进任何要落库或返回的东西** ──────────────
#
# ⚠️ 这不是防御性编程。这个仓库记着:
# > 一条从没被攻击过的「结构性保证」,实际上仍然只是约定。
# 所以 `probe` 落 capabilities 之前过这一道,而 `boundary_audit` 那边会攻击它。

_可疑 = re.compile(
    r"(sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{12,}"
    r"|eyJ[A-Za-z0-9._\-]{12,})")
# ⚠️ **这上面不许写出真实的匹配串** —— 被扫描的文件里写出真串会让
# `scan_secrets.sh` 匹配到自己。这几个是**形状**(前缀 + 长度),不是真值。
_可疑键 = ("authorization", "x-api-key", "api_key", "apikey",
          "access_token", "accesstoken", "secret", "password")


def 查有没有漏凭据(东西, 路径="capabilities"):
    """递归查一个将要落库/返回的结构里有没有凭据。返回问题列表(空 = 干净)。

    判两样:**键名像凭据**,和**值长得像凭据**。
    只判一样不够 —— 一个叫 `note` 的字段里塞一个 Bearer 串,键名那一关过得去。
    """
    坏 = []

    def 走(x, 路):
        if isinstance(x, dict):
            for k, v in x.items():
                if str(k).lower() in _可疑键:
                    坏.append(f"{路}.{k}:**键名像凭据**")
                走(v, f"{路}.{k}")
        elif isinstance(x, (list, tuple)):
            for i, v in enumerate(x):
                走(v, f"{路}[{i}]")
        elif isinstance(x, str) and _可疑.search(x):
            # ⚠️ **不把命中的那段写进问题里** —— 那就等于把凭据抄进了错误体
            坏.append(f"{路}:**值长得像凭据**(不回显)")

    走(东西, 路径)
    return 坏
