"""接收器、后台桥接口与 Worker 的联合演练，传输由进程内调用替代。"""
from contextlib import closing, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import HTTPException
from sqlalchemy import text
import asyncio, importlib.util, io, json, os, shutil, sqlite3, subprocess, sys, unittest

sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_bridge_checkpoint as bc


def run(root):
    eng=bc.connect(root)
    db=root+"/store.db"
    def guard(name,args):
        if name in ("socket.connect","os.system") or (name=="sqlite3.connect" and str(args[0])!=db):
            raise RuntimeError("仅限本机临时库")
        if name=="subprocess.Popen":
            cmd=args[1]
            if not (Path(str(args[0])).name=="pg_ctl" or
                    len(cmd)>4 and cmd[2]==bc.__file__ and cmd[4]==root):
                raise RuntimeError("拒绝外部进程")
    sys.addaudithook(guard)
    bc.init(eng,db)
    import bridge_api as api
    project=bc.P
    def child(stage,run_id,card=None):
        proc=subprocess.run([sys.executable,"-B",bc.__file__,stage,root,run_id,"normal"],
                     input=json.dumps(card),text=True,stdout=subprocess.PIPE,timeout=18,check=True)
        if proc.stdout.strip():return json.loads(proc.stdout)
    def seed(run_id):
        with eng.begin() as c:
            c.execute(text('insert into execution_runs(id) values(:i)'),dict(i=run_id))
            c.execute(text("insert into human_requests values(:i,'fixture',:i)"),dict(i=run_id))
            c.execute(text("insert into human_decisions values('reviewer','fixture','approved',now(),:i)"),dict(i=run_id))
        child("worker",run_id)
    def cancel(run_id):
        with eng.begin() as c:
            c.execute(text("update execution_runs set status='cancelled' where id=:i"),dict(i=run_id))
    def transport(method,url,cfg,body=None):
        if "?" in url:
            data=api.桥请求列表(project,bc.USER,"待执行",None,100)
            if point=="before" and data["rows"]:
                cancel(point)
        elif method=="GET":
            data=api.桥请求详情(project,url.split('/')[2],bc.USER)
        else:
            packets.append(dict(body))
            if (point=="not_sent" and not retried) or (point=="cancel_lost" and len(packets)==1):
                return None,"fixture"
            async def load():return body
            try:data=asyncio.run(api.桥回执(project,url.split('/')[2],SimpleNamespace(json=load),bc.USER))
            except HTTPException as e:return str(e.status_code),"fixture"
            if point=="lost_reply":return None,"fixture"
        return "200",json.dumps(data,ensure_ascii=False)
    def execute(card,谁):
        assert card["办事人澜绣工号"]=="test"
        reply=child("receiver",card["运行"],card)
        if point in ("after","cancel_lost"):
            cancel(point)
        return reply["结果"],reply.get("输出"),reply.get("失败")
    def counts():
        with closing(sqlite3.connect(db)) as c:
            writes=c.execute("select count(*) from task where ref=?",(point,)).fetchone()[0]
        with eng.begin() as c:
            jobs=c.scalar(text("select count(*) from jobs where target_ref->>'run_id'=:r"),dict(r=point))
            receipt=c.scalar(text("select status from bridge_calls where execution_run_id=:r"),dict(r=point))
        return {"writes":writes,"jobs":jobs,"receipt":receipt}
    modules={"artifact_report":SimpleNamespace(_curl=transport),"usage_report":SimpleNamespace(),
             "workflow_bridge":SimpleNamespace(执行=execute)}
    report={}
    with patch.dict(sys.modules,modules), patch.object(sys,"path",list(sys.path)), \
         patch.object(api,"事务",eng.begin),patch.object(api,"连接",eng.connect):
        script=Path(__file__).resolve().parents[3]/"tools/supervise_sync.py"
        spec=importlib.util.spec_from_file_location("local_sync",script)
        sync=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sync)
        def poll():
            with redirect_stdout(io.StringIO()):
                n,error=sync.跑桥({"项目":project})
                return [n,bool(error)]
        for point in ("before","after","lost_reply","not_sent","cancel_lost","ordinary"):
            seed(point)
            packets=[]
            retried=False
            first=poll()
            early=counts()
            retried=True
            second=poll()
            end=counts()
            report[point]={"first":first,"second":second,"early":early,"end":end,"packets":len(packets)}
            assert end["writes"]==int(point!="before"),report
            assert end["jobs"]==int(point not in ("before","after","cancel_lost")),report
            if point=="before":
                assert first==second==[0,False] and not packets
            else:
                assert end["receipt"]=="已执行"
                if point=="not_sent":
                    assert first==[0,True] and second==[1,False] and early["jobs"]==0
                    assert len(packets)==3 and packets[0]==packets[1]
                else:
                    assert first==[1,False] and second==[0,False] and end==early
                    if point=="cancel_lost":
                        assert len(packets)==2 and packets[0]==packets[1]
                    else:assert len(packets)==1
    eng.dispose()
    return report


class SyncRecovery(unittest.TestCase):
    @unittest.skipUnless(os.name=="posix" and shutil.which("initdb") and shutil.which("pg_ctl") and os.geteuid()!=0,
                         "需要本机 PostgreSQL 和非 root 账号")
    def test_sync_recovery(self):
        subprocess.run([sys.executable,"-B",__file__],check=True,timeout=100)


if __name__=="__main__":
    bc.run=run
    bc.main()
