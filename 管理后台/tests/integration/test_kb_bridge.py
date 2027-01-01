"""离线检查门店知识检索，不加载真实 api、数据库或 curl。"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


def guard(name, _args):
    if name in {"sqlite3.connect", "socket.connect", "subprocess.Popen"}:
        raise AssertionError(name)


def main():
    sys.addaudithook(guard)
    run = Mock()
    stub = SimpleNamespace(岗位到后台角色={"门店顾问": "viewer"}, subprocess=SimpleNamespace(run=run),
                           _后台基址="http://offline.invalid", _后台项目="p", _后台身份="fixture")
    path = Path(__file__).resolve().parents[3] / "backend" / "api_kb.py"
    spec = importlib.util.spec_from_file_location("offline_bridge", path)
    kb = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"api": stub, "worldclock": SimpleNamespace()}), patch.dict(
            os.environ, {}, clear=True):
        spec.loader.exec_module(kb)
        check(kb, run)


def check(kb, run):
    checks, errors = [], []
    secret = "合成反馈标记"
    fragment = {"证据": "第 1 段", "文": "合成原文", "分数": 0.9}
    normal = {"选片": [fragment], "试跑id": "rr_fixture"}
    empty = {"选片": [], "试跑id": "rr_zero"}
    question = "合成提问"
    def case(name, data, ok=None, *, status=200, raw=None, code=0, exc=None, args=None):
        def respond(argv, **_kwargs):
            if exc:
                raise exc
            text = json.dumps(data, ensure_ascii=False) if raw is None else raw
            if "--write-out" in argv:
                text += "\n" + str(status)
            return SimpleNamespace(stdout=text, stderr=secret, returncode=code)
        run.reset_mock()
        run.side_effect = respond
        checks.append(name)
        try:
            reply = kb.kb_rag(*(args if args is not None else [question]))
            if ok is None:
                assert reply.get("error") and reply.get("怎么办") and "hit" not in reply
                assert secret not in json.dumps(reply, ensure_ascii=False)
            else:
                assert ok(reply)
            assert run.call_count == (0 if args is not None else 1)
        except Exception as exc:
            errors.append([name, type(exc).__name__])

    case("refused", {"detail": {"message": secret}})
    case("missing", {})
    case("top", {"code": "VALIDATION", "message": secret, "advice": secret})
    case("partial", {"error": secret, **empty})
    case("http_error", empty, status=503)
    case("redirect", normal, status=302)
    case("bad_json", None, raw=secret)
    case("curl_failed", None, code=28)
    case("no_curl", None, exc=FileNotFoundError(secret))
    case("timeout", None, exc=subprocess.TimeoutExpired(secret, 30))
    for i, value in enumerate([None, True, False, "", {}, "1", 0, [0], [{}],
                               [fragment, {}], [dict(fragment, 文=" ")], [dict(fragment, 证据=[])],
                               [dict(fragment, 分数=False)], [dict(fragment, 分数=float("inf"))]]):
        case(f"bad_{i}", {"选片": value})
    for i, args in enumerate([[""], [42], ["问", []], ["问", "陌生岗位"]]):
        case(f"arg_{i}", {}, args=args)
    case("bad_id", dict(normal, 试跑id=" "))
    case("bad_score", {"选片": [dict(fragment, 分数=11)]})
    case("zero", empty, lambda x: x["hit"] == 0 and x["试跑id"] == "rr_zero")
    case("hit", normal, lambda x: x["hit"] == 1 and x["证据们"][0]["正文"] == "合成原文")
    case("vector", {"选片": [dict(fragment, 分数=None)]},
         lambda x: x["hit"] == 1 and x["试跑id"] is None and "未存档" in x["怎么评价"])
    case("no_record", {"选片": []}, lambda x: x["hit"] == 0 and "未存档" in x["怎么评价"])
    case("stdin", normal, lambda _: question not in str(run.call_args.args) and
         json.loads(run.call_args.kwargs["input"])["要生成"] is False)
    print(json.dumps({"count": len(checks), "failed": errors}, ensure_ascii=False, indent=2))
    assert not errors


if __name__ == "__main__":
    main()
