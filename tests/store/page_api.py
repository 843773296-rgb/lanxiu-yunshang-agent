"""Line-based bridge for the offline page test. No listening socket, only one in-memory case."""
from test_journey import Flow,api,NOW,json,sys
f=Flow()
try:
    f.prepare('no_permission')
    for line in sys.stdin:
        req=json.loads(line)
        assert req['op'] in ('session','tracking','journey_save')
        print(json.dumps(api.execute(f.c,f.me,req,NOW)),flush=True)
finally:f.doCleanups()
