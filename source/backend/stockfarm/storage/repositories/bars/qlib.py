"""Bounded Qlib imports independent of market-wide daily checkpoints."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable
from sqlite3 import Connection
from time import time_ns

from stockfarm.services.backfill.qlib import rows

from ..changes import changed
from .archive import Equity


def import_group(
    db: Connection,
    cache: Connection,
    group: list[str],
    stocks: dict[str, Equity],
    days: list[int],
    first: int,
    last: int,
    baseline: str,
    tag: str,
    full: bool,
    authorize: Callable[[], None],
) -> tuple[int, int, int]:
    marks = ", ".join("?" for _ in group)
    prior = {
        pk: (base, low, high)
        for pk, base, low, high in db.execute(
            f"SELECT instrument_id, baseline, first_date, last_date FROM qlib_imports WHERE instrument_id IN ({marks})",
            tuple(stocks[s].instrument_id for s in group),
        )
    }
    windows = {}
    skipped = 0
    for symbol in group:
        stock = stocks[symbol]
        start = bisect_left(days, max(first, stock.list_date))
        stop = bisect_right(days, last)
        if stock.delist_date:
            stop = min(stop, bisect_left(days, stock.delist_date))
        low = start
        old = prior.get(stock.instrument_id)
        if not full and old and old[0] == baseline:
            _, begin, end = old
            previous_stop = bisect_right(days, end)
            if start < stop and begin <= days[start] and start <= previous_stop:
                low = bisect_left(days, begin)
                start = previous_stop
        if start >= stop:
            skipped += 1
            continue
        windows[symbol] = (stock.instrument_id, low, start, stop)
    if not windows:
        return 0, 0, skipped
    features = defaultdict(dict)
    for symbol, field, data in cache.execute(
        f"SELECT symbol,field,data FROM series WHERE symbol IN ({marks})", group
    ):
        features[symbol][field] = data
    totals = [0, 0]
    factor_base = int(baseline.replace("-", ""))

    def records():
        for symbol, (pk, _, start, stop) in windows.items():
            for record in rows(pk, days, start, stop, features[symbol]):
                _, _, factor, *basic = record
                totals[0] += int(factor is not None)
                totals[1] += int(any(x is not None for x in basic))
                yield (*record, factor_base)

    stamp = time_ns() // 1_000_000
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.executemany(
            "DELETE FROM qlib_daily WHERE instrument_id = ? AND trade_date BETWEEN ? AND ?",
            (
                (pk, days[start], days[stop - 1])
                for pk, _, start, stop in windows.values()
            ),
        )
        db.executemany(
            """
            INSERT INTO qlib_daily
                (instrument_id, trade_date, factor, turnover_rate, turnover_rate_f,
                 volume_ratio, pe, pe_ttm, pb, ps, ps_ttm, dv_ratio, dv_ttm,
                 total_share, float_share, free_share, total_mv, circ_mv, factor_base)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            records(),
        )
        db.executemany(
            """
            INSERT OR REPLACE INTO qlib_imports
                (instrument_id, baseline, release_tag, first_date, last_date, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """,
            (
                (pk, baseline, tag, days[low], days[stop - 1], stamp)
                for pk, low, _, stop in windows.values()
            ),
        )
        changed(
            db,
            "qlib",
            min(days[w[2]] for w in windows.values()),
            max(days[w[3] - 1] for w in windows.values()),
        )
        authorize()
    return *totals, skipped
