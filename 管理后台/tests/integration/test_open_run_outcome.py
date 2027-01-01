"""合成数据验收。访问密钥和计费不接真实服务，业务行只在临时 PG。"""
from pathlib import Path
import sys, json, unittest, subprocess, os, shutil
from unittest.mock import patch
from contextlib import ExitStack
from sqlalchemy import text
from fastapi import HTTPException
sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_bridge_checkpoint as bc

def run(root):
    eng=bc.connect(root)
    bc.init(eng, root+"/store.db")
    def guard(name,args):
        if name in ("socket.connect","sqlite3.connect"):raise RuntimeError("offline")
    sys.addaudithook(guard)
    import open_api as oa
    report={}
    cases={
        "legacy":("succeeded","assign_task","已执行",{},{}),
        "malformed":("succeeded","assign_task","已执行",{"是新执行的": "true"},{}),
        "review":("succeeded","差评处置","已执行",{"是新执行的":False,"数据":{"写了":False}},{}),
        "read":("succeeded","store_report","已执行",{},{}),
        "write":("succeeded","assign_task","已执行",{"是新执行的":True},{}),
        "repeat":("succeeded","assign_task","已执行",{"是新执行的":False},{}),
        "empty_batch":("succeeded","派回访任务","已执行",{"是新执行的":False,"数据":{"派了":[]}},{}),
        "unknown":("reconciling","assign_task","执行失败",{},{"code":"IN_DOUBT"}),
        "pending":("cancelled","assign_task","待执行",{},{}),
        "expired":("expired","store_report","已执行",{},{}),
        "rejected":("failed","assign_task","执行失败",{},{"code":"TOOL_REFUSED"}),
    }
    with eng.begin() as c:
        c.execute(text("alter table execution_runs add column output_ref jsonb"))
        c.execute(text("create table run_steps(project_id text,execution_run_id text,node_id text,status text,error_detail jsonb)"))
        c.execute(text("create table run_events(project_id text,execution_run_id text,seq int,event_type text,step_id text,occurred_at timestamptz)"))
        for rid,(st,tool,receipt,data,detail) in cases.items():
            c.execute(text("""insert into execution_runs(id,status,definition_ref,completion_reason) values(:rid,:st,:ref,:why)"""),
                      dict(rid=rid,st=st,ref=json.dumps({"密钥id":"test-id"}),why="needs_verification" if st=="reconciling" else None))
            c.execute(text("""insert into bridge_calls(id,project_id,execution_run_id,node_id,idempotency_key,status,tool_name,
              arguments_snapshot,error_detail,acked_at,result_output)
              values (:rid,'fixture',:rid,'agent',:rid,:receipt,:tool,:args,:detail,now(),:data)"""),
              dict(rid=rid,receipt=receipt,tool=tool,args=json.dumps({"input":"DO_NOT_SURFACE"}),
                   detail=json.dumps(dict(detail,消息="DO_NOT_SURFACE")),data=json.dumps(dict(data,结果="DO_NOT_SURFACE"))))
    with ExitStack() as stack:
        for name,v in [('事务',eng.begin),('连接',eng.connect),('_过闸',lambda *a:True),('_记一笔',lambda *a,**kw:None),
                       ('_认密钥',lambda c,key:{"id":key,"project_id":"fixture"})]:
            stack.enter_context(patch.object(oa,name,v))
        for rid in cases:
            cancel=oa.对外取消(rid,"test-id")
            result=oa.对外查结果(rid,"test-id")
            events=oa.对外事件(rid,"test-id")
            assert "DO_NOT_SURFACE" not in str([result,events,cancel])
            assert result["状态"]==events["状态"]==cancel["状态"]
            assert result["跑完了吗"]==events["跑完了吗"]==(rid!="unknown")
            assert len(cancel["已经发生的写入"])==int(rid=="write")
            assert len(cancel["待核实的写入"])==int(rid in ("unknown","legacy","malformed","pending"))
            assert len(cancel["未新增写入的请求"])==int(rid in ("repeat","empty_batch","review"))
            if rid=="unknown":
                assert cancel["状态"]=="写入待核实" and "核对" in result["下一步"] and "还没有" not in cancel["note"]
            if rid=="expired":assert result["状态"]=="已过期"
            report[rid]={"status":cancel["状态"],"writes":len(cancel["已经发生的写入"]),"pending":len(cancel.get("待核实的写入",[])),
                         "finished":[result["跑完了吗"],events["跑完了吗"]],"note":cancel["note"][-68:]}
        for fn in (oa.对外查结果,oa.对外事件,oa.对外取消):
            try:fn("read","another")
            except HTTPException as ex:assert ex.status_code==404
            else:raise AssertionError("wrong owner")
    eng.dispose()
    return report

class OpenRunOutcome(unittest.TestCase):
    @unittest.skipUnless(os.name=="posix" and shutil.which("initdb") and shutil.which("pg_ctl"),
                         "需要可运行临时数据库的 PostgreSQL 工具")
    def test_open_run_outcome(self):
        # 独立子进程，测试的网络保护和临时库地址不能污染其他用例。
        subprocess.run([sys.executable, "-B", __file__], check=True, timeout=75)


if __name__=="__main__":
    bc.run=run
    bc.main()
