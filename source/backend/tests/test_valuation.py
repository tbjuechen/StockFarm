"""Tests for daily circ_mv/total_mv fallback estimation panel."""

import numpy as np
import pytest

from stockfarm.services.market.valuation import (
    SRC_CARRY,
    SRC_NONE,
    SRC_QLIB,
    SRC_TURNOVER,
    build_market_cap_panel,
)
from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories.bars.daily import store


def _seed(tmp_path):
    initialize_databases(tmp_path)
    with store(tmp_path) as db, db:
        db.executemany(
            """INSERT INTO meta.instruments
            (symbol, exchange, code, name, asset_type, status, list_date, updated_at)
            VALUES (?, ?, ?, ?, 'STOCK', 'LISTED', 20200101, 1)""",
            [
                ("600000.SH", "SH", "600000", "浦发银行"),
                ("000001.SZ", "SZ", "000001", "平安银行"),
            ],
        )
        ids = dict(db.execute("SELECT symbol, id FROM meta.instruments"))
        # Day 1 (20261209): Qlib present for 600000.SH; absent for 000001.SZ
        # Day 2 (20261210): Qlib absent; 600000.SH small turnover jitter (<1% drift -> smooth carry), 000001.SZ pure BaoStock
        # Day 3 (20261211): Qlib absent; 600000.SH float shares jump 20% (unlock -> switch to turnover implied)
        bars = [
            # (pk, day, close*10000, volume, turnover_rate)
            (ids["600000.SH"], 20261209, 100000, 1_000_000, 0.01),
            (ids["600000.SH"], 20261210, 110000, 1_003_000, 0.01),  # +0.3% jitter
            (ids["600000.SH"], 20261211, 120000, 1_200_000, 0.01),  # +20% unlock
            (ids["000001.SZ"], 20261209, 200000, 500_000, 0.01),  # implied 50M shares
            (ids["000001.SZ"], 20261210, 210000, 0, None),  # zero turnover -> carry
            (ids["000001.SZ"], 20261211, 220000, 500_000, 0.01),
        ]
        db.executemany(
            """INSERT INTO bars_1d
            (instrument_id, trade_date, open, high, low, close, volume, amount,
             turnover_rate, adjust_flag, trade_status, is_st, factors_checked,
             is_final, source, available_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, 3, 1, 0, 1, 1, 'baostock', 1, 1)""",
            [(pk, d, c, c, c, c, vol, rate) for pk, d, c, vol, rate in bars],
        )
        # Qlib only on 20261209 for 600000.SH: float_share=100M, total_share=150M
        db.execute(
            """INSERT INTO qlib_daily
            (instrument_id, trade_date, float_share, total_share, circ_mv, total_mv, factor_base)
            VALUES (?, 20261209, 100000000, 150000000, 1000000000, 1500000000, 20261209)""",
            (ids["600000.SH"],),
        )
    return ids


def test_market_cap_fallback_and_smoothing(tmp_path):
    _seed(tmp_path)
    panel = build_market_cap_panel(tmp_path, [20261209, 20261210, 20261211])
    c_600 = panel.slots["600000.SH"]
    c_000 = panel.slots["000001.SZ"]

    # 600000.SH Day 1: exact Qlib
    assert panel.circ_source[0, c_600] == SRC_QLIB
    assert panel.total_source[0, c_600] == SRC_QLIB
    assert panel.circ_mv[0, c_600] == pytest.approx(1_000_000_000.0)
    assert panel.total_mv[0, c_600] == pytest.approx(1_500_000_000.0)

    # 600000.SH Day 2: jitter < 1% stays smoothly anchored to Qlib float_share; total_mv carries total_share
    assert panel.circ_source[1, c_600] == SRC_CARRY
    assert panel.circ_mv[1, c_600] == pytest.approx(11.0 * 100_000_000)
    assert panel.total_source[1, c_600] == SRC_CARRY
    assert panel.total_mv[1, c_600] == pytest.approx(11.0 * 150_000_000)

    # 600000.SH Day 3: +20% unlock detected from turnover_rate -> updates float_share
    assert panel.circ_source[2, c_600] == SRC_TURNOVER
    assert panel.circ_mv[2, c_600] == pytest.approx(12.0 * 120_000_000)
    assert panel.total_mv[2, c_600] == pytest.approx(12.0 * 150_000_000)

    # 000001.SZ: no Qlib ever -> circ_mv derived from BaoStock turnover and carried when turnover missing; total_mv NaN
    assert panel.circ_source[0, c_000] == SRC_TURNOVER
    assert panel.circ_mv[0, c_000] == pytest.approx(20.0 * 50_000_000)
    assert panel.circ_source[1, c_000] == SRC_CARRY
    assert panel.circ_mv[1, c_000] == pytest.approx(21.0 * 50_000_000)
    assert panel.total_source[0, c_000] == SRC_NONE
    assert np.isnan(panel.total_mv[0, c_000])


def test_market_cap_panel_carries_prior_qlib_before_window(tmp_path):
    _seed(tmp_path)
    # Request only [20261210, 20261211]; must still pick up 20261209 Qlib shares!
    panel = build_market_cap_panel(tmp_path, [20261210, 20261211])
    c_600 = panel.slots["600000.SH"]
    assert panel.circ_source[0, c_600] == SRC_CARRY
    assert panel.total_source[0, c_600] == SRC_CARRY
    assert panel.total_mv[0, c_600] == pytest.approx(11.0 * 150_000_000)


def test_partial_share_disclosures_on_skipped_dates(tmp_path):
    ids = _seed(tmp_path)
    with store(tmp_path) as db, db:
        db.execute(
            """INSERT INTO qlib_daily
            (instrument_id, trade_date, float_share, factor_base)
            VALUES (?, 20261210, 119900000, 20261209)""",
            (ids["600000.SH"],),
        )
    for dates in ([20261211], [20261209, 20261211]):
        panel = build_market_cap_panel(tmp_path, dates)
        col = panel.slots["600000.SH"]
        assert panel.circ_mv[-1, col] == 12 * 119_900_000
        assert panel.total_mv[-1, col] == 12 * 150_000_000


def test_share_warmup_for_single_day_picks(tmp_path):
    _seed(tmp_path)
    full = build_market_cap_panel(tmp_path, [20261209, 20261210])
    fast = build_market_cap_panel(tmp_path, [20261210], history_start=20261209)
    np.testing.assert_equal(fast.circ_mv[0], full.circ_mv[-1])
    np.testing.assert_equal(fast.total_mv[0], full.total_mv[-1])
