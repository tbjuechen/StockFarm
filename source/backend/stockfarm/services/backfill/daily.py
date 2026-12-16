"""Check the full market response before replacing any existing bars."""

import json
from collections.abc import Iterable, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from math import isfinite
from typing import NamedTuple

from stockfarm.providers.baostock import daily as wire
from stockfarm.services.market.benchmarks import BENCHMARK_INDICES, DEFAULT_INDEX_SYMBOL
from stockfarm.services.metadata.snapshot import A_SHARE, day_number, flag

INDEX_SYMBOL = DEFAULT_INDEX_SYMBOL
INDEX_CODES = frozenset(value[0] for value in BENCHMARK_INDICES.values())
INDEX_CODE = "sh.000001"


class StockSpec(NamedTuple):
    source_symbol: str
    instrument_id: int
    list_date: int
    delist_date: int | None


class DailyBar(NamedTuple):
    """SQLite binding order. Prices x 10,000, shares, fen and fractional turnover."""

    instrument_id: int
    trade_date: int
    open: int
    high: int
    low: int
    close: int
    prev_close: int | None
    volume: int
    amount: int
    turnover_rate: float | None
    adjust_flag: int
    trade_status: int | None
    is_st: int | None
    pct_chg: float | None
    pe_ttm: float | None
    pb_mrq: float | None
    ps_ttm: float | None
    pcf_ncf_ttm: float | None


class Status(NamedTuple):
    pk: int
    day: int
    trading: int
    st: int | None
    suspension: str | None


class Quotes(NamedTuple):
    bars: list[DailyBar]
    statuses: list[Status]


def optional_number(value: str) -> float | None:
    if not value:
        return None
    n = float(value)
    if not isfinite(n):
        raise ValueError("非有限数值")
    return n


def price(value: str) -> int:
    scaled = Decimal(value) * 10000
    units = int(scaled)
    if scaled != units:
        raise ValueError(f"价格精度超限 {value}")
    return units


def normalize(
    day: int, rows: Iterable[wire.RawRow], universe: Sequence[StockSpec]
) -> Quotes:
    ids = {code: pk for code, pk, _, _ in universe}
    expected = {
        code
        for code, _, start, end in universe
        if start <= day and (not end or day < end)
    }
    seen = set()
    bars = []
    statuses = []
    for row in rows:
        dt, code, adjust = row[wire.DATE], row[wire.CODE], row[wire.ADJUST]
        if not A_SHARE.fullmatch(code):
            continue
        if code not in ids:
            raise ValueError(f"未知证券 {code}，请更新证券资料")
        if code in seen or day_number(dt) != day or adjust != wire.UNADJUSTED:
            raise ValueError(f"{day} {code} 重复、日期错误或非原始行情")
        seen.add(code)
        append_quote(
            ids[code],
            day,
            row,
            bars,
            statuses,
        )
    missing = expected - seen
    if not seen or missing:
        raise ValueError(
            f"{day} 数据为空或缺少 {len(missing)} 只证券 {sorted(missing)[:3]}"
        )
    return Quotes(bars, statuses)


def append_quote(
    pk: int, day: int, row: wire.RawRow, bars: list[DailyBar], statuses: list[Status]
) -> None:
    is_trading = flag(row[wire.TRADING])
    if is_trading and not row[wire.VOLUME] and not row[wire.AMOUNT]:
        is_trading = 0
    raw = None
    if is_trading:
        bars.append(bar_values(pk, day, row))
    else:
        raw = json.dumps(
            dict(zip(wire.COLUMNS, row, strict=True)), separators=(",", ":")
        )
    statuses.append(
        Status(pk, day, is_trading, flag(row[wire.ST]) if row[wire.ST] else None, raw)
    )


def bar_values(pk: int, day: int, row: wire.RawRow) -> DailyBar:
    (
        _,
        _,
        o,
        h,
        l,
        c,
        prev,
        volume,
        amount,
        adjust,
        turn,
        trading,
        st,
        pct,
        pe,
        pb,
        ps,
        pcf,
    ) = row
    fen = int((Decimal(amount) * 100).to_integral_value(rounding=ROUND_HALF_UP))
    rate = float(Decimal(turn) / 100) if turn else None
    if rate is not None and (not isfinite(rate) or rate < 0):
        raise ValueError("换手率必须是有限非负数")
    return DailyBar(
        pk,
        day,
        price(o),
        price(h),
        price(l),
        price(c),
        price(prev) or None if prev else None,
        int(volume),
        fen,
        rate,
        int(adjust),
        flag(trading) if trading else None,
        flag(st) if st else None,
        optional_number(pct),
        optional_number(pe),
        optional_number(pb),
        optional_number(ps),
        optional_number(pcf),
    )


def normalize_stock(
    code: str,
    pk: int,
    rows: Iterable[wire.RawRow],
    dates: set[int],
    first: int,
    last: int,
    expected: int,
) -> Quotes:
    bars = []
    statuses = []
    seen = set()
    for row in rows:
        dt, key, adjust = row[wire.DATE], row[wire.CODE], row[wire.ADJUST]
        day = day_number(dt)
        if (
            key != code
            or adjust != wire.UNADJUSTED
            or day in seen
            or not first <= day <= last
        ):
            raise ValueError(f"{code} 代码、日期或复权标记异常")
        seen.add(day)
        if day in dates:
            append_quote(
                pk,
                day,
                row,
                bars,
                statuses,
            )
    if any(
        not (0 < bar.low <= bar.open <= bar.high and bar.low <= bar.close <= bar.high)
        or (bar.prev_close is not None and bar.prev_close <= 0)
        or bar.volume < 0
        or bar.amount < 0
        or (bar.turnover_rate is not None and bar.turnover_rate < 0)
        for bar in bars
    ):
        raise ValueError(f"{code} 量价数据异常")
    if len(statuses) != expected:
        raise ValueError(f"{code} 应有 {expected} 天，收到 {len(statuses)} 天")
    return Quotes(bars, statuses)


def normalize_index(
    pk: int,
    rows: Iterable[wire.RawRow],
    dates: set[int],
    *,
    code: str = INDEX_CODE,
    full: bool = False,
) -> tuple[list[DailyBar], list[str]]:
    """Reject incomplete responses, but isolate inconsistent historical OHLC rows."""
    seen = set()
    skipped = []
    bars = []
    invalid_amount = []
    for row in rows:
        dt, key = row[wire.DATE], row[wire.CODE]
        day = day_number(dt)
        if (
            key != code
            or row[wire.ADJUST] != wire.UNADJUSTED
            or day not in dates
            or day in seen
        ):
            raise ValueError(f"指数代码或日期异常 {code} {dt}")
        seen.add(day)
        try:
            bar = bar_values(pk, day, row)
        except (InvalidOperation, ValueError, OverflowError):
            invalid_amount.append(dt)
            continue
        if not (
            0 < bar.low <= bar.open <= bar.high and bar.low <= bar.close <= bar.high
        ):
            skipped.append(dt)
            continue
        bars.append(bar)
    if (
        not dates
        or not seen
        or not bars
        or max(seen) != max(dates)
        or (not full and seen != dates)
    ):
        raise ValueError(
            f"指数应有 {len(dates)} 天，收到 {len(seen)} 天，有效 {len(bars)} 天"
        )
    return bars, skipped + invalid_amount
