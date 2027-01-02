"""使用本机管道和可控时间验证，无需启动模型进程。"""
from pathlib import Path
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / "services/api/app"))
from model_stream import ModelStream, StreamClosed


class StreamTests(unittest.TestCase):
    def stream(self, raw, **kw):
        read, write = os.pipe()
        source = os.fdopen(read, "rb")
        self.addCleanup(source.close)
        with os.fdopen(write, "wb") as w:
            w.write(raw)
        return ModelStream(SimpleNamespace(stdout=source), 30, **kw)

    def test_separate_lines_and_budget(self):
        s = self.stream(b'{}\n{}\n{}\n', line_bytes=3, total_bytes=6)
        self.assertEqual([{}, {}], [s.read(), s.read()])
        with self.assertRaises(StreamClosed):
            s.read()

    def test_bad_message_closes(self):
        for payload in (b'BAD', b'[]\n', b'{"a":1,"a":2}\n', b'{"n":NaN}\n', b'\xff\n', b'{"x":2}\n'):
            with self.subTest(payload=payload):
                s = self.stream(payload + b'{}\n', line_bytes=7 if payload == b'{"x":2}\n' else 128)
                with self.assertRaises(StreamClosed):
                    s.read()
                self.assertTrue(s.closed)
                with self.assertRaises(StreamClosed):
                    s.read()

    def test_event_cap(self):
        s = self.stream(b'{}\n{}\n', events=1)
        self.assertEqual(s.read(), {})
        with self.assertRaises(StreamClosed):
            s.read()

    def test_partial_eof(self):
        s = self.stream(b'{"n":42}')
        with self.assertRaises(StreamClosed):
            s.read()

    def test_wall_and_elapsed(self):
        for clock in ("time", "monotonic"):
            with patch("model_stream.time." + clock, return_value=42) as now:
                s = self.stream(b'{}\n{}\n')
                s.read()
                now.return_value += 31
                with self.assertRaises(StreamClosed):
                    s.read()

    def test_overslept_poll(self):
        with patch("model_stream.time.time", return_value=10) as now:
            s = self.stream(b'{}\n')
            def wake(*_):
                now.return_value = 41
                return [1], [], []
            with patch("model_stream.select.select",side_effect=wake):
                with self.assertRaises(StreamClosed):
                    s.read()

    def test_send(self):
        read, write = os.pipe()
        with os.fdopen(read,"rb") as r, os.fdopen(write,"wb") as w:
            s = ModelStream(SimpleNamespace(stdin=w), 10, line_bytes=12)
            s.send({})
            self.assertEqual(r.readline(), b"{}\n")
            with self.assertRaises(StreamClosed):
                s.send({"n": "a" * 30})
            self.assertTrue(s.closed)


if __name__ == "__main__":
    unittest.main()
