"""临时目录中并发写技能调用日志，校验中途读、滚动和替换失败。"""
from concurrent.futures import ThreadPoolExecutor
import threading
from unittest.mock import patch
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
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "agentsite"))
    import skill_stats as ss
    path = root / "skill_usage.jsonl"
    ss.LOG = str(path)
    ready = threading.Barrier(12, timeout=10)
    invalid = []

    def parse():
        return [json.loads(s) for s in path.read_text().splitlines() if s.strip()]

    def worker(i):
        ready.wait()
        for j in range(12):
            ss.record(f"s{i}_{j}", "离线验证")
            try:
                if not parse():
                    invalid.append("空")
            except ValueError:
                invalid.append("断行")

    with ThreadPoolExecutor(max_workers=12) as ex:
        list(ex.map(worker, range(12)))
    rows = parse()
    print("应有144条，实际",len(rows),"中途空或坏",len(invalid),file=sys.stderr)
    assert not invalid and len(rows) == len({x["skill"] for x in rows}) == 144
    for k in range(80):
        ss.record(f"extra-{k}", "")
    rows = parse()
    assert len(rows) == 200 and [r["skill"] for r in rows[-80:]] == [f"extra-{k}" for k in range(80)]
    old = path.read_bytes()
    with patch.object(ss.os, "replace", side_effect=OSError("模拟存储故障")):
        try:
            ss.record("failed", "")
        except OSError:
            pass
        else:
            raise AssertionError("未报告保存失败")
    assert path.read_bytes() == old
    assert not list(root.glob("*.tmp"))
    path.write_bytes(old.rstrip(b"\n"))
    ss.record("after", "")
    assert len(parse()) == 200 and parse()[-1]["skill"] == "after"
    print(json.dumps({"并发写入":144,"中途坏读":len(invalid),"保留":len(rows),"故障保持原文件":True},ensure_ascii=False))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="lx-offline-") as folder:
        main(Path(folder).resolve())
