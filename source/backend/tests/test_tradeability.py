import numpy as np
import pytest
from test_factor_market import populate

from stockfarm.services.factors import panel_cache
from stockfarm.services.factors.calculate import VALID
from stockfarm.services.factors.market import calendar
from stockfarm.services.market.tradeability import TradeFlag as F
from stockfarm.services.market.tradeability import (
    build_tradeability,
    can_buy,
    can_sell,
    compute_tradeability,
)
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import cursor


def test_panel_boundaries():
    fields = {
        k: np.full((1, 7), v)
        for k, v in {
            "open": 11.0,
            "high": 11.0,
            "low": 11.0,
            "close": 11.0,
            "prev_close": 10.0,
            "is_st": 0.0,
            "amount": 100.0,
            "volume": 10.0,
        }.items()
    }
    fields["open"][0, 1] = fields["high"][0, 1] = fields["low"][0, 1] = fields["close"][
        0, 1
    ] = 9
    fields["low"][0, 2] = 10
    fields["low"][0, 3] = 8
    fields["prev_close"][0, 4] = np.nan
    fields["amount"][0, 5] = 0
    fields["is_st"][0, 6] = 1
    panel = compute_tradeability(
        [20261211],
        {},
        fields,
        np.full((1, 7), VALID),
        np.full(7, "MAIN"),
        np.full((1, 7), 100),
        min_amount=1,
    )
    flags = panel.flags[0]
    assert flags[0] & F.ONE_WORD_UP
    assert flags[1] & F.ONE_WORD_DOWN
    assert flags[2] & F.LIMIT_UP_OPEN and not flags[2] & F.ONE_WORD_UP
    assert flags[3] & F.UNLIMITED_PRICE and np.isnan(panel.limit_up[0, 3])
    assert np.isnan(panel.limit_up[0, 4])
    assert flags[5] & F.LOW_LIQUIDITY
    assert flags[6] & F.IS_ST
    assert not can_buy(flags)[0] and not can_sell(flags)[1]
    assert can_buy(flags, strict_one_word=True)[2]
    assert not can_buy(flags, price_mode="close")[2]
    assert not can_buy(flags, price_mode="close", strict_one_word=True)[2]
    assert not can_sell(flags, price_mode="close")[1]
    with pytest.raises(ValueError):
        can_buy(flags, price_mode="bad")


def test_build_and_missing(tmp_path):
    populate(tmp_path)
    panel = build_tradeability(tmp_path, [20261210, 20261211])
    assert panel.flags.dtype == np.uint16
    j = panel.slots["600000.SH"]
    assert panel.flags[0, panel.slots["000001.SZ"]] & F.SUSPENDED
    assert panel.listed_days[0, j] > 60
    with connection(tmp_path / "metadata.db") as db:
        assert (
            db.execute(
                "SELECT board FROM instruments WHERE symbol='600000.SH'"
            ).fetchone()[0]
            == "MAIN"
        )
    with store(tmp_path) as db, db:
        db.execute("DELETE FROM bars_1d WHERE trade_date=20261210")
    missing = build_tradeability(tmp_path, [20261210])
    assert missing.flags[0, j] & F.NO_BAR
    assert not can_sell(missing.flags)[0, j]
    with pytest.raises(ValueError):
        build_tradeability(tmp_path, [20261212])
    with pytest.raises(ValueError):
        build_tradeability(tmp_path, [20261211], slots={"600000.SH": 0})


def test_cache_matches_direct(tmp_path):
    populate(tmp_path)
    direct = build_tradeability(tmp_path, [20261210, 20261211])
    names = ("open", "high", "low", "close", "prev_close", "is_st", "amount", "volume")
    with store(tmp_path) as db:
        days, _ = calendar(db)
        panel_cache.sync(tmp_path, db, days, cursor(db), direct.slots, names)
    cached = build_tradeability(tmp_path, [20261210, 20261211])
    np.testing.assert_array_equal(direct.flags, cached.flags)
    np.testing.assert_allclose(direct.limit_up, cached.limit_up)


def test_code_change_and_new_listing(tmp_path):
    populate(tmp_path)
    with store(tmp_path) as db, db:
        db.execute(
            "UPDATE meta.instruments SET list_date=20261211 WHERE symbol='600000.SH'"
        )
    panel = build_tradeability(tmp_path, [20261210, 20261211])
    j = panel.slots["600000.SH"]
    assert panel.flags[0, j] & F.OUTSIDE
    assert panel.flags[1, j] & F.NEW_LISTING
    assert panel.flags[1, j] & F.UNLIMITED_PRICE
    assert panel.listed_days[:, j].tolist() == [0, 1]


def test_identity_columns_preserve_listing_age(tmp_path):
    from stockfarm.storage.backends.sqlite import initialize_databases

    initialize_databases(tmp_path)
    with store(tmp_path) as db, db:
        db.executemany(
            "INSERT INTO meta.trading_calendar(exchange,trade_date,is_open) VALUES('SH',?,1)",
            [(20181225,), (20181226,), (20181227,)],
        )
        db.executemany(
            """INSERT INTO meta.instruments(symbol,code,exchange,name,asset_type,list_date,status,updated_at)
            VALUES(?,?,'SZ','换码','STOCK',?,'LISTED',0)""",
            [("000022.SZ", "000022", 19900101), ("001872.SZ", "001872", 20181226)],
        )
    panel = build_tradeability(tmp_path, [20181225, 20181226], slots={"001872.SZ": 3})
    assert panel.flags.shape == (2, 4)
    assert panel.listed_days[:, 3].tolist() == [1000000, 1000000]
    assert np.all(panel.flags[:, 3] & F.NO_BAR)
    assert not np.any(panel.flags[:, 3] & F.NEW_LISTING)


def test_large_panel_performance():
    from time import perf_counter

    shape = (2500, 5500)
    fields = {
        k: np.broadcast_to(v, shape)
        for k, v in {
            "open": 10.0,
            "high": 10.0,
            "low": 10.0,
            "close": 10.0,
            "prev_close": 10.0,
            "is_st": 0.0,
            "amount": 100.0,
            "volume": 10.0,
        }.items()
    }
    mask = np.zeros(shape, dtype=np.uint8)
    age = np.full(shape, 100, dtype=np.int32)
    began = perf_counter()
    panel = compute_tradeability(
        np.full(2500, 20261211), {}, fields, mask, np.full(5500, "MAIN"), age
    )
    elapsed = perf_counter() - began
    assert panel.flags.shape == shape
    assert elapsed < 0.5, f"{elapsed:.3f}s exceeds the 500 ms budget"


def test_listing_on_calendar_start(tmp_path):
    populate(tmp_path)
    with store(tmp_path) as db, db:
        first = db.execute(
            "SELECT min(trade_date) FROM meta.trading_calendar WHERE exchange='SH' AND is_open=1"
        ).fetchone()[0]
        db.execute(
            "UPDATE meta.instruments SET list_date=? WHERE symbol='600000.SH'", (first,)
        )
    panel = build_tradeability(tmp_path, [first])
    assert panel.listed_days[0, panel.slots["600000.SH"]] == 1
