"""Exercise both POST handlers inside this process. No listener, model, or live database."""
import io
import os
import sys
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# server initializes the operation log at import time.
os.environ['LANXIU_DB'] = ':memory:'
from test_journey import Flow, NOW, json, SRC

sys.path[:0] = [str(SRC / x) for x in ('agentsite', 'agent', 'backend')]
import spans
import server
import chat_tracking

sdk = SimpleNamespace(网站默认模型=lambda: '')
sessions = SimpleNamespace(check=lambda sid, me: (True, ''), 记这一轮=lambda *a: None)
with patch.dict(sys.modules, sdk=sdk, sessions=sessions):
    import app


def post(module, path, body):
    handler = object.__new__(module.H)
    handler.path = path
    handler.headers = Message()
    payload = json.dumps(body).encode()
    handler.rfile = io.BytesIO(payload)
    handler.wfile = io.BytesIO()
    handler.headers['Content-Type'] = 'application/json'
    handler.headers['Content-Length'] = str(len(payload))
    handler.send_response = lambda status: setattr(handler, 'status', status)
    handler.send_header = lambda *a: None
    handler.end_headers = lambda: None
    handler.do_POST()
    return handler.status, handler.wfile.getvalue()


def run():
    f = Flow()
    try:
        f.run_case('paid_return')
        def reply(req, timeout):
            assert req.full_url == app.BACKEND + '/api/visit-profile'
            assert json.loads(req.data) == {'op': 'tracking'}
            code, data = post(server, '/api/visit-profile', json.loads(req.data))
            assert code == 200
            return io.BytesIO(data)

        with patch.object(server,'_me',return_value=None):
            assert post(server,'/api/visit-profile',{'op':'tracking'})[0] == 401
        with patch.object(server,'_me',return_value=f.me), \
             patch.object(server,'_conn',return_value=f.c), \
             patch.object(server,'_wnow',return_value=NOW), \
             patch.object(app,'_who',return_value=f.me), \
             patch.object(chat_tracking.urllib.request,'urlopen',side_effect=reply), \
             patch.object(spans.一棵树,'_写',return_value=None), \
             patch.object(spans.一棵树,'落盘',return_value=None):
            code, raw = post(app,'/run',{'kind':'all','prompt':'复访进展'})
            result = json.loads(raw)
            assert code == 200 and result.get('cost_usd') == 0, list(result)
            assert result['tracking']['cards'][0]['journey']['paid'] == '有付款记录'
            print('PASS 未登录拦截、聊天查询、预约场次与返店付款核对')
    finally:
        f.doCleanups()


if __name__ == '__main__':
    run()
