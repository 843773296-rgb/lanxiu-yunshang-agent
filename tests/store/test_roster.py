"""从原生成器只复制源码，在临时目录建空白库验证跨年周与提交边界。"""
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import date, timedelta

GEN = "tools/backfill_roster.py"
CHECK = "backend/roster_check.py"


def test(source, root):
    for path in (GEN, CHECK, "backend/roster.py", "backend/seed.py", "backend/dbpath.py",
                 "knowledge/shift.py", "knowledge/lifecycle.py"):
        (root / path).parent.mkdir(exist_ok=True)
        shutil.copyfile(source / path, root / path)
    db = root / "backend/lanxiu.db"

    def run(script, failure=None):
        r = subprocess.run([sys.executable, "-B", script], cwd=root, timeout=20,
                           env=dict(os.environ, LANXIU_DB=str(db), PYTHONPATH=""),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if failure is None:
            assert r.returncode == 0, r.stdout
        else:
            assert r.returncode != 0 and failure in r.stdout, r.stdout

    with closing(sqlite3.connect(db)) as c:
        c.executescript("""
            CREATE TABLE world_meta(k TEXT PRIMARY KEY,v TEXT);
            CREATE TABLE staff(no TEXT PRIMARY KEY,name TEXT,shop TEXT,role TEXT,status TEXT);
            INSERT INTO staff(no,name,shop,role,status) VALUES ('M1','模拟店长','测试店','店长','启用');
        """)
        c.executemany("INSERT INTO staff(no,name,shop,role,status) VALUES (?,?,'测试店','顾问','启用')",
                      [(f'A{i}', f'模拟顾问{i}') for i in range(8)])
        for day in ("2024-02-29", "2024-12-31", "2026-12-21", "2027-01-01",
                    "2027-12-29", "2028-01-03", "2026-12-28"):
            c.execute("INSERT OR REPLACE INTO world_meta(k,v) VALUES ('world_today',?)", (day,))
            c.commit()
            run(GEN)
            run(CHECK)
            groups = {}
            for person, value, shift in c.execute("SELECT staff_no,d,shift FROM roster WHERE status='已发布'"):
                d = date.fromisoformat(value)
                groups.setdefault((person, d - timedelta(days=d.weekday())), []).append(shift)
            assert len(groups) == 32 and all(len(g) == 7 and g.count('S0') == 1 for g in groups.values())
        print("7 个业务日通过，含跨年、元旦、整周及闰日，每次 32 个完整人周。")
        # 强制去掉跨年周一的唯一休息。生成器应报错，且不能留下新排班或请假记录。
        c.executescript("""
            CREATE TRIGGER force_work AFTER INSERT ON roster
            WHEN NEW.staff_no='A0' AND NEW.status='已发布' AND NEW.d='2026-12-28'
            BEGIN UPDATE roster SET shift='S1' WHERE id=NEW.id; END;
        """)
        def snapshot():
            return [c.execute("SELECT * FROM "+table+" ORDER BY rowid").fetchall()
                    for table in ("shift_tpl", "roster", "leave_req", "sqlite_sequence")]
        before = snapshot()
        run(GEN, "1 个「人×周」")
        assert before == snapshot()
        c.execute("UPDATE roster SET shift='S1' WHERE staff_no='A0' AND d='2026-12-28'")
        c.commit()
        run(CHECK, "1 个人周不合规")
        print("真实无休反例被两处拦截，失败时原排班、请假、模板和序号保持不变。")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("请开启断言运行。")
    source = Path(sys.argv[1]) if len(sys.argv) == 2 else Path(__file__).resolve().parents[2]
    with TemporaryDirectory() as directory:
        test(source, Path(directory))
