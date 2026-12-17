import sqlite3
from pathlib import Path

import pytest

from stockfarm.storage.backends import sqlite as storage


def test_initialize_and_repeat(tmp_path):
    paths = storage.initialize_databases(tmp_path)
    assert {p.name for p in paths} == {
        "metadata.db",
        "factors.db",
        "system.db",
        "user.db",
        "daily.db",
        "financial.db",
        "intraday.db",
        "backtests.db",
    }
    for path in paths:
        with storage.connection(path) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (storage.VERSION,)
            assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    with storage.connection(tmp_path / "user.db") as db, db:
        db.execute("INSERT INTO watchlist_groups(name, created_at) VALUES ('A', 1)")
        db.execute(
            "INSERT INTO watchlist_items(group_id, instrument_id, added_at) VALUES (1, 2, 3)"
        )
    storage.initialize_databases(tmp_path)
    with storage.connection(tmp_path / "user.db") as db:
        assert db.execute("SELECT instrument_id FROM watchlist_items").fetchall() == [
            (2,)
        ]
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(
                "INSERT INTO watchlist_items(group_id, instrument_id, added_at) VALUES (9, 2, 3)"
            )


def test_directory_precedence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("STOCKFARM_DATA_DIR", raising=False)
    root = Path(__file__).resolve().parents[3]
    assert storage.data_directory() == root / "data"
    monkeypatch.setenv("STOCKFARM_DATA_DIR", "custom")
    assert storage.data_directory() == root / "custom"
    assert storage.data_directory(tmp_path) == tmp_path.resolve()


def test_daily_constraints(tmp_path):
    storage.initialize_databases(tmp_path)
    with storage.connection(tmp_path / "daily.db") as db:
        sql = """INSERT INTO bars_1d
            (instrument_id, trade_date, open, high, low, close, volume,
             is_final, source, available_at, updated_at)
            VALUES (1, ?, 10, 12, 9, ?, 100, 1, 'test', 1, 1)"""
        db.execute(sql, (20261210, 11))
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute(sql, (20261210, 12))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            db.execute(sql, (20261211, 15))


@pytest.mark.parametrize("version", [0, 99])
def test_protect_unknown_schema(tmp_path, version):
    path = tmp_path / "metadata.db"
    with storage.connection(path) as db:
        db.execute("CREATE TABLE existing (value INTEGER)")
        db.execute(f"PRAGMA user_version = {version}")
    with pytest.raises(RuntimeError):
        storage.initialize_databases(tmp_path)
    with storage.connection(path) as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [
            ("existing",)
        ]
        assert db.execute("PRAGMA user_version").fetchone() == (version,)


def test_failed_migration_rolls_back_and_can_retry(tmp_path, monkeypatch):
    scripts = tmp_path / "001"
    scripts.mkdir()
    (scripts / "metadata.sql").write_text(
        "CREATE TABLE partial (id INTEGER);\nINVALID;"
    )
    with monkeypatch.context() as patch:
        patch.setattr(storage, "MIGRATIONS", tmp_path)
        with pytest.raises(sqlite3.OperationalError):
            storage.initialize_databases(tmp_path)
    with storage.connection(tmp_path / "metadata.db") as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == []
        assert db.execute("PRAGMA user_version").fetchone() == (0,)
    storage.initialize_databases(tmp_path)


def test_upgrade_existing_daily_rows(tmp_path, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(storage, "VERSION", 3)
        patch.setitem(storage.TABLES, "user", {"watchlist_groups", "watchlist_items"})
        patch.setitem(storage.TABLES, "daily", {"bars_1d", "daily_imports"})
        storage.initialize_databases(tmp_path)
    with storage.connection(tmp_path / "daily.db") as db, db:
        db.execute("""INSERT INTO bars_1d
            (instrument_id,trade_date,open,high,low,close,volume,is_final,source,available_at,updated_at)
            VALUES (1,20261210,10,12,9,11,100,1,'baostock',1,1)""")
        db.execute("INSERT INTO daily_imports VALUES(20261210,'old',1,0,1)")
    storage.initialize_databases(tmp_path)
    storage.initialize_databases(tmp_path)
    with storage.connection(tmp_path / "daily.db") as db:
        assert db.execute(
            "SELECT close,adjust_flag,pe_ttm FROM bars_1d"
        ).fetchone() == (11, None, None)
        assert db.execute("SELECT fields_complete FROM daily_imports").fetchone() == (
            0,
        )


def test_v5_upgrade_preserves_prices(tmp_path):
    path = tmp_path / "daily.db"
    with storage.connection(path) as db, db:
        for version in range(1, 6):
            storage._apply(db, storage.MIGRATIONS / f"{version:03d}" / "daily.sql")
        db.execute("PRAGMA user_version = 5")
        db.execute("""INSERT INTO bars_1d
            (instrument_id, trade_date, open, high, low, close, volume,
             is_final, source, available_at, updated_at)
            VALUES (1, 20261210, 10, 12, 9, 11, 100, 1, 'tdx', 1, 1)""")
    storage.initialize_databases(tmp_path)
    with storage.connection(path) as db:
        assert db.execute("SELECT close,source FROM bars_1d").fetchone() == (11, "tdx")
        assert db.execute("SELECT COUNT(*) FROM qlib_daily").fetchone() == (0,)
