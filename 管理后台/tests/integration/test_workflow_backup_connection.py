"""只读解析合成工作流备份，禁止接触业务库、网络或执行进程。"""
import copy
from contextlib import closing
from sqlalchemy import create_engine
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
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/api/app"))
    import workflow_backup as wb
    engine=create_engine("sqlite:///"+os.environ["LANXIU_DB"])
    with engine.connect() as c:
        c.exec_driver_sql("""create table model_connections(project_id,id,display_name,status)""")
        c.exec_driver_sql("""create table connection_versions(project_id,connection_id,id,created_at,config_hash,secret_ref)""")
        c.exec_driver_sql("""insert into model_connections values ('source','sa','通用','active'),
             ('target','ta','通用','active'),('target','tb','通用','active'),('target','td','通用','disabled')""")
        c.exec_driver_sql("""insert into connection_versions values
          ('source','sa','original',1,'cfg1','KEEP_PRIVATE'),
          ('source','sa','other',3,'cfg2','KEEP_PRIVATE'),
          ('target','ta','matches',1,'cfg1','KEEP_PRIVATE'),
          ('target','tb','newest',2,'cfg2','KEEP_PRIVATE'),
          ('target','td','inactive',3,'cfg1','KEEP_PRIVATE')""")
        graph=dict(nodes=[dict(id="M",type="llm",config=dict(connection_version_id="original"))],edges=[])
        refs=wb.引用表(c,"source",graph)
        assert "KEEP_PRIVATE" not in json.dumps(refs)
        doc={"格式":wb.格式,"格式版本":wb.格式版本,"定义":graph,"引用":refs}
        def parse(project,body=doc):
            value,_,missing,changed=wb.解析(c,project,body)
            result=value["nodes"][0]["config"]["connection_version_id"]
            return result,len(missing),len(changed)
        print(json.dumps(dict(source=parse("source"),target=parse("target"))),flush=True)
        assert parse("source")==("original",0,0)
        assert parse("target")==("matches",0,1)
        legacy=copy.deepcopy(doc)
        legacy["引用"][0].pop("配置哈希",None)
        assert parse("source",legacy)==("original",0,0)
        assert parse("target",legacy)==("original",1,0)
        c.exec_driver_sql("insert into connection_versions values ('target','tb','dupe',4,'cfg1','KEEP_PRIVATE')")
        assert parse("target")==("original",1,0)
        c.exec_driver_sql("update connection_versions set config_hash='changed' where config_hash='cfg1'")
        assert parse("target")==("original",1,0)
        try:
            parse("source")
        except wb.备份不对:
            pass
        else:
            raise AssertionError("相同编号发生配置变化不能带着可用的错误连接落入草稿")
        assert parse("unknown")==("original",1,0)
        print(json.dumps(dict(local_exact=True,remote_unique=True,ambiguous_blocked=True,legacy=True)))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="lx-offline-") as folder:
        main(Path(folder).resolve())
