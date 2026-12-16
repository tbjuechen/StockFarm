"""Tests for the derived monthly columnar market panel cache."""

import sqlite3

import pytest
from test_factor_engine import start

from benchmarks.pipeline import add, sample
from stockfarm.services.factors import panel_cache
from stockfarm.services.factors.engine import compute, preview, publish, warm_cache
from stockfarm.services.factors.market import checked_days
from stockfarm.services.factors.results import collect, values
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import changed, cursor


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


def test_prepared_cache_reads_do_not_write_refresh_receipts(tmp_path):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close", "volume"})
    with (
        panel_cache._connect(tmp_path, write=True) as observer,
        store(tmp_path) as market,
        reg.catalog(tmp_path) as catalog,
    ):
        observer.commit()
        version = observer.execute("PRAGMA data_version").fetchone()[0]
        market.execute("BEGIN")
        days = checked_days(market)
        state = cursor(market)
        mapping = dict(
            catalog.execute("SELECT security_id,slot_id FROM security_slots")
        )
        for field in ("close", "volume"):
            with panel_cache.synced_reader(
                tmp_path, market, days, state, mapping, {field}, refresh_id=field
            ) as reader:
                assert reader.is_fresh(state, days)
            assert observer.execute("PRAGMA data_version").fetchone()[0] == version
        assert observer.execute("SELECT count(*) FROM refreshes").fetchone()[0] == 0


def test_panel_cache_recovery_waits_for_existing_connections(tmp_path, monkeypatch):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close"})
    cache = panel_cache.path(tmp_path)
    inode = cache.stat().st_ino
    monkeypatch.setattr(panel_cache, "LOCK_TIMEOUT", 0.05)
    with panel_cache._connect(tmp_path):
        with panel_cache._connect(tmp_path, write=True) as writer:
            writer.execute(f"PRAGMA user_version={panel_cache.SCHEMA + 1}")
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


@pytest.mark.parametrize("field", ["adj_close", "close"])
def test_full_rebuild_keeps_reader_snapshot(tmp_path, field):
    sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        price = reg.register(db, "price", "价格", f"MA({field},5)", {})
        volume = reg.register(db, "vol", "成交量", "volume", {})
    for item in (price, volume):
        publish(tmp_path, start(tmp_path, item["job_id"]))
    expected = values(tmp_path, "price", "600000.SH")["items"]
    with reg.catalog(tmp_path, True) as db:
        jobs = [reg.enqueue(db, item["version_id"], "full") for item in (price, volume)]
        for job in jobs:
            db.execute(
                "UPDATE factor_jobs SET state='running',run_id=? WHERE id=?",
                (reg.uid(), job),
            )

    def rebuild_other_factor(done, total, month):
        if done == 1:
            # Force the other worker's destructive rebuild between monthly reads.
            publish(tmp_path, compute(tmp_path, jobs[1]))

    publish(tmp_path, compute(tmp_path, jobs[0], rebuild_other_factor))
    assert values(tmp_path, "price", "600000.SH")["items"] == expected
    with reg.catalog(tmp_path) as db:
        assert all(reg.job_info(db, job)["state"] == "succeeded" for job in jobs)


def test_rebuild_between_sync_and_snapshot_retries(tmp_path, monkeypatch):
    sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        price = reg.register(db, "price", "价格", "MA(adj_close,5)", {})
    publish(tmp_path, start(tmp_path, price["job_id"]))
    expected = values(tmp_path, "price", "600000.SH")["items"]
    with reg.catalog(tmp_path, True) as db:
        job = reg.enqueue(db, price["version_id"], "full")
    original_sync = panel_cache.sync
    calls = []

    def interleave(root, market, days, state, mapping, names, *, force=False, **kwargs):
        original_sync(root, market, days, state, mapping, names, force=force, **kwargs)
        calls.append(force)
        if len(calls) == 1:
            original_sync(root, market, days, state, mapping, {"volume"}, force=True)

    monkeypatch.setattr(panel_cache, "sync", interleave)
    publish(tmp_path, start(tmp_path, job))
    assert calls == [True, False]
    assert values(tmp_path, "price", "600000.SH")["items"] == expected


def test_preview_keeps_validated_snapshot(tmp_path, monkeypatch):
    sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        price = reg.register(db, "price", "价格", "adj_close", {})
    publish(tmp_path, start(tmp_path, price["job_id"]))
    expected = preview(tmp_path, "RANK(adj_close)")
    original_read = panel_cache.CachedMarketReader._read_into

    def interleave(reader, *args):
        with store(tmp_path) as market, reg.catalog(tmp_path) as db:
            market.execute("BEGIN")
            mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
            panel_cache.sync(
                tmp_path,
                market,
                checked_days(market),
                cursor(market),
                mapping,
                {"volume"},
                force=True,
            )
        return original_read(reader, *args)

    monkeypatch.setattr(panel_cache.CachedMarketReader, "_read_into", interleave)
    assert preview(tmp_path, "RANK(adj_close)") == expected


def test_preview_falls_back_when_snapshot_lacks_fields(tmp_path):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"volume"})
    expected = preview(tmp_path, "RANK(adj_close)")
    with store(tmp_path) as market, reg.catalog(tmp_path) as db:
        mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
        with panel_cache.preview_reader(
            tmp_path, cursor(market), checked_days(market), len(mapping), {"adj_close"}
        ) as reader:
            assert reader is None
    assert preview(tmp_path, "RANK(adj_close)") == expected


def test_old_snapshot_cannot_regress_shared_cache(tmp_path):
    from stockfarm.services.factors.errors import RetryableFactorError

    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close"})
    with store(tmp_path) as market, reg.catalog(tmp_path) as db:
        market.execute("BEGIN")
        days = checked_days(market)
        state = cursor(market)
        mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
        with store(tmp_path) as newer, newer:
            newer.execute("BEGIN IMMEDIATE")
            changed(newer, "prices", days[-1], days[-1])
        warm_cache(tmp_path, {"close"})
        with pytest.raises(RetryableFactorError, match="落后"):
            panel_cache.sync(
                tmp_path, market, days, state, mapping, {"close"}, force=True
            )
    with panel_cache._connect(tmp_path) as cache, store(tmp_path) as market:
        import json

        assert json.loads(
            cache.execute("SELECT cursor FROM meta").fetchone()[0]
        ) == cursor(market)


def test_prepared_full_jobs_share_one_refresh(tmp_path, monkeypatch):
    sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        factors = [reg.register(db, key, key, "close", {}) for key in ("a", "b")]
    for item in factors:
        publish(tmp_path, start(tmp_path, item["job_id"]))
    with reg.catalog(tmp_path, True) as db:
        jobs = [reg.enqueue(db, item["version_id"], "full") for item in factors]
    reads = []
    original = panel_cache.Market.read_raw

    def counted(*args, **kwargs):
        reads.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(panel_cache.Market, "read_raw", counted)
    warm_cache(tmp_path, {"close"}, jobs)
    warmed = len(reads)
    assert warmed > 0
    for job in jobs:
        publish(tmp_path, start(tmp_path, job))
    assert len(reads) == warmed


def test_cache_scanning_leaves_writer_lock_available(tmp_path, monkeypatch):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close"})
    original = panel_cache.Market.read_raw
    reads = []

    def inspect(*args, **kwargs):
        with panel_cache._connect(tmp_path, write=True) as writer:
            writer.execute("BEGIN IMMEDIATE")
            assert writer.execute("SELECT count(*) FROM fields").fetchone()[0] > 0
            assert not writer.execute(
                "SELECT 1 FROM fields WHERE field='volume'"
            ).fetchone()
            writer.rollback()
        reads.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(panel_cache.Market, "read_raw", inspect)
    warm_cache(tmp_path, {"volume"})
    assert len(reads) > 1
    with panel_cache._connect(tmp_path) as db:
        assert db.execute("SELECT 1 FROM fields WHERE field='volume'").fetchone()


def test_cache_concurrent_commit_discards_staged_build(tmp_path, monkeypatch):
    from stockfarm.services.factors.errors import RetryableFactorError

    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close"})
    original = panel_cache.Market.read_raw
    writes = []

    def interleave(*args, **kwargs):
        if not writes:
            with panel_cache._connect(tmp_path, write=True) as db:
                db.execute("INSERT INTO refreshes SELECT 'other-job',cursor FROM meta")
                db.commit()
            writes.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(panel_cache.Market, "read_raw", interleave)
    with pytest.raises(RetryableFactorError, match="构建期间"):
        warm_cache(tmp_path, {"volume"})
    with panel_cache._connect(tmp_path) as db:
        assert db.execute("SELECT 1 FROM refreshes WHERE job_id='other-job'").fetchone()
        assert db.execute("SELECT 1 FROM fields WHERE field='close'").fetchone()
        assert not db.execute("SELECT 1 FROM fields WHERE field='volume'").fetchone()
    warm_cache(tmp_path, {"volume"})
    with panel_cache._connect(tmp_path) as db:
        assert db.execute("SELECT 1 FROM fields WHERE field='volume'").fetchone()


def test_cache_publish_failure_rolls_back_all_staged_rows(tmp_path):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"close"})
    with panel_cache._connect(tmp_path, write=True) as db:
        before = db.execute("SELECT * FROM months ORDER BY month").fetchall()
        db.execute("""CREATE TRIGGER reject_volume BEFORE INSERT ON fields
            WHEN NEW.field='volume' BEGIN SELECT RAISE(ABORT,'publish failed'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="publish failed"):
        warm_cache(tmp_path, {"volume"}, ("full-job",))
    with panel_cache._connect(tmp_path, write=True) as db:
        assert db.execute("SELECT * FROM months ORDER BY month").fetchall() == before
        assert db.execute("SELECT 1 FROM fields WHERE field='close'").fetchone()
        assert not db.execute("SELECT 1 FROM fields WHERE field='volume'").fetchone()
        assert not db.execute(
            "SELECT 1 FROM refreshes WHERE job_id='full-job'"
        ).fetchone()
        db.execute("DROP TRIGGER reject_volume")
    warm_cache(tmp_path, {"volume"}, ("full-job",))


def test_cache_sync_reports_progress_and_supports_cancellation(tmp_path):
    sample(tmp_path, 4, 70)
    events = []
    warm_cache(
        tmp_path,
        {"close"},
        progress=lambda done, total, month, phase: events.append(
            (done, total, month, phase)
        ),
    )
    assert events[0][0] == 0 and events[0][2] is None and events[0][3] == "cache"
    total = events[0][1]
    assert total >= 3
    assert events[-1][0] == total and events[-1][1] == total
    assert len(events) == total + 1

    # Cache hit emits no redundant progress events.
    events.clear()
    warm_cache(
        tmp_path,
        {"close"},
        progress=lambda done, total, month, phase: events.append(
            (done, total, month, phase)
        ),
    )
    assert events == []

    # Cancellation during sync rolls back staged rows without committing new field.
    seen = []
    with pytest.raises(panel_cache.CacheCancelledError):
        warm_cache(
            tmp_path,
            {"volume"},
            progress=lambda done, total, month, phase: seen.append(done),
            cancelled=lambda: len(seen) >= 2,
        )
    with panel_cache._connect(tmp_path) as db:
        assert not db.execute("SELECT 1 FROM fields WHERE field='volume'").fetchone()


def test_cache_sync_fetches_only_missing_fields_and_skips_cached_adj(
    tmp_path, monkeypatch
):
    sample(tmp_path, 4, 70)
    warm_cache(tmp_path, {"adj_close"})
    requested = []
    orig_init = panel_cache.Market.__init__

    def spy_init(self, db, days, names, symbol=None, slots=None):
        requested.append(list(names))
        return orig_init(self, db, days, names, symbol=symbol, slots=slots)

    monkeypatch.setattr(panel_cache.Market, "__init__", spy_init)
    warm_cache(tmp_path, {"adj_close", "volume"})
    assert requested == [["volume"]]

    # Also verify adding adj_close when close is already cached only fetches multiplier.
    sample_adj = tmp_path / "adj_only"
    sample_adj.mkdir()
    sample(sample_adj, 4, 70)
    warm_cache(sample_adj, {"close"})
    requested.clear()
    warm_cache(sample_adj, {"adj_close"})
    assert requested == [["adj_close"]]
    with store(sample_adj) as market, reg.catalog(sample_adj) as db:
        mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
        with panel_cache.preview_reader(
            sample_adj,
            cursor(market),
            checked_days(market),
            len(mapping),
            {"adj_close"},
        ) as reader:
            assert reader is not None


def test_incremental_sync_preserves_existing_cached_fields_and_multipliers(tmp_path):
    days = sample(tmp_path, 4, 70)
    warm_cache(tmp_path, panel_cache.COMMON_FIELDS)
    # Daily append dirties only the latest month; syncing just `close` must keep
    # all existing cached fields and multipliers fresh across every month.
    add(tmp_path, days[-1:], 4)
    warm_cache(tmp_path, {"close"})
    with store(tmp_path) as market, reg.catalog(tmp_path) as db:
        market.execute("BEGIN")
        latest_days = checked_days(market)
        mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
        with panel_cache.preview_reader(
            tmp_path,
            cursor(market),
            latest_days,
            max(mapping.values()) + 1,
            panel_cache.COMMON_FIELDS,
        ) as reader:
            assert reader is not None
