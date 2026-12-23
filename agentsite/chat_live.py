"""One request, one progress channel. Never stream a draft, chain of thought or raw arguments."""
import contextvars
import json
import re
import time

current = contextvars.ContextVar('chat_progress', default=None)


class Progress:
    def __init__(self, handler):
        self.handler = handler
        self.t0 = time.monotonic()
        self.trace = (None, None)
        self.closed = False
        self.review=None
        self.calls={}
        self.observed={}
        self.serial=0
        self.streaming = any(v.split(';')[0].strip().lower()=='application/x-ndjson' for v in handler.headers.get('Accept','').split(','))
        if self.streaming:
            handler.send_response(200)
            handler.send_header('Content-Type','application/x-ndjson; charset=utf-8')
            handler.send_header('Cache-Control','no-store, no-transform')
            handler.send_header('X-Accel-Buffering','no')
            handler.send_header('Connection','close')
            handler.end_headers()
            handler.close_connection = True
        handler.progress = self
        self.token = current.set(self)

    def send(self, obj):
        if self.streaming and not self.closed:
            try:
                self.handler.wfile.write((json.dumps(obj,ensure_ascii=False)+'\n').encode())
                self.handler.wfile.flush()
            except OSError:
                self.closed = True

    def finish(self, body, code):
        self.handler.progress = None
        current.reset(self.token)
        if self.review is not None and not self.streaming and isinstance(body,dict):
            body['review']=self.review
        if self.streaming:
            # Preserve public fields only. Raw exception text belongs to the private log.
            if isinstance(body,dict) and 'detail' in body:
                body = {k:v for k,v in body.items() if k!='detail'}
            self.send(dict(type='final',code=code,data=body))
        return self.streaming


def event(label, stage='step', *, products=None, activity=None, related=None):
    p = current.get()
    if p:
        payload = dict(type=stage,text=label[:260],elapsed=round(time.monotonic()-p.t0,1),trace_id=p.trace[0])
        if products:
            payload['products'] = products
        if activity:payload['activity']=activity
        if related:payload['related']=related
        p.send(payload)


def bind(tid, root):
    p = current.get()
    if p:
        p.trace = tid,root


def _describe(name, args):
    if name == 'visit_tracking':
        return '门店业务跟踪', name, None
    return '业务工具', '', None


def tool_start(name,args,call_id=None):
    p=current.get()
    if not p or not getattr(p,'streaming',False):return
    try:
        title,code,doc=_describe(name,args if isinstance(args,dict) else {})
        p.serial+=1
        data=dict(id=p.serial,title=title,code=code,status='pending')
        if doc:data['document']=doc
        if call_id:p.calls[call_id]=data
        event('请求工具 · '+title+(' · '+doc if doc else ''),'tool',activity=data)
    except Exception:
        event('等待工具回执','tool')

def complete(call_id,*,failed=False,summary='',tables=(),products=None):
    p=current.get()
    if not p or not p.streaming:return
    info=p.calls.pop(call_id,None)
    if info is None:
        p.serial+=1
        info=dict(id=p.serial,title='业务工具',code='')
    data=dict(info,status='failed' if failed else 'returned')
    if not failed:
        if summary:data['summary']=summary
        valid=sorted({n for n in tables if isinstance(n,str) and re.fullmatch('[a-zA-Z0-9_]{1,60}',n)})
        if valid:
            data['tables']=[dict(name=n,label=n) for n in valid[:24]]
            data['tableCount']=len(valid)
    text=('工具返回错误 · ' if failed else '收到工具回执 · ')+data['title']
    if not failed and summary:text+=' · '+summary
    event(text,'tool',activity=data,products=products if not failed else None)
    if data.get('tables'):
        event('已读数据表 · '+'、'.join(v['name'] for v in data['tables']),'source',related=data['id'])
