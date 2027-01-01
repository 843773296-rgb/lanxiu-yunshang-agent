"""检查点和待执行单子的实际参数、工具及回执应完全对应。"""
import asyncio
import json
import subprocess
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import AsyncMock, patch
from sqlalchemy import text

sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_bridge_checkpoint as bc


def run(root):
    engine=bc.connect(root)
    bc.init(engine,root+"/store.db")

    def guard(event,args):
        if event in ("socket.connect","sqlite3.connect"):
            raise RuntimeError("只允许临时库")
    sys.addaudithook(guard)
    import bridge_api as api
    import deps
    import worker
    me=deps.身份("fixture","org",bc.P,"editor",[])
    cases=("good","order","empty","different","wrong_tool","no_payload","null","list","lost_arg")
    with engine.begin() as c, patch.object(api,"连接",lambda:nullcontext(c)), patch.object(api,"事务",lambda:nullcontext(c)):
        for case in cases:
            args={"qty":1,"task":"test"}
            payload={"工具":"assign_task","参数":args}
            actual=args
            if case=="order":
                actual=dict(reversed(list(args.items())))
            if case=="empty":
                actual=payload["参数"]={}
            if case=="different":
                actual={"qty":2,"task":"test"}
            if case=="wrong_tool":
                payload["工具"]="写跟进"
            if case=="no_payload":
                payload=None
            if case=="null":
                actual=payload["参数"]=None
            if case=="list":
                actual=payload["参数"]=[1]
            if case=="lost_arg":
                del payload["参数"]
                actual={}
            snap={"从":"n","等待":{"种类":"external","node_id":"n","载荷":payload}}
            c.execute(text("""insert into execution_runs(id,status,current_step_id,checkpoint_seq,resume_snapshot)
                        values(:i,'waiting_external','n',1,:s)"""),dict(i=case,s=json.dumps(snap)))
            c.execute(text("""insert into bridge_calls(id,project_id,execution_run_id,node_id,tool_name,
                    arguments_snapshot,idempotency_key,status,created_at,revision)
                    values(:i,'fixture',:i,'n','assign_task',:a,:k,'待执行',now(),1)"""),
                    dict(i=case,a=json.dumps(actual),k=case+":n:1"))
        rows=api.桥请求列表(bc.P,me,"待执行",None,100)["rows"]
        listed=sorted(r["id"] for r in rows)
        waiting=sorted(i for i in cases if api.桥请求详情(bc.P,i,me)["还在等它吗"])
        accepted,available=[],[]
        for case in sorted(cases):
            req=AsyncMock()
            req.json.return_value={"结果":"已执行","输出":{"ok":True}}
            ack=asyncio.run(api.桥回执(bc.P,case,req,me))
            if ack["恢复任务"]:
                accepted.append(case)
            assert api.桥请求详情(bc.P,case,me)["状态"]=="已执行"
            if worker._本轮桥回执(c,bc.P,case,"n",1):
                available.append(case)
        count=c.scalar(text("select count(*) from jobs"))
    report=dict(可拉取=listed,当前等待=waiting,触发恢复=accepted,可恢复回执=available,保留回执=len(cases),任务=count)
    print(json.dumps(report,ensure_ascii=False),file=sys.stderr)
    assert listed==waiting==accepted==available==["empty","good","order"] and count==3
    return report


class BridgePayload(unittest.TestCase):
    def test_offline(self):
        subprocess.run([sys.executable,"-B",__file__],check=True,timeout=75)


if __name__=="__main__":
    bc.run=run
    bc.main()
