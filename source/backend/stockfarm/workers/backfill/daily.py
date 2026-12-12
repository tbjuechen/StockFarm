"""Parallel downloads, single writer and per-day publication."""

import os
import sys
from sqlite3 import IntegrityError
from time import monotonic

from stockfarm.services.backfill.daily import normalize
from stockfarm.services.metadata.snapshot import day_number
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.bars.daily import plan, save_day, store, universe
from stockfarm.storage.repositories.bars.staging import (
    outstanding,
    read_day,
    save_stock,
    staging,
    stock_ranges,
)
from stockfarm.workers.metadata.download import progress

from .pool import download, iso


def authorize():
    print('SF_EVENT {"kind":"day_commit"}', flush=True)
    if sys.stdin.readline() != "COMMIT\n":
        raise RuntimeError("未获当日提交许可")


def stats(total):
    return {
        "rows": 0,
        "pages": 0,
        "total": total,
        "bars": 0,
        "suspended": 0,
        "failed": 0,
    }


def publish(db, day, rows, stocks, metrics):
    metrics["pages"] += 1
    try:
        bars, statuses = normalize(day, rows, stocks)
        save_day(db, day, os.environ["STOCKFARM_RUN_ID"], bars, statuses, authorize)
    except (ValueError, IntegrityError, ArithmeticError) as exc:
        metrics["failed"] += 1
        return f"{iso(day)} 未提交 · {exc}"
    suspended = len(statuses) - len(bars)
    metrics["bars"] += len(bars)
    metrics["suspended"] += suspended
    metrics["rows"] += 1
    return f"{iso(day)} 已提交 · 日 K {len(bars):,} 条 · 停牌 {suspended:,} 只"


def verify(metrics):
    if metrics["failed"]:
        raise RuntimeError(f"{metrics['failed']} 项未完成，请查看日志后重试")


def download_block(stage, days, jobs, workers, metrics):
    dates = set(days)
    metrics["range"] = f"{iso(days[-1])} 至 {iso(days[0])}"
    progress(1, f"{metrics['range']} · 待下载 {len(jobs)} 只股票", transfer=metrics)
    for key, rows in download(jobs, workers, metrics):
        metrics["pages"] += 1
        try:
            save_stock(stage, key, rows, dates)
        except ValueError as exc:
            metrics["failed"] += 1
            metrics["message"] = str(exc)
        else:
            metrics["rows"] += 1
            metrics["records"] = metrics.get("records", 0) + len(rows)
            metrics["message"] = f"{key} 已暂存 · {len(rows):,} 条"


def by_stock(db, root, start, end, full, days, stocks, workers):
    # Anchor four-year windows to the requested end, not to remaining dates.
    blocks = {}
    for day in days:
        block = (int(end[:4]) - day // 10000) // 4
        blocks.setdefault(block, []).append(day)
    total = sum(
        sum(1 for _ in stock_ranges(chunk, stocks)) for chunk in blocks.values()
    )
    downloads = stats(total)
    commits = stats(len(days))
    for index, chunk in blocks.items():
        with staging(root, start, f"{end}-{index}", full) as stage:
            jobs = outstanding(stage, chunk, stocks)
            reused = sum(1 for _ in stock_ranges(chunk, stocks)) - len(jobs)
            downloads["reused"] = downloads.get("reused", 0) + reused
            downloads["rows"] += reused
            downloads["pages"] += reused
            download_block(stage, chunk, jobs, workers, downloads)
            progress(2, "逐日校验并写入 " + downloads["range"], transfer=commits)
            began = monotonic()
            prior_ms = commits.get("write_ms", 0)
            for day in chunk:
                message = publish(db, day, read_day(stage, day), stocks, commits)
                commits["write_ms"] = prior_ms + round((monotonic() - began) * 1000)
                progress(2, message, transfer={**commits, "cursor": iso(day)})
            if commits["failed"]:
                with stage:
                    stage.execute("DELETE FROM ready")
            verify(commits)
            verify(downloads)


def main(start, end, mode, strategy, workers):
    root = data_directory()
    workers = int(workers)
    with store(root) as db:
        days, _ = plan(db, day_number(start), day_number(end), mode == "full")
        stocks = universe(db)
        if strategy == "stock":
            by_stock(db, root, start, end, mode == "full", days, stocks, workers)
            progress(3, "已完成全部交易日")
        else:
            metrics = stats(len(days))
            progress(1, f"计划回补 {len(days)} 个交易日", transfer=metrics)
            for dt, rows in download(
                [(iso(day), None, None) for day in days], workers, metrics
            ):
                metrics["message"] = publish(db, day_number(dt), rows, stocks, metrics)
            verify(metrics)
            progress(2, "已完成全部交易日")


if __name__ == "__main__":
    main(*sys.argv[1:])
