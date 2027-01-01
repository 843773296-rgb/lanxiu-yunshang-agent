"""技能使用统计从同一组合成轨迹计算，覆盖拦截、多技能、旧格式和断行。"""
import json
import os
from pathlib import Path
import sys
import tempfile


def main(root):
    os.environ["LANXIU_DB"] = str(root / "fixture.db")

    def offline(name, args):
        if name in ("socket.connect", "subprocess.Popen"):
            raise RuntimeError("离线测试")
        if name == "sqlite3.connect" and str(root) not in str(args[0]):
            raise RuntimeError("仅可访问隔离临时库")

    sys.addaudithook(offline)
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "agentsite"))
    import skill_registry as sr
    import skill_stats as ss
    import aihub as hub
    sr.ROOT = hub.ROOT = str(root)
    ss.LOG = str(root / "agentsite/evals/skill_usage.jsonl")
    ss._declared = lambda: ["quote","growth","blocked","new"]
    hub._今天 = lambda: "fixture"
    hub._可留数 = hub._检索数 = lambda: (0,0)
    hub._候选数 = lambda: 0
    ss.record([], "")
    ss.record("blocked","",被拦=["blocked"])
    ss.record(["quote","growth"],"",seconds=2)
    ss.record(["growth","growth","blocked"],"",被拦=["growth","blocked"],seconds=4)
    detail = hub.细目()["技能"]
    counts = ss.stats()
    print("触发轮数",counts["触发了技能"],"按技能",counts["各技能"],"后台",sr.使用()[0],
          "看板",[(x["名"],x["次数"]) for x in detail],file=sys.stderr)
    assert counts["触发了技能"]==2 and counts["触发率"]=="50%"
    assert counts["各技能"] == sr.使用()[0] == {"quote":1,"growth":2}
    assert counts["被拦下的"] == sr.使用()[2] == {"growth":1,"blocked":2}
    assert counts["只被闸拦下过的"] == ["blocked"]
    assert counts["从未触发的"] == ["new"]
    assert {x["名"]:x["次数"] for x in detail if x["名"] in ss._declared()} == {"quote":1,"growth":2}
    assert "50%" in next(m["有"] for m in hub.概览()["模块"] if m["号"]==5)
    assert hub.列表("skills")[0]["技能"] == "growth"
    original_ts = sr.使用("quote")["最近"]
    with open(ss.LOG,"ab") as f:
        f.write(b'{"skills":\n\xff\nnull\n[]\n')
        f.write(b'{"skill":"quote","ts":"1970-10-11 11:12:13"}\n')
    assert ss.stats()["总轮次"] == 5
    assert ss.stats()["各技能"] == sr.使用()[0] == {"quote":2, "growth":2}
    assert sr.使用("quote")["最近"] == original_ts
    assert len(hub.列表("skills")) == 5
    assert next(x for x in hub.细目()["技能"] if x["名"]=="quote")["次数"] == 2
    print(json.dumps({"正常轮数":4, "实际放行轮数":2,"放行":counts["各技能"],
                      "被拦":counts["被拦下的"],"损坏后有效记录":ss.stats()["总轮次"]},ensure_ascii=False))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="lx-offline-") as folder:
        main(Path(folder).resolve())
