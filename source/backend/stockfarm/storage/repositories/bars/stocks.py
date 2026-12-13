"""Plan stock downloads and reconcile committed rows with the trading calendar."""

from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import accumulate, groupby
from sqlite3 import Connection
from time import time_ns
from typing import NamedTuple

from stockfarm.services.backfill.daily import StockSpec

from .daily import Checkpoint, write_checkpoints


@dataclass(slots=True)
class Coverage:
    expected: dict[int, int]
    traded: Counter[int] = field(default_factory=Counter)
    suspended: Counter[int] = field(default_factory=Counter)

    def record(self, rows: Iterable[tuple[int, int]]) -> None:
        for day, trading in rows:
            (self.traded if trading else self.suspended)[day] += 1

    def finish(self, db: Connection, run_id: str, authorize: Callable[[], None]) -> int:
        complete = [
            Checkpoint(day, self.traded[day], self.suspended[day])
            for day, n in self.expected.items()
            if n and self.traded[day] + self.suspended[day] == n
        ]
        stamp = time_ns() // 1_000_000
        with db:
            db.execute("BEGIN IMMEDIATE")
            write_checkpoints(db, complete, run_id, stamp)
            authorize()
        return len(complete)


class BackfillSpec(NamedTuple):
    instrument_id: int
    first: int
    last: int
    expected: int


class StockRange(NamedTuple):
    code: str
    first: int
    last: int


class StockPlan(NamedTuple):
    jobs: list[StockRange]
    specs: dict[str, BackfillSpec]
    coverage: Coverage


def _reusable(
    db: Connection, specs: dict[str, BackfillSpec], dates: list[int], coverage: Coverage
) -> set[int]:
    """Stream one stock at a time, with bounded IN lists instead of one SELECT per stock."""
    selected = set(dates)
    by_id = {spec.instrument_id: spec for spec in specs.values()}
    ids = list(by_id)
    reused = set()
    for offset in range(0, len(ids), 256):
        chunk = ids[offset : offset + 256]
        placeholders = ", ".join("?" for _ in chunk)
        result = db.execute(
            f"""
            SELECT s.instrument_id, s.trade_date, s.is_trading
            FROM meta.instrument_status AS s
            LEFT JOIN bars_1d AS b
              ON b.instrument_id = s.instrument_id AND b.trade_date = s.trade_date
            WHERE s.instrument_id IN ({placeholders}) AND s.trade_date BETWEEN ? AND ?
              AND (
                (s.is_trading = 0 AND b.instrument_id IS NULL AND EXISTS (
                    SELECT 1 FROM daily_suspensions AS ds
                    WHERE ds.instrument_id = s.instrument_id AND ds.trade_date = s.trade_date
                      AND ds.factors_checked = 1
                ))
                OR (s.is_trading = 1 AND b.is_final = 1 AND b.source = 'baostock'
                    AND b.adjust_flag = 3 AND b.factors_checked = 1)
              )
            ORDER BY s.instrument_id, s.trade_date
            """,
            (*chunk, dates[0], dates[-1]),
        )
        for pk, group in groupby(result, lambda row: row[0]):
            spec = by_id[pk]
            rows = [
                (day, flag)
                for _, day, flag in group
                if spec.first <= day <= spec.last and day in selected
            ]
            if len(rows) == spec.expected:
                coverage.record(rows)
                reused.add(pk)
    return reused


def stock_plan(
    db: Connection, days: list[int], stocks: Sequence[StockSpec], full: bool
) -> StockPlan:
    dates = sorted(days)
    changes = [0] * (len(days) + 1)
    specs = {}
    for code, pk, start, end in stocks:
        left = bisect_left(dates, start)
        right = bisect_left(dates, end) if end else len(dates)
        if left >= right:
            continue
        changes[left] += 1
        changes[right] -= 1
        specs[code] = BackfillSpec(pk, dates[left], dates[right - 1], right - left)
    coverage = Coverage(dict(zip(dates, accumulate(changes[:-1]), strict=True)))
    reused = set() if full else _reusable(db, specs, dates, coverage)
    jobs = [
        StockRange(code, s.first, s.last)
        for code, s in specs.items()
        if s.instrument_id not in reused
    ]
    return StockPlan(jobs, specs, coverage)
