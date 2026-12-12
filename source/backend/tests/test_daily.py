import pytest
from test_metadata import sample
from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories.instruments.metadata import publish
from stockfarm.services.metadata.snapshot import normalize as snapshot
from stockfarm.storage.repositories.bars.daily import store, plan, save_day, universe
from stockfarm.services.backfill.daily import normalize

ROWS = [
    (
        "2026-12-11",
        code,
        "10.1234",
        "11",
        "9",
        "10",
        "9",
        "120",
        "1234.567",
        "3",
        "1.5",
        trading,
        "1",
    )
    for code, trading in [("sh.600000", "1"), ("sz.000001", "0")]
]


def seed(root):
    initialize_databases(root)
    publish(root / "metadata.db", snapshot(*sample()))


def test_resume(tmp_path):
    seed(tmp_path)
    day = 20261211

    def abort():
        raise RuntimeError("cancel")

    with store(tmp_path) as db:
        assert plan(db, 20261210, 20261212)[0] == [day, 20261210]
        data = normalize(day, ROWS, universe(db))
        for rows in ([], ROWS[:1], ROWS * 2):
            with pytest.raises(ValueError):
                normalize(day, rows, universe(db))
        with pytest.raises(RuntimeError):
            save_day(db, day, "a", *data, abort)
        assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (0,)
        save_day(db, day, "a", *data, lambda: None)
        with pytest.raises(RuntimeError):
            save_day(db, day, "b", *data, abort)
    with store(tmp_path) as db:
        assert db.execute(
            "SELECT open,volume,amount,turnover_rate FROM bars_1d"
        ).fetchall() == [(101234, 120, 123457, 0.015)]
        assert db.execute(
            "SELECT sum(is_st) FROM meta.instrument_status"
        ).fetchone() == (2,)
        assert plan(db, 20261210, 20261212)[0] == [20261210]
        assert plan(db, day, day, True)[0] == [day]
        db.execute("DELETE FROM meta.status_imports")
        assert plan(db, day, day)[0] == [day]
