import pytest
from test_daily import ROWS, seed
from test_metadata import sample

from stockfarm.services.backfill.daily import normalize
from stockfarm.services.metadata.snapshot import normalize as snapshot
from stockfarm.storage.repositories.bars.daily import save_day, store, universe
from stockfarm.storage.repositories.changes import changes_since, cursor
from stockfarm.storage.repositories.instruments.metadata import publish


def test_changes_follow_commit(tmp_path):
    seed(tmp_path)
    with store(tmp_path) as db:
        initial = cursor(db)
        publish(tmp_path / "metadata.db", snapshot(*sample()))
        assert changes_since(db, initial) == []
        rows = normalize(20261211, ROWS, universe(db))

        def stop():
            raise RuntimeError("cancel")

        with pytest.raises(RuntimeError, match="cancel"):
            save_day(db, 20261211, "stop", *rows, stop, factors=[])
        assert cursor(db) == initial
        save_day(db, 20261211, "ok", *rows, lambda: None, factors=[])
        assert {r[0] for r in changes_since(db, initial)} == {
            "status",
            "daily",
            "coverage",
        }
        with db:
            db.execute("DELETE FROM change_log")
        assert changes_since(db, initial) is None
