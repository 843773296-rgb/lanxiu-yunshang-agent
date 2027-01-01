"""空白 PG 上的用户操作。禁止联网，不接业务桥、不发消息。"""
from pathlib import Path
import sys, asyncio, json, unittest, subprocess, os, shutil
from unittest.mock import patch
from sqlalchemy import text
from fastapi import HTTPException
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_bridge_checkpoint as bc

def run(root):
    eng=bc.connect(root)
    bc.init(eng, root+"/store.db")
    def guard(name,args):
        if name in ("socket.connect","sqlite3.connect"):raise RuntimeError("offline")
    sys.addaudithook(guard)
    import runctl as ra, workflows_api as wa
    report={}
    with eng.begin() as c:
        for sql in (
            "alter table execution_runs add column cancel_requested boolean, add column pause_requested boolean",
            "alter table jobs add column cancel_requested boolean, add column lease_owner text",
            """create table run_steps(id text primary key, organization_id text, project_id text,execution_run_id text,node_id text,
            kind text, iteration_path text,attempt int, execution_key text, logical_action_id text,status text,started_at timestamptz,
            ended_at timestamptz,error_code text,input_ref jsonb,created_at timestamptz,created_by text,updated_at timestamptz,
            revision int,unique(project_id,execution_key))""",
            """create table run_events(id text, organization_id text,project_id text,execution_run_id text,seq int,event_type text,
            payload jsonb,occurred_at timestamptz,created_at timestamptz,created_by text)""",
            """insert into execution_runs(id,status,completion_reason,current_step_id,checkpoint_seq)
                values('r','reconciling','needs_verification','agent',1), ('run','running',null,null,0),('done','succeeded',null,null,0)""",
            """insert into run_steps(id,project_id,execution_run_id,node_id,kind,iteration_path,status,error_code)
                values('s','fixture','r','agent','agent','/','reconciling','NEEDS_VERIFICATION'),
                ('s2','fixture','r','previous','tool','/','failed','TOOL_REFUSED')"""):
            c.execute(text(sql))
        c.execute(text("""insert into bridge_calls(id,project_id,execution_run_id,node_id,idempotency_key,status,tool_name,arguments_snapshot,error_detail,acked_at)
           values ('bc','fixture','r','agent','r:agent:1','执行失败','assign_task',:a,:e,now())"""),
           dict(a=json.dumps({"input":"DO_NOT_SURFACE"}),e=json.dumps({"code":"IN_DOUBT","消息":"DO_NOT_SURFACE"})))
    def execute(key,op):
        try:return op()
        except HTTPException as e:return {"http":e.status_code,"code":e.detail.get("code")}
    conclusion=wa._业务结论("reconciling","needs_verification",[{"status":"reconciling","node_id":"agent"}],None)
    assert conclusion["结论"]=="写入待核实" and conclusion["哪一步"]=="agent"
    report["controls"]=[a["动作"] for a in wa._控制动作们("reconciling") if a["现在能吗"]]
    with patch.object(ra,"事务",eng.begin):
        for rid in ("r","r","run","done"):
            reply=execute(rid,lambda: asyncio.run(ra.核实外部状态("fixture",rid,None,"key",bc.USER)))
            assert "DO_NOT_SURFACE" not in str(reply)
            report.setdefault("check",[]).append({k:reply.get(k) for k in ("status","revision","http","code","要核实的步数","核实结论") if k in reply})
        for step in ("s","s2"):
            ans=execute(step,lambda: asyncio.run(ra.安全重试这一步("fixture","r",step,None,"test",bc.USER)))
            report["retry-"+step]=ans.get("code","new step" if ans.get("新的步") else "unknown")
        with eng.begin() as c:
            r=ra._取(c,"fixture","r",True)
            ans=execute("cancel",lambda: ra.取消一次(c,"fixture","r",r,r["revision"],谁="tester"))
            report["cancel"]=ans.get("code",ans.get("status"))
        with eng.begin() as c:
            report["result"]=list(c.execute(text("""select status,completion_reason,revision,
                (select count(*) from jobs), (select count(*) from run_steps),(select count(*) from run_events where execution_run_id='r')
                from execution_runs where id='r'""")).one())
        with eng.begin() as c:
            c.execute(text("update execution_runs set checkpoint_seq=2 where id='r'"))
        changed=asyncio.run(ra.核实外部状态("fixture","r",None,"next",bc.USER))
        assert changed["桥请求"] is None and changed["改了吗"] is False
    assert report["controls"]==["reconcile"]
    assert report["check"][0]==report["check"][1]
    assert report["check"][0]["status"]=="reconciling" and report["check"][0]["要核实的步数"]==1
    assert [v["status"] for v in report["check"][2:]]==["running","succeeded"]
    assert report["retry-s"]==report["retry-s2"]=="STEP_NOT_SAFE_TO_RETRY"
    assert report["cancel"]=="reconciling"
    assert report["result"]==["reconciling","needs_verification",1,0,2,0]
    eng.dispose()
    return report


class RunReconciliation(unittest.TestCase):
    @unittest.skipUnless(os.name=="posix" and shutil.which("initdb") and shutil.which("pg_ctl"),
                         "需要可运行临时数据库的 PostgreSQL 工具")
    def test_reconciliation(self):
        # 独立子进程，测试的网络保护和临时库地址不能污染其他用例。
        subprocess.run([sys.executable, "-B", __file__], check=True, timeout=75)


if __name__=="__main__":
    bc.run=run
    bc.main()
