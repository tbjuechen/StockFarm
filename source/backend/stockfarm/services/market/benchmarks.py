"""Shared benchmark registry and strictly aligned price series."""

from typing import NamedTuple

import numpy as np

DEFAULT_INDEX_SYMBOL = "000001.SH"
BENCHMARK_INDICES = {
    "000001.SH": ("sh.000001", "上证指数", 19901219),
    "000300.SH": ("sh.000300", "沪深300", 20050104),
    "000905.SH": ("sh.000905", "中证500", 20050104),
    "000852.SH": ("sh.000852", "中证1000", 20050104),
    "000016.SH": ("sh.000016", "上证50", 20040102),
    "399001.SZ": ("sz.399001", "深证成指", 19910403),
    "399006.SZ": ("sz.399006", "创业板指", 20100601),
}


class BenchmarkCoverageError(ValueError):
    def __init__(self, missing_days):
        self.missing_days = missing_days
        super().__init__(f"基准缺少交易日 {missing_days}")


class BenchmarkSeries(NamedTuple):
    symbol: str
    days: np.ndarray
    open: np.ndarray
    close: np.ndarray
    ret_close: np.ndarray
    ret_open: np.ndarray
    missing_days: list[int]


def load_benchmark(db, symbol, days, *, strict=True):
    if symbol not in BENCHMARK_INDICES:
        raise ValueError("未知宽基指数")
    days = np.asarray(days, dtype=np.int32)
    if days.ndim != 1 or np.any(np.diff(days) <= 0):
        raise ValueError("交易日必须严格递增")
    calendar = [
        d
        for (d,) in db.execute(
            "SELECT trade_date FROM meta.trading_calendar WHERE exchange='SH' AND is_open=1 ORDER BY trade_date"
        )
    ]
    previous_days = dict(zip(calendar[1:], calendar[:-1]))
    first = previous_days.get(int(days[0]), int(days[0])) if len(days) else 0
    last = int(days[-1]) if len(days) else 0
    rows = db.execute(
        """SELECT b.trade_date,b.open/10000.0,b.close/10000.0
        FROM bars_1d b JOIN meta.instruments i ON i.id=b.instrument_id
        WHERE i.symbol=? AND b.is_final=1 AND b.adjust_flag=3
          AND b.trade_date BETWEEN ? AND ? ORDER BY b.trade_date""",
        (symbol, first, last),
    ).fetchall()
    values = {d: (o, c) for d, o, c in rows}
    missing = [int(d) for d in days if d not in values]
    if strict and missing:
        raise BenchmarkCoverageError(missing)
    prices = np.array(
        [values.get(d, (np.nan, np.nan)) for d in days], dtype=float
    ).reshape(-1, 2)
    returns = np.full(prices.shape, np.nan)
    for j, day in enumerate(days):
        previous = previous_days.get(int(day))
        prior = values.get(previous)
        if prior is not None:
            np.divide(prices[j], prior, out=returns[j], where=np.asarray(prior) > 0)
            returns[j] -= 1
    return BenchmarkSeries(
        symbol, days, prices[:, 0], prices[:, 1], returns[:, 1], returns[:, 0], missing
    )


def list_benchmarks(root, *, coverage_days=None):
    from stockfarm.services.factors.market import calendar
    from stockfarm.storage.repositories.bars.daily import store

    with store(root) as db:
        stock_days, status = calendar(db)
        through = status["complete_through"]
        required = {d for d in stock_days if through is not None and d <= through}
        dates = [
            d
            for (d,) in db.execute(
                "SELECT trade_date FROM meta.trading_calendar WHERE exchange='SH' AND is_open=1 ORDER BY trade_date"
            )
        ]
        result = []
        for symbol, (_, name, _) in BENCHMARK_INDICES.items():
            seen = {
                d
                for (d,) in db.execute(
                    """SELECT b.trade_date FROM bars_1d b
                JOIN meta.instruments i ON i.id=b.instrument_id WHERE i.symbol=? AND b.is_final=1 AND b.adjust_flag=3""",
                    (symbol,),
                )
            }
            first, last = (min(seen), max(seen)) if seen else (None, None)
            expected = [d for d in dates if first is not None and first <= d <= last]
            missing = [d for d in expected if d not in seen]
            continuous = next(
                (d for d in expected if not missing or d > missing[-1]), None
            )
            window = required if coverage_days is None else coverage_days
            relevant = {d for d in window if d >= BENCHMARK_INDICES[symbol][2]}
            gaps = relevant - seen
            result.append(
                {
                    "symbol": symbol,
                    "coverage_missing": len(gaps),
                    "coverage_through": max(relevant)
                    if relevant and not gaps
                    else None,
                    "name": name,
                    "exchange": symbol[-2:],
                    "first_date": first,
                    "last_date": last,
                    "continuous_from": continuous,
                    "bar_count": len(seen),
                    "missing_count": len(missing),
                    "aligned_through": through
                    if through in seen and required <= seen
                    else None,
                }
            )
        return result
