#!/usr/bin/env python3
"""本机一次处理至多一张经营报告取数单。缺少独立配置时拒绝，不启动通用同步。"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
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


def reserve(profile, item):
    """先落盘再读取。只留授权范围与单号的摘要，未核实收件前不可自动重取。"""
    disk = RI.load_profile(server=False)
    if not profile.get("shop_digest") or RI.fingerprint(profile) != RI.fingerprint(disk):
        raise RI.Denied()
    directory = Path(os.environ[RI.CLIENT]).parent
    key = hashlib.sha256((RI.fingerprint(profile) + ":" + item["call"]).encode()).hexdigest()
    path = directory / ("receipt-" + key)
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


def once(db):
    profile = RI.preflight()
    pending = RI.exchange(profile, "GET", "next")
    if "item" not in pending:
        raise RI.Denied()
    item = pending["item"]
    if item is None:
        return "空闲"
    if (type(item) is not dict or set(item) != {"staff","ticket","args","call"}
            or type(item["call"]) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",item["call"])
            or type(item["ticket"]) is not str or not re.fullmatch(r"[0-9a-f]{64}",item["ticket"])):
        raise RI.Denied()
    record = reserve(profile, item)
    if record is None:
        return "待核对"
    data = collect(db, profile, item)
    payload = {"call": item["call"], "ticket": item["ticket"], "data": data}
    if len(json.dumps(payload, allow_nan=False).encode()) > 1024 * 1024:
        raise RI.Denied()
    try:
        ack = RI.exchange(profile, "POST", "ack", payload)
    except RI.Denied:
        return "待核对"
    if ack.get("accepted") is not True or ack.get("ticket") != item["ticket"]:
        return "待核对"
    record.rename(record.with_suffix(".accepted"))
    return "已签收"


def main():
    parser = argparse.ArgumentParser(description="本机经营报告取数，每次仅一单，不补跑历史。")
    parser.add_argument("--once", required=True, action="store_true")
    parser.parse_args()
    try:
        db = source_path()
        RI.load_profile(server=False)
        # 进程间锁随进程结束自动释放。服务端同一检查点只接收一次回执。
        with open(os.environ[RI.CLIENT], "rb") as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = once(db)
        print(result)
        return 2 if result == "待核对" else 0
    except Exception:
        print("同步未完成，请核对专用授权、数据源、门店绑定和执行状态。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
