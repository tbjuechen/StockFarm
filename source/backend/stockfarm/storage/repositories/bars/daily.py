"""Daily OHLCV and matching status checkpoints across the two WAL databases."""

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from time import time_ns
from typing import NamedTuple, TypedDict

from stockfarm.services.backfill.daily import (
    DailyBar,
    Quotes,
    Status,
    StockSpec,
)
from stockfarm.services.backfill.factors import AdjustmentFactor, FactorSet
from stockfarm.services.backfill.qlib import factor_events
from stockfarm.services.market.benchmarks import BENCHMARK_INDICES
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.changes import changed


@contextmanager
def store(root: Path) -> Iterator[sqlite3.Connection]:
    with connection(root / "daily.db") as db:
        db.execute("ATTACH DATABASE ? AS meta", (str(root / "metadata.db"),))
        yield db


def ensure_indices(root: Path) -> None:
    """Register the curated indices without changing existing instrument IDs."""
    with connection(root / "metadata.db") as db, db:
        db.execute(
            "INSERT OR IGNORE INTO data_sources(code,name) VALUES ('baostock','BaoStock')"
        )
        for symbol, (source, name, first) in BENCHMARK_INDICES.items():
            code, exchange = symbol.split(".")
            db.execute(
                """INSERT INTO instruments
                (symbol,code,exchange,name,asset_type,list_date,status,updated_at)
                SELECT ?,?,?,?,'INDEX',?,'LISTED',? WHERE NOT EXISTS (SELECT 1 FROM instruments WHERE symbol=?)""",
                (symbol, code, exchange, name, first, time_ns() // 1_000_000, symbol),
            )
            db.execute(
                """INSERT OR IGNORE INTO instrument_mappings
                (instrument_id,source,source_symbol)
                SELECT id,'baostock',? FROM instruments WHERE symbol=? AND asset_type='INDEX'""",
                (source, symbol),
            )


ensure_index = ensure_indices


class PlanSummary(TypedDict):
    trading_days: int
    pending: int
    completed: int
    bars: int
    suspended: int


class DailyPlan(NamedTuple):
    days: list[int]
    summary: PlanSummary


def trading_bounds(
    db: sqlite3.Connection, cutoff: int, stock: StockSpec | None = None
) -> tuple[int | None, int | None]:
    """The listing day is inclusive and the delisting day exclusive."""
    first = stock.list_date if stock else 0
    delisted = stock.delist_date if stock else None
    return db.execute(
        """
        SELECT MIN(trade_date), MAX(trade_date)
        FROM meta.trading_calendar
        WHERE exchange = 'SH' AND is_open = 1 AND trade_date BETWEEN ? AND ?
          AND (? IS NULL OR trade_date < ?)
        """,
        (first, cutoff, delisted, delisted),
    ).fetchone()


def open_dates(db: sqlite3.Connection, start: int, end: int) -> set[int]:
    return {
        day
        for (day,) in db.execute(
            """
            SELECT trade_date FROM meta.trading_calendar
            WHERE exchange = 'SH' AND is_open = 1 AND trade_date BETWEEN ? AND ?
            """,
            (start, end),
        )
    }


def previous_status(db: sqlite3.Connection, instrument_id: int) -> dict[int, int]:
    return dict(
        db.execute(
            """
            SELECT trade_date, is_trading FROM meta.instrument_status
            WHERE instrument_id = ?
            """,
            (instrument_id,),
        )
    )


def plan(db: sqlite3.Connection, start: int, end: int, full: bool = False) -> DailyPlan:
    if not db.execute(
        "SELECT 1 FROM meta.instrument_mappings WHERE source = 'baostock' LIMIT 1"
    ).fetchone():
        raise ValueError("请先同步证券资料")
    # Two attached WAL files may survive a crash at different commits.
    cursor = db.execute(
        """
        SELECT c.trade_date, c.is_open, d.bar_count, d.suspended, s.run_id AS matched_run
        FROM meta.trading_calendar AS c
        LEFT JOIN daily_imports AS d ON d.trade_date = c.trade_date
        LEFT JOIN meta.status_imports AS s
          ON s.trade_date = c.trade_date AND s.run_id = d.run_id AND d.fields_complete = 1
        WHERE c.exchange = 'SH' AND c.trade_date BETWEEN ? AND ?
        ORDER BY c.trade_date DESC
        """,
        (start, end),
    )
    cursor.row_factory = sqlite3.Row
    rows = cursor.fetchall()
    if not rows or rows[0]["trade_date"] != end or rows[-1]["trade_date"] != start:
        raise ValueError("日期超出本地交易日历，请先同步元数据")
    days = []
    summary = PlanSummary(trading_days=0, pending=0, completed=0, bars=0, suspended=0)
    for row in rows:
        if row["is_open"]:
            summary["trading_days"] += 1
            if full or not row["matched_run"]:
                days.append(row["trade_date"])
        if row["matched_run"]:
            summary["completed"] += 1
            summary["bars"] += row["bar_count"]
            summary["suspended"] += row["suspended"]
    summary["pending"] = len(days)
    return DailyPlan(days, summary)


_STOCKS = """
    SELECT m.source_symbol, i.id AS instrument_id, i.list_date, i.delist_date
    FROM meta.instrument_mappings AS m
    JOIN meta.instruments AS i ON i.id = m.instrument_id
    WHERE m.source = 'baostock' AND i.asset_type = 'STOCK'
"""


def universe(db: sqlite3.Connection) -> list[StockSpec]:
    return [StockSpec(*row) for row in db.execute(_STOCKS)]


def target_stock(db: sqlite3.Connection, symbol: str) -> StockSpec | None:
    row = db.execute(
        """SELECT m.source_symbol,i.id,i.list_date,i.delist_date
        FROM meta.instruments i JOIN meta.instrument_mappings m ON m.instrument_id=i.id
        WHERE i.asset_type='INDEX' AND i.symbol=? AND m.source='baostock'""",
        (symbol,),
    ).fetchone()
    if row is None:
        row = db.execute(_STOCKS + " AND i.symbol = ?", (symbol,)).fetchone()
    return StockSpec(*row) if row else None


class Checkpoint(NamedTuple):
    day: int
    bars: int
    suspended: int


def write_checkpoints(
    db: sqlite3.Connection, entries: Sequence[Checkpoint], run_id: str, stamp: int
) -> None:
    """Write both halves in the caller's transaction, before its commit authorization."""
    if entries:
        first = min(row.day for row in entries)
        last = max(row.day for row in entries)
        changed(db, "coverage", first, last)
        changed(db, "coverage", first, last, meta=True)
    db.executemany(
        """
        INSERT OR REPLACE INTO daily_imports
            (trade_date, run_id, bar_count, suspended, updated_at, fields_complete)
        VALUES (?, ?, ?, ?, ?, 1)
        """,
        ((r.day, run_id, r.bars, r.suspended, stamp) for r in entries),
    )
    db.executemany(
        """
        INSERT OR REPLACE INTO meta.status_imports (trade_date, run_id)
        VALUES (?, ?)
        """,
        ((r.day, run_id) for r in entries),
    )


def write_factors(
    db: sqlite3.Connection, factors: Iterable[AdjustmentFactor], stamp: int
) -> None:
    db.executemany(
        """
        INSERT INTO adjustment_factors
            (instrument_id, ex_date, fore_adjust_factor, back_adjust_factor, adjust_factor, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        ((*row, stamp) for row in factors),
    )


def save_day(
    db: sqlite3.Connection,
    day: int,
    run_id: str,
    bars: list[DailyBar],
    statuses: list[Status],
    authorize: Callable[[], None],
    *,
    factors: list[AdjustmentFactor],
) -> None:
    stamp = time_ns() // 1_000_000
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """
            DELETE FROM bars_1d
            WHERE trade_date = ? AND source IN ('baostock', 'tdx')
              AND instrument_id NOT IN (SELECT id FROM meta.instruments WHERE asset_type = 'INDEX')
            """,
            (day,),
        )
        db.execute("DELETE FROM daily_suspensions WHERE trade_date = ?", (day,))
        db.execute("DELETE FROM adjustment_factors WHERE ex_date = ?", (day,))
        write_factors(db, factors, stamp)
        write_quotes(db, bars, statuses, stamp)
        changed(db, "daily", day, day)
        changed(db, "status", day, day, meta=True)
        entry = Checkpoint(day, len(bars), len(statuses) - len(bars))
        write_checkpoints(db, [entry], run_id, stamp)
        authorize()


def write_quotes(
    db: sqlite3.Connection,
    bars: Iterable[DailyBar],
    statuses: Iterable[Status],
    stamp: int,
) -> None:
    timestamps = (stamp, stamp)
    db.executemany(
        """
        INSERT INTO bars_1d
            (instrument_id, trade_date, open, high, low, close, prev_close, volume, amount, turnover_rate,
             adjust_flag, trade_status, is_st, pct_chg, pe_ttm, pb_mrq, ps_ttm, pcf_ncf_ttm,
             factors_checked, is_final, source, available_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 'baostock', ?, ?)
        ON CONFLICT (instrument_id, trade_date) DO UPDATE SET
            open = excluded.open, high = excluded.high, low = excluded.low, close = excluded.close,
            prev_close = excluded.prev_close, volume = excluded.volume, amount = excluded.amount,
            factors_checked = 1, adjust_flag = excluded.adjust_flag,
            trade_status = excluded.trade_status, is_st = excluded.is_st,
            pct_chg = excluded.pct_chg, pe_ttm = excluded.pe_ttm, pb_mrq = excluded.pb_mrq,
            ps_ttm = excluded.ps_ttm, pcf_ncf_ttm = excluded.pcf_ncf_ttm,
            turnover_rate = excluded.turnover_rate, is_final = 1, source = excluded.source,
            available_at = excluded.available_at, updated_at = excluded.updated_at
        """,
        (bar + timestamps for bar in bars),
    )
    if not isinstance(statuses, list):
        statuses = list(statuses)
    db.executemany(
        """
        INSERT OR REPLACE INTO daily_suspensions
            (instrument_id, trade_date, source_row, updated_at, factors_checked)
        VALUES (?, ?, ?, ?, 1)
        """,
        ((s.pk, s.day, s.suspension, stamp) for s in statuses if not s.trading),
    )
    db.executemany(
        """
        INSERT INTO meta.instrument_status(instrument_id, trade_date, is_trading, is_st)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (instrument_id, trade_date) DO UPDATE SET
            is_trading = excluded.is_trading, is_st = excluded.is_st
        """,
        ((s.pk, s.day, s.trading, s.st) for s in statuses),
    )


def save_batch(
    db: sqlite3.Connection,
    batch: Sequence[Quotes],
    authorize: Callable[[], None],
    invalidate: Sequence[int] | set[int] = (),
    *,
    factor_sets: Sequence[FactorSet],
    selected: set[int] | None = None,
) -> None:
    """Publish a bounded group of validated stocks, including suspension corrections."""
    from itertools import chain

    stamp = time_ns() // 1_000_000
    with db:
        db.execute("BEGIN IMMEDIATE")
        if factor_sets:
            # Match the small batch in one indexed query. Keep completed dates inside sparse gaps.
            ranges = [(pk, first, last) for pk, first, last, _ in factor_sets]
            placeholders = ", ".join(["(?, ?, ?)"] * len(ranges))
            existing = db.execute(
                f"""
                WITH ranges(id, first_day, last_day) AS (VALUES {placeholders})
                SELECT f.instrument_id, f.ex_date
                FROM ranges AS r JOIN adjustment_factors AS f
                  ON f.instrument_id = r.id AND f.ex_date BETWEEN r.first_day AND r.last_day
                """,
                tuple(chain.from_iterable(ranges)),
            ).fetchall()
            db.executemany(
                "DELETE FROM adjustment_factors WHERE instrument_id = ? AND ex_date = ?",
                (
                    (pk, day)
                    for pk, day in existing
                    if selected is None or day in selected
                ),
            )
            write_factors(
                db, chain.from_iterable(rows for _, _, _, rows in factor_sets), stamp
            )
        dates = {s.day for _, statuses in batch for s in statuses} | set(invalidate)
        for _, start, end, _ in factor_sets:
            dates.update((start, end))
        if dates:
            changed(db, "daily", min(dates), max(dates))
            changed(db, "status", min(dates), max(dates), meta=True)
        if invalidate:
            db.executemany(
                "DELETE FROM daily_imports WHERE trade_date = ?",
                ((d,) for d in invalidate),
            )
            db.executemany(
                "DELETE FROM meta.status_imports WHERE trade_date = ?",
                ((d,) for d in invalidate),
            )
        db.executemany(
            "DELETE FROM bars_1d WHERE instrument_id = ? AND trade_date = ? AND source IN ('baostock', 'tdx')",
            ((s.pk, s.day) for _, statuses in batch for s in statuses if not s.trading),
        )
        db.executemany(
            "DELETE FROM daily_suspensions WHERE instrument_id = ? AND trade_date = ?",
            ((s.pk, s.day) for _, statuses in batch for s in statuses if s.trading),
        )
        write_quotes(
            db,
            chain.from_iterable(bars for bars, _ in batch),
            chain.from_iterable(statuses for _, statuses in batch),
            stamp,
        )
        authorize()


def chart_data(root: Path, symbol: str) -> dict | None:
    """Return final unadjusted prices in yuan, volume in shares, turnover in yuan."""

    with store(root) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        stock = db.execute(
            """
            SELECT id, symbol, name, exchange, status, asset_type, list_date FROM meta.instruments
            WHERE asset_type IN ('STOCK', 'INDEX') AND symbol = ?
            """,
            (symbol,),
        ).fetchone()
        if not stock:
            return None
        bars = db.execute(
            """
            SELECT b.trade_date, b.open / 10000.0 AS open, b.high / 10000.0 AS high,
                   b.low / 10000.0 AS low, b.close / 10000.0 AS close,
                   b.prev_close / 10000.0 AS prev_close, b.volume, b.amount / 100.0 AS turnover,
                   COALESCE(b.turnover_rate, q.turnover_rate) AS turnover_rate,
                   b.adjust_flag, b.trade_status, b.is_st, b.pct_chg,
                   COALESCE(b.pe_ttm, q.pe_ttm) AS pe_ttm,
                   COALESCE(b.pb_mrq, q.pb) AS pb_mrq,
                   COALESCE(b.ps_ttm, q.ps_ttm) AS ps_ttm, b.pcf_ncf_ttm,
                   b.factors_checked, q.total_mv, q.circ_mv, q.factor AS qlib_factor, q.factor_base
            FROM bars_1d AS b
            LEFT JOIN qlib_daily AS q USING (instrument_id, trade_date)
            WHERE b.instrument_id = ? AND b.is_final = 1
            ORDER BY b.trade_date
            """,
            (stock["id"],),
        )
        factors = db.execute(
            """
            SELECT ex_date, fore_adjust_factor, back_adjust_factor, adjust_factor, updated_at
            FROM adjustment_factors WHERE instrument_id = ? ORDER BY ex_date
            """,
            (stock["id"],),
        )
        history = [dict(row) for row in bars]
        ready = False
        if stock["asset_type"] == "STOCK" and history and stock["list_date"]:
            # A price gap may hide an ex-date. Include confirmed suspensions in coverage.
            start, end = stock["list_date"], history[-1]["trade_date"]
            first, missing = db.execute(
                """
                SELECT MIN(c.trade_date),
                SUM(CASE WHEN b.factors_checked = 1 OR s.factors_checked = 1 THEN 0 ELSE 1 END)
                FROM meta.trading_calendar c
                LEFT JOIN bars_1d b ON b.instrument_id = ? AND b.trade_date = c.trade_date AND b.is_final = 1
                LEFT JOIN daily_suspensions s ON s.instrument_id = ? AND s.trade_date = c.trade_date
                WHERE c.exchange = 'SH' AND c.is_open = 1 AND c.trade_date BETWEEN ? AND ?
                """,
                (stock["id"], stock["id"], start, end),
            ).fetchone()
            ready = first == start and missing == 0
        source = "baostock" if ready else None
        events = [dict(row) for row in factors]
        if not ready and stock["asset_type"] == "STOCK":
            alternative = factor_events(history)
            if alternative is not None:
                events, source, ready = alternative, "qlib", True
        for bar in history:
            del bar["qlib_factor"], bar["factor_base"]
        return {
            **dict(stock),
            "factor_source": source,
            "adjustment_ready": ready,
            "bars": history,
            "factors": events,
        }


def search_stocks(root: Path, query: str) -> list[dict[str, str]]:
    with connection(root / "metadata.db") as db:
        return [
            {"symbol": symbol, "name": name}
            for symbol, name in db.execute(
                """
                SELECT symbol, name FROM instruments WHERE asset_type IN ('STOCK', 'INDEX')
                AND (INSTR(symbol, :q)>0 OR INSTR(name, :q)>0 OR INSTR(exchange||code, :q)>0)
                ORDER BY (code = :q OR name = :q OR symbol = :q) DESC, (status = 'LISTED') DESC,
                         (INSTR(code, :q) = 1) DESC, symbol LIMIT 12
                """,
                {"q": query.strip().upper()},
            )
        ]
