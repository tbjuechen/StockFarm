import numpy as np
import pytest
from fastapi.testclient import TestClient
from test_daily import ROWS, seed

from stockfarm.main import app
from stockfarm.services.backfill.daily import normalize_index
from stockfarm.services.capabilities import capabilities
from stockfarm.services.market.benchmarks import (
    BENCHMARK_INDICES,
    BenchmarkCoverageError,
    list_benchmarks,
    load_benchmark,
)
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.bars.daily import (
    ensure_indices,
    save_batch,
    store,
    target_stock,
)
from stockfarm.workers.backfill import daily


def test_registry_and_series(tmp_path):
    seed(tmp_path)
    ensure_indices(tmp_path)
    with store(tmp_path) as db:
        ids = dict(
            db.execute(
                "SELECT symbol,id FROM meta.instruments WHERE asset_type='INDEX'"
            )
        )
        seq = db.execute(
            "SELECT seq FROM meta.sqlite_sequence WHERE name='instruments'"
        ).fetchone()
    ensure_indices(tmp_path)
    with store(tmp_path) as db:
        assert (
            dict(
                db.execute(
                    "SELECT symbol,id FROM meta.instruments WHERE asset_type='INDEX'"
                )
            )
            == ids
        )
        assert (
            db.execute(
                "SELECT seq FROM meta.sqlite_sequence WHERE name='instruments'"
            ).fetchone()
            == seq
        )
        assert len(ids) == 7
        for symbol, (code, _, _) in BENCHMARK_INDICES.items():
            stock = target_stock(db, symbol)
            assert stock.source_symbol == code
            row = ("2026-12-11", code, *ROWS[0][2:])
            bars, _ = normalize_index(stock.instrument_id, [row], {20261211}, code=code)
            save_batch(db, [(bars, [])], lambda: None, factor_sets=[])
        assert db.execute("SELECT count(*) FROM daily_imports").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM daily_suspensions").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM change_log").fetchone()[0] == 0
        with pytest.raises(BenchmarkCoverageError) as error:
            load_benchmark(db, "000300.SH", [20261210, 20261211])
        assert error.value.missing_days == [20261210]
        series = load_benchmark(db, "000300.SH", [20261210, 20261211], strict=False)
        assert np.isnan(series.open[0]) and series.close[1] == 10
        assert np.isnan(series.ret_close).all()
        assert load_benchmark(db, "000300.SH", []).days.size == 0
    assert all(b["bar_count"] == 1 for b in list_benchmarks(tmp_path))
    with connection(tmp_path / "factors.db") as db:
        assert db.execute("SELECT count(*) FROM security_slots").fetchone()[0] == 0


def test_history_gap_and_incremental(monkeypatch, tmp_path):
    seed(tmp_path)
    ensure_indices(tmp_path)
    calls, logs = [], []

    def download(jobs, workers, metrics):
        for job in jobs:
            calls.append(job)
            yield job.key, ([(job.end, job.key, *ROWS[0][2:])], [])

    monkeypatch.setattr(daily, "download", download)
    monkeypatch.setattr(daily, "progress", lambda *args, **kwargs: logs.append(args))
    monkeypatch.setattr(daily, "authorize", lambda: None)
    monkeypatch.setattr(
        daily,
        "submit",
        lambda db, action, quotes, **kw: save_batch(
            db, quotes, lambda: None, factor_sets=[]
        ),
    )
    with store(tmp_path) as db:
        daily.sync_benchmarks(
            db, ["000852.SH", "000300.SH"], "2026-12-10", "2026-12-11", "full"
        )
        assert any("历史缺失" in str(line) for line in logs)
        daily.sync_benchmarks(db, ["000852.SH"], "2026-12-10", "2026-12-11")
        assert len(calls) == 3
        assert calls[-1].start == calls[-1].end == "2026-12-10"
        daily.sync_benchmarks(db, ["000852.SH"], "2026-12-10", "2026-12-11")
        assert len(calls) == 3
        with pytest.raises(ValueError):
            daily.sync_index(db, "2026-12-10", "2026-12-11", "000300.SH")
        monkeypatch.setattr(
            daily,
            "sync_index",
            lambda *a, **kw: (_ for _ in ()).throw(ValueError("failed")),
        )
        daily.sync_benchmarks(
            db, ["000300.SH"], "2026-12-10", "2026-12-11", "full", tolerate_errors=True
        )
        assert any("告警" in str(line) for line in logs)


def test_capabilities_and_sync_api(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        data = client.get("/api/capabilities").json()
        assert not data["daily_ready"] and not data["benchmarks"]["ready"]
        assert data["tradeability"]["rules_version"] == 1
        for name in (
            "historical_industries",
            "historical_index_members",
            "financial_pit",
        ):
            assert not data[name]["ready"] and data[name]["disabled_reason"]
        assert len(client.get("/api/daily/benchmarks").json()) == 7
        assert (
            client.post(
                "/api/daily/sync-benchmarks", json={"symbols": ["invalid"]}
            ).status_code
            == 422
        )
        assert client.post("/api/daily/sync-benchmarks").status_code == 409
        seed(tmp_path)
        scheduler = app.state.metadata
        monkeypatch.setattr(scheduler, "request_benchmarks", lambda *a: "run-test")
        response = client.post("/api/daily/sync-benchmarks")
        assert response.status_code == 202 and len(response.json()["symbols"]) == 7
        monkeypatch.setattr(scheduler, "request_benchmarks", lambda *a: False)
        assert client.post("/api/daily/sync-benchmarks").status_code == 409


def test_returns_and_continuous_coverage(tmp_path):
    seed(tmp_path)
    ensure_indices(tmp_path)
    with store(tmp_path) as db:
        stock = target_stock(db, "000300.SH")
        rows = [
            (f"2026-12-{d}", stock.source_symbol, *ROWS[0][2:]) for d in ("10", "11")
        ]
        bars, _ = normalize_index(
            stock.instrument_id, rows, {20261210, 20261211}, code=stock.source_symbol
        )
        save_batch(db, [(bars, [])], lambda: None, factor_sets=[])
        series = load_benchmark(db, "000300.SH", [20261211])
        assert series.ret_close[0] == 0 and series.ret_open[0] == 0
        with db:
            db.execute(
                "INSERT INTO meta.trading_calendar(exchange,trade_date,is_open) VALUES('SH',20261209,1)"
            )
            db.execute(
                "UPDATE bars_1d SET trade_date=20261209 WHERE trade_date=20261210"
            )
        series = load_benchmark(db, "000300.SH", [20261211])
        assert np.isnan(series.ret_close[0])
    item = next(b for b in list_benchmarks(tmp_path) if b["symbol"] == "000300.SH")
    assert item["missing_count"] == 1 and item["continuous_from"] == 20261211


@pytest.mark.parametrize(
    ("days", "aligned"),
    [
        ([], False),
        ([10], False),
        ([10, 14], False),
        ([9, 11, 14], False),
        ([11], False),
        ([10, 11], True),
        ([10, 11, 14, 16], True),
        ([8, 10, 11], True),
    ],
)
def test_alignment_requires_complete_stock_interval(
    tmp_path, monkeypatch, days, aligned
):
    from test_factor_market import populate

    monkeypatch.setenv("STOCKFARM_FACTOR_START", "20261210")
    populate(tmp_path)
    ensure_indices(tmp_path)
    with store(tmp_path) as db:
        with db:
            db.executemany(
                "INSERT INTO meta.trading_calendar(exchange,trade_date,is_open) VALUES('SH',?,?)",
                [(20261208, 1), (20261209, 1), (20261213, 0)]
                + [(20261200 + day, 1) for day in (14, 15, 16)],
            )
        stock = target_stock(db, "000300.SH")
        if days:
            bars, _ = normalize_index(
                stock.instrument_id,
                [
                    (f"2026-12-{day:02}", stock.source_symbol, *ROWS[0][2:])
                    for day in days
                ],
                {20261200 + day for day in days},
                code=stock.source_symbol,
            )
            save_batch(db, [(bars, [])], lambda: None, factor_sets=[])
    item = next(b for b in list_benchmarks(tmp_path) if b["symbol"] == "000300.SH")
    assert item["aligned_through"] == (20261211 if aligned else None)
    status = capabilities(tmp_path)
    assert status["daily_ready"] and status["complete_through"] == 20261211
    assert ("000300.SH" in status["benchmarks"]["aligned"]) == aligned
    if aligned:
        with store(tmp_path) as db:
            assert not load_benchmark(
                db, "000300.SH", [20261210, 20261211]
            ).missing_days


def test_attached_refresh_preserves_stock_checkpoints(tmp_path, monkeypatch):
    from test_factor_market import populate

    populate(tmp_path)
    ensure_indices(tmp_path)
    with store(tmp_path) as db:
        stock = target_stock(db, "000300.SH")
        bars, _ = normalize_index(
            stock.instrument_id,
            [("2026-12-10", stock.source_symbol, *ROWS[0][2:])],
            {20261210},
            code=stock.source_symbol,
        )
        save_batch(db, [(bars, [])], lambda: None, factor_sets=[])
        checkpoints = db.execute("SELECT * FROM daily_imports").fetchall()
        changes = db.execute("SELECT * FROM change_log").fetchall()
        seen = []

        def fail(*args, **kwargs):
            seen.append(args)
            raise RuntimeError("offline")

        monkeypatch.setattr(daily, "sync_index", fail)
        monkeypatch.setattr(daily, "progress", lambda *a, **kw: None)
        daily.refresh_benchmarks(db, "2026-12-11")
        # All 7 registered benchmarks are attempted, including empty cold-start indices.
        assert {call[3] for call in seen} == set(BENCHMARK_INDICES)
        assert db.execute("SELECT * FROM daily_imports").fetchall() == checkpoints
        assert db.execute("SELECT * FROM change_log").fetchall() == changes


def test_batch_scheduler_runs_on_event_loop(tmp_path, monkeypatch):
    import asyncio

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        scheduler = app.state.metadata
        captured = []

        def launch(run):
            assert asyncio.get_running_loop().is_running()
            captured.append(run.options)
            return run.id

        monkeypatch.setattr(scheduler, "launch", launch)
        response = client.post(
            "/api/daily/sync-benchmarks",
            json={"symbols": ["000300.SH", "000905.SH"], "mode": "full"},
        )
        assert response.status_code == 202
        assert captured[0]["symbol"] == "000300.SH,000905.SH"
        assert captured[0]["source"] == "baostock"
        assert captured[0]["mode"] == "full"
        scheduler.jobs["baostock"] = object()
        assert client.post("/api/daily/sync-benchmarks").status_code == 409
        scheduler.jobs.clear()
