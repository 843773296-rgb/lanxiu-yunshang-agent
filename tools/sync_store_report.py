#!/usr/bin/env python3
"""本机一次处理至多一张经营报告取数单。缺少独立配置时拒绝，不启动通用同步。"""
import argparse
from bisect import bisect_right
import tempfile
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "管理后台/services/api/app"
sys.path.insert(0, str(APP))
import report_identity as RI


def source_path():
    value = Path(os.environ.get("LANXIU_DB", ""))
    if not value.is_absolute() or not value.is_file() or value.resolve(strict=True) != value:
        raise RI.Denied()
    return value


CALENDAR_WAIT = "业务日未就绪，未读取经营指标。请核对数据日期和同步版本。"


def business_day_ready(db, expected):
    """只读库的日期标记。缺表、空值、重复值和错期均不得按默认日期继续。"""
    try:
        if (type(expected) is not str or len(expected) != 10
                or datetime.date.fromisoformat(expected).isoformat() != expected):
            return False
        conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=4)
        try:
            rows = conn.execute("select v from world_meta where k='world_today' limit 2").fetchall()
            return rows == [(expected,)]
        finally:
            conn.close()
    except (ValueError, sqlite3.Error):
        return False


def staff(db, code, store):
    if not isinstance(code, str) or not code.strip():
        raise RI.Denied()
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=4)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""select no, name, shop, role from staff
            where no=? and upper(trim(shop_code))=? and role='店长' and status='启用'""",
                            (code, store)).fetchall()
        if len(rows) != 1 or not str(rows[0]["shop"] or "").strip():
            raise RI.Denied()
        return dict(rows[0])
    finally:
        conn.close()


def arguments(value):
    if not isinstance(value, dict) or set(value) - {"kind", "date"} or value.get("kind") not in ("日","周","月"):
        raise RI.Denied()
    day = value.get("date")
    if day is not None:
        try:
            if not isinstance(day, str) or datetime.date.fromisoformat(day).isoformat() != day:
                raise RI.Denied()
        except ValueError:
            raise RI.Denied() from None
    return value


def collect(db, profile, work):
    args = arguments(work["args"])
    actor = staff(db, work["staff"], profile["store"])
    if RI.shop_digest(actor["shop"]) != profile.get("shop_digest"):
        raise RI.Denied()
    sys.path[:0] = [str(ROOT / part) for part in ("backend", "agent", "knowledge")]
    import api
    if Path(api.DB) != db or source_path() != db:
        raise RI.Denied()
    with api.as_user(actor):
        result = api.TOOLS["store_report"](**args)
    if (staff(db, work["staff"], profile["store"]) != actor or not isinstance(result, dict)
            or "error" in result or result.get("范围") != actor["shop"] or result.get("种类") != args["kind"]):
        raise RI.Denied()
    return result


def receipt_path(profile, item):
    key = hashlib.sha256((RI.fingerprint(profile) + ":" + item["call"]).encode()).hexdigest()
    return Path(os.environ[RI.CLIENT]).parent / ("receipt-" + key)


def reserve(profile, item):
    """先落盘再读取。只留授权范围与单号的摘要，未核实收件前不可自动重取。"""
    disk = RI.load_profile(server=False)
    if not profile.get("shop_digest") or RI.fingerprint(profile) != RI.fingerprint(disk):
        raise RI.Denied()
    path = receipt_path(profile, item)
    directory = path.parent
    if path.with_suffix(".accepted").exists():
        return None
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return None
    with os.fdopen(fd, "w") as out:
        out.write(item["ticket"] + "\n")
        out.flush()
        os.fsync(out.fileno())
    dfd = os.open(directory,os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return path


def seal(path, payload):
    proof = hashlib.sha256(json.dumps(payload,sort_keys=True,allow_nan=False).encode()).hexdigest()
    with os.fdopen(os.open(path,os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW),"w") as f:
        f.write(proof + "\n")
        f.flush()
        os.fsync(f.fileno())
    return proof


def pending_records():
    folder = Path(os.environ[RI.CLIENT]).parent
    return sorted(item for item in folder.iterdir() if re.fullmatch("receipt-[a-f0-9]{64}",item.name))


def receipt_page(files):
    """仅记录遍历进度。每次最多一页，走到末尾才从头复核。调用方持有客户端锁。"""
    folder = files[0].parent
    cursor = folder / ".receipt-cursor"
    try:
        fd = os.open(cursor, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if len(files) <= 100:
            return files
        offset = 0
    else:
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            RI._private(info)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RI.Denied()
            key = f.read(73)
        if not re.fullmatch(b"receipt-[a-f0-9]{64}", key):
            raise RI.Denied()
        offset = bisect_right(files, folder / key.decode("ascii"))
        if offset == len(files):
            offset = 0
    page = files[offset:offset + 100]
    # 进度仅影响核对顺序，不能证明签收。即使本页超时也允许下一次检查后续记录。
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as fp:
        tmp = Path(fp.name)
        try:
            fp.write(page[-1].name.encode("ascii"))
            fp.flush()
            os.fsync(fp.fileno())
            os.replace(tmp, cursor)
        finally:
            tmp.unlink(missing_ok=True)
    return page


def reconcile():
    """只重查原签收，不访问业务库，不重新提交结果，不更改服务端记录。"""
    profile = RI.preflight()
    files = pending_records()
    if not files:
        return "没有待核对记录"
    pending = len(files)
    for path in receipt_page(files):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as source:
            info = os.fstat(fd)
            RI._private(info)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 130:
                continue
            raw = source.read(131)
        if not re.fullmatch(b"[a-f0-9]{64}\n[a-f0-9]{64}\n", raw):
            continue
        proof = raw.splitlines()[1].decode("ascii")
        r = RI.exchange(profile,"POST","receipt",{"proof":proof})
        if r.get("proof") == proof and r.get("accepted") is True:
            path.rename(path.with_suffix(".accepted"))
            pending -= 1
    return "待核对" if pending else "已核实签收"


def once(db):
    profile = RI.preflight()
    pending = RI.exchange(profile, "GET", "next")
    if "item" not in pending:
        raise RI.Denied()
    item = pending["item"]
    if item is None:
        return "待核对" if pending_records() else "空闲"
    if (type(item) is not dict or set(item) != {"staff","ticket","args","call"}
            or type(item["call"]) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",item["call"])
            or type(item["ticket"]) is not str or not re.fullmatch(r"[0-9a-f]{64}",item["ticket"])):
        raise RI.Denied()
    path = receipt_path(profile, item)
    if os.path.lexists(path) or os.path.lexists(path.with_suffix(".accepted")):
        return "待核对"
    expected = pending.get("business_day")
    if not business_day_ready(db, expected):
        return CALENDAR_WAIT
    record = reserve(profile, item)
    if record is None:
        return "待核对"
    data = collect(db, profile, item)
    if data.get("截至") != expected or not business_day_ready(db, expected):
        return "待核对"
    payload = {"call": item["call"], "ticket": item["ticket"], "data": data}
    if len(json.dumps(payload, allow_nan=False).encode()) > 1024 * 1024:
        raise RI.Denied()
    proof = seal(record, payload)
    try:
        ack = RI.exchange(profile, "POST", "ack", payload)
    except RI.Denied:
        return "待核对"
    if ack.get("accepted") is not True or ack.get("ticket") != item["ticket"] or ack.get("proof") != proof:
        return "待核对"
    record.rename(record.with_suffix(".accepted"))
    return "已签收"


def main():
    parser = argparse.ArgumentParser(description="本机经营报告取数，每次仅一单，不补跑历史。")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true")
    group.add_argument("--reconcile", action="store_true", help="只核对已提交的回执摘要，最多100笔，不重取原文")
    args = parser.parse_args()
    try:
        RI.load_profile(server=False)
        # 进程间锁随进程结束自动释放。服务端同一检查点只接收一次回执。
        with open(os.environ[RI.CLIENT], "rb") as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = reconcile() if args.reconcile else once(source_path())
        print(result)
        if result == CALENDAR_WAIT:
            return 3
        return 2 if result == "待核对" else 0
    except Exception:
        print("同步未完成，请核对专用授权、数据源、门店绑定和执行状态。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
