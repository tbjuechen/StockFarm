"""Run independent price and enrichment batches under one cancellable supervisor."""

import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from stockfarm.providers.qlib.cache import prepare
from stockfarm.providers.qlib.releases import latest
from stockfarm.services.metadata.selection import ALL
from stockfarm.services.metadata.snapshot import day_number
from stockfarm.services.processes.progress import DIRECT_DONE, DOWNLOAD, PIPELINE_QLIB
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.bars.archive import equities
from stockfarm.storage.repositories.bars.daily import plan, store, trading_bounds
from stockfarm.storage.repositories.instruments.metadata import current
from stockfarm.workers.metadata.download import progress, sync
from stockfarm.workers.metadata.scheduler import SHANGHAI, next_delay

from . import archive, daily
from .pool import iso
from .writer import submit


def prices(root: Path, source: str, cutoff: int) -> tuple[int, int]:
    snapshot = current(root / "metadata.db")
    stamp = snapshot and snapshot["full_sync_at"]
    if not stamp or not next_delay({"synced_at": stamp}, datetime.now(SHANGHAI)):
        progress(0, "同步基础元数据")
        sync(ALL, batch_commit=daily.authorize)
    else:
        progress(0, "复用已同步的基础元数据")
    with store(root) as db:
        first, last = trading_bounds(db, cutoff)
        if not first or not last:
            raise ValueError("交易日历没有可用交易日")
        start = first if source == "bootstrap" else last
        pending = plan(db, start, last).days
    if not pending:
        progress(2, "所选交易日已经核对，跳过量价")
        if source == "update":
            with store(root) as db:
                daily.refresh_benchmarks(db, iso(last))
    elif source == "bootstrap":
        archive.main(iso(first), iso(last), "incremental", offset=1)
    else:
        daily.main(iso(last), iso(last), "incremental", "day", 1)
    return first, last


def main(start: str, end: str, mode: str, source: str) -> None:
    root = data_directory()
    first, last = day_number(start), day_number(end)
    step = 0
    if source != "qlib":
        first, last = prices(root, source, last)
        if source == "update":
            return
        step = PIPELINE_QLIB

    def log(message: str):
        progress(step, message)

    def report(name: str, size: int, total: int | None):
        progress(
            step,
            f"{name} · {size / 1048576:.1f} MiB",
            transfer={"unit": "bytes", "rows": size, "pages": size, "total": total},
        )

    log("查找配套 Qlib 版本")
    tag = latest()
    folder = root / "qlib"
    folder.mkdir(exist_ok=True)
    full = mode == "full"
    with closing(sqlite3.connect(folder / "cache.sqlite")) as cache, store(root) as db:
        days, baseline = prepare(cache, root, tag, report, log, full)
        if last > days[-1] or first < days[0]:
            log(f"只处理包内日期 · 日历 {days[0]} 至 {days[-1]}，各字段覆盖可能更短")
        first, last = max(first, days[0]), min(last, days[-1])
        if first > last:
            raise ValueError("Qlib 日历与请求区间没有交集")
        stocks = equities(db, first, last)
        symbols = sorted(
            stocks.keys()
            & {s for (s,) in cache.execute("SELECT DISTINCT symbol FROM series")}
        )
        total = len(symbols)
        if not total:
            raise ValueError("Qlib 未匹配到本地沪深 A 股")
        factors = records = reused = 0
        for pos in range(0, total, daily.BATCH_SIZE):
            group = symbols[pos : pos + daily.BATCH_SIZE]
            f, r, skipped = submit(
                db,
                "qlib",
                group,
                {s: stocks[s] for s in group},
                days,
                first,
                last,
                baseline,
                tag,
                full,
                authorize=daily.authorize,
                cache=cache,
            )
            factors += f
            records += r
            reused += skipped
            done = pos + len(group)
            progress(
                step + DOWNLOAD,
                f"Qlib {tag} · 已处理 {done}/{total} 只",
                transfer={
                    "unit": "stock",
                    "release": tag,
                    "range": f"{first} – {last}",
                    "rows": done,
                    "pages": done,
                    "total": total,
                    "factors": factors,
                    "records": records,
                    "reused": reused,
                    "missing": len(stocks) - total,
                    "cursor": group[-1],
                },
            )
    progress(step + DIRECT_DONE, "Qlib 导入完成")


if __name__ == "__main__":
    main(*sys.argv[1:])
