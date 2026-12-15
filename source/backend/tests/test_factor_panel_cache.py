"""Tests for the derived monthly columnar market panel cache."""

import sqlite3

import pytest
from test_factor_engine import start

from benchmarks.pipeline import add, sample
from stockfarm.services.factors import panel_cache
from stockfarm.services.factors.engine import preview, publish, warm_cache
from stockfarm.services.factors.results import collect, values
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import changed


def test_panel_cache_incremental_sync_and_corrupt_recovery(tmp_path):
    days = sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        f1 = reg.register(db, "m1", "动量1", "RET(adj_close, 5)", {})
        f2 = reg.register(db, "m2", "动量2", "MA(adj_close, 5)", {})
    publish(tmp_path, start(tmp_path, f1["job_id"]))
    assert panel_cache.path(tmp_path).is_file()
    # Second factor reuses cached monthly panels and matches preview exactly.
    publish(tmp_path, start(tmp_path, f2["job_id"]))
    assert (
        values(tmp_path, "m2", "600000.SH")["items"][-10:]
        == preview(tmp_path, "MA(adj_close, 5)", "600000.SH")["items"][-10:]
    )
    # Historical price revision + daily append updates only affected months accurately.
    early = days[5]
    with store(tmp_path) as db, db:
        db.execute(
            "UPDATE bars_1d SET high=300000, close=220000 WHERE trade_date=? AND instrument_id=1",
            (early,),
        )
        changed(db, "prices", early, early)
    add(tmp_path, days[-1:], 4)
    with reg.catalog(tmp_path, True) as db:
        inc = reg.enqueue(db, f2["version_id"], "incremental")
        full = reg.enqueue(db, f2["version_id"], "full")
    inc_rel = publish(tmp_path, start(tmp_path, inc))
    full_rel = publish(tmp_path, start(tmp_path, full))
    assert (
        values(tmp_path, "m2", "600000.SH", release_id=inc_rel)["items"]
        == values(tmp_path, "m2", "600000.SH", release_id=full_rel)["items"]
    )
    # Corrupt cache file is safely discarded and rebuilt automatically.
    panel_cache.path(tmp_path).write_bytes(b"corrupted header")
    with reg.catalog(tmp_path, True) as db:
        f3 = reg.register(db, "m3", "均线3", "MA(close, 3)", {})
    publish(tmp_path, start(tmp_path, f3["job_id"]))
    assert values(tmp_path, "m3", "600000.SH")["items"][-1]["value"] is not None
    # Deleting all factors and running GC removes _market.db as well.
    with reg.catalog(tmp_path, True) as db:
        for key in ("m1", "m2", "m3"):
            reg.remove(db, key)
    assert collect(tmp_path, True)["bytes"] > 0
    assert not panel_cache.path(tmp_path).exists()


def test_panel_cache_handles_new_stock_width_growth(tmp_path):
    days = sample(tmp_path, 3, 50)
    with reg.catalog(tmp_path, True) as db:
        f1 = reg.register(db, "c1", "收盘", "close", {})
    publish(tmp_path, start(tmp_path, f1["job_id"]))
    # Append a newly listed 4th stock on the new trading day (expands permanent slot width).
    new_day = days[-1]
    with store(tmp_path) as db, db:
        db.execute(
            """INSERT INTO meta.instruments(id,symbol,code,exchange,name,asset_type,list_date,status,updated_at)
            VALUES(4,'600003.SH','600003','SH','新股','STOCK',?,'LISTED',1)""",
            (new_day,),
        )
    add(tmp_path, [new_day], 4)
    with reg.catalog(tmp_path, True) as db:
        f2 = reg.register(db, "v1", "成交量", "volume", {})
        inc = reg.enqueue(db, f1["version_id"], "incremental")
    publish(tmp_path, start(tmp_path, inc))
    publish(tmp_path, start(tmp_path, f2["job_id"]))
    assert values(tmp_path, "c1", day=new_day)["total"] == 4
    assert values(tmp_path, "v1", "600003.SH")["items"][0]["day"] == new_day


def test_panel_cache_lock_timeout_preserves_active_writer(tmp_path, monkeypatch):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close"})
    cache = panel_cache.path(tmp_path)
    inode = cache.stat().st_ino
    monkeypatch.setattr(panel_cache, "LOCK_TIMEOUT", 0.05)
    with panel_cache._connect(tmp_path, write=True) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            warm_cache(tmp_path, {"volume"})
        assert cache.stat().st_ino == inode
        assert writer.in_transaction
        writer.execute("UPDATE meta SET width=width WHERE singleton=1")
        writer.commit()
    warm_cache(tmp_path, {"volume"})
    with panel_cache._connect(tmp_path) as db:
        assert db.execute(
            "SELECT count(*) FROM fields WHERE field='volume'"
        ).fetchone()[0]


def test_panel_cache_recovery_waits_for_existing_connections(tmp_path, monkeypatch):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close"})
    cache = panel_cache.path(tmp_path)
    inode = cache.stat().st_ino
    monkeypatch.setattr(panel_cache, "LOCK_TIMEOUT", 0.05)
    with panel_cache._connect(tmp_path):
        with panel_cache._connect(tmp_path, write=True) as writer:
            writer.execute("PRAGMA user_version=2")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            warm_cache(tmp_path, {"volume"})
        assert cache.stat().st_ino == inode
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            panel_cache.remove_files(tmp_path)
        assert cache.exists()
    warm_cache(tmp_path, {"volume"})
    with panel_cache._connect(tmp_path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == panel_cache.SCHEMA


def test_panel_cache_validation_error_does_not_remove_files(tmp_path, monkeypatch):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close"})
    cache = panel_cache.path(tmp_path)
    inode = cache.stat().st_ino

    def invalid_market(*args):
        raise ValueError("invalid market sample")

    monkeypatch.setattr(panel_cache.Market, "read_raw", invalid_market)
    with pytest.raises(ValueError, match="invalid market sample"):
        warm_cache(tmp_path, {"volume"})
    assert cache.stat().st_ino == inode
    with panel_cache._connect(tmp_path) as db:
        assert db.execute("SELECT count(*) FROM fields WHERE field='close'").fetchone()[
            0
        ]
