"""桥请求列表、明细、迟到回执按运行门店快照过滤。只在临时库执行。"""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import HTTPException
from sqlalchemy import text
import asyncio
import json
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_bridge_checkpoint as bc


def run(root):
    engine = bc.connect(root)
    bc.init(engine, root + "/store.db")

    def guard(event, args):
        if event in ("socket.connect", "sqlite3.connect"):
            raise RuntimeError("仅允许临时数据库")

    sys.addaudithook(guard)
    import bridge_api as bridge
    from deps import 身份
    project = bc.P
    shop = 身份("user", "org", project, "editor", [], " sh001 ")
    service = 身份("receiver", "org", project, "editor", [])
    with engine.begin() as conn, patch.object(bridge, "连接", lambda: nullcontext(conn)), \
            patch.object(bridge, "事务", lambda: nullcontext(conn)):
        conn.execute(text("alter table human_requests add column store_id text"))
        conn.execute(text("create table workflow_documents(project_id text,execution_run_id text,store_id text)"))

        def add(rid, source=None, docs=(), tasks=(), current=False, result=None):
            ref = {"受理门店": source} if source else {}
            snap = {"从": "n", "等待": {"种类": "external", "node_id": "n", "载荷": {"工具": "写跟进", "参数": {}}}}
            conn.execute(text("""insert into execution_runs
                    (id,definition_ref,status,current_step_id,checkpoint_seq,resume_snapshot)
                    values(:i,:ref,:s,'n',1,:snap)"""),
                         dict(i=rid, ref=json.dumps(ref), s="waiting_external" if current else "cancelled",
                              snap=json.dumps(snap)))
            for tbl, stores in (("workflow_documents", docs), ("human_requests", tasks)):
                for store in stores:
                    conn.execute(text(f"insert into {tbl}(project_id,execution_run_id,store_id) values(:p,:i,:s)"),
                                 dict(p=project, i=rid, s=store))
            conn.execute(text("""insert into bridge_calls
                  (id,project_id,execution_run_id,node_id,tool_name,arguments_snapshot,idempotency_key,status,
                   result_output,created_at,revision) values(:i,:p,:i,'n','写跟进','{}',:k,:s,:r,now(),1)"""),
                         dict(i=rid, p=project, k=rid + ":n:1", s="已执行" if result else "待执行",
                              r=json.dumps(result) if result else None))

        add("a-other", "SH002", current=True)
        add("b-conflict", "SH001", ["SH001"], ["SH002"], current=True)
        add("c-empty", "SH001", [None], current=True)
        add("d-unknown", current=True)
        add("e-local", "SH001", current=True)
        add("f-task", tasks=[" sh001 "], current=True)
        add("late-away", docs=["SH002"])
        add("late-local", docs=["SH001"])
        add("done-away", "SH002", result={"是新写的": True})
        add("done-local", "SH001", result={"是新写的": False})

        def fetch(who=shop, state="待执行", rid=None, limit=100):
            return bridge.桥请求列表(project, who, state, rid, limit)

        def status(call):
            try:
                call()
                return 200
            except HTTPException as exc:
                return exc.status_code

        async def body():
            return {"结果": "已执行", "输出": {"是新写的": True}}

        def ack(who, rid):
            return asyncio.run(bridge.桥回执(project, rid, SimpleNamespace(json=body), who))

        items = fetch()
        probe = dict(门店待办总数=items["total"], 首页=[r["id"] for r in fetch(limit=1)["items"]],
                     外店按编号查询=fetch(rid="a-other")["total"], 门店已执行总数=fetch(state="已执行")["total"],
                     同步账号总数=fetch(service)["total"],
                     详情状态=[status(lambda: bridge.桥请求详情(project, i, shop))
                           for i in ("a-other", "b-conflict", "c-empty", "d-unknown", "late-away", "done-away")],
                     外店回执状态=status(lambda: ack(shop, "late-away")))
        print(json.dumps(probe, ensure_ascii=False), file=sys.stderr)
        assert probe == dict(门店待办总数=2, 首页=["e-local"], 外店按编号查询=0, 门店已执行总数=1, 同步账号总数=6,
                             详情状态=[404]*6, 外店回执状态=404)
        assert [r["id"] for r in items["rows"]] == ["e-local", "f-task"]
        assert bridge.桥请求详情(project, "done-local", shop)["业务结果"]["结论"] == "本次未新增"
        assert bridge.桥请求详情(project, "late-away", service)["状态"] == "待执行"
        for who, rid in [(shop, "late-local"), (service, "late-away")]:
            assert ack(who, rid)["恢复任务"] is None
            detail = bridge.桥请求详情(project, rid, who)
            assert detail["业务结果"]["结论"] == "已确认写入" and detail["运行状态"] == "cancelled"
            assert status(lambda: ack(who, rid)) == 409
        assert conn.scalar(text("select count(*) from jobs")) == 0
        return probe


class BridgeScopeTest(unittest.TestCase):
    def test_scope(self):
        subprocess.run([sys.executable, "-B", __file__], check=True, timeout=75)


if __name__ == "__main__":
    bc.run = run
    bc.main()
