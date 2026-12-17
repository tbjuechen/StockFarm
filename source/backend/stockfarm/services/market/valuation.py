"""Daily market-cap panel with BaoStock turnover fallback and share carry-forward."""

from pathlib import Path
from typing import NamedTuple

import numpy as np

from stockfarm.services.factors.identity import listings
from stockfarm.storage.repositories.bars.daily import store

SRC_NONE = np.uint8(0)
SRC_QLIB = np.uint8(1)
SRC_TURNOVER = np.uint8(2)
SRC_CARRY = np.uint8(3)

SHARE_DRIFT_THRESHOLD = 0.01


class MarketCapPanel(NamedTuple):
    days: np.ndarray
    slots: dict[str, int]
    circ_mv: np.ndarray
    total_mv: np.ndarray
    circ_source: np.ndarray
    total_source: np.ndarray


def build_market_cap_panel(
    root: Path,
    days,
    *,
    slots: dict[str, int] | None = None,
) -> MarketCapPanel:
    """Build (T, N) circ_mv and total_mv panels in yuan without mutating raw tables.

    Priority:
    - circ_mv: exact qlib_daily.circ_mv -> smoothed BaoStock close * (volume / turnover_rate)
      -> carried-forward float_share * close.
    - total_mv: exact qlib_daily.total_mv -> carried-forward qlib_daily.total_share * close.
    """
    days_arr = np.asarray(days, dtype=np.int32)
    if days_arr.ndim != 1 or (len(days_arr) > 1 and np.any(np.diff(days_arr) <= 0)):
        raise ValueError("交易日必须严格递增")

    with store(root) as db:
        items = listings(db)
        if slots is None:
            resolved_slots = {
                key: idx for idx, key in enumerate(sorted({s.security for s in items}))
            }
        else:
            resolved_slots = dict(slots)
        width = max(resolved_slots.values(), default=-1) + 1
        shape = (len(days_arr), width)
        circ_mv = np.full(shape, np.nan, dtype=np.float64)
        total_mv = np.full(shape, np.nan, dtype=np.float64)
        circ_src = np.full(shape, SRC_NONE, dtype=np.uint8)
        total_src = np.full(shape, SRC_NONE, dtype=np.uint8)
        if not len(days_arr) or not width:
            return MarketCapPanel(
                days_arr, resolved_slots, circ_mv, total_mv, circ_src, total_src
            )

        pk_to_slot = {
            s.pk: resolved_slots[s.security]
            for s in items
            if s.security in resolved_slots
        }
        first_day = int(days_arr[0])
        last_day = int(days_arr[-1])
        day_pos = {int(d): i for i, d in enumerate(days_arr)}

        # Seed latest known shares strictly prior to `first_day` for carry-forward.
        last_float = np.full(width, np.nan, dtype=np.float64)
        last_total = np.full(width, np.nan, dtype=np.float64)
        # The two fields may have different last publication dates.
        for pk, col in pk_to_slot.items():
            f_share, t_share = db.execute(
                """SELECT
                    (SELECT float_share FROM qlib_daily
                     WHERE instrument_id = ? AND trade_date < ? AND float_share > 0
                     ORDER BY trade_date DESC LIMIT 1),
                    (SELECT total_share FROM qlib_daily
                     WHERE instrument_id = ? AND trade_date < ? AND total_share > 0
                     ORDER BY trade_date DESC LIMIT 1)""",
                (pk, first_day, pk, first_day),
            ).fetchone()
            if f_share and f_share > 0:
                last_float[col] = float(f_share)
            if t_share and t_share > 0:
                last_total[col] = float(t_share)

        rows = db.execute(
            """SELECT b.trade_date, b.instrument_id, b.close, b.volume, b.turnover_rate,
                      q.circ_mv, q.total_mv, q.float_share, q.total_share
            FROM bars_1d b
            LEFT JOIN qlib_daily q
              ON q.instrument_id = b.instrument_id AND q.trade_date = b.trade_date
            WHERE b.is_final = 1 AND b.adjust_flag = 3
              AND b.trade_date BETWEEN ? AND ?
            ORDER BY b.trade_date, b.instrument_id""",
            (first_day, last_day),
        )
        for (
            trade_date,
            pk,
            close_raw,
            volume,
            turnover_rate,
            q_circ_mv,
            q_total_mv,
            q_float_share,
            q_total_share,
        ) in rows:
            ti = day_pos.get(trade_date)
            col = pk_to_slot.get(pk)
            if col is None:
                continue
            close = close_raw / 10000.0 if close_raw and close_raw > 0 else np.nan

            # Update known share anchors from exact Qlib data when available.
            if q_float_share and q_float_share > 0:
                last_float[col] = float(q_float_share)
            if q_total_share and q_total_share > 0:
                last_total[col] = float(q_total_share)

            # Sparse output dates still need intervening share disclosures.
            if ti is None:
                continue

            # 1. Circulation market cap
            if q_circ_mv is not None and q_circ_mv > 0:
                circ_mv[ti, col] = float(q_circ_mv)
                circ_src[ti, col] = SRC_QLIB
                if (
                    not np.isfinite(last_float[col])
                    and np.isfinite(close)
                    and close > 0
                ):
                    last_float[col] = float(q_circ_mv) / close
            elif np.isfinite(close) and close > 0:
                implied = (
                    float(volume) / float(turnover_rate)
                    if volume and volume > 0 and turnover_rate and turnover_rate > 0
                    else np.nan
                )
                prior = last_float[col]
                if np.isfinite(implied):
                    if (
                        not np.isfinite(prior)
                        or abs(implied - prior) / prior > SHARE_DRIFT_THRESHOLD
                    ):
                        effective = implied
                        last_float[col] = implied
                        circ_src[ti, col] = SRC_TURNOVER
                    else:
                        effective = prior
                        circ_src[ti, col] = SRC_CARRY
                    circ_mv[ti, col] = close * effective
                elif np.isfinite(prior):
                    circ_mv[ti, col] = close * prior
                    circ_src[ti, col] = SRC_CARRY

            # 2. Total market cap
            if q_total_mv is not None and q_total_mv > 0:
                total_mv[ti, col] = float(q_total_mv)
                total_src[ti, col] = SRC_QLIB
                if (
                    not np.isfinite(last_total[col])
                    and np.isfinite(close)
                    and close > 0
                ):
                    last_total[col] = float(q_total_mv) / close
            elif np.isfinite(close) and close > 0 and np.isfinite(last_total[col]):
                total_mv[ti, col] = close * last_total[col]
                total_src[ti, col] = SRC_CARRY

    return MarketCapPanel(
        days_arr, resolved_slots, circ_mv, total_mv, circ_src, total_src
    )
