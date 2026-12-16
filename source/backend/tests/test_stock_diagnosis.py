import numpy as np
from fastapi.testclient import TestClient

from benchmarks.pipeline import run, sample
from stockfarm.main import app
from stockfarm.services.factors import backtest, diagnosis, portfolio
from stockfarm.services.factors.backtest import evaluate, for_bucket
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories import watchlists
from stockfarm.storage.repositories.bars.daily import store


def test_direction_and_excess():
    x = np.tile(np.arange(30, dtype=float), (200, 1))
    prices = (1 + x / 10000) ** np.arange(200)[:, None]
    for sign in [1, -1]:
        result = for_bucket(evaluate(x * sign, prices, list(range(200)), 1), 5)
        assert result["direction"] == sign
        assert result["score"] == 3
        assert all(result["same"]) and all(result["matches"])
        assert result["signal"] == ("偏多" if sign == 1 else "偏空")
        assert result["segments"][0]["start"] == 120
    assert evaluate(x, prices, list(range(200)), 60) is None
    assert evaluate(x * 0, prices, list(range(200)), 1) is None


def test_stock_diagnosis(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    url = "/api/factors/diagnosis/stock/600000.SH"
    days = sample(tmp_path, 32, 600)
    with store(tmp_path) as db, db:
        db.execute("UPDATE bars_1d SET open=close")
    with connection(tmp_path / "user.db") as db, db:
        gid = db.execute("SELECT id FROM watchlist_groups LIMIT 1").fetchone()[0]
        watchlists.save(db, gid, days[-2], {"600001.SH": "test"})
    for key, formula in [
        ("move", "RET(adj_close,5)"),
        ("entry", "adj_open"),
        ("avg", "MA(adj_close,5)"),
    ]:
        with reg.catalog(tmp_path, True) as db:
            info = reg.register(db, key, key, formula, {})
        run(tmp_path, info["job_id"])
    with TestClient(app) as c:
        r = c.get(url)
        assert r.status_code == 200, r.text
        assert r.json()["missing"] == 1 and not r.json()["items"]
        assert r.json()["highlights"] == []
        report = c.post(url).json()
        assert report["filled"] == 1

        def forbidden(*args):
            raise AssertionError("read must not recompute")

        with monkeypatch.context() as patch:
            patch.setattr(backtest, "panel", forbidden)
            patch.setattr(backtest, "evaluate", forbidden)
            assert c.post(url).json()["filled"] == 0
            assert (
                c.get(url.replace("600000", "600001") + "?horizon=10").json()["items"][
                    0
                ]["test"]["observations"]
                == 23
            )
            off_page = c.get(url + "?page=1").json()
            assert off_page["summary"] == report["summary"]
            assert not off_page["items"]
            assert off_page["highlights"] == report["highlights"]
            assert [row["key"] for row in off_page["highlights"]] == ["move"]

        assert report["count"] == 32
        assert report["total"] == 1
        (move,) = report["items"]
        assert move["key"] == "move"
        assert move["value"] is not None
        assert len(move["test"]["segments"]) == 8
        assert move["test"]["observations"] == 47
        assert c.get(url + "?pool=top2000").json()["count"] == 0
        outside = c.post(url + f"?pool={gid}").json()
        assert outside["count"] == 1 and outside["items"][0]["value"] is None
        with connection(tmp_path / "user.db") as db, db:
            watchlists.save(db, gid, days[-2], {"600000.SH": "changed"})
        changed = c.get(url + f"?pool={gid}").json()
        assert changed["missing"] == 1 and not changed["items"]
        assert c.get(url).json()["missing"] == 0
        with reg.catalog(tmp_path, True) as db:
            db.execute("DELETE FROM diagnosis_results WHERE pool='all' AND key='move'")
        partial = c.get(url).json()
        assert partial["missing"] == 1 and partial["summary"] is None
        assert not partial["highlights"]
        assert c.post(url).json()["filled"] == 1
        assert c.get(url + "?horizon=0").status_code == 409
        assert c.get(url + "?horizon=20").status_code == 409
        assert c.get(url + "?horizon=60").status_code == 409

        with reg.catalog(tmp_path, True) as db:
            db.execute("UPDATE factors SET archived=1 WHERE key='entry'")
        no_price = c.post(url).json()
        assert "adj_open" in no_price["message"]
        assert not no_price["highlights"]
        assert no_price["items"][0]["test"] is None
        assert no_price["items"][0]["value"] == move["value"]
        with reg.catalog(tmp_path, True) as db:
            db.execute("UPDATE factor_releases SET cursor='{}'")
        stale = c.get(url).json()
        assert stale["skipped"] == 1 and not stale["items"]


def test_majority_and_quality_weights():
    def item(avg, hits, score):
        result = for_bucket(
            {
                "win_rates": [0.5],
                "groups": [avg],
                "score": score,
                "segments": [{"means": [avg if i < hits else -avg]} for i in range(8)],
            },
            1,
        )
        return {"test": result}

    def composite(items):
        indexed = [dict(row, key=str(i)) for i, row in enumerate(items)]
        return portfolio.composite(
            indexed,
            {
                (a, b): (0, 32)
                for a in map(str, range(len(items)))
                for b in map(str, range(len(items)))
                if a < b
            },
        )

    rows = [item(0.002, 5, 0), item(-0.001, 6, 2), item(1, 4, 3), item(1, 8, None)]
    result = composite(rows)
    assert result["positive"] == result["negative"] == 1
    np.testing.assert_allclose(result["weighted_excess"], (0.002 * 5 - 0.001 * 18) / 23)
    assert composite(rows[2:])["weighted_excess"] is None
    np.testing.assert_allclose(
        composite([rows[0]] * 12 + [rows[1]])["weighted_excess"],
        (0.002 * 60 - 0.001 * 18) / 78,
    )
    assert composite([item(0.003, 5, 0), item(-0.002, 5, 0)])["weighted_excess"] > 0
    assert composite([item(0.002, 5, 0), item(-0.002, 5, 0)])["weighted_excess"] == 0


def test_equal_weight_groups():
    # Unequal group sizes, so the benchmark must weight each stock equally.
    x = np.tile(np.arange(31, dtype=float), (200, 1))
    prices = (1 + x / 10000) ** np.arange(200)[:, None]
    result = evaluate(x, prices, list(range(200)), 1)
    np.testing.assert_allclose(
        result["groups"],
        (np.array([3, 9.5, 15.5, 21.5, 27.5]) - 15) / 10000,
        atol=1e-12,
    )


def test_market_cap_tag(tmp_path):
    days = sample(tmp_path, 501, 3)
    with store(tmp_path) as db, db:
        db.execute(
            "INSERT INTO meta.instruments(symbol,exchange,code,name,asset_type,status,updated_at) VALUES('430001.BJ','BJ','430001','BJ','STOCK','LISTED',1)"
        )
        bj_id = db.execute(
            "SELECT id FROM meta.instruments WHERE symbol='430001.BJ'"
        ).fetchone()[0]
        db.execute(
            "INSERT INTO meta.instruments(symbol,exchange,code,name,asset_type,status,updated_at) VALUES('688999.SH','SH','688999','UNSLOTTED','STOCK','LISTED',1)"
        )
        unslotted_id = db.execute(
            "SELECT id FROM meta.instruments WHERE symbol='688999.SH'"
        ).fetchone()[0]
        db.execute(
            "INSERT INTO qlib_daily(instrument_id,trade_date,total_mv,factor_base) SELECT id,?,CASE WHEN id IN (?,?) THEN 1000000 ELSE id END,1 FROM meta.instruments",
            (days[-2], bj_id, unslotted_id),
        )
        mapping = dict(
            db.execute(
                "SELECT symbol,id FROM meta.instruments WHERE exchange IN ('SH','SZ') AND symbol<>'688999.SH'"
            )
        )
        _, stamp, members = diagnosis.universe(
            tmp_path, db, "top500", days[-2], mapping
        )
        assert (
            stamp == days[-2]
            and len(members) == 500
            and "600000.SH" not in members
            and "430001.BJ" not in members
            and "688999.SH" not in members
        )
        assert not diagnosis.universe(tmp_path, db, "top500", days[-1], mapping)[2]


def test_index_snapshot_dates(tmp_path, monkeypatch):
    days = sample(tmp_path, 2, 3)
    monkeypatch.setattr(watchlists, "today", lambda: days[-1])
    with connection(tmp_path / "user.db") as db, db:
        assert (
            db.execute(
                "SELECT id FROM watchlist_groups WHERE index_code='000906'"
            ).fetchone()[0]
            == -5
        )
        watchlists.save(db, -1, days[-1], {"600001.SH": "new"})
        watchlists.save(db, 0, days[-1], {"600001.SH": "new"})
    mapping = {"600000.SH": 0, "600001.SH": 1}
    assert not diagnosis.universe(tmp_path, None, "0", days[1], mapping)[2]
    assert diagnosis.universe(tmp_path, None, "-1", days[1], mapping)[1:] == (
        days[-1],
        ["600001.SH"],
    )
    with connection(tmp_path / "user.db") as db, db:
        watchlists.save(db, -1, days[0], {"600000.SH": "old"})
    assert diagnosis.universe(tmp_path, None, "-1", days[1], mapping)[1:] == (
        days[0],
        ["600000.SH"],
    )


def test_pair_filter():
    x = np.arange(26, dtype=float)
    y = -(x**2)
    y[0] = np.nan
    rho, n = portfolio.correlation(x, y)
    assert n == 25 and np.isclose(rho, -1)
    assert portfolio.correlation(x[2:], y[2:]) == (None, 24)
    assert portfolio.correlation(x, x * 0) == (None, 26)

    def row(k, r):
        return {
            "key": k,
            "name": k,
            "test": {
                "signal": "偏多" if r > 0 else "偏空",
                "matches": [True] * 8,
                "score": 2,
                "excess": r,
            },
        }

    rows = [row("b", 0.02), row("c", 0.01), row("a", -0.03), row("d", 0.005)]
    result = portfolio.composite(
        rows, {("a", "b"): (-0.5, 32), ("a", "c"): (0.49, 32), ("a", "d"): (None, 20)}
    )
    assert result["positive"] == result["negative"] == 1
    assert rows[0]["excluded"]["by"] == "a" and rows[3]["excluded"]["rho"] is None
    assert np.isclose(result["weighted_excess"], -0.01)


def test_saved_pairs(tmp_path, monkeypatch):
    sample(tmp_path, 32, 60)
    for key, formula in [
        ("move", "RET(adj_close,5)"),
        ("inverse", "0-RET(adj_close,5)"),
    ]:
        with reg.catalog(tmp_path, True) as db:
            job = reg.register(db, key, key, formula, {})["job_id"]
        run(tmp_path, job)

    def report(fill=False):
        return diagnosis.diagnosis(tmp_path, "600000.SH", "all", 5, 0, fill=fill)

    first = report(True)
    assert first["filled"] == 2 and first["filled_pairs"] == 1 and first["cached"] == 2
    with reg.catalog(tmp_path, True) as db:
        assert db.execute("select count(*) from factor_correlations").fetchone()[0] == 1
        db.execute("delete from factor_correlations")
    assert report()["missing_pairs"] == 1

    def forbidden(*args):
        raise AssertionError("unnecessary computation")

    monkeypatch.setattr(backtest, "panel", forbidden)
    pairs_only = report(True)
    assert (
        pairs_only["missing_pairs"] == 0
        and pairs_only["filled"] == 0
        and pairs_only["filled_pairs"] == 1
    )
    monkeypatch.setattr(portfolio, "correlation", forbidden)
    again = report(True)
    assert again["filled"] == 0 and again["filled_pairs"] == 0
    with reg.catalog(tmp_path, True) as db:
        db.execute("update diagnosis_results set members_hash='stale' where key='move'")
    assert report()["missing_pairs"] == 1 and report()["cached"] == 1
    with reg.catalog(tmp_path, True) as db:
        db.execute("delete from diagnosis_results where key='move'")
        assert db.execute("select count(*) from factor_correlations").fetchone()[0] == 0


def test_recommend_smallest_complete_pool(tmp_path):
    days = sample(tmp_path, 501, 3)
    day = days[-2]
    with store(tmp_path) as db, db:
        mapping = dict(db.execute("SELECT symbol,id FROM meta.instruments"))
        ordered = sorted(mapping, key=mapping.get, reverse=True)
        db.execute(
            "INSERT INTO qlib_daily(instrument_id,trade_date,total_mv,factor_base) SELECT id,?,id,1 FROM meta.instruments",
            (day,),
        )
        with connection(tmp_path / "user.db") as user, user:
            for gid, n in [(-1, 300), (-2, 500), (-4, 50), (0, 1)]:
                watchlists.save(user, gid, day, {s: s for s in ordered[:n]})

        def pick(i):
            return diagnosis.recommended_pool(tmp_path, db, day, mapping, ordered[i])

        assert pick(0) == "-4"
        assert pick(55) == "-1"
        with connection(tmp_path / "user.db") as user, user:
            watchlists.save(user, -1, day, {s: s for s in ordered[:296]})
        assert pick(55) == "-2"
        assert pick(301) == "-2"
        assert pick(500) == "all"
        with connection(tmp_path / "user.db") as user, user:
            watchlists.save(user, -2, day, {s: s for s in ordered[:499]})
        assert pick(301) == "-2"
        with connection(tmp_path / "user.db") as user, user:
            watchlists.save(user, -2, day, {ordered[301]: "partial"})
        assert pick(301) == "top500"


def test_reader_gate_concurrent_and_cancel_safe():
    import asyncio
    import threading

    from stockfarm.workers.factors.scheduler import ReaderGate

    async def scenario():
        gate = ReaderGate()
        entered = threading.Event()
        release = threading.Event()

        def slow_read():
            entered.set()
            release.wait(timeout=5)
            return "done"

        first = asyncio.create_task(gate.run_read(slow_read))
        while not entered.is_set():
            await asyncio.sleep(0.01)

        # Second reader proceeds immediately without waiting for the first.
        second = await asyncio.wait_for(gate.run_read(lambda: "fast"), timeout=1)
        assert second == "fast"

        # Cancelling the awaiting coroutine must not release the read permit early.
        first.cancel()
        try:
            await first
        except asyncio.CancelledError:
            pass

        writer_entered = asyncio.Event()
        second_writer_entered = asyncio.Event()
        queued_reader_entered = asyncio.Event()

        async def writer(flag):
            async with gate.exclusive():
                flag.set()
                await asyncio.sleep(0.02)

        w1 = asyncio.create_task(writer(writer_entered))
        await asyncio.sleep(0.02)
        assert not writer_entered.is_set()

        # Writer-preferring: new reader waits behind waiting writer.
        async def queued_reader():
            async with gate.read():
                queued_reader_entered.set()

        r3 = asyncio.create_task(queued_reader())
        w2 = asyncio.create_task(writer(second_writer_entered))
        await asyncio.sleep(0.02)
        assert not queued_reader_entered.is_set()

        # Once the cancelled thread truly finishes, writers run serially, then reader runs.
        release.set()
        await asyncio.wait_for(asyncio.gather(w1, w2, r3), timeout=2)
        assert (
            writer_entered.is_set()
            and second_writer_entered.is_set()
            and queued_reader_entered.is_set()
        )

    asyncio.run(scenario())


def test_diagnosis_fill_does_not_block_values_query(tmp_path, monkeypatch):
    import threading

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    sample(tmp_path, 32, 80)
    with reg.catalog(tmp_path, True) as db:
        info = reg.register(db, "move", "move", "RET(adj_close,5)", {})
    run(tmp_path, info["job_id"])

    started = threading.Event()
    finish = threading.Event()
    real_supplement = diagnosis.supplement

    def slow_supplement(*args, **kwargs):
        started.set()
        finish.wait(timeout=5)
        return real_supplement(*args, **kwargs)

    monkeypatch.setattr(diagnosis, "supplement", slow_supplement)
    with TestClient(app) as c:
        response_box = {}

        def run_post():
            response_box["post"] = c.post("/api/factors/diagnosis/stock/600000.SH")

        thread = threading.Thread(target=run_post)
        thread.start()
        try:
            assert started.wait(timeout=5)
            query = c.get("/api/factors/move/values?symbol=600000.SH&limit=5")
            assert query.status_code == 200, query.text
            assert query.json()["items"]
        finally:
            finish.set()
            thread.join(timeout=5)
        assert response_box["post"].status_code == 200


def test_diagnosis_fill_remains_serial_after_request_cancellation(monkeypatch):
    import asyncio
    import threading
    from types import SimpleNamespace

    from stockfarm.api import factors as api
    from stockfarm.workers.factors.scheduler import ReaderGate

    async def scenario():
        entered = asyncio.Event()
        finish = threading.Event()
        loop = asyncio.get_running_loop()
        calls = []

        def fill(*args, **kwargs):
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                loop.call_soon_threadsafe(entered.set)
                assert finish.wait(timeout=5)
            return {"filled": len(calls)}

        monkeypatch.setattr(api, "diagnosis", fill)
        worker = SimpleNamespace(
            root=None, readers=ReaderGate(), diagnosis_lock=asyncio.Lock()
        )
        request = SimpleNamespace(
            method="POST", app=SimpleNamespace(state=SimpleNamespace(factors=worker))
        )

        async def post():
            return await api.stock_diagnosis(request, "600000.SH", page=0)

        first = asyncio.create_task(post())
        await asyncio.wait_for(entered.wait(), timeout=2)
        try:
            first.cancel()
            try:
                await first
            except asyncio.CancelledError:
                pass
            assert worker.diagnosis_lock.locked()
            assert await worker.readers.run_read(lambda: "fast") == "fast"

            waiting = asyncio.create_task(post())
            await asyncio.sleep(0)
            waiting.cancel()
            try:
                await waiting
            except asyncio.CancelledError:
                pass
            assert worker.diagnosis_lock.locked() and calls == [1]

            second = asyncio.create_task(post())
            await asyncio.sleep(0)
            assert not second.done() and calls == [1]
        finally:
            finish.set()
        assert await asyncio.wait_for(second, timeout=2) == {"filled": 2}
        assert not worker.diagnosis_lock.locked()

    asyncio.run(scenario())


def test_reader_gate_releases_serial_lock_before_thread_start():
    import asyncio

    import pytest

    from stockfarm.workers.factors.scheduler import ReaderGate

    async def scenario():
        gate = ReaderGate()
        serial_lock = asyncio.Lock()

        def forbidden():
            raise AssertionError("cancelled reader must not start")

        async with gate.exclusive():
            waiting = asyncio.create_task(
                gate.run_read(forbidden, serial_lock=serial_lock)
            )
            await asyncio.sleep(0)
            assert serial_lock.locked()
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            assert not serial_lock.locked()

        def fail():
            raise ValueError("failed read")

        with pytest.raises(ValueError, match="failed read"):
            await gate.run_read(fail, serial_lock=serial_lock)
        assert not serial_lock.locked()
        assert await gate.run_read(lambda: "retry", serial_lock=serial_lock) == "retry"

    asyncio.run(scenario())


def test_top_filters_before_cutoff(tmp_path):
    day = sample(tmp_path, 503, 3)[-2]
    with store(tmp_path) as db, db:
        db.execute("UPDATE meta.instruments SET exchange='BJ' WHERE id=503")
        db.execute(
            "UPDATE meta.instruments SET symbol='300114.SZ',exchange='SZ' WHERE id=501"
        )
        db.execute(
            "INSERT INTO qlib_daily(instrument_id,trade_date,total_mv,factor_base) SELECT id,?,id,1 FROM meta.instruments",
            (day,),
        )
        mapping = dict(
            db.execute("SELECT symbol,id FROM meta.instruments WHERE id!=502")
        )
        mapping["302132.SZ"] = 501
        _, _, members = diagnosis.universe(tmp_path, db, "top500", day, mapping)
        assert len(members) == 500 and "600000.SH" in members


def test_small_index_gap():
    from stockfarm.providers.csindex import parse

    rows = [
        ["20261215", "000300", "", "", str(600000 + i), "sample", "", "上海证券交易所"]
        for i in range(299)
    ]
    assert len(parse("000300", rows)[1]) == 299
    with np.testing.assert_raises(ValueError):
        parse("000300", rows[:296])


def test_prepare_from_dashboard(tmp_path, monkeypatch):
    from test_factor_worker import wait_for

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    sample(tmp_path, 32, 600)
    with store(tmp_path) as db, db:
        db.execute("UPDATE bars_1d SET open=close")
    url = "/api/factors/diagnosis/stock/600000.SH?pool=auto"
    prepare = "/api/factors/diagnosis/prepare"
    with TestClient(app) as c:
        assert c.get(url).json()["presets"] == 9
        assert not c.get("/api/factors").json()["items"]
        jobs = c.post(prepare).json()
        assert len(jobs) == 9, jobs
        assert {j["job_id"] for j in c.post(prepare).json()} <= {
            j["job_id"] for j in jobs
        }
        for job in jobs:
            wait_for(tmp_path, job["key"])
        r = c.post(url).json()
        assert r["price_release"] and r["filled"] == 8 and r["presets"] == 0
        assert all(row["test"] for row in r["items"])
        assert c.post(prepare).json() == []
        assert c.post(url).json()["filled"] == 0


def test_prepare_preserves_custom(tmp_path):
    from stockfarm.services.factors import presets

    sample(tmp_path, 32, 60)
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "return_open", "custom", "RET(adj_close,20)", {})
    run(tmp_path, job["job_id"])
    jobs = presets.prepare(tmp_path)
    assert "diagnosis_open" in {j["key"] for j in jobs}
    with reg.catalog(tmp_path) as db:
        assert reg.defaults(db)["return_open"] == job["version_id"]
