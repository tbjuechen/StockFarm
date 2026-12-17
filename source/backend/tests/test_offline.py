import json
import zipfile

import pytest
from test_daily import ROWS, seed
from test_metadata import sample

from stockfarm.offline import export, restore
from stockfarm.providers.baostock.daily import COLUMNS, FACTOR_FIELDS
from stockfarm.services.backfill import offline
from stockfarm.services.backfill.daily import normalize
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.bars.daily import plan, save_day, store, universe


def test_round_trip_with_wal(tmp_path):
    root = tmp_path / "source"
    seed(root)
    path = tmp_path / "data.sfk"
    target = tmp_path / "target"
    with store(root) as db:
        save_day(
            db,
            20261211,
            "test",
            *normalize(20261211, ROWS, universe(db)),
            lambda: None,
            factors=[],
        )
        export(root, path)
    with zipfile.ZipFile(path) as archive:
        assert sorted(archive.namelist()) == [
            "daily.db",
            "manifest.json",
            "metadata.db",
        ]
    restore(path, target)
    with store(target) as db:
        assert plan(db, 20261210, 20261212).days == [20261210]
        assert db.execute("SELECT open,volume,amount FROM bars_1d").fetchall() == [
            (101234, 120, 123457)
        ]
        assert db.execute("SELECT count(*) FROM daily_suspensions").fetchone() == (1,)
    with pytest.raises(FileExistsError):
        export(root, path)
    with pytest.raises(FileExistsError):
        restore(path, target)


@pytest.mark.parametrize("field", ["format", "schema", "sha256"])
def test_invalid_archive_is_never_published(tmp_path, field):
    seed(tmp_path)
    path = tmp_path / "data.sfk"
    export(tmp_path, path)
    bad = tmp_path / "bad.sfk"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(bad, "w") as dest:
        for name in src.namelist():
            content = src.read(name)
            if name == "manifest.json":
                info = json.loads(content)
                info[field] = {"daily.db": "bad"} if field == "sha256" else "bad"
                content = json.dumps(info)
            dest.writestr(name, content)
    with pytest.raises(ValueError):
        restore(bad, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_parquet_resume_and_partial_day(tmp_path, monkeypatch):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    def write(name, columns, values):
        path = tmp_path / (name + ".parquet")
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table(dict(zip(columns, zip(*values), strict=True))), path)

    calendar, basics, end, stocks, industries = sample()
    write("metadata/trade_dates", ["calendar_date", "is_trading_day"], calendar)
    write(
        "metadata/stock_basic",
        ["code", "code_name", "ipoDate", "outDate", "type", "status"],
        basics,
    )
    write("metadata/all_stock", ["code", "tradeStatus"], stocks)
    write("metadata/stock_industry", ["code", "industry"], industries)
    (tmp_path / "progress.json").write_text(
        json.dumps(
            {
                "state": "review",
                "start": "2026-12-10",
                "end": end,
                "complete_days": 2,
                "total_days": 2,
                "daily_rows": 3,
                "factor_rows": 2,
            }
        )
    )
    (tmp_path / "checks/2026").mkdir(parents=True)
    for day, missing in [("2026-12-10", []), (end, ["sz.000001"])]:
        values = [(day, *row[1:]) for row in ROWS if row[1] not in missing]
        write(f"daily/2026/{day}", COLUMNS, values)
        write(
            f"factors/2026/{day}",
            FACTOR_FIELDS.split(),
            [("sh.600000", day, "1", "1", "1")],
        )
        (tmp_path / f"checks/2026/{day}.json").write_text(
            json.dumps(
                {
                    "date": day,
                    "rows": len(values),
                    "events": 1,
                    "unknown": [],
                    "invalid_factors": [],
                    "missing": missing,
                }
            )
        )
    target = tmp_path / "result"
    monkeypatch.setattr(offline, "BATCH_DAYS", 1)
    original = offline.write_quotes

    def interrupt(db, bars, statuses, stamp):
        original(db, bars, statuses, stamp)
        if bars[0].trade_date == 20261211:
            raise RuntimeError("stop")

    with monkeypatch.context() as patch:
        patch.setattr(offline, "write_quotes", interrupt)
        with pytest.raises(RuntimeError, match="stop"):
            offline.convert(tmp_path, target)
    assert not target.exists()
    with store(tmp_path / "result.partial") as db:
        assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM adjustment_factors").fetchone() == (1,)
    progress = tmp_path / "progress.json"
    original_info = progress.read_bytes()
    progress.write_bytes(original_info + b" ")
    with pytest.raises(ValueError, match="来源不一致"):
        offline.convert(tmp_path, target)
    progress.write_bytes(original_info)
    offline.convert(tmp_path, target)
    with pytest.raises(FileExistsError):
        offline.convert(tmp_path, target)
    with store(target) as db:
        assert plan(db, 20261210, 20261212).days == [20261211]
        assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM daily_suspensions").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM adjustment_factors").fetchone() == (2,)


def test_initialize_replace_and_rollback(tmp_path, monkeypatch):
    from stockfarm.offline import import_market
    from stockfarm.storage.backends.sqlite import connection, initialize_databases
    from stockfarm.storage.repositories.bars.daily import ensure_index
    from stockfarm.storage.writers import offline as writer

    src, dst, package = tmp_path / "src", tmp_path / "dst", tmp_path / "test.sfk"
    seed(src)
    with store(src) as db:
        save_day(
            db,
            20261211,
            "sample",
            *normalize(20261211, ROWS, universe(db)),
            lambda: None,
            factors=[],
        )
        export(src, package)
    import_market(package, tmp_path / "blank")
    initialize_databases(dst)
    ensure_index(dst)
    seed(dst)
    with store(dst) as db, db:
        db.execute("UPDATE meta.metadata_versions SET effective_date=20261214")
        db.execute("UPDATE meta.instruments SET name='new' WHERE symbol='600000.SH'")
        pk = db.execute(
            "SELECT id FROM meta.instruments WHERE symbol='600000.SH'"
        ).fetchone()[0]
    with connection(dst / "user.db") as db, db:
        db.execute("INSERT INTO watchlist_groups(name,created_at) VALUES('A',1)")
        db.execute(
            "INSERT INTO watchlist_items(group_id,instrument_id,added_at) VALUES (1,?,1)",
            (pk,),
        )
    import_market(package, dst)
    with store(dst) as db, db:
        assert db.execute("SELECT instrument_id FROM bars_1d").fetchone() == (pk,)
        assert db.execute(
            "SELECT name FROM meta.instruments WHERE id=?", (pk,)
        ).fetchone() == ("new",)
        db.execute("UPDATE bars_1d SET volume=999")
        db.execute("DELETE FROM meta.status_imports")
    with pytest.raises(ValueError, match="replace"):
        import_market(package, dst)
    original = writer.copy_rows

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        if args[3] == "bars_1d":
            raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(writer, "copy_rows", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            import_market(package, dst, replace=True)
    with store(dst) as db:
        assert db.execute("SELECT volume FROM bars_1d").fetchall() == [(999,)]
        assert not db.execute("SELECT * FROM meta.status_imports").fetchall()
        assert db.execute("PRAGMA main.journal_mode").fetchone() == ("wal",)
        assert db.execute("PRAGMA meta.journal_mode").fetchone() == ("wal",)
    for _ in range(2):
        import_market(package, dst, replace=True)
        with store(dst) as db:
            assert db.execute(
                "SELECT instrument_id,volume FROM bars_1d"
            ).fetchall() == [(pk, 120)]
            assert plan(db, 20261210, 20261212).days == [20261210]
    with connection(dst / "user.db") as db:
        assert db.execute("SELECT instrument_id FROM watchlist_items").fetchall() == [
            (pk,)
        ]


def test_latest_metadata_uses_index_seeks(tmp_path):
    from stockfarm.services.metadata.selection import ALL
    from stockfarm.storage.writers.offline import latest_versions

    seed(tmp_path)
    with connection(tmp_path / "metadata.db") as db, db:
        db.executemany(
            """INSERT INTO metadata_versions
                (dataset,source,version,record_count,effective_date,last_sync_at)
                VALUES(?,'baostock',?,1,20261214,1000)""",
            ((dataset, version) for dataset in ALL for version in range(2, 102)),
        )
        statements = []
        db.set_trace_callback(statements.append)
        versions = latest_versions(db, "main")
        db.set_trace_callback(None)
        assert len(versions) == len(statements) == 4
        for statement in statements:
            plan = db.execute("EXPLAIN QUERY PLAN " + statement).fetchall()
            assert all("SCAN" not in row[-1] for row in plan)
            assert any("USING PRIMARY KEY" in row[-1] for row in plan)


@pytest.mark.parametrize(
    "preserved",
    [
        (),
        ("trading_calendar",),
        ("instruments",),
        ("industries",),
        ("instrument_status",),
        ("trading_calendar", "instruments", "industries", "instrument_status"),
    ],
)
def test_import_compares_each_metadata_dataset(tmp_path, preserved):
    from stockfarm.offline import import_market
    from stockfarm.storage.repositories.instruments.metadata import current

    src, dst, package = tmp_path / "src", tmp_path / "dst", tmp_path / "test.sfk"
    seed(src)
    seed(dst)
    with connection(src / "metadata.db") as db, db:
        db.execute("UPDATE metadata_versions SET last_sync_at=2000")
    with connection(dst / "metadata.db") as db, db:
        db.execute(
            "UPDATE metadata_versions SET effective_date=20261210,last_sync_at=1000"
        )
        for dataset in preserved:
            db.execute(
                """INSERT INTO metadata_versions
                    (dataset,source,version,record_count,effective_date,last_sync_at)
                    SELECT dataset,source,2,record_count,20261214,3000
                    FROM metadata_versions WHERE dataset=?""",
                (dataset,),
            )
        db.execute(
            "UPDATE instruments SET name='local',industry='local' WHERE symbol='600000.SH'"
        )
        db.execute("UPDATE trading_calendar SET is_open=1 WHERE trade_date=20261212")
        db.execute(
            "INSERT INTO trading_calendar(exchange,trade_date,is_open) VALUES('SH',20261214,1)"
        )
        db.execute("UPDATE instrument_status SET is_trading=0")
        db.execute(
            """INSERT INTO instrument_status(instrument_id,trade_date,is_trading)
                SELECT id,20261214,0 FROM instruments WHERE symbol='600000.SH'"""
        )
    export(src, package)
    count = None
    for _ in range(2):
        import_market(package, dst)
        with connection(dst / "metadata.db") as db:
            assert db.execute(
                "SELECT name,industry FROM instruments WHERE symbol='600000.SH'"
            ).fetchone() == (
                "local" if "instruments" in preserved else "甲",
                "local" if "industries" in preserved else "银行",
            )
            assert db.execute(
                "SELECT is_open FROM trading_calendar WHERE exchange='SH' AND trade_date=20261212"
            ).fetchone() == (int("trading_calendar" in preserved),)
            assert db.execute(
                "SELECT count(*) FROM trading_calendar WHERE trade_date=20261214"
            ).fetchone() == (int("trading_calendar" in preserved),)
            assert db.execute(
                """SELECT is_trading FROM instrument_status JOIN instruments ON id=instrument_id
                    WHERE symbol='600000.SH' AND trade_date=20261211"""
            ).fetchone() == (1,)
            assert db.execute(
                "SELECT count(*) FROM instrument_status WHERE trade_date=20261214"
            ).fetchone() == (int("instrument_status" in preserved),)
            versions = db.execute("SELECT count(*) FROM metadata_versions").fetchone()
            if count is not None:
                assert versions == count
            count = versions
        summary = current(dst / "metadata.db")
        assert summary["trade_date"] == (
            20261214 if "instrument_status" in preserved else 20261211
        )
        assert summary["full_sync_at"] == (
            3000 if len(preserved) == 4 else 1000 if preserved else 2000
        )


@pytest.mark.parametrize("collecting", [False, True])
def test_import_api(tmp_path, monkeypatch, collecting):
    import asyncio
    import time

    from stockfarm.services.realtime.process import MarketProcess

    if collecting:
        monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "1")

        async def supervise(self):
            # Keep the same metadata connection alive as a resident collector.
            with connection(dst / "metadata.db") as db:
                db.execute("SELECT count(*) FROM instruments").fetchone()
                await asyncio.Event().wait()

        monkeypatch.setattr(MarketProcess, "_supervise", supervise)

    from fastapi.testclient import TestClient
    from test_processes import wait_state

    from stockfarm.main import app

    src, dst, package = tmp_path / "src", tmp_path / "dst", tmp_path / "test.sfk"
    seed(src)
    with store(src) as db:
        save_day(
            db,
            20261211,
            "sample",
            *normalize(20261211, ROWS, universe(db)),
            lambda: None,
            factors=[],
        )
        export(src, package)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(dst))
    url = "/api/daily/import"
    body = package.read_bytes()
    headers = {"Content-Type": "application/octet-stream"}
    with TestClient(app) as client:

        def idle():
            for _ in range(300):
                if app.state.metadata.idle.is_set():
                    break
                time.sleep(0.01)
            assert app.state.metadata.idle.is_set()
            assert app.state.processes.writes.status()["pid"]
            assert not list(dst.glob("sfk-*"))

        assert client.post(url, json={}).status_code == 415
        assert client.post(url, headers=headers, content=b"invalid").status_code == 422
        response = client.post(url, headers=headers, content=body)
        assert response.status_code == 202
        assert client.post(url, headers=headers, content=body).status_code == 409
        assert client.post("/api/metadata/refresh").status_code == 409
        run = wait_state(client, "succeeded")
        assert run["id"] == response.json()["id"]
        idle()
        assert (
            client.get("/api/daily/bars/600000.SH").json()["bars"][0]["volume"] == 120
        )
        with store(dst) as db, db:
            db.execute("UPDATE bars_1d SET volume=111")
        assert client.post(url, headers=headers, content=body).status_code == 202
        wait_state(client, "failed")
        idle()
        assert (
            client.get("/api/daily/bars/600000.SH").json()["bars"][0]["volume"] == 111
        )
        response = client.post(url + "?replace=true", headers=headers, content=body)
        assert response.status_code == 202
        assert (
            client.post(
                "/api/processes/" + response.json()["id"] + "/cancel"
            ).status_code
            == 202
        )
        wait_state(client, "cancelled")
        idle()
        assert (
            client.get("/api/daily/bars/600000.SH").json()["bars"][0]["volume"] == 111
        )
        assert (
            client.post(
                url + "?replace=true", headers=headers, content=body
            ).status_code
            == 202
        )
        wait_state(client, "succeeded")
        idle()
        assert (
            client.get("/api/daily/bars/600000.SH").json()["bars"][0]["volume"] == 120
        )


@pytest.mark.parametrize("schema", range(8, 20))
def test_older_snapshot_migrates(tmp_path, monkeypatch, schema):
    from stockfarm import offline as transfer
    from stockfarm.storage.backends import sqlite

    src = tmp_path / "src"
    with monkeypatch.context() as m:
        m.setattr(sqlite, "VERSION", schema)
        m.setattr(transfer, "VERSION", schema)
        if schema < 10:
            m.setitem(sqlite.TABLES, "user", {"watchlist_groups", "watchlist_items"})
        sqlite.initialize_databases(src)
        export(src, tmp_path / "old.sfk")
    restore(tmp_path / "old.sfk", tmp_path / "dest")
    with connection(tmp_path / "dest" / "backtests.db") as db:
        assert db.execute("pragma user_version").fetchone() == (sqlite.VERSION,)
        assert db.execute("select count(*) from strategies").fetchone() == (0,)
    with store(tmp_path / "dest") as db:
        assert db.execute("pragma user_version").fetchone() == (sqlite.VERSION,)
        assert db.execute("select instance from input_state").fetchone()
        assert not db.execute("select * from meta.change_log").fetchall()


@pytest.mark.parametrize("kind", ["trigger", "view"])
def test_restore_rejects_executable_schema(tmp_path, kind):
    src = tmp_path / "src"
    seed(src)
    with connection(src / "daily.db") as db:
        if kind == "trigger":
            db.execute("""CREATE TRIGGER injected AFTER UPDATE ON input_state
                BEGIN DELETE FROM bars_1d; END""")
        else:
            db.execute("CREATE VIEW injected AS SELECT * FROM bars_1d")
    package = tmp_path / "bad.sfk"
    export(src, package)
    target = tmp_path / "restored"
    with pytest.raises(ValueError, match="触发器或视图"):
        restore(package, target)
    assert not target.exists()
