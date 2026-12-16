"""Common execution filters for daily research panels."""

from enum import IntFlag

import numpy as np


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
        f"ONE_WORD_{side}" if strict_one_word else f"LIMIT_{side}_{price_mode.upper()}"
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
