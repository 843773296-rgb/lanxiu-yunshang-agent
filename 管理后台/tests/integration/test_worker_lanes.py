"""不创建数据库连接，检查专用 Worker 的入口和轮询开销。"""
from io import StringIO
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch


def main():
    os.environ.update(DATABASE_URL="postgresql+psycopg://lxoffline@/offline?host=/unavailable",
                      MODEL_ADAPTER="mock",APP_ENV="test",AUTH_MODE="dev")
    def offline(name,args):
        if name in ("socket.connect","sqlite3.connect","subprocess.Popen","os.system"):
            raise RuntimeError("离线执行")
    sys.addaudithook(offline)
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"workers"))
    import worker
    class OutsideLane(Exception):
        pass
    class Sink(StringIO):
        def reconfigure(self,**kw):
            pass
    with patch.object(worker,"扫定时",side_effect=OutsideLane), \
         patch.object(worker,"事务",side_effect=OutsideLane), \
         patch.object(worker,"跑一轮",return_value=None) as run:
        def start(args):
            with patch.object(sys,"argv",["worker.py","--一轮",*args]), \
                 patch.object(sys,"stdout",Sink()), patch.object(sys,"stderr",Sink()), \
                 patch.object(worker.time,"monotonic",return_value=12345):
                worker.main()
        try:
            start(["--type","workflow_run","--dedicated"])
        except OutsideLane:
            raise AssertionError("专用处理进程仍进入全局定时、评审、通知或发件箱") from None
        run.assert_called_once_with(类型="workflow_run")
        run.reset_mock()
        start(["--type=agent_run","--dedicated","--responsive"])
        run.assert_called_once_with(类型="agent_run")
        run.reset_mock()
        for args in (["--type"],["--type","typo"],["--dedicated"],["--type","agent_run","--type","index_build"],
                     ["--type","agent_run","--responsiv"],["--responsive"]):
            try:
                start(args)
            except SystemExit as error:
                assert error.code!=0
            else:
                raise AssertionError("参数不完整却开始领任务")
        assert not run.called
        try:
            start([])
        except OutsideLane:
            pass
        else:
            raise AssertionError("旧入口不得丢失全局维护")
    for i in range(100):
        assert worker.轮询等待(i,False)==(min(5.0,.2*i) if i else .05)
    assert [worker.轮询等待(i,True) for i in range(4)]==[.01,.025,.05,.1]
    assert worker.轮询等待(50,True)==5
    print(json.dumps({"worker_only":True,"bad_args":6,"default_preserved":True}))


if __name__=="__main__":
    main()
