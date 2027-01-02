"""有界的本机模型进程行协议。所有等待共用截止时间，迟到的数据不能延长会话。"""
import json
import os
import select
import time


class StreamClosed(Exception):
    """异常仅含固定分类，无请求或回执。"""


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise StreamClosed("模型返回重复字段")
    return result


def _number(_):
    raise StreamClosed("模型返回非标准数字")


class ModelStream:
    def __init__(self, proc, seconds, *, line_bytes=1048576, total_bytes=16777216, events=8192):
        if any(type(n) is not int or n <= 0 for n in (seconds, line_bytes, total_bytes, events)):
            raise ValueError("时间和容量必须为正整数")
        self.proc = proc
        self.deadline = time.monotonic() + seconds
        self.wall_deadline = time.time() + seconds
        self.limit = line_bytes
        self.remaining_bytes = total_bytes
        self.events = events
        self.buffer = bytearray()
        self.closed = False

    def _left(self):
        left = min(self.deadline - time.monotonic(), self.wall_deadline - time.time())
        if left <= 0 or self.closed:
            self.closed = True
            raise StreamClosed("模型连接已过期，未重发")
        return left

    def _wait(self, fd, *, write=False):
        while True:
            timeout = min(1.0, self._left())
            r, w, _ = select.select([] if write else [fd], [fd] if write else [], [], timeout)
            self._left()
            if r or w:
                return

    def send(self, value):
        self._left()
        try:
            data = json.dumps(value, allow_nan=False, ensure_ascii=False).encode() + b"\n"
            if len(data) > self.limit:
                raise StreamClosed("模型输入过长")
            fd = self.proc.stdin.fileno()
            os.set_blocking(fd, False)
            offset = 0
            while offset < len(data):
                self._wait(fd, write=True)
                try:
                    n = os.write(fd, data[offset:offset + 4096])
                except BlockingIOError:
                    continue
                if n <= 0:
                    raise StreamClosed("模型进程无法接收")
                offset += n
            self._left()
        except StreamClosed:
            self.closed = True
            raise
        except (OSError, TypeError, ValueError, RecursionError):
            self.closed = True
            raise StreamClosed("模型发送未确认，未重发") from None

    def read(self):
        self._left()
        try:
            if not self.events:
                raise StreamClosed("模型返回事件过多")
            self.events -= 1
            fd = self.proc.stdout.fileno()
            offset = 0
            while True:
                pos = self.buffer.find(b"\n", offset)
                if pos >= 0:
                    if pos + 1 > self.limit:
                        raise StreamClosed("模型单条返回过长")
                    line = self.buffer[:pos]
                    del self.buffer[:pos + 1]
                    break
                if len(self.buffer) >= self.limit or self.remaining_bytes <= 0:
                    raise StreamClosed("模型返回超出限额")
                self._wait(fd)
                part = os.read(fd, min(65536, self.remaining_bytes, self.limit - len(self.buffer)))
                if not part:
                    raise StreamClosed("模型进程中断")
                offset = len(self.buffer)
                self.remaining_bytes -= len(part)
                self.buffer.extend(part)
            obj = json.loads(line.decode("utf-8"), object_pairs_hook=_object, parse_constant=_number)
            if not isinstance(obj, dict):
                raise StreamClosed("模型返回缺少事件对象")
            self._left()
            return obj
        except StreamClosed:
            self.closed = True
            raise
        except (OSError, ValueError, RecursionError):
            self.closed = True
            raise StreamClosed("模型返回不完整") from None
