import pytest
from test_daily import ROWS, seed

from stockfarm.services.backfill.daily import normalize
from stockfarm.services.factors.calculate import SUSPENDED, UNVERIFIED
from stockfarm.services.factors.market import Market, calendar
from stockfarm.storage.repositories.bars.daily import save_day, store, universe


def populate(root):
    seed(root)
    with store(root) as db:
        assert not calendar(db)[1]["ready"]
        for date in ("2026-12-10", "2026-12-11"):
            day = int(date.replace("-", ""))
            rows = [(date, *r[1:]) for r in ROWS]
            save_day(
                db,
                day,
                "ok",
                *normalize(day, rows, universe(db)),
                lambda: None,
                factors=[(1, day, 1, 1.5, 1.5)] if day == 20261210 else [],
            )


def test_market(tmp_path):
    populate(tmp_path)
    with store(tmp_path) as db:
        days, state = calendar(db)
        assert state["ready"]
        pk = db.execute(
            "SELECT id FROM meta.instruments WHERE symbol='600000.SH'"
        ).fetchone()[0]
        db.execute("UPDATE adjustment_factors SET instrument_id=?", (pk,))
        reader = Market(db, days, {"close", "amount", "adj_close", "volume"})
        for day in days:
            data, mask = reader.read([day])
            i = reader.slots["600000.SH"]
            assert mask[0, reader.slots["000001.SZ"]] == SUSPENDED
            assert data["close"][0][0, i] == 10
            assert data["adj_close"][0][0, i] == 15
            assert data["volume"][0][0, i] == 120
            assert data["amount"][0][0, i] == 1234.57
        db.execute("UPDATE bars_1d SET factors_checked=0 WHERE trade_date=20261210")
        assert (
            Market(db, days, {"adj_close"}, "600000.SH").read(days[-1:])[0][
                "adj_close"
            ][1][0, 0]
            == UNVERIFIED
        )
        db.execute("DELETE FROM bars_1d WHERE trade_date=20261210")
        with pytest.raises(ValueError, match="缺少"):
            reader.read(days)
        db.execute("DELETE FROM meta.status_imports WHERE trade_date=20261210")
        assert calendar(db)[1]["gaps"] == [20261210]


def test_unchecked_suspension_before_window(tmp_path):
    populate(tmp_path)
    with store(tmp_path) as db:
        days, _ = calendar(db)
        pk = db.execute(
            "SELECT id FROM meta.instruments WHERE symbol='600000.SH'"
        ).fetchone()[0]
        db.execute(
            "DELETE FROM bars_1d WHERE instrument_id=? AND trade_date=?", (pk, days[0])
        )
        db.execute(
            "UPDATE meta.instrument_status SET is_trading=0 WHERE instrument_id=? AND trade_date=?",
            (pk, days[0]),
        )
        for window in (days, days[-1:]):
            source = Market(db, days, {"adj_close"}, "600000.SH")
            inputs, _ = source.read(window)
            assert inputs["adj_close"][1][-1, 0] == UNVERIFIED


def test_daily_metrics(tmp_path):
    from stockfarm.services.factors.calculate import MISSING
    from stockfarm.services.factors.formula import FIELDS

    populate(tmp_path)
    with store(tmp_path) as db:
        days, _ = calendar(db)
        db.execute(
            "UPDATE bars_1d SET prev_close=90000, pct_chg=2, pb_mrq=3, pe_ttm=NULL"
        )
        db.execute("""INSERT INTO qlib_daily(instrument_id,trade_date,factor_base,pb,pe_ttm,total_mv)
                      SELECT instrument_id,trade_date,20261210,4,11,123456 FROM bars_1d WHERE trade_date=20261210""")
        reader = Market(db, days, FIELDS, "600000.SH")
        data, _ = reader.read(days)
        for key, value in {
            "prev_close": 9,
            "pct_chg": 0.02,
            "pb": 3,
            "pe_ttm": 11,
            "total_mv": 123456,
        }.items():
            assert data[key][0][0, 0] == value
        assert data["total_mv"][1][1, 0] == MISSING


def test_unfinalized_history_does_not_invalidate_adjusted_tail(tmp_path):
    populate(tmp_path)
    with store(tmp_path) as db:
        days, _ = calendar(db)
        db.execute(
            "UPDATE bars_1d SET is_final=0,factors_checked=0 WHERE trade_date=?",
            (days[0],),
        )
        source = Market(db, days, {"adj_close"}, "600000.SH")
        inputs, _ = source.read(days[-1:])
        assert inputs["adj_close"][0][0, 0] == 15
        assert inputs["adj_close"][1][0, 0] == 0
