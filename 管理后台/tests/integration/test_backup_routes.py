"""临时 PostgreSQL 及进程内 API。只导入合成草稿，不触发运行或发布。"""
import sys
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
import test_bridge_checkpoint as bc


def run(root):
    engine=bc.connect(root)
    def offline(name,args):
        if name in ("socket.connect","sqlite3.connect"):
            raise RuntimeError("仅允许隔离 PostgreSQL")
    sys.addaudithook(offline)
    import workflows_api as wa
    import workflow_backup as wb

    with engine.begin() as c:
        for sql in (
            """create table graph_drafts(id text primary key, organization_id text,project_id text, workflow_id text,
               revision int,definition jsonb,layout jsonb,validation_report jsonb,created_at timestamptz,
               created_by text,updated_at timestamptz)""",
            """create table workflows(id text primary key, organization_id text,project_id text,name text,purpose text,
               owner text,tags jsonb,draft_revision int,validation_status text,status text,takeover_skill_name text,
               chat_takeover_enabled boolean,created_at timestamptz,created_by text,updated_at timestamptz,revision int)""",
            """create table audit_events(id text,organization_id text,project_id text,actor text,action text,
               target_ref jsonb,environment text,at timestamptz,result text,reason text,created_at timestamptz,created_by text)""",
            "create table model_connections(project_id text,id text,display_name text,status text)",
            """create table connection_versions(project_id text,connection_id text,id text,
               created_at timestamptz,config_hash text,secret_ref text)""",
            "insert into model_connections values ('p','a','合成连接','active')",
            """insert into connection_versions values ('p','a','v1',now(),'a1','DO_NOT_EXPORT'),
               ('p','a','v2',now()+interval '1 minute','a2','DO_NOT_EXPORT')"""):
            c.execute(text(sql))
    wa.事务=engine.begin
    app=FastAPI()
    app.include_router(wa.router)
    for route in wa.router.routes:
        for dep in route.dependant.dependencies:
            app.dependency_overrides[dep.call]=lambda:SimpleNamespace(user_id="editor",role="editor",org_id="o",project_id="p")
    prefix="/api/v1/projects/p/workflows"
    node=dict(id="m",type="llm",config=dict(connection_version_id="v1"))
    backup={"格式":wb.格式,"格式版本":1,"定义":dict(nodes=[node],edges=[]),
            "引用":[{"节点":"m","字段":"connection_version_id","id":"v1","名":"合成连接","配置哈希":"a1"}]}
    body={"名称":"合成导入","备份":backup}
    with TestClient(app,raise_server_exceptions=False) as client:
        def send(data,url=prefix+"/import",match=None):
            return client.post(url,json=data,headers={"If-Match":match} if match else {})
        res=send(body)
        print("create",res.status_code,file=sys.stderr)
        assert res.status_code==201 and not res.json()["改写了"]
        wid=res.json()["id"]
        url=prefix+"/"+wid
        exp=client.get(url+"/export")
        assert exp.status_code==200 and "DO_NOT_EXPORT" not in exp.text
        assert exp.json()["引用"][0]["配置哈希"]=="a1"
        target=url+"/import"
        errors=[send(i).status_code for i in ([],{"名称":[],"备份":backup},
             {"用途":{},"备份":backup},{"备份":dict(backup,引用=[None])})]
        malformed=client.post(prefix+"/import",content="{",headers={"Content-Type":"application/json"})
        errors.extend([malformed.status_code,send([],target,"1").status_code])
        bad_match=send(body,target,'1"').status_code
        print("invalid",errors,"revision",bad_match,file=sys.stderr)
        assert errors==[422]*6 and bad_match==409
        assert send(body,target).status_code==409
        assert send(body,target,"0").status_code==409
        assert send({"备份":dict(backup,定义=dict(nodes=[dict(id="code",type="code",config=dict(code=""))]))},target,"1").status_code==403
        ok=send({"备份":exp.json()},target,'"1"')
        assert ok.status_code==200 and ok.json()["revision"]==2
        assert send(body,target,"1").status_code==409
    with engine.connect() as c:
        assert c.scalar(text("select count(*) from workflows"))==1
        assert c.scalar(text("select revision from graph_drafts"))==2
        assert c.scalar(text("select count(*) from audit_events"))==3
    engine.dispose()
    return dict(bad_requests=errors,stale=409,revision=2,workflows=1,audits=3)


if __name__=="__main__":
    bc.run=run
    bc.main()
