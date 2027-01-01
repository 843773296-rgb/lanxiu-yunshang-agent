"""在离线库中核对四种门店场景用到的 MCP 字段与服务契约，不运行工具。"""
import sqlite3
from contextlib import closing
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
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend"))
    # 临时工作树的服务模块优先，读源码和公开契约；注入模拟助手挂载及技能，不启动 SDK。
    import mcp_registry as m
    import domains
    import api
    import skill_registry as skills
    import pending_actions
    m.ROOT = str(root)
    skills.技能目录 = str(root / "skill")
    quote = root / "skill/quote/SKILL.md"
    quote.parent.mkdir(parents=True)
    quote.write_text("核对报价 `kb_bom` `get_stock`")
    db = os.environ["LANXIU_DB"]
    with closing(sqlite3.connect(db)) as c:
        m.确保表(c)
        skills.确保表(c)
        c.execute("insert into mcp_tool_cfg(name,enabled,version) values('get_stock',0,3)")
        c.execute("insert into skill_cfg(name,status) values('quote','已发布')")
        c.commit()
    before = Path(db).read_bytes()
    roles = {t:["all"] for t in m._全部工具()}
    roles["assign_task"].append("task")
    with patch.object(m,"角色挂载",return_value=roles):
        data = m.总览(db)
    cases = {r["场景"]:r for r in data.get("场景",[])}
    print("场景", list(cases),file=sys.stderr)
    assert set(cases) == {"派单","交付","跟进","报价"}
    tools = {x["名称"]:x for x in data["工具"]}
    names = {"派单":"assign_task","交付":"record_delivery_notice","跟进":"recovery_followup","报价":"kb_bom"}
    for scene,case in cases.items():
        ids = [s["工具"] for s in case["步骤"]]
        assert names[scene] in ids
        for k in ids:
            t = tools[k]
            assert t["服务"] == "lanxiu-"+domains.归属[k] and t["全名"]==domains.全名(k)
            assert t["服务版本"] == domains.服务版本 and t["契约标识"]
            assert scene in t["适用场景"] and t["角色"] == roles[k]
            assert t["读写"] == ("写" if k in api.WRITE_TOOLS else "读")
            assert t["确认档"] == (pending_actions.档位(k) if k in api.WRITE_TOOLS else None)
    assert "get_stock" in cases["报价"]["停用"] and tools["get_stock"]["配置版本"]==3
    assert cases["报价"]["技能"][0]["状态"]=="已发布"
    assert "get_stock" in cases["报价"]["技能"][0]["引用"]
    assert all(tools[s["工具"]]["读写"]=="读" for s in cases["报价"]["步骤"])
    with patch.object(m,"角色挂载",return_value=None), patch.object(m,"_全部工具",return_value=["kb_bom"]):
        degraded=m.总览(db)
        assert not degraded["角色取得到"]
        assert "assign_task" in degraded["场景"][0]["缺失"]
    with patch.object(m,"角色挂载",return_value=roles), patch.dict(
            next(x for x in api.SCHEMAS+api.SHOP_SCHEMAS+api.KB_SCHEMAS if x["name"]=="get_stock"),
            {"description":"合成变更"}):
        edited = {t["名称"]:t for t in m.总览(db)["工具"]}
        assert edited["get_stock"]["契约标识"] != tools["get_stock"]["契约标识"]
        assert edited["kb_bom"]["契约标识"] == tools["kb_bom"]["契约标识"]
    assert Path(db).read_bytes() == before
    print(json.dumps({"映射":{k:len(v["步骤"]) for k,v in cases.items()},
                      "服务":len(data["服务"]), "目录":len(tools), "报价停用项":cases["报价"]["停用"],
                      "缺失可见":True,"契约变更可识别":True,"只读":True},ensure_ascii=False))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="lx-offline-") as folder:
        main(Path(folder).resolve())
