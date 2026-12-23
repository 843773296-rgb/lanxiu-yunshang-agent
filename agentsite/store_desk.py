"""同源虚拟门店适配器。只允许本机主动配置的固定供数程序，不读业务库。"""
import json
import os
from pathlib import Path
import subprocess
import threading

_slots=threading.BoundedSemaphore(4)


def chat_read(handler,me,tid):
    job=dict(path='/read?mode=today&shop_code=SH001',actor='SIMM01',body=None)
    return _chat_job(handler,me,job,tid)


def chat_tracking_read(handler,me):
    actor = {'店长':'SIMM01','顾问':'SIMA01'}[me['role']]
    return _chat_job(handler,me,dict(path='/api/visit-profile',actor=actor,body={'op':'tracking'}))


def _chat_job(handler,me,job,tid=None):
    # No prompt, cookie, identity or arbitrary operation is forwarded to the isolated worker.
    class Request:
        headers=handler.headers
        server=handler.server
        client_address=handler.client_address
        def _send(self,body,code=200):
            if code!=200:raise ValueError('虚拟门店不可用')
            return body
    return respond(Request(),me,json.dumps(job).encode(),trace=tid)


def respond(handler,me,raw,trace=None):
    if not me or not me.get('no'):
        return handler._send({'error':'请先登录'},code=401)
    if me.get('must_change_pwd'):
        return handler._send({'error':'请先完成改密'},code=403)
    host=handler.headers.get('Host','')
    local={f'{h}:{handler.server.server_port}' for h in ('127.0.0.1','localhost')}
    if (handler.client_address[0]!='127.0.0.1' or host not in local
        or handler.headers.get('Origin')!='http://'+host
        or handler.headers.get('X-Store-Source')!='virtual'
        or handler.headers.get_content_type()!='application/json'):
        return handler._send({'error':'仅允许本机平台同源操作'},code=403)
    cfg=Path(__file__).with_name('.store-virtual.local')
    if not cfg.is_file() or cfg.is_symlink() or cfg.stat().st_uid!=os.getuid() or cfg.stat().st_mode & 0o077:
        return handler._send({'error':'当前环境未启用虚拟门店'},code=503)
    program=Path(cfg.read_text().strip())
    if not (program.is_absolute() and program.name=='运维供数.command' and program.is_file()
            and not program.is_symlink() and program.stat().st_uid==os.getuid() and not program.stat().st_mode & 0o022):
        return handler._send({'error':'虚拟门店供数程序未就绪'},code=503)
    if not _slots.acquire(timeout=1):
        return handler._send({'error':'门店繁忙，请稍后刷新核对'},code=429)
    try:
        job=json.loads(raw)
        allowed={'/session','/visits','/api/visit-profile','/mine','/finish','/read','/api/store-behavior','/api/store-ops'}
        if not isinstance(job,dict) or set(job)!={'actor','body','path'} or not isinstance(job['path'],str) or job['path'].split('?')[0] not in allowed:
            raise ValueError
        res=subprocess.run([str(program)]+(["--chat-trace="+trace] if trace else []),input=raw,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=40,
                           cwd=program.parent,env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin','LANG':'en_US.UTF-8'},check=True)
        return handler._send(json.loads(res.stdout))
    except (OSError,ValueError,subprocess.SubprocessError):
        return handler._send({'error':'虚拟门店读取失败，请刷新核对后再操作'},code=503)
    finally:
        _slots.release()
