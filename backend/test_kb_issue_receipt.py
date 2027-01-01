"""合成记录，仅使用独立临时目录。运行 python -m unittest test_kb_issue_receipt。"""
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import kb_issue as issues


class IssueReceiptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / 'synthetic.db')
        self.owner = {'no': 'fixture-A', 'role': '门店顾问', 'name': '顾问'}
        self.ops = {'no': 'fixture-O', 'role': '总部运营', 'name': '运营'}
        self.other = {'no': 'fixture-B', 'role': '门店顾问', 'name': '其他'}
        issues.记检索([{'试跑id': 'fixture', '问的是': '仅用于验证的合成问题'}], self.owner, self.db)

    def snapshot(self):
        with closing(sqlite3.connect(self.db)) as conn:
            return (conn.execute('SELECT * FROM kb_rag_record').fetchall(),
                    conn.execute('SELECT * FROM kb_rag_record_log').fetchall())

    def check(self, note, user, rid='fixture'):
        return issues.核对上报(rid, '过期', note, user, self.db)

    def send(self, note):
        return issues.提类型('fixture', '过期', note, self.owner, self.db, 仅新增=True)

    def test_read_does_not_mutate_or_reveal(self):
        before = self.snapshot()
        self.assertEqual(self.check('待核', self.owner), dict(ok=True, 试跑id='fixture', 核对='暂未查到'))
        for user in (self.other, {}, None):
            self.assertFalse(self.check('待核', user)['ok'])
        self.assertEqual(self.check('待核', self.other), self.check('待核', self.other, 'absent'))
        for note in (None, {}, ' ', 'x'*501):
            self.assertFalse(self.check(note, self.owner)['ok'])
        self.assertEqual(before, self.snapshot())

    def test_lost_response_replay_and_conflict(self):
        self.assertTrue(self.send('第一版')['ok'])
        before = self.snapshot()
        self.assertTrue(self.send(' 第一版 ')['重复'])
        self.assertTrue(self.send('第二版')['conflict'])
        self.assertEqual(self.check('第一版', self.ops),
                         dict(ok=True, 试跑id='fixture', 核对='一致', 状态='待处理'))
        self.assertFalse(self.check('第一版', self.other)['ok'])
        self.assertEqual(self.check('第二版', self.owner),
                         dict(ok=True, 试跑id='fixture', 核对='内容不同'))
        self.assertEqual(before, self.snapshot())
        # 后台有意修改仍按原权限执行。聊天重试不可回滚该修改。
        self.assertTrue(issues.提类型('fixture', '答错', '经核对更新', self.ops, self.db)['ok'])
        after = self.snapshot()
        self.assertTrue(self.send('第一版')['conflict'])
        self.assertEqual(after, self.snapshot())

    def test_concurrent_new_reports_do_not_overwrite(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            res = list(pool.map(self.send, ['版本一', '版本二']))
        self.assertEqual(sum(r['ok'] for r in res), 1)
        self.assertEqual(sum(bool(r.get('conflict')) for r in res), 1)
        self.assertCountEqual([self.check(n, self.owner)['核对'] for n in ('版本一', '版本二')],
                              ['一致', '内容不同'])


if __name__ == '__main__':
    unittest.main()
