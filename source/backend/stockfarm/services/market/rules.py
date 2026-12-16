"""Historical mainland equity daily price limits."""

from typing import Literal

import numpy as np

Board = Literal["MAIN", "CHINEXT", "STAR"]

RULES_VERSION = 1


def infer_board(exchange: str, code: str) -> Board:
    if exchange == "SH" and code.startswith(("688", "689")):
        return "STAR"
    if exchange == "SZ" and code.startswith("30"):
        return "CHINEXT"
    if (exchange == "SH" and code.startswith("60")) or (
        exchange == "SZ" and code.startswith("00")
    ):
        return "MAIN"
    raise ValueError(f"无法识别板块 {exchange}.{code}")


def price_limit_percent(board, day, is_st, listed_days):
    """Return broadcast integer percentages, using zero for unlimited days."""
    board, day, k = np.asarray(board), np.asarray(day), np.asarray(listed_days)
    st = np.asarray(is_st, dtype=bool)
    modern = (board == "STAR") | ((board == "CHINEXT") & (day >= 20200824))
    unlimited = (
        (day < 19961216)
        | (modern & (k <= 5))
        | ((board == "MAIN") & (day >= 20230410) & (k <= 5))
        | ((k == 1) & (day < 20140101))
    )
    up = np.where(modern, 20, np.where(st & (day >= 19980422), 5, 10))
    ipo = (k == 1) & (day >= 20140101) & (day < 20230410) & ~modern
    down = np.where(ipo, 36, up)
    up = np.where(ipo, 44, up)
    return np.where(unlimited, 0, up), np.where(unlimited, 0, down)


def price_limits(prev_close, up_pct, down_pct):
    """Calculate prices in yuan using integer half-up rounding to cents."""
    p = np.asarray(prev_close, dtype=float)
    valid = np.isfinite(p) & (p > 0) & (np.asarray(up_pct) > 0)
    raw = np.rint(np.where(valid, p, 0) * 10000).astype(np.int64)
    up = ((raw * (100 + np.asarray(up_pct)) + 5000) // 10000) / 100
    down = ((raw * (100 - np.asarray(down_pct)) + 5000) // 10000) / 100
    return np.where(valid, up, np.nan), np.where(valid, down, np.nan)
