"""One BaoStock session, descending dates, one transaction per session day."""

import os
import socket
import sys
import time
from datetime import date
from sqlite3 import IntegrityError

from stockfarm.providers.baostock.metadata import check, read_rows
from stockfarm.services.backfill.daily import FIELDS, normalize
from stockfarm.services.metadata.snapshot import day_number
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.bars.daily import plan, save_day, store, universe
from stockfarm.workers.metadata.download import progress


def authorize():
    print('SF_EVENT {"kind":"day_commit"}', flush=True)
    if sys.stdin.readline() != "COMMIT\n":
        raise RuntimeError("未获当日提交许可")


def collect(db, days, run_id, query, qps):
    stocks = universe(db)
    metrics = {
        "rows": 0,
        "pages": 0,
        "total": len(days),
        "bars": 0,
        "suspended": 0,
        "failed": 0,
    }
    progress(1, f"计划回补 {len(days)} 个交易日", transfer=metrics)
    next_request = 0
    for day in days:
        dt = date.fromisoformat(str(day)).isoformat()
        progress(1, f"正在下载 {dt}", transfer={**metrics, "cursor": dt})
        time.sleep(max(0, next_request - time.monotonic()))
        next_request = time.monotonic() + 1 / qps
        try:
            bars, statuses = normalize(day, query(dt), stocks)
            save_day(db, day, run_id, bars, statuses, authorize)
        except (ValueError, IntegrityError, ArithmeticError) as exc:
            metrics["failed"] += 1
            message = f"{dt} 未提交 · {exc}"
        else:
            suspended = len(statuses) - len(bars)
            metrics["bars"] += len(bars)
            metrics["suspended"] += suspended
            metrics["rows"] += 1
            message = f"{dt} 已提交 · 日 K {len(bars):,} 条 · 停牌 {suspended:,} 只"
        metrics["pages"] += 1
        progress(1, message, transfer={**metrics, "cursor": dt})
    if metrics["failed"]:
        raise RuntimeError(f"{metrics['failed']} 个交易日未提交，请查看日志后重试")


def main(start, end, mode, qps):
    import baostock as bs

    socket.setdefaulttimeout(90)
    with store(data_directory()) as db:
        days, _ = plan(db, day_number(start), day_number(end), mode == "full")
        check(bs.login())
        try:
            collect(
                db,
                days,
                os.environ["STOCKFARM_RUN_ID"],
                lambda dt: read_rows(bs.query_daily_history_k_AStock(date=dt), FIELDS),
                float(qps),
            )
        finally:
            bs.logout()
    progress(2, "已完成全部交易日")


if __name__ == "__main__":
    main(*sys.argv[1:])
