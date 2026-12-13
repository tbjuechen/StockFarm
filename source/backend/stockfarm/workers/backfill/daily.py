"""Parallel downloads, single writer and per-day publication."""

import os
import sys
from sqlite3 import IntegrityError
from time import monotonic

from stockfarm.providers.baostock.daily import DownloadJob
from stockfarm.services.backfill.daily import (
    INDEX_SYMBOL,
    normalize,
    normalize_index,
    normalize_stock,
)
from stockfarm.services.backfill.factors import FactorSet, normalize_factors
from stockfarm.services.metadata.snapshot import day_number
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.bars.daily import (
    plan,
    save_batch,
    save_day,
    store,
    target_stock,
    universe,
)
from stockfarm.storage.repositories.bars.stocks import stock_plan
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
        "factors": 0,
        "suspended": 0,
        "failed": 0,
    }


def publish(db, day, result, stocks, metrics):
    rows, raw = result
    metrics["pages"] += 1
    try:
        bars, statuses = normalize(day, rows, stocks)
        factors = normalize_factors(
            raw, {code: pk for code, pk, _, _ in stocks}, day, day
        )
        save_day(
            db,
            day,
            os.environ["STOCKFARM_RUN_ID"],
            bars,
            statuses,
            authorize,
            factors=factors,
        )
        metrics["factors"] += len(factors)
    except (ValueError, IntegrityError, ArithmeticError) as exc:
        metrics["failed"] += 1
        return f"{iso(day)} 未提交 · {exc}"
    suspended = len(statuses) - len(bars)
    metrics["bars"] += len(bars)
    metrics["suspended"] += suspended
    metrics["rows"] += 1
    return f"{iso(day)} 已提交 · 日 K {len(bars):,} 条 · 停牌 {suspended:,} 只 · 因子 {len(factors)} 条"


def verify(metrics):
    if metrics["failed"]:
        raise RuntimeError(f"{metrics['failed']} 项未完成，请查看日志后重试")


BATCH_SIZE = 10


def by_stock(db, full, days, stocks, workers, single=False):
    db.execute("PRAGMA main.cache_size=-65536")
    db.execute("PRAGMA meta.cache_size=-65536")
    planned, specs, coverage = stock_plan(db, days, stocks, full)
    jobs = [DownloadJob(key, iso(first), iso(last)) for key, first, last in planned]
    reused = len(specs) - len(jobs)
    metrics = stats(len(specs))
    metrics.update(
        unit="stock",
        reused=reused,
        rows=reused,
        pages=reused,
        batch_size=1 if single else BATCH_SIZE,
        committed=0,
        write_ms=0,
        range=f"{iso(days[-1])} 至 {iso(days[0])}",
    )
    dates = set(days)
    invalidate = set(days) if full else set()
    batch = []
    factor_sets = []

    def flush():
        if not batch:
            return
        began = monotonic()
        affected = (
            invalidate.intersection(s.day for _, statuses in batch for s in statuses)
            if invalidate
            else set()
        )
        if single:
            # Never promote one stock to a full-market checkpoint.
            old = dict(
                db.execute(
                    "SELECT trade_date,is_trading FROM meta.instrument_status WHERE instrument_id=?",
                    (stocks[0][1],),
                )
            )
            affected = {s.day for s in batch[0][1] if old.get(s.day) != s.trading}
        save_batch(
            db, batch, authorize, affected, factor_sets=factor_sets, selected=dates
        )
        metrics["factors"] += sum(len(item.factors) for item in factor_sets)
        factor_sets.clear()
        invalidate.difference_update(affected)
        elapsed = round((monotonic() - began) * 1000)
        metrics["write_ms"] += elapsed
        for bars, statuses in batch:
            metrics["bars"] += len(bars)
            metrics["suspended"] += len(statuses) - len(bars)
            coverage.record((s.day, s.trading) for s in statuses)
        metrics["committed"] += len(batch)
        progress(
            1,
            f"已入库 {len(batch)} 只 · {elapsed} ms · 累计 {metrics['committed']} 只",
            transfer=metrics,
        )
        batch.clear()

    progress(
        1,
        f"待下载 {len(jobs)} 只 · 每 {metrics['batch_size']} 只提交",
        transfer=metrics,
    )
    for key, (rows, raw) in download(jobs, workers, metrics):
        metrics["pages"] += 1
        pk, first, last, n = specs[key]
        try:
            factors = normalize_factors(raw, {key: pk}, first, last, key)
            data = normalize_stock(key, pk, rows, dates, first, last, n)
        except (ValueError, ArithmeticError) as exc:
            metrics["failed"] += 1
            metrics["message"] = f"{key} 未入库 · {exc}"
        else:
            batch.append(data)
            factor_sets.append(
                FactorSet(
                    pk, first, last, [row for row in factors if row.ex_date in dates]
                )
            )
            metrics["rows"] += 1
            metrics["records"] = metrics.get("records", 0) + len(rows)
            metrics["message"] = (
                f"{key} 已下载 · {len(rows):,} 条 · 因子 {len(factors)} 条"
            )
            if len(batch) == metrics["batch_size"]:
                flush()
    flush()
    if single:
        verify(metrics)
        return
    progress(2, "核对交易日覆盖")
    complete = coverage.finish(db, os.environ["STOCKFARM_RUN_ID"], authorize)
    summary = stats(len(days))
    summary.update(
        rows=complete,
        pages=len(days),
        failed=len(days) - complete,
        bars=metrics["bars"],
        suspended=metrics["suspended"],
    )
    progress(2, f"已核对 {complete} / {len(days)} 个交易日", transfer=summary)
    verify(metrics)
    verify(summary)


def sync_index(db, start, end):
    code, pk, _, _ = target_stock(db, INDEX_SYMBOL)
    dates = {
        row[0]
        for row in db.execute(
            """SELECT trade_date FROM meta.trading_calendar
        WHERE exchange='SH' AND is_open=1 AND trade_date BETWEEN ? AND ?""",
            (day_number(start), day_number(end)),
        )
    }
    if not dates:
        raise ValueError("请先同步交易日历")
    metrics = stats(1)
    metrics.pop("factors")
    metrics.update(unit="stock", batch_size=1, range=f"{start} 至 {end}")
    for _, (rows, _) in download([DownloadJob(code, start, end)], 1, metrics):
        bars, skipped = normalize_index(pk, rows, dates)
        if skipped:
            progress(
                1, f"跳过 {len(skipped)} 条高低点异常的指数日 K · {', '.join(skipped)}"
            )
        began = monotonic()
        save_batch(db, [(bars, [])], authorize, factor_sets=[])
        metrics.update(
            rows=1,
            pages=1,
            committed=1,
            records=len(rows),
            skipped=len(skipped),
            bars=len(bars),
            write_ms=round((monotonic() - began) * 1000),
            message=f"上证指数已入库 · {len(bars):,} 条",
        )
    verify(metrics)


def main(start, end, mode, strategy, workers, symbol=None):
    root = data_directory()
    workers = int(workers)
    with store(root) as db:
        if symbol == INDEX_SYMBOL:
            sync_index(db, start, end)
            progress(2, "上证指数已同步")
            return
        days, _ = plan(db, day_number(start), day_number(end), mode == "full")
        if symbol:
            stock = target_stock(db, symbol)
            if not stock or not days:
                raise ValueError("未找到可同步的股票或交易日")
            by_stock(db, True, days, [stock], 1, single=True)
            progress(2, f"{symbol} 已同步")
            return
        stocks = universe(db)
        if strategy == "stock":
            by_stock(db, mode == "full", days, stocks, workers)
            progress(3, "已完成全部交易日")
        else:
            metrics = stats(len(days))
            progress(1, f"计划回补 {len(days)} 个交易日", transfer=metrics)
            for dt, rows in download(
                [DownloadJob(iso(day)) for day in days], workers, metrics
            ):
                metrics["message"] = publish(db, day_number(dt), rows, stocks, metrics)
            verify(metrics)
            progress(2, "已完成全部交易日")


if __name__ == "__main__":
    main(*sys.argv[1:])
