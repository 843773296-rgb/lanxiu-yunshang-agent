"""合成工具日志。禁止连接真实数据库、SDK 或网络。"""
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
    import mcp_registry as m
    m.ROOT = str(root)
    path = root / ".feynman" / "spans.jsonl"
    path.parent.mkdir()
    assert m.最近调用() == {}

    def row(tid, sid, ts=1800000000, status="ok", result="合成返回", **kw):
        return dict(trace_id=tid,span_id=sid,start=ts,end=ts+0.125,status=status,
                    attr={"gen_ai.operation.name":"execute_tool","gen_ai.tool.name":"mcp__tasks__dispatch",
                          "gen_ai.tool.call.result":result}, **kw)

    def line(r):
        return (json.dumps(r, ensure_ascii=False)+"\n").encode()

    first = line(row("t","s"))
    path.write_bytes(first)
    one = m.最近调用()
    print("单行",one,file=sys.stderr)
    assert one["dispatch"]["次数"] == 1
    content = b"".join([first, line(row("t","s",status="error")),
        line(row("t2","s",ts=1800000010,status="未收尾")),
        line(row("t3","s",ts=1799999922,result="参数不对，合成返回")),
        line({"attr":{"gen_ai.operation.name":"invoke_agent","gen_ai.tool.name":"dispatch",
                      "message":"execute_tool dispatch"}}),
        line({"attr":"execute_tool"}), line(["execute_tool"]), b'{"execute_tool":',
        b'\xff\n', line(row("t4","s",status="ok") | {"start": "bad"}),
        line(row("t5","s") | {"start":1e55})])
    path.write_bytes(content)
    result = m.最近调用()
    d = result["dispatch"]
    assert d["次数"] == 3 and d["报错"] == 2 and d["未收尾"] == 1, d
    assert d["平均毫秒"] == 125 and d["最近状态"] == "未收尾"
    assert "合成返回" not in json.dumps(d,ensure_ascii=False)
    assert d["最近"] == m.time.strftime("%m-%d %H:%M",m.time.localtime(1800000010))
    path.write_bytes(first + line(row("v","w")))
    assert m.最近调用(len(first))["dispatch"]["次数"] == 1
    assert not m.最近调用(len(first)-3)
    path.write_bytes(line(row("",""))*2)
    assert m.最近调用()["dispatch"]["次数"] == 2
    # 同一短名历史服务兼容，外部同名和不属于工具的记录不混入。
    def entry(domain):
        r = row("test",domain)
        r["attr"].update({"gen_ai.tool.name":"assign_task",
                          "lanxiu.tool.full_name":f"mcp__{domain}__assign_task"})
        return line(r)
    path.write_bytes(entry("work")+entry("task")+entry("unrelated"))
    assert m.最近调用()["assign_task"]["次数"] == 2
    print(json.dumps({"同名归属":True, "首行":1,"合并后":d,"切边":True,"匿名各计":True},ensure_ascii=False))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="lx-offline-") as folder:
        main(Path(folder).resolve())
