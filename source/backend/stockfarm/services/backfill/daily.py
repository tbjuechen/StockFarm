"""Check the full market response before replacing any existing bars."""

import json
from decimal import ROUND_HALF_UP, Decimal
from math import isfinite
from typing import NamedTuple

from stockfarm.services.metadata.snapshot import A_SHARE, day_number, flag

INDEX_SYMBOL = "000001.SH"
INDEX_CODE = "sh.000001"
FIELDS = (
    "date code open high low close preclose volume amount adjustflag turn "
    "tradestatus isST pctChg peTTM pbMRQ psTTM pcfNcfTTM"
)


class Status(NamedTuple):
    pk: int
    day: int
    trading: int
    st: int | None
    suspension: str | None


def optional_number(value):
    if not value:
        return None
    n = float(value)
    if not isfinite(n):
        raise ValueError("非有限数值")
    return n


def price(value):
    scaled = Decimal(value) * 10000
    if scaled != int(scaled):
        raise ValueError(f"价格精度超限 {value}")
    return int(scaled)


def normalize(day, rows, universe):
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
        dt, code, adjust = row[0], row[1], row[9]
        if not A_SHARE.fullmatch(code):
            continue
        if code not in ids:
            raise ValueError(f"未知证券 {code}，请更新证券资料")
        if code in seen or day_number(dt) != day or adjust != "3":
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
    return bars, statuses


def append_quote(pk, day, row, bars, statuses):
    is_trading = flag(row[11])
    if is_trading and not row[7] and not row[8]:
        is_trading = 0
    raw = None
    if is_trading:
        bars.append(bar_values(pk, day, row))
    else:
        raw = json.dumps(
            dict(zip(FIELDS.split(), row, strict=True)), separators=(",", ":")
        )
    statuses.append(
        Status(pk, day, is_trading, flag(row[12]) if row[12] else None, raw)
    )


def bar_values(pk, day, row):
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
    return (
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
        *(optional_number(v) for v in (pct, pe, pb, ps, pcf)),
    )


def normalize_stock(code, pk, rows, dates, first, last, expected):
    bars = []
    statuses = []
    seen = set()
    for row in rows:
        dt, key, adjust = row[0], row[1], row[9]
        day = day_number(dt)
        if key != code or adjust != "3" or day in seen or not first <= day <= last:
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
        not (0 < l <= o <= h and l <= c <= h)
        or (prev is not None and prev <= 0)
        or vol < 0
        or fen < 0
        or (rate is not None and rate < 0)
        for _, _, o, h, l, c, prev, vol, fen, rate, *_ in bars
    ):
        raise ValueError(f"{code} 量价数据异常")
    if len(statuses) != expected:
        raise ValueError(f"{code} 应有 {expected} 天，收到 {len(statuses)} 天")
    return bars, statuses


def normalize_index(pk, rows, dates):
    """Reject incomplete responses, but isolate inconsistent historical OHLC rows."""
    seen = set()
    skipped = []
    bars = []
    for row in rows:
        dt, code = row[:2]
        day = day_number(dt)
        if code != INDEX_CODE or row[9] != "3" or day not in dates or day in seen:
            raise ValueError(f"指数代码或日期异常 {code} {dt}")
        seen.add(day)
        bar = bar_values(pk, day, row)
        opening, high, low, close = bar[2:6]
        if not (0 < low <= opening <= high and low <= close <= high):
            skipped.append(dt)
            continue
        bars.append(bar)
    if seen != dates or not bars:
        raise ValueError(
            f"指数应有 {len(dates)} 天，收到 {len(seen)} 天，有效 {len(bars)} 天"
        )
    return bars, skipped
