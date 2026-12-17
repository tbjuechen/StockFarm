"""Parallel downloads, single writer and per-day publication."""

import os
import sys
from collections.abc import Sequence
from sqlite3 import Connection, IntegrityError
from time import monotonic

from stockfarm.providers.baostock.daily import DownloadJob, DownloadResult
from stockfarm.services.backfill.daily import (
    INDEX_SYMBOL,
    Quotes,
    StockSpec,
    normalize,
    normalize_index,
    normalize_stock,
)
from stockfarm.services.backfill.factors import FactorSet, normalize_factors
from stockfarm.services.market.benchmarks import BENCHMARK_INDICES
from stockfarm.services.metadata.snapshot import day_number
from stockfarm.services.processes.progress import (
    DIRECT_DONE,
    DOWNLOAD,
    RECONCILE,
    RECONCILED_DONE,
    TransferMetrics,
)
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.bars.daily import (
    open_dates,
    plan,
    previous_status,
    store,
    target_stock,
    universe,
)
from stockfarm.storage.repositories.bars.stocks import stock_plan
from stockfarm.workers.metadata.download import progress

from .pool import download, iso
from .writer import submit


def authorize():
    print('SF_EVENT {"kind":"day_commit"}', flush=True)
    if sys.stdin.readline() != "COMMIT\n":
        raise RuntimeError("未获当日提交许可")


def stats(total: int) -> TransferMetrics:
    return {
        "rows": 0,
        "pages": 0,
        "total": total,
        "bars": 0,
        "factors": 0,
        "suspended": 0,
        "failed": 0,
    }


def publish(
    db: Connection,
    day: int,
    result: DownloadResult,
    stocks: Sequence[StockSpec],
    metrics: TransferMetrics,
) -> str:
    rows, raw = result
    metrics["pages"] += 1
    try:
        bars, statuses = normalize(day, rows, stocks)
        factors = normalize_factors(
            raw, {code: pk for code, pk, _, _ in stocks}, day, day
        )
        submit(
            db,
            "day",
            day,
            os.environ["STOCKFARM_RUN_ID"],
            bars,
            statuses,
            authorize=authorize,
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


def verify(metrics: TransferMetrics) -> None:
    if metrics["failed"]:
        raise RuntimeError(f"{metrics['failed']} 项未完成，请查看日志后重试")


BATCH_SIZE = 10


def by_stock(
    db: Connection,
    full: bool,
    days: list[int],
    stocks: Sequence[StockSpec],
    workers: int,
    single: bool = False,
) -> None:
    if not days:
        progress(DOWNLOAD, "所选交易日均已完成，无需回补", transfer=stats(0))
        return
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
    batch: list[Quotes] = []
    factor_sets: list[FactorSet] = []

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
            (stock,) = stocks
            (quotes,) = batch
            old = previous_status(db, stock.instrument_id)
            affected = {s.day for s in quotes.statuses if old.get(s.day) != s.trading}
        submit(
            db,
            "stocks",
            batch,
            authorize=authorize,
            invalidate=affected,
            factor_sets=factor_sets,
            selected=dates,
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
            DOWNLOAD,
            f"已入库 {len(batch)} 只 · {elapsed} ms · 累计 {metrics['committed']} 只",
            transfer=metrics,
        )
        batch.clear()

    progress(
        DOWNLOAD,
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
    progress(RECONCILE, "核对交易日覆盖")
    complete = submit(
        db, "coverage", coverage, os.environ["STOCKFARM_RUN_ID"], authorize=authorize
    )
    summary = stats(len(days))
    summary.update(
        rows=complete,
        pages=len(days),
        failed=len(days) - complete,
        bars=metrics["bars"],
        suspended=metrics["suspended"],
    )
    progress(RECONCILE, f"已核对 {complete} / {len(days)} 个交易日", transfer=summary)
    verify(metrics)
    verify(summary)


def sync_index(
    db: Connection,
    start: str,
    end: str,
    symbol: str = INDEX_SYMBOL,
    *,
    full: bool = False,
    report_transfer: bool = True,
    attempts: int | None = None,
) -> None:
    stock = target_stock(db, symbol)
    if not stock:
        raise ValueError(f"未找到宽基指数 {symbol}")
    code, pk = stock.source_symbol, stock.instrument_id
    dates = open_dates(db, day_number(start), day_number(end))
    if not dates:
        raise ValueError("请先同步交易日历")
    metrics = stats(1)
    metrics.pop("factors")
    metrics.update(unit="stock", batch_size=1, range=f"{start} 至 {end}")
    kwargs = {}
    if not report_transfer:
        kwargs["report_transfer"] = False
    if attempts is not None:
        kwargs["attempts"] = attempts
    for _, (rows, _) in download([DownloadJob(code, start, end)], 1, metrics, **kwargs):
        bars, skipped = normalize_index(pk, rows, dates, code=code, full=full)
        missing = dates - {day_number(row[0]) for row in rows}
        if missing:
            years = sorted({d // 10000 for d in missing})
            progress(
                DOWNLOAD, f"{symbol} 上游历史缺失 {len(missing)} 天 · 年份 {years}"
            )
        if skipped:
            progress(
                DOWNLOAD,
                f"跳过 {len(skipped)} 条高低点异常的指数日 K · {', '.join(skipped)}",
            )
        began = monotonic()
        submit(db, "stocks", [Quotes(bars, [])], authorize=authorize, factor_sets=[])
        metrics.update(
            rows=1,
            pages=1,
            committed=1,
            records=len(rows),
            skipped=len(skipped),
            bars=len(bars),
            write_ms=round((monotonic() - began) * 1000),
            message=f"{symbol} 已入库 · {len(bars):,} 条",
        )
    verify(metrics)


def sync_benchmarks(
    db, symbols, start, end, mode="incremental", *, tolerate_errors=False
):
    if mode not in ("incremental", "full") or set(symbols) - BENCHMARK_INDICES.keys():
        raise ValueError("宽基代码或同步模式无效")
    for symbol in symbols:
        try:
            stock = target_stock(db, symbol)
            if stock is None:
                raise ValueError(f"未注册宽基 {symbol}")
            first = max(day_number(start), stock.list_date)
            dates = open_dates(db, first, day_number(end))
            full = mode == "full"
            if not full:
                seen = {
                    d
                    for (d,) in db.execute(
                        "SELECT trade_date FROM bars_1d WHERE instrument_id=? AND is_final=1 AND adjust_flag=3",
                        (stock.instrument_id,),
                    )
                }
                dates -= seen
                # Some providers omit early history. Keep valid later dates and log holes.
                full = not seen or tolerate_errors
            if dates:
                extra = (
                    {"report_transfer": False, "attempts": 1} if tolerate_errors else {}
                )
                sync_index(
                    db,
                    iso(min(dates)),
                    iso(max(dates)),
                    symbol,
                    full=full,
                    **extra,
                )
        except Exception as exc:
            if not tolerate_errors:
                raise
            progress(DOWNLOAD, f"宽基 {symbol} 更新告警 · {exc}")


def refresh_benchmarks(db, end):
    # Repair internal holes too, without fetching decades before the local stock window.
    first = db.execute(
        """SELECT MIN(d.trade_date) FROM daily_imports d
        JOIN meta.status_imports USING(trade_date,run_id)
        WHERE d.fields_complete=1 AND d.trade_date<=?""",
        (day_number(end),),
    ).fetchone()[0]
    if first:
        sync_benchmarks(db, BENCHMARK_INDICES, iso(first), end, tolerate_errors=True)


def main(start, end, mode, strategy, workers, symbol=None):
    root = data_directory()
    workers = int(workers)
    if not 1 <= workers <= 8:
        raise ValueError("BaoStock 下载并发必须为 1 到 8")
    with store(root) as db:
        if symbol and all(s in BENCHMARK_INDICES for s in symbol.split(",")):
            sync_benchmarks(db, symbol.split(","), start, end, mode)
            progress(DIRECT_DONE, "宽基指数已同步")
            return
        days, _ = plan(db, day_number(start), day_number(end), mode == "full")
        if symbol:
            stock = target_stock(db, symbol)
            if not stock or not days:
                raise ValueError("未找到可同步的股票或交易日")
            by_stock(db, True, days, [stock], 1, single=True)
            progress(DIRECT_DONE, f"{symbol} 已同步")
            return
        stocks = universe(db)
        if strategy == "stock":
            by_stock(db, mode == "full", days, stocks, workers)
            refresh_benchmarks(db, end)
            progress(RECONCILED_DONE, "已完成全部交易日")
        else:
            metrics = stats(len(days))
            progress(DOWNLOAD, f"计划回补 {len(days)} 个交易日", transfer=metrics)
            for dt, rows in download(
                [DownloadJob(iso(day)) for day in days], workers, metrics
            ):
                metrics["message"] = publish(db, day_number(dt), rows, stocks, metrics)
            verify(metrics)
            refresh_benchmarks(db, end)
            progress(DIRECT_DONE, "已完成全部交易日")


if __name__ == "__main__":
    main(*sys.argv[1:])
