"""Plan stock downloads and reconcile committed rows with the trading calendar."""

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field
from itertools import accumulate
from time import time_ns


@dataclass
class Coverage:
    expected: dict[int, int]
    traded: Counter = field(default_factory=Counter)
    suspended: Counter = field(default_factory=Counter)

    def record(self, rows):
        for day, trading in rows:
            (self.traded if trading else self.suspended)[day] += 1

    def finish(self, db, run_id, authorize):
        complete = [
            d
            for d, n in self.expected.items()
            if n and self.traded[d] + self.suspended[d] == n
        ]
        stamp = time_ns() // 1_000_000
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany(
                "INSERT OR REPLACE INTO daily_imports (trade_date,run_id,bar_count,suspended,updated_at,fields_complete) VALUES(?,?,?,?,?,1)",
                (
                    (d, run_id, self.traded[d], self.suspended[d], stamp)
                    for d in complete
                ),
            )
            db.executemany(
                "INSERT OR REPLACE INTO meta.status_imports VALUES(?,?)",
                ((d, run_id) for d in complete),
            )
            authorize()
        return len(complete)


def stock_plan(db, days, stocks, full):
    dates = sorted(days)
    selected = set(dates)
    changes = [0] * (len(days) + 1)
    coverage = Coverage({})
    jobs = []
    specs = {}
    for code, pk, start, end in stocks:
        left = bisect_left(dates, start)
        right = bisect_left(dates, end) if end else len(dates)
        if left >= right:
            continue
        changes[left] += 1
        changes[right] -= 1
        first, last = dates[left], dates[right - 1]
        specs[code] = (pk, first, last, right - left)
        if not full:
            rows = [
                (d, flag)
                for d, flag in db.execute(
                    """
                SELECT s.trade_date,s.is_trading FROM meta.instrument_status s
                LEFT JOIN bars_1d b ON b.instrument_id=s.instrument_id AND b.trade_date=s.trade_date
                WHERE s.instrument_id=? AND s.trade_date BETWEEN ? AND ?
                AND ((s.is_trading=0 AND b.instrument_id IS NULL AND EXISTS (SELECT 1 FROM daily_suspensions ds WHERE ds.instrument_id=s.instrument_id AND ds.trade_date=s.trade_date AND ds.factors_checked=1))
                  OR (s.is_trading=1 AND b.is_final=1 AND b.source='baostock' AND b.adjust_flag=3 AND b.factors_checked=1))
                """,
                    (pk, first, last),
                )
                if d in selected
            ]
            if len(rows) == right - left:
                coverage.record(rows)
                continue
        jobs.append((code, first, last))
    coverage.expected = dict(zip(dates, accumulate(changes[:-1]), strict=True))
    return jobs, specs, coverage
