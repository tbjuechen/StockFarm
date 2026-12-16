import time

from fastapi.testclient import TestClient
from test_factor_market import populate

from stockfarm.main import app
from stockfarm.services.factors.results import values
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import changed


def wait_for(root, key, old=None):
    end = time.monotonic() + 12
    while time.monotonic() < end:
        with reg.catalog(root) as db:
            info = next(v for v in reg.versions(db) if v["key"] == key)
        if info["state"] == "succeeded" and info["current_release"] != old:
            return info
        assert info["state"] != "failed", info["error"]
        time.sleep(0.03)
    raise AssertionError(info)


def test_recover_auto_update(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_FACTOR_AUTO", "1")
    populate(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        reg.register(db, "avg", "均线", "MA(close,2)", {})
        db.execute("UPDATE factor_jobs SET state='running',run_id='lost'")
    with TestClient(app) as client:
        first = wait_for(tmp_path, "avg")
        assert client.get("/api/processes/" + first["run_id"]).json()["datasets"] == [
            "factor"
        ]
    with reg.catalog(tmp_path, True) as db:
        reg.register(db, "twice", "两倍", "2*avg", reg.defaults(db))
    with store(tmp_path) as db, db:
        db.execute("UPDATE bars_1d SET close=110000 WHERE trade_date=20261211")
        changed(db, "prices", 20261211, 20261211)
    with TestClient(app):
        wait_for(tmp_path, "twice")
        wait_for(tmp_path, "avg", first["current_release"])
        assert values(tmp_path, "twice")["items"][0]["value"] == 21
        assert app.state.processes.history.metadata_result() is None


def test_batch_recovers_after_cancellation(tmp_path, monkeypatch):
    import asyncio

    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History
    from stockfarm.workers.factors.scheduler import FactorWorker
    from stockfarm.workers.metadata.scheduler import MetadataScheduler

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        for key in ("alpha", "beta", "gamma"):
            reg.register(db, key, key, "close", {})

    async def run():
        manager = ProcessManager(History(tmp_path / "system.db"))
        worker = FactorWorker(MetadataScheduler(manager), workers=1)
        try:
            task = asyncio.create_task(worker.process_queue())
            while not worker.current and not task.done():
                await asyncio.sleep(0)
            assert worker.current.cancel()
            await asyncio.wait_for(task, 12)
            cancelled, b, c = manager.runs.values()
            assert cancelled.state == "cancelled"
            assert b.state == c.state == "succeeded" and b.pid == c.pid
            assert cancelled.pid != b.pid
            with reg.catalog(tmp_path) as db:
                versions = {v["key"]: v for v in reg.versions(db)}
                assert not versions["alpha"]["current_release"]
                assert versions["alpha"]["state"] == "cancelled"
        finally:
            await worker.close_pool()

    asyncio.run(run())


def test_same_cursor_rebuild_propagates_and_start_date_invalidates(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_FACTOR_AUTO", "1")
    populate(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        reg.register(db, "original", "原值", "close", {})
    with TestClient(app):
        original = wait_for(tmp_path, "original")
    with reg.catalog(tmp_path, True) as db:
        reg.register(db, "double", "两倍", "original * 2", reg.defaults(db))
    with TestClient(app):
        first = wait_for(tmp_path, "double")
    with store(tmp_path) as db, db:
        # Simulate an out-of-band repair followed by a manual full rebuild.
        db.execute("UPDATE bars_1d SET close=110000 WHERE trade_date=20261211")
    with reg.catalog(tmp_path, True) as db:
        reg.enqueue(db, original["id"], "full")
    with TestClient(app):
        second = wait_for(tmp_path, "double", first["current_release"])
        assert values(tmp_path, "double")["items"][0]["value"] == 22
    monkeypatch.setenv("STOCKFARM_FACTOR_START", "20261211")
    with TestClient(app):
        newest = wait_for(tmp_path, "double", second["current_release"])
        assert newest["first_date"] == 20261211


def test_restart_cleans_abandoned_blocks_and_pending_files(tmp_path, monkeypatch):
    from test_factor_engine import start

    from stockfarm.services.factors.engine import publish
    from stockfarm.storage.repositories import tiles

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        one = reg.register(db, "keep", "保留", "close", {})
        two = reg.register(db, "discard", "删除", "close", {})
    for job in (one, two):
        publish(tmp_path, start(tmp_path, job["job_id"]))
    with reg.catalog(tmp_path, True) as db:
        reg.remove(db, "discard")
        interrupted = reg.enqueue(db, one["version_id"], "full")
    orphan = start(tmp_path, interrupted)[3][202612][0]
    old = values(tmp_path, "keep")["release_id"]
    with TestClient(app):
        wait_for(tmp_path, "keep", old)
        assert not tiles.path(tmp_path, two["version_id"]).exists()
        with tiles.blocks(tmp_path, one["version_id"]) as db:
            assert not db.execute(
                "SELECT 1 FROM tiles WHERE block=?", (orphan,)
            ).fetchone()
        assert values(tmp_path, "keep", release_id=old)["items"][0]["value"] == 10


def test_busy_commit_requeues_without_unknown_state(tmp_path, monkeypatch):
    import asyncio
    import os

    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History
    from stockfarm.workers.factors.scheduler import COMMAND, FactorWorker
    from stockfarm.workers.metadata.scheduler import MetadataScheduler

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "retry_me", "重试", "close", {})

    async def run():
        manager = ProcessManager(History(tmp_path / "system.db"))
        scheduler = MetadataScheduler(manager)
        worker = FactorWorker(scheduler)
        scheduler.running = True
        child = await asyncio.create_subprocess_exec(
            *COMMAND,
            "batch",
            env=worker.env,
            start_new_session=os.name == "posix",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        await worker.execute(job, child)
        first = next(iter(manager.runs.values()))
        assert first.state == "failed"
        assert first.error_code == "STALE_INPUT"
        with reg.catalog(tmp_path) as db:
            info = reg.job_info(db, job["job_id"])
            assert info["state"] == "queued" and info["error"] is None
        scheduler.running = False
        try:
            await asyncio.wait_for(worker.process_queue(), 12)
            with reg.catalog(tmp_path) as db:
                info = reg.job_info(db, job["job_id"])
                assert info["state"] == "succeeded"
        finally:
            await worker.close_pool()

    asyncio.run(run())


def test_multi_worker_dag_parallel_and_resident_reuse(tmp_path, monkeypatch):
    import asyncio

    from benchmarks.pipeline import add, sample
    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History
    from stockfarm.workers.factors.scheduler import FactorWorker
    from stockfarm.workers.metadata.scheduler import MetadataScheduler

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    days = sample(tmp_path, 4, 40)
    with reg.catalog(tmp_path, True) as db:
        up = {}
        for i in range(4):
            up[f"u{i}"] = reg.register(db, f"u{i}", f"上{i}", f"close * {i + 1}", {})[
                "version_id"
            ]

    async def run():
        manager = ProcessManager(History(tmp_path / "system.db"))
        worker = FactorWorker(MetadataScheduler(manager), workers=3)
        worker.auto = True
        try:
            await asyncio.wait_for(worker.process_queue(), 15)
            first_pids = {r.pid for r in manager.runs.values()}
            assert len(first_pids) >= 2
            assert all(r.state == "succeeded" for r in manager.runs.values())
            # Register two downstream factors depending on distinct upstream pairs.
            with reg.catalog(tmp_path, True) as db:
                defs = reg.defaults(db)
                reg.register(
                    db, "d0", "下0", "u0 + u1", {"u0": defs["u0"], "u1": defs["u1"]}
                )
                reg.register(
                    db, "d1", "下1", "u2 + u3", {"u2": defs["u2"], "u3": defs["u3"]}
                )
            add(tmp_path, days[-1:], 4)
            before_count = len(manager.runs)
            await asyncio.wait_for(worker.process_queue(), 15)
            second_runs = list(manager.runs.values())[before_count:]
            assert len(second_runs) == 6
            assert all(r.state == "succeeded" for r in second_runs)
            # Resident workers are reused across batches without respawning.
            assert {r.pid for r in second_runs} <= first_pids
            d0_val = values(tmp_path, "d0", "600000.SH")["items"][-1]["value"]
            u0_val = values(tmp_path, "u0", "600000.SH")["items"][-1]["value"]
            assert d0_val == u0_val * 3
            await worker.drain()
            assert not worker.active_pids()
        finally:
            await worker.close_pool()

    asyncio.run(run())


def test_parallel_full_rebuilds_with_distinct_cached_fields(tmp_path, monkeypatch):
    import asyncio

    from benchmarks.pipeline import sample
    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History
    from stockfarm.workers.factors.scheduler import FactorWorker
    from stockfarm.workers.metadata.scheduler import MetadataScheduler

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        factors = [
            reg.register(db, key, key, formula, {})
            for key, formula in (
                ("price", "MA(adj_close,5)"),
                ("vol", "MA(volume,5)"),
                ("high_price", "high"),
            )
        ]

    async def run():
        manager = ProcessManager(History(tmp_path / "system.db"))
        worker = FactorWorker(MetadataScheduler(manager), workers=3)
        worker.auto = False
        try:
            await asyncio.wait_for(worker.process_queue(), 15)
            expected = {
                item["key"]: values(tmp_path, item["key"], "600000.SH")["items"]
                for item in factors
            }
            for _ in range(3):
                with reg.catalog(tmp_path, True) as db:
                    for item in factors:
                        reg.enqueue(db, item["version_id"], "full")
                await asyncio.wait_for(worker.process_queue(), 15)
                assert all(r.state == "succeeded" for r in manager.runs.values())
                for key, items in expected.items():
                    assert values(tmp_path, key, "600000.SH")["items"] == items
            assert len(manager.runs) == 12
        finally:
            await worker.close_pool()

    asyncio.run(run())


def test_claim_keeps_latest_job_and_respects_cancellation(tmp_path):
    from stockfarm.workers.factors.scheduler import claim_jobs

    populate(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        item = reg.register(db, "price", "price", "close", {})
        newer = reg.enqueue(db, item["version_id"], "full")
    jobs, _, _ = claim_jobs(tmp_path, True)
    assert [job["job_id"] for job in jobs] == [newer]
    with reg.catalog(tmp_path, True) as db:
        assert reg.job_info(db, item["job_id"])["state"] == "cancelled"
        db.execute(
            "UPDATE factor_jobs SET state='cancelled',target=NULL WHERE id=?", (newer,)
        )
    assert not claim_jobs(tmp_path, True)[0]


def test_retry_is_bounded_and_cancel_has_priority(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    import asyncio
    from types import SimpleNamespace

    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History
    from stockfarm.workers.factors.scheduler import FactorWorker, next_job
    from stockfarm.workers.metadata.scheduler import MetadataScheduler

    populate(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        reg.register(db, "price", "price", "close", {})

    async def exercise():
        manager = ProcessManager(History(tmp_path / "system.db"))
        worker = FactorWorker(MetadataScheduler(manager), workers=1)
        child = SimpleNamespace(returncode=1)
        cancelling = False

        async def fail(run, *args, **kwargs):
            run.error_code = "STALE_INPUT"
            if cancelling:
                run.cancel()
            run.finish("failed", "stale snapshot")

        monkeypatch.setattr(manager, "execute", fail)
        job = next_job(tmp_path, False)
        for attempt in range(4):
            await worker.execute(job, child)
            with reg.catalog(tmp_path) as db:
                assert reg.job_info(db, job["job_id"])["state"] == (
                    "queued" if attempt < 3 else "failed"
                )
            if attempt < 3:
                assert worker.retries[job["job_id"]][1] > time.monotonic()
        assert not worker.retries
        with reg.catalog(tmp_path, True) as db:
            db.execute(
                "UPDATE factor_jobs SET state='queued' WHERE id=?", (job["job_id"],)
            )
        cancelling = True
        await worker.execute(job, child)
        with reg.catalog(tmp_path) as db:
            assert reg.job_info(db, job["job_id"])["state"] == "cancelled"
        assert not worker.retries

    asyncio.run(exercise())


def test_worker_reports_structured_progress_and_job_endpoint(tmp_path, monkeypatch):
    import asyncio

    from benchmarks.pipeline import sample
    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History
    from stockfarm.workers.factors.scheduler import FACTOR_STAGES, FactorWorker
    from stockfarm.workers.metadata.scheduler import MetadataScheduler

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        a = reg.register(db, "a_mom", "A动量", "MA(close, 5)", {})
        b = reg.register(db, "b_vol", "B量能", "MA(volume, 5)", {})

    async def run():
        manager = ProcessManager(History(tmp_path / "system.db"))
        worker = FactorWorker(MetadataScheduler(manager), workers=2)
        worker.auto = False
        try:
            await asyncio.wait_for(worker.process_queue(), 15)
            runs = list(manager.runs.values())
            assert len(runs) == 2
            for r in runs:
                assert r.state == "succeeded"
                assert r.stages == FACTOR_STAGES
                # Both warm-cache (step 0) and monthly compute (step 1) transfers recorded.
                assert (
                    0 in r.transfers
                    and r.transfers[0]["rows"] == r.transfers[0]["total"]
                )
                assert r.transfers[0]["unit"] == "month"
                assert (
                    1 in r.transfers
                    and r.transfers[1]["rows"] == r.transfers[1]["total"]
                )
                assert r.transfers[1]["unit"] == "month"
        finally:
            await worker.close_pool()

    asyncio.run(run())

    # Verify /api/factors/jobs/{job} exposes live progress when a run is registered.
    with TestClient(app) as client:
        with reg.catalog(tmp_path, True) as db:
            job_id = reg.enqueue(db, a["version_id"], "full")
            run = app.state.processes.register(
                "因子 · a_mom", "因子队列", list(FACTOR_STAGES), ("factor",)
            )
            run.state = "running"
            run.progress(
                {
                    "step": 0,
                    "message": "同步行情缓存 202611 · 2/4 个月",
                    "transfer": {
                        "rows": 2,
                        "total": 4,
                        "unit": "month",
                        "phase": "cache",
                    },
                }
            )
            db.execute(
                "UPDATE factor_jobs SET run_id=?,state='running' WHERE id=?",
                (run.id, job_id),
            )
        resp = client.get(f"/api/factors/jobs/{job_id}").json()
        assert resp["progress"]["stage"] == "准备行情缓存"
        assert resp["progress"]["percent"] == 50.0
        assert "2/4 个月" in resp["progress"]["message"]
        with reg.catalog(tmp_path, True) as db:
            db.execute("UPDATE factor_jobs SET state='cancelled' WHERE id=?", (job_id,))
        run.finish("cancelled", "测试结束")
        assert b["job_id"]


def test_warm_cache_cancellation_cleans_up_prepared_runs(tmp_path, monkeypatch):
    import asyncio

    from benchmarks.pipeline import sample
    from stockfarm.services.factors import panel_cache
    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History
    from stockfarm.workers.factors.scheduler import FactorWorker
    from stockfarm.workers.metadata.scheduler import MetadataScheduler

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        jobs = [
            reg.register(db, "c1", "C1", "close", {}),
            reg.register(db, "c2", "C2", "volume", {}),
        ]

    async def run():
        manager = ProcessManager(History(tmp_path / "system.db"))
        worker = FactorWorker(MetadataScheduler(manager), workers=2)
        worker.auto = False
        orig_sync = panel_cache.sync

        def cancel_mid_sync(*args, **kwargs):
            for active_run in list(worker.active_runs.values()):
                active_run.cancel()
            return orig_sync(*args, **kwargs)

        monkeypatch.setattr(panel_cache, "sync", cancel_mid_sync)
        try:
            await asyncio.wait_for(worker.process_queue(), 15)
            assert not worker.active_runs
            runs = list(manager.runs.values())
            assert len(runs) == 2
            assert all(r.state == "cancelled" for r in runs)
            with reg.catalog(tmp_path) as db:
                for item in jobs:
                    assert reg.job_info(db, item["job_id"])["state"] == "cancelled"
        finally:
            await worker.close_pool()

    asyncio.run(run())


def test_single_factor_sharded_parallel_matches_serial_across_month_boundaries(
    tmp_path, monkeypatch
):
    import asyncio

    from benchmarks.pipeline import sample
    from stockfarm.services.factors.engine import compute, publish
    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History
    from stockfarm.workers.factors.scheduler import FactorWorker
    from stockfarm.workers.metadata.scheduler import MetadataScheduler

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_FACTOR_CACHE_AUTO", "0")
    # 280 trading days span ~14 months -> 3 shards of <= 6 months each.
    sample(tmp_path, 6, 280)
    expr = "RANK(MA(adj_close, 20) / MA(adj_close, 60) - 1)"
    with reg.catalog(tmp_path, True) as db:
        reg.register(db, "sharded_mom", "分片动量", expr, {})
        serial = reg.register(db, "serial_mom", "串行动量", expr, {})
        db.execute(
            "UPDATE factor_jobs SET state='running',run_id=? WHERE id=?",
            (reg.uid(), serial["job_id"]),
        )

    publish(tmp_path, compute(tmp_path, serial["job_id"]))

    async def run():
        manager = ProcessManager(History(tmp_path / "system.db"))
        worker = FactorWorker(MetadataScheduler(manager), workers=3)
        worker.auto = False
        try:
            await asyncio.wait_for(worker.process_queue(), 20)
            runs = list(manager.runs.values())
            assert len(runs) == 1
            r = runs[0]
            assert r.state == "succeeded"
            assert 1 in r.transfers
            assert r.transfers[1]["rows"] == r.transfers[1]["total"]
            assert r.transfers[1]["total"] >= 12
            alive_pids = [s["pid"] for s in worker.slot_snapshot() if s["alive"]]
            assert len(alive_pids) >= 2
        finally:
            await worker.close_pool()

    asyncio.run(run())

    for code in ("600000.SH", "600001.SH", "600005.SH"):
        assert (
            values(tmp_path, "sharded_mom", code)["items"]
            == values(tmp_path, "serial_mom", code)["items"]
        )
