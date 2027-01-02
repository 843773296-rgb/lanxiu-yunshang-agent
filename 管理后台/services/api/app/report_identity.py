"""本机经营报告同步身份。配置不进入数据库，关闭服务端配置即可撤销。"""
import argparse
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import time

SERVER = "LANXIU_REPORT_SERVICE_FILE"
CLIENT = "LANXIU_REPORT_CLIENT_FILE"
FORMAT = "local-report-v1"
FIELDS = {"project", "store", "principal", "version", "service", "issued", "expires", "port", "format"}
MAX_SECONDS = 30 * 86400


class Denied(Exception):
    """只对外提供固定状态，不包含输入或凭据。"""


def shop_digest(name):
    if (not isinstance(name,str) or not name.strip() or len(name)>128 or not name.isprintable()
            or name != name.strip() or name in ("全部门店", "所有门店", "*")):
        raise Denied()
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


def _check(data, side):
    if type(data) is not dict or data.get("format") != FORMAT:
        raise Denied()
    fields = FIELDS | {side}
    if "shop_digest" in data:
        if type(data["shop_digest"]) is not str or not re.fullmatch("[a-f0-9]{64}",data["shop_digest"]):
            raise Denied()
        fields.add("shop_digest")
    if set(data) != fields:
        raise Denied()
    for key in ("project", "store", "principal", "version"):
        if not isinstance(data[key], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", data[key]):
            raise Denied()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,63}", data["store"]):
        raise Denied()
    if type(data["service"]) is not str or not re.fullmatch("svc_report_[a-f0-9]{24}", data["service"]):
        raise Denied()
    if type(data[side]) is not str or not re.fullmatch("[a-f0-9]{64}", data[side]):
        raise Denied()
    if any(type(data[k]) is not int for k in ("issued", "expires", "port")):
        raise Denied()
    if not (1024 <= data["port"] <= 65535 and data["issued"] <= time.time() < data["expires"]
            <= data["issued"] + MAX_SECONDS):
        raise Denied()
    return data


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise Denied()
    return dict(pairs)


def _private(info):
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise Denied()


def load_profile(*, server):
    """每次请求重读，过期、替换、内容缺失一律拒绝。"""
    try:
        path = Path(os.environ.get(SERVER if server else CLIENT, ""))
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise Denied()
        _private(path.parent.stat())
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            _private(info)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 4096:
                raise Denied()
            data = os.read(fd, 4097)
            if len(data) != info.st_size:
                raise Denied()
        finally:
            os.close(fd)
        doc = json.loads(data.decode("ascii"), object_pairs_hook=_unique)
        return _check(doc, "digest" if server else "token")
    except (OSError, RuntimeError, ValueError):
        raise Denied() from None


def _scope(data):
    scope = {k: data[k] for k in FIELDS}
    if "shop_digest" in data:
        scope["shop_digest"] = data["shop_digest"]
    return scope


def fingerprint(profile):
    return hashlib.sha256(json.dumps(_scope(profile), sort_keys=True).encode("ascii")).hexdigest()


def _digest(profile, token):
    return hashlib.sha256((fingerprint(profile) + ":" + token).encode("ascii")).hexdigest()


def authorize(project, request):
    """独立凭证仅允许本机专用接口。任何项目成员身份头都不能进入此通道。"""
    import runtime_cfg as cfg

    if cfg.APP_ENV not in ("development", "test") or cfg.AUTH_MODE != "dev":
        raise Denied()
    data = load_profile(server=True)
    if not request.client or request.client.host != "127.0.0.1" or project != data["project"]:
        raise Denied()
    if tuple(request.scope.get("server") or ()) != ("127.0.0.1", data["port"]):
        raise Denied()
    if any(k in request.headers for k in ("x-dev-user", "forwarded", "x-forwarded-for", "x-forwarded-host")):
        raise Denied()
    headers = request.headers.getlist("authorization")
    match = re.fullmatch("Bearer ([0-9a-f]{64})", headers[0]) if len(headers) == 1 else None
    if not match or not hmac.compare_digest(_digest(data, match[1]), data["digest"]):
        raise Denied()
    return _scope(data)


def create(directory, *, project, store, principal, version, port, hours, shop=None):
    if type(hours) is not int or not 1 <= hours <= MAX_SECONDS // 3600:
        raise Denied()
    directory = Path(directory)
    if not directory.is_absolute() or directory.resolve() != directory:
        raise Denied()
    if any((p / ".git").exists() for p in directory.parents):
        raise Denied()
    issued = int(time.time())
    client = _check(dict(project=project, store=store, principal=principal, version=version,
                         service="svc_report_" + secrets.token_hex(12), token=secrets.token_hex(32),
                         issued=issued, expires=issued + hours * 3600, port=port, format=FORMAT), "token")
    if shop is not None:
        client["shop_digest"] = shop_digest(shop)
    policy = dict(_scope(client), digest=_digest(client, client["token"]))
    directory.mkdir(mode=0o700)
    _private(directory.stat())
    for name, data in (("client.json", client), ("service.json", policy)):
        with os.fdopen(os.open(directory / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as fp:
            json.dump(data, fp)
    return client["service"]


def exchange(profile, method, suffix, payload=None):
    """专用请求只经 IPv4 回环，禁用代理、自动重定向和自动重试。"""
    current = load_profile(server=False)
    if not hmac.compare_digest(fingerprint(current), fingerprint(profile)):
        raise Denied()
    path = "/api/v1/projects/" + current["project"] + "/store-report-sync/" + suffix
    client = http.client.HTTPConnection("127.0.0.1", current["port"], timeout=8)
    try:
        body = json.dumps(payload).encode() if payload is not None else None
        client.request(method, path, body=body, headers={
            "Authorization": "Bearer " + current["token"], "Content-Type": "application/json"})
        reply = client.getresponse()
        if reply.status != 200:
            raise Denied()
        raw = reply.read(262145)
        if len(raw) > 262144:
            raise Denied()
        msg = json.loads(raw, object_pairs_hook=_unique)
        if type(msg) is not dict or msg.get("scope") != fingerprint(current):
            raise Denied()
        return msg
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise Denied() from None
    finally:
        client.close()


def preflight():
    profile = load_profile(server=False)
    msg = exchange(profile, "GET", "permission")
    if msg.get("ready") is not True or msg.get("format") != FORMAT:
        raise Denied()
    return _scope(profile)


def main():
    parser = argparse.ArgumentParser(description="本机经营报告同步专用账号")
    cmd = parser.add_subparsers(dest="op", required=True)
    make = cmd.add_parser("init", help="仅创建本机配置文件，不启用，不修改项目授权")
    for key in ("directory", "project", "store", "principal", "version"):
        make.add_argument("--" + key, required=True)
    make.add_argument("--port", type=int, required=True)
    make.add_argument("--hours", type=int, default=12)
    make.add_argument("--shop-stdin", action="store_true", help="从标准输入读一行门店全称，未提供时仅可预检")
    cmd.add_parser("check", help="只读核对账号和范围，无业务操作")
    options = vars(parser.parse_args())
    op = options.pop("op")
    try:
        if op == "init":
            if options.pop("shop_stdin"):
                options["shop"] = sys.stdin.readline(131).rstrip("\r\n")
            print("已生成本机文件，尚未启用。专用账号", create(**options))
        else:
            preflight()
            print("专用账号和门店范围已核实。未拉单，未调用模型。")
    except (Denied, OSError, ValueError, RuntimeError):
        print("未完成。请检查本机专用配置、有效期、后台端口和门店授权。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
