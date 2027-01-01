"""本地隔离进程测试。空白临时 PostgreSQL 只开独立 Unix socket，业务写入仅临时 SQLite。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import json
import os
import shutil
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
TEMP = Path('/private/tmp' if sys.platform == 'darwin' else '/tmp').resolve()
ADMIN = ROOT / '管理后台'
APP = ADMIN / 'services/api/app'
P = 'fixture'
USER = SimpleNamespace(user_id='offline')
ACTION = {"type":"订单跟踪", "assignee":"test-owner", "note":"offline", "end":"2027-01-08"}

def receiver(db, point):
    def guard(event,args):
        if event in ("socket.connect","subprocess.Popen","os.system") or (
                event=="sqlite3.connect" and str(args[0])!=db):
            raise RuntimeError("temporary SQLite only")
    sys.addaudithook(guard)
    os.environ['LANXIU_DB']=db
    sys.path.insert(0,str(ROOT/'backend'))
    import workflow_bridge as wb
    def assign(**params):
        if point=='before_write':
            os._exit(71)
        with closing(sqlite3.connect(db)) as c,c:
            task=c.execute("insert into task(ref) values(?)",(params["ref_id"],)).lastrowid
        if point=='after_write':
            os._exit(72)
        return {"ok":True,"task_id":task}
    sys.modules["api"]=SimpleNamespace(TOOLS={"assign_task":assign},WRITE_TOOLS={"assign_task"},as_user=nullcontext)
    status,out,err=wb.执行(json.load(sys.stdin),db=db)
    if point=='before_ack':
        os._exit(73)
    print(json.dumps({"结果":status,"输出":out,"失败":err},ensure_ascii=False))

def pg_start(root):
    return f"postgresql+psycopg://lxoffline@/postgres?host={root}&port=56521"

def connect(root):
    from sqlalchemy import create_engine,text
    url=pg_start(root)
    assert Path(root).resolve().parent == TEMP and Path(root).name.startswith('lx-recovery-') and Path(root,'db','postmaster.pid').is_file()
    os.environ.update(DATABASE_URL=url,APP_ENV='test',AUTH_MODE='dev',MODEL_ADAPTER='mock')
    sys.path[:0]=[str(APP),str(APP/'contract'),str(APP/'runtime'),str(APP/'jobs'),str(ADMIN/'workers')]
    eng=create_engine(url,connect_args={"connect_timeout":3,"options":"-c statement_timeout=7000"},hide_parameters=True)
    with eng.begin() as c:
        assert c.scalar(text("select current_database()='postgres' and inet_server_addr() is null and current_setting('listen_addresses')=''"))
        assert c.scalar(text("show data_directory"))==root+'/db'
    return eng

def suspend(root,run,point):
    from sqlalchemy import text
    eng=connect(root)
    import worker
    with eng.begin() as c:
        row=c.execute(text("select checkpoint_seq from execution_runs where id=:i for update"),dict(i=run)).mappings().one()
        job={"project_id":P,"organization_id":"org"}
        arg={"工具":"assign_task","参数":{**ACTION,"ref_id":run}}
        wait={"node_id":"write","种类":"external","载荷":arg}
        approved={"review":{"决定":"approve","处理人":"reviewer"}} if point!='reject' else {}
        snap={"从":"write","等待":wait,"节点输出":approved,"逻辑哈希":"test"}
        outcome={"检查点":snap,"执行状态":"waiting_external","用量":{}}
        graph={"nodes":[{"id":"review","type":"human"},{"id":"write","type":"tool"}]}
        ret=worker._挂起(c,job,row,run,graph,outcome,lambda *args:None)
        if point=='reject':
            assert ret["执行状态"]=='failed'
        else:
            assert ret["执行状态"]=='waiting_external'
        if point=='before_commit':
            os._exit(74)
    eng.dispose()

def init(eng,db):
    from sqlalchemy import text
    with closing(sqlite3.connect(db)) as c,c:
        c.executescript("""
            create table staff(no text,name text,role text,shop text,status text);
            insert into staff values('test','合成店员','店长','test','启用');
            create table op_log(id integer primary key,ts,actor,machine,target,frm,too,allowed,code,reason,ctx);
            create table task(id integer primary key,ref text);
        """)
    with eng.begin() as c:
        for stmt in (
            """create table execution_runs(id text primary key,organization_id text default 'org',project_id text default 'fixture',
            principal text default 'author',status text default 'running',kind text default 'workflow',
            definition_ref jsonb default '{}',resume_snapshot jsonb,checkpoint_seq int default 0,current_step_id text,
            usage_snapshot jsonb,updated_at timestamptz,revision int default 1,archived_at timestamptz,
            completion_reason text,ended_at timestamptz)""",
            """create table bridge_calls(id text primary key,organization_id text,project_id text,execution_run_id text,
            node_id text,tool_name text,arguments_snapshot jsonb,idempotency_key text,status text,result_output jsonb,
            error_detail jsonb,created_at timestamptz,created_by text,updated_at timestamptz,revision int,acked_at timestamptz,
            archived_at timestamptz,unique(project_id,idempotency_key))""",
            "create table staff_bindings(user_id text,lanxiu_staff_code text,project_id text,archived_at timestamptz)",
            "insert into staff_bindings values ('reviewer','test','fixture',null)",
            "create table human_requests(id text,project_id text,execution_run_id text)",
            "create table human_decisions(actor text,project_id text,decision text,at timestamptz,human_request_id text)",
            """create table jobs(id text,organization_id text,project_id text,type text,target_ref jsonb,
            status text,attempts int,max_attempts int,snapshot_hash text,idempotency_key text,
            created_at timestamptz,created_by text,updated_at timestamptz,revision int,unique(project_id,idempotency_key))""",
            """create table job_events(id text,organization_id text,project_id text,job_id text,seq int,kind text,
            payload jsonb,at timestamptz,created_at timestamptz,created_by text)""",
            """create table outbox(id text,organization_id text,project_id text,job_id text,topic text,payload jsonb,
            attempts int,created_at timestamptz,created_by text,updated_at timestamptz,revision int)"""):
            c.execute(text(stmt))

def lost_reply(root,point):
    eng=connect(root)
    import bridge_api as b
    b.事务=eng.begin
    req=json.load(sys.stdin)
    async def request():
        return req['body']
    if point=="before_ack_commit":
        import outbox
        original=outbox.入箱
        def interrupt(*a,**kw):
            original(*a,**kw)
            os._exit(75)
        outbox.入箱=interrupt
    reply=asyncio.run(b.桥回执(P,req['id'],SimpleNamespace(json=request),USER))
    assert reply["恢复任务"]
    os._exit(76)

def run(root):
    from sqlalchemy import text
    from fastapi import HTTPException
    eng=connect(root)
    import bridge_api as b
    b.事务,b.连接=eng.begin,eng.connect
    db=root+'/store.db'
    init(eng,db)
    with eng.begin() as c:
        c.execute(text("""create table run_steps(project_id text,execution_run_id text,node_id text,
                status text,error_code text,ended_at timestamptz,updated_at timestamptz,revision int)"""))
    def child(stage,which,point,data=None,expected=0):
        result=subprocess.run([sys.executable,"-B",__file__,stage,root,which,point],
                    input=json.dumps(data),text=True,stdout=subprocess.PIPE,timeout=15)
        assert result.returncode==expected,(stage,point,result.returncode)
        if result.stdout.strip():return json.loads(result.stdout)
    def seed(rid):
        with eng.begin() as c:
            c.execute(text('insert into execution_runs(id) values(:i)'),dict(i=rid))
            c.execute(text("insert into human_requests values(:i,'fixture',:i)"),dict(i=rid))
            c.execute(text("insert into human_decisions values('reviewer','fixture','approved',now(),:i)"),dict(i=rid))
    def one(q,i):
        with eng.begin() as c:return c.scalar(text(q),dict(i=i))
    def pending(rid):
        return b.桥请求列表(P,USER,'待执行',rid,100)['rows']
    def ack(call,body):
        async def load():return body
        try:return asyncio.run(b.桥回执(P,call,SimpleNamespace(json=load),USER))
        except HTTPException as e:return {"error":e.status_code,"code":e.detail["code"]}
    def queued(rid):
        return one("select count(*) from jobs where target_ref->>'run_id'=:i",rid)
    def state(rid):
        return one('select status from execution_runs where id=:i',rid)
    report={}
    seed('reject')
    child('worker','reject','reject')
    assert not pending('reject') and state('reject')=='failed'
    for point,rc in [('before_commit',74),('before_write',71),('after_write',72),('before_ack',73),('after_ack',0)]:
        seed(point)
        if point=='before_commit':
            child('worker',point,point,expected=rc)
            assert state(point)=='running' and not pending(point)
        child('worker',point,'normal')
        card,=pending(point)
        assert card['办事人']=='reviewer' and card['办事人澜绣工号']=='test'
        if point in ('before_write','after_write','before_ack'):
            child('receiver',point,point,card,expected=rc)
        body=child('receiver',point,'resume',card)
        with closing(sqlite3.connect(db)) as c:
            count=c.execute("select count(*) from task where ref=?",(point,)).fetchone()[0]
        assert count==int(point!='before_write')
        if point in ('before_write','after_write'):
            assert body['失败']['code']=='IN_DOUBT'
        else: assert body['结果']=='已执行'
        if point=='before_ack':
            child('receipt',point,'before_ack_commit',{'id':card['id'],'body':body},75)
            assert state(point)=='waiting_external' and not queued(point)
            assert len(pending(point))==1
        if point=='after_ack':
            with ThreadPoolExecutor(max_workers=6) as pool:
                replies=list(pool.map(lambda _:ack(card['id'],body),range(6)))
            assert sum('恢复任务' in x for x in replies)==1 and sum(x.get('error')==409 for x in replies)==5
        else:
            assert ack(card['id'],body)['恢复任务']
        assert not pending(point) and queued(point)==1
        assert one("select count(*) from outbox where payload->>'run_id'=:i",point)==1
        report[point]=dict(writes=count,receipt=(body['失败'] or {}).get('code',body['结果']),jobs=queued(point))
    seed('lost_response')
    child('worker','lost_response','normal')
    msg,=pending('lost_response')
    reply=child('receiver','lost_response','resume',msg)
    child('receipt','lost_response','after_ack_commit',{'id':msg['id'],'body':reply},76)
    assert ack(msg['id'],reply)['error']==409 and not pending('lost_response')
    assert queued('lost_response')==1
    report['lost_response']={'jobs':1,'duplicateAck':409}
    body={'结果':'已执行','输出':{'数据':{'task_id':1}}}
    for case in ('paused','waiting_approval','stale','archived','cancelled','run_archived','node_changed','unrelated'):
        seed(case)
        child('worker',case,'normal')
        card,=pending(case)
        with eng.begin() as c:
            if case=='stale':
                c.execute(text("update execution_runs set checkpoint_seq=checkpoint_seq+1 where id=:i"),dict(i=case))
            elif case=='archived':
                c.execute(text("update bridge_calls set archived_at=now() where execution_run_id=:i"),dict(i=case))
            elif case=='run_archived':
                c.execute(text("update execution_runs set archived_at=now() where id=:i"),dict(i=case))
            elif case=='node_changed':
                c.execute(text("update execution_runs set current_step_id='other' where id=:i"),dict(i=case))
            elif case=='unrelated':
                c.execute(text("""update execution_runs set resume_snapshot=jsonb_set(resume_snapshot,
                         '{等待,种类}',to_jsonb('human'::text)) where id=:i"""),dict(i=case))
            else:c.execute(text("update execution_runs set status=:i where id=:i"),dict(i=case))
        listed=len(pending(case))
        if case!='archived':
            assert not b.桥请求详情(P,card['id'],USER)['还在等它吗']
        resp=ack(card['id'],body)
        report[case]=dict(listed=listed,jobs=queued(case),status=state(case),http=resp.get('error',200))
        assert not queued(case) and listed==0 and state(case)!='queued',(case,report[case])
        if case=='archived': assert resp["error"]==404
        else: assert resp['恢复任务'] is None and b.桥请求详情(P,card['id'],USER)['状态']=='已执行'
    import worker
    seed('repeat')
    child('worker','repeat','normal')
    old,=pending('repeat')
    child('worker','repeat','normal')
    new,=pending('repeat')
    assert old['id']!=new['id']
    assert b.桥请求详情(P,new["id"],USER)["还在等它吗"]
    assert b.桥请求列表('other',USER,'待执行','repeat',100)['rows']==[]
    assert not ack(old['id'],body)['恢复任务'] and not queued('repeat')
    with eng.begin() as c:
        c.execute(text("update bridge_calls set created_at=now() where id=:i"),dict(i=old['id']))
    assert ack(new['id'],{'结果':'已执行','输出':{'数据':{'task_id':2}}})['恢复任务']
    with eng.begin() as c:
        # 历史单仍可在详情逐条核实，Worker 只允许注入当前轮次。
        for i,card in enumerate((old,new),1):
            assert b.桥请求详情(P,card['id'],USER)['结果']['数据']['task_id']==i
        assert worker._本轮桥回执(c,P,'repeat','write',1) is None
        assert worker._本轮桥回执(c,P,'repeat','write',2)['result_output']['数据']['task_id']==2
        assert worker._本轮桥回执(c,P,'repeat','write',3) is None
    assert queued('repeat')==1
    report['repeat']={"sameNode":2,"jobs":1,"isolated":True}
    seed("agentflow")
    child('worker','agentflow','normal')
    with eng.begin() as c:
        c.execute(text("""update execution_runs set kind='agent',current_step_id='agent',
             resume_snapshot=jsonb_build_object('从','agent','检查点',jsonb_build_object('step',1),
                '等待',jsonb_build_object('种类','external','node_id','agent',
                    '载荷',resume_snapshot #> '{等待,载荷}'))
             where id='agentflow'"""))
        c.execute(text("""update bridge_calls set node_id='agent',idempotency_key='agentflow:agent:1'
             where execution_run_id='agentflow'"""))
    ac,=pending('agentflow')
    assert ack(ac['id'],body)['恢复任务']
    assert one("select type from jobs where target_ref->>'run_id'=:i",'agentflow')=='agent_run'
    report['agent']={'jobs':queued('agentflow'),'type':'agent_run'}
    eng.dispose()
    return report

def main():
    if not __debug__:raise RuntimeError("需要启用断言")
    if len(sys.argv)>2:
        stage,root,which,point=sys.argv[1:]
        assert Path(root).resolve().parent == TEMP and Path(root).name.startswith('lx-recovery-') and Path(root,'db','postmaster.pid').is_file()
        if stage=='worker':suspend(root,which,point)
        elif stage=='receiver':receiver(root+'/store.db',point)
        elif stage=='receipt':lost_reply(root,point)
        return
    with TemporaryDirectory(dir=TEMP,prefix='lx-recovery-') as root:
        def pg(cmd,*args):
            subprocess.run([shutil.which(cmd),*args],check=True,timeout=40,stdout=subprocess.DEVNULL)
        folder=root+'/db'
        pg('initdb','-D',folder,'-U','lxoffline','-A','trust','-E','UTF8','--no-locale','--no-sync')
        pg('pg_ctl','-D',folder,'-l',root+'/pg.log','-o',f"-c listen_addresses='' -p 56521 -k {root}",'-w','start')
        try:report=run(root)
        finally:pg('pg_ctl','-D',folder,'-m','fast','-w','stop')
    print(json.dumps(report,ensure_ascii=False,indent=2))

class BridgeCheckpointTest(unittest.TestCase):
    @unittest.skipUnless(os.name=="posix" and all(shutil.which(cmd) for cmd in ("initdb","pg_ctl"))
                         and os.geteuid()!=0, "需要可独立启动的本机 PostgreSQL 及非 root 账号")
    def test_isolated_recovery(self):
        subprocess.run([sys.executable,"-B",__file__],check=True,timeout=120)

if __name__=="__main__":
    main()
