"""本机接收器演练。所有导入的业务模块、HTTP 和执行器均为本地替身。"""
import unittest, contextlib, importlib.util, io, json, os, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def exercise(path):
    calls=[]
    executed=[]
    def request(method,url,cfg,body=None):
        calls.append((method,url))
        if "?" in url:
            return "200",json.dumps({"rows":batch})
        key=url.split("/")[2]
        if method=="GET":
            if key=="offline":
                return "503","fixture-private"
            if key=="broken":
                return "200","[]"
            if key=="lost" and key in executed:
                return "200",json.dumps(dict(source[key],状态="已执行",结果={"结果":"fixture-private"},还在等它吗=False))
            return "200",json.dumps(source[key])
        if key=="refused":
            return "200",json.dumps({"id":key,"状态":"执行失败"})
        if key in ("lost","unverified"):
            return None,"fixture-private"
        if key=="wrong":
            return "200",json.dumps({"id":"else","状态":"已执行"})
        return "200",json.dumps({"id":key,"状态":body["结果"]})
    def execute(row,谁):
        executed.append(row["id"])
        if row["id"]=="refused":
            return "执行失败",None,{"code":"TEST","消息":"fixture-private"}
        if row["id"]=="first" and "cancelled" in source:
            source["cancelled"].update(运行状态="cancelled",还在等它吗=False)
        return "已执行",{"结果":"fixture-private"},None
    def card(key):
        return dict(id=key,运行="r-"+key,步骤="s",工具="写跟进",幂等键="r-"+key+":s:1",参数={"input":"fixture-private"},
                    跑法="正常",状态="待执行",created_by="u",办事人="u",办事人澜绣工号="bound")
    fake=SimpleNamespace(_curl=request)
    modules={"artifact_report":fake,"usage_report":SimpleNamespace(),"workflow_bridge":SimpleNamespace(执行=execute)}
    reports={}
    with patch.dict(sys.modules,modules),patch.object(sys,"path",list(sys.path)):
        spec=importlib.util.spec_from_file_location("sync_fixture",path)
        ss=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ss)
        for group,names in (("stale","first cancelled late foreign changed offline broken done"),
                            ("ack","lost unverified wrong ok"),("duplicate","first first"),("failure","refused")):
            batch=[card(key) for key in names.split()]
            source={x["id"]:dict(x,运行状态="waiting_external",还在等它吗=True) for x in batch}
            if group=="stale":
                source["late"]["还在等它吗"]=False
                source["foreign"]["运行"]="else"
                source["changed"]["参数"]={"input":"other"}
                source["done"]["状态"]="已执行"
            calls.clear()
            executed.clear()
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                n,problem=ss.跑桥({"项目":"test"})
            reports[group]={"confirmed":n,"error":bool(problem),"executed":list(executed),
                            "logged_body":"fixture-private" in output.getvalue()+str(problem),
                            "ack_count":sum(m=="POST" for m,u in calls)}
        assert reports["stale"]["executed"]==["first"] and reports["stale"]["error"]
        assert reports["stale"]["ack_count"]==reports["stale"]["confirmed"]==1
        assert reports["ack"]["confirmed"]==2 and reports["ack"]["error"]
        assert reports["ack"]["ack_count"]==5
        assert reports["ack"]["executed"]==["lost","unverified","wrong","ok"]
        assert reports["duplicate"]["executed"]==["first"] and not reports["duplicate"]["error"]
        assert reports["failure"]["confirmed"]==1 and not reports["failure"]["error"]
        assert not any(r["logged_body"] for r in reports.values())
        fake.积压=lambda:(0,0,[],None)
        fake.待执行的决定=lambda cfg:([],None)
        ss.U.配置=lambda:{"地址":"fixture","工号":"local","项目":"test"}
        ss.推派任务提醒=lambda *a:(0,0,None)
        with patch.dict(os.environ,{"LANXIU_BRIDGE_PROJECT":"test"}),contextlib.redirect_stdout(io.StringIO()):
            for code,body,expect in (("404","",0),("200",'{"rows":[]}',0),("200","[]",1),(None,"fixture-private",1)):
                fake._curl=lambda *a:(code,body)
                assert ss.一轮()==expect
    return reports


class BridgeSyncCheck(unittest.TestCase):
    def test_isolated_receiver(self):
        exercise(Path(__file__).resolve().parents[3]/"tools/supervise_sync.py")


if __name__=="__main__":
    unittest.main()
