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
        c.exec_driver_sql("create table prompt_versions(id,project_id,key,version_no)")
        c.exec_driver_sql("insert into prompt_versions values('PA','target','draft',2)")
        cfg=dict(prompt_version_id="ABSENT")
        node=dict(id="N1",type="llm",config=cfg)
        ref={"节点":"N1","字段":"prompt_version_id","名":"draft","版本":2,"id":"DIFFERENT"}
        body={"格式":wb.格式,"格式版本":wb.格式版本,"定义":dict(nodes=[node],edges=[]),"引用":[ref]}
        def parse(b):
            return wb.解析(c,"target",b)
        old=copy.deepcopy(body)
        graph,layout,missing,changed=parse(body)
        print(json.dumps(dict(missing=len(missing),changed=len(changed))),flush=True)
        assert len(missing)==1 and missing[0]["原id"]=="ABSENT" and not changed and body==old
        ref["id"]="ABSENT"
        graph,layout,missing,changed=parse(body)
        assert not missing and len(changed)==1 and graph["nodes"][0]["config"]["prompt_version_id"]=="PA"
        assert cfg["prompt_version_id"]=="ABSENT"
        def graph(nodes,edges=None):
            return dict(body,定义=dict(nodes=nodes,edges=[] if edges is None else edges))
        invalid=[graph([None]),graph([dict(node,id=[])]),graph([node,node]),graph([dict(node,config=[])]),
                 graph([dict(node,config=dict(prompt_version_id=42))]),graph([node],{}),graph([node],[1]),
                 dict(body,格式版本=True),dict(body,引用="N1"),dict(body,引用=[None]),dict(body,引用=[ref,ref]),
                 dict(body,引用=[dict(ref,节点=[])]),dict(body,引用=[dict(ref,字段={})]),
                 dict(body,引用=[dict(ref,名=[])]),dict(body,引用=[dict(ref,版本=False)])]
        for i,data in enumerate(invalid):
            try:
                parse(data)
            except wb.备份不对:
                continue
            raise AssertionError(i)
        assert not parse(dict(body,定义=dict(nodes=[]),引用=[]))[2]
        print(json.dumps(dict(invalid=len(invalid),present=1,unchanged=True)))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="lx-offline-") as folder:
        main(Path(folder).resolve())
