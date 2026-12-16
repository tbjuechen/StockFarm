"""Common execution filters for daily research panels."""

from enum import IntFlag
from typing import NamedTuple

import numpy as np

from stockfarm.services.factors import panel_cache
from stockfarm.services.factors.calculate import MISSING, OUTSIDE, SUSPENDED, VALID
from stockfarm.services.factors.identity import listings
from stockfarm.services.factors.market import Market, calendar
from stockfarm.services.market.rules import (
    infer_board,
    price_limit_percent,
    price_limits,
)
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import cursor
from stockfarm.storage.repositories.factors import slots as ensure_slots


class TradeFlag(IntFlag):
    OUTSIDE = 1 << 0
    SUSPENDED = 1 << 1
    NO_BAR = 1 << 2
    IS_ST = 1 << 3
    NEW_LISTING = 1 << 4
    LIMIT_UP_OPEN = 1 << 5
    LIMIT_DOWN_OPEN = 1 << 6
    LIMIT_UP_CLOSE = 1 << 7
    LIMIT_DOWN_CLOSE = 1 << 8
    ONE_WORD_UP = 1 << 9
    ONE_WORD_DOWN = 1 << 10
    UNLIMITED_PRICE = 1 << 11
    LOW_LIQUIDITY = 1 << 12


def _blocked(price_mode, strict_one_word, buy):
    if price_mode not in ("open", "close"):
        raise ValueError("price_mode 必须为 open 或 close")
    side = "UP" if buy else "DOWN"
    name = (
        f"ONE_WORD_{side}"
        if strict_one_word and price_mode == "open"
        else f"LIMIT_{side}_{price_mode.upper()}"
    )
    return TradeFlag.OUTSIDE | TradeFlag.SUSPENDED | TradeFlag.NO_BAR | TradeFlag[name]


def can_buy(
    flags,
    *,
    price_mode="open",
    exclude_st=True,
    exclude_new=True,
    strict_one_word=False,
    exclude_low_liq=False,
):
    blocked = _blocked(price_mode, strict_one_word, True)
    for enabled, flag in (
        (exclude_st, TradeFlag.IS_ST),
        (exclude_new, TradeFlag.NEW_LISTING),
        (exclude_low_liq, TradeFlag.LOW_LIQUIDITY),
    ):
        if enabled:
            blocked |= flag
    return (np.asarray(flags) & int(blocked)) == 0


def can_sell(flags, *, price_mode="open", strict_one_word=False):
    return (np.asarray(flags) & int(_blocked(price_mode, strict_one_word, False))) == 0


class TradeabilityPanel(NamedTuple):
    days: np.ndarray
    slots: dict[str, int]
    flags: np.ndarray
    limit_up: np.ndarray
    limit_down: np.ndarray
    listed_days: np.ndarray


def _compute_tradeability(
    days,
    slots,
    fields,
    mask,
    boards,
    listed_days,
    *,
    new_listing_days=60,
    min_amount=0.0,
):
    """Vectorized calculation with prices in yuan and amounts in yuan."""
    flags = np.zeros(mask.shape, dtype=np.uint16)
    valid = mask == VALID

    def mark(where, flag):
        flags[where] |= int(flag)

    mark(mask == OUTSIDE, TradeFlag.OUTSIDE)
    mark(mask == SUSPENDED, TradeFlag.SUSPENDED)
    mark(mask == MISSING, TradeFlag.NO_BAR)
    st = fields["is_st"] == 1
    mark(st, TradeFlag.IS_ST)
    mark((listed_days > 0) & (listed_days <= new_listing_days), TradeFlag.NEW_LISTING)
    up_pct, down_pct = price_limit_percent(
        boards, np.asarray(days)[:, None], st, listed_days
    )
    up, down = price_limits(fields["prev_close"], up_pct, down_pct)
    # A whole cent beyond the theoretical boundary identifies an exempt session.
    exempt = valid & (
        (up_pct == 0)
        | (np.rint(fields["high"] * 10000) >= np.rint(up * 10000) + 100)
        | (np.rint(fields["low"] * 10000) <= np.rint(down * 10000) - 100)
    )
    mark(exempt, TradeFlag.UNLIMITED_PRICE)
    up[~valid | exempt] = np.nan
    down[~valid | exempt] = np.nan
    for price, boundary, flag in (
        (fields["open"], up, TradeFlag.LIMIT_UP_OPEN),
        (fields["close"], up, TradeFlag.LIMIT_UP_CLOSE),
        (fields["open"], down, TradeFlag.LIMIT_DOWN_OPEN),
        (fields["close"], down, TradeFlag.LIMIT_DOWN_CLOSE),
    ):
        hit = (
            price >= boundary
            if flag in (TradeFlag.LIMIT_UP_OPEN, TradeFlag.LIMIT_UP_CLOSE)
            else price <= boundary
        )
        mark(valid & hit, flag)
    one_word = fields["high"] == fields["low"]
    mark(
        one_word & ((flags & int(TradeFlag.LIMIT_UP_OPEN)) != 0), TradeFlag.ONE_WORD_UP
    )
    mark(
        one_word & ((flags & int(TradeFlag.LIMIT_DOWN_OPEN)) != 0),
        TradeFlag.ONE_WORD_DOWN,
    )
    mark(valid & (fields["amount"] < min_amount), TradeFlag.LOW_LIQUIDITY)
    return TradeabilityPanel(
        np.asarray(days, dtype=np.int32), slots, flags, up, down, listed_days
    )


def compute_tradeability(
    days,
    slots,
    fields,
    mask,
    boards,
    listed_days,
    *,
    new_listing_days=60,
    min_amount=0.0,
):
    """Bound temporary allocations while retaining vectorized column operations."""
    if len(days) <= 8:
        return _compute_tradeability(
            days,
            slots,
            fields,
            mask,
            boards,
            listed_days,
            new_listing_days=new_listing_days,
            min_amount=min_amount,
        )
    flags = np.empty(mask.shape, dtype=np.uint16)
    up = np.empty(mask.shape)
    down = np.empty(mask.shape)
    for first in range(0, len(days), 8):
        part = slice(first, first + 8)
        result = _compute_tradeability(
            days[part],
            slots,
            {k: v[part] for k, v in fields.items()},
            mask[part],
            boards,
            listed_days[part],
            new_listing_days=new_listing_days,
            min_amount=min_amount,
        )
        flags[part], up[part], down[part] = (
            result.flags,
            result.limit_up,
            result.limit_down,
        )
    return TradeabilityPanel(
        np.asarray(days, dtype=np.int32), slots, flags, up, down, listed_days
    )


def build_tradeability(root, days, *, new_listing_days=60, min_amount=0.0, slots=None):
    days = list(days)
    if not days or np.any(np.diff(days) <= 0):
        raise ValueError("交易日必须非空且严格递增")
    if new_listing_days < 0 or not np.isfinite(min_amount) or min_amount < 0:
        raise ValueError("次新天数和最低成交额必须非负")
    names = ("open", "high", "low", "close", "prev_close", "is_st", "amount", "volume")
    with store(root) as db:
        db.execute("BEGIN")
        items = listings(db)
        if slots is None:
            with connection(root / "factors.db") as factors, factors:
                slots = ensure_slots(factors, {s.security for s in items})
        if (
            not slots
            or len(set(slots.values())) != len(slots)
            or min(slots.values()) < 0
            or not {s.security for s in items}.issubset(slots)
        ):
            raise ValueError("永久证券列映射不完整或无效")
        all_days = [
            d
            for (d,) in db.execute(
                "SELECT trade_date FROM meta.trading_calendar WHERE exchange='SH' AND is_open=1 ORDER BY trade_date"
            )
        ]
        if not set(days).issubset(all_days):
            raise ValueError("请求日期不在本地开放日历中")
        source = Market(db, all_days, names, slots=slots)
        full_days, status = calendar(db)
        fields = mask = None
        if status["ready"] and set(days).issubset(full_days):
            with panel_cache.preview_reader(
                root, cursor(db), full_days, source.width, names
            ) as cached:
                if cached is not None:
                    inputs, mask = cached.read(days)
                    fields = {name: value[0] for name, value in inputs.items()}
        if fields is None:
            fields, mask, _ = source.read_raw(days, allow_missing=True)
        shape = mask.shape
        boards = np.full(shape[1], "MAIN", dtype="U7")
        age = np.zeros(shape, dtype=np.int32)
        metadata = {
            pk: (board, code, exchange, first)
            for pk, board, code, exchange, first in db.execute(
                "SELECT id,board,code,exchange,list_date FROM meta.instruments WHERE asset_type='STOCK'"
            )
        }
        original_first = {}
        for item in items:
            original_first[item.security] = min(
                original_first.get(item.security, 99991231), metadata[item.pk][3]
            )
        positions = np.searchsorted(all_days, days)
        for item in items:
            board, code, exchange, first = metadata[item.pk]
            first = original_first[item.security]
            j = slots[item.security]
            active = (np.asarray(days) >= item.first) & (np.asarray(days) < item.stop)
            # Old listings predating the available calendar have mature status.
            k = (
                positions - np.searchsorted(all_days, first) + 1
                if first >= all_days[0]
                else np.full(len(days), 1000000)
            )
            age[active, j] = k[active]
            # Code changes retain the original security's listing age.
            boards[j] = board or infer_board(exchange, code)
        return compute_tradeability(
            days,
            slots,
            fields,
            mask,
            boards,
            age,
            new_listing_days=new_listing_days,
            min_amount=min_amount,
        )
