import asyncio
from itertools import pairwise
from time import monotonic, sleep

import httpx
import pytest
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.providers.tencent.intraday import parse
from stockfarm.services.realtime import collector, intraday


def http_error(status_code, url):
    request = httpx.Request("GET", url)
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(
        f"HTTP {status_code}", request=request, response=response
    )


def test_minutes():
    code = "sz000001"
    q = [""] * 39
    q[2:7] = ["000001", "10.2", "10", "10.1", "12"]
    q[30] = "20260105130100"
    q[33:35] = ["10.3", "10"]
    q[37:39] = ["1.2", "2"]
    rows = ["0930 10.1 10 10100", "1301 10.2 12 12140", "1501 10 13 13140"]
    data = {
        "data": {code: {"qt": {code: q}, "data": {"date": "20260105", "data": rows}}}
    }
    result = parse(data, code)
    assert result["bar"]["limit_up"] is None
    q.extend([""] * 8 + ["11", "9"])
    assert parse(data, code)["bar"]["limit_up"] == 11
    assert parse(data, code)["bar"]["limit_down"] == 9
    for invalid in ("", "NaN", "10.1", None):
        q[47] = invalid
        assert parse(data, code)["bar"]["limit_down"] is None
    assert result["bar"]["turnover"] == 12000
    assert result["bar"]["turnover_rate"] == 0.02
    assert result["bar"]["volume"] == 1200
    a, b = result["points"]
    assert (a["volume"], b["volume"], a["average"]) == (1000, 200, 10.1)
    q[38] = ""
    assert parse(data, code)["bar"]["turnover_rate"] is None
    for field, bad in [(3, "nan"), (6, "-1"), (30, ""), (37, "inf"), (38, "-1")]:
        old = q[field]
        q[field] = bad
        with pytest.raises(ValueError):
            parse(data, code)
        q[field] = old
    data["data"][code]["qt"][code] = q[:38]
    with pytest.raises(ValueError, match="incomplete"):
        parse(data, code)
    data["data"][code]["qt"][code] = q
    rows[1] = "1301 10.2 9 12140"
    with pytest.raises(ValueError):
        parse(data, code)


def test_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")

    async def offline(*args):
        raise ValueError

    monkeypatch.setattr(intraday, "fetch", offline)
    with TestClient(app) as client:
        assert client.post("/api/intraday/000001.SZ/heartbeat").status_code == 404
        body = client.post("/api/intraday/000001.SH/heartbeat").json()
        assert body["snapshot"] is None
        assert body["source"] is None
        assert body["status"]["total_nodes"] == 3


def test_heartbeat_restores_local_snapshot_after_api_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    symbol = "000001.SH"
    code = "sh000001"
    heartbeat = f"/api/intraday/{symbol}/heartbeat"
    q = [""] * 39
    q[2:7] = ["000001", "10.2", "10", "10.1", "12"]
    q[30] = "20261211130100"
    q[33:35] = ["10.3", "10"]
    q[37:39] = ["1.2", "2"]
    snapshot = parse(
        {
            "data": {
                code: {
                    "qt": {code: q},
                    "data": {
                        "date": "20261211",
                        "data": ["0930 10.1 10 10100", "1301 10.2 12 12140"],
                    },
                }
            }
        },
        code,
    )
    online = True

    async def fetch(client, requested, url):
        assert requested == symbol
        if not online:
            raise httpx.ConnectError("offline")
        return snapshot

    async def closed():
        return False

    def await_source(client, source, *, version="", error=False):
        deadline = monotonic() + 3
        while True:
            response = client.post(heartbeat, params={"version": version})
            assert response.status_code == 200
            body = response.json()
            if body["source"] == source and body["error"] == error:
                return body
            assert monotonic() < deadline, body
            sleep(0.01)

    monkeypatch.setattr(intraday, "fetch", fetch)
    with TestClient(app) as client:
        monkeypatch.setattr(app.state.market_hours, "is_open", closed)
        assert client.get("/api/processes/history?performance=true").json()["resident"][
            "market"
        ]["paused"]
        first = await_source(client, "tencent")
        assert first["snapshot"] == snapshot
        assert first["version"]
        online = False
        fallback = await_source(client, "local", version=first["version"], error=True)
        assert fallback["version"] == first["version"]
        assert fallback["snapshot"] is None

    with TestClient(app) as client:
        restored = await_source(client, "local", error=True)
        assert restored["snapshot"] == first["snapshot"]
        assert restored["version"]


def test_shared_polling_and_expiry(monkeypatch):
    async def run():
        feed = intraday.IntradayFeed(
            interval=0.01,
            ttl=0.06,
            endpoints=(("n1", "https://n1.example"),),
            jitter=0.0,
            node_cooldown=0.0,
        )
        calls = []

        async def fake(client, symbol, url):
            calls.append((symbol, url))
            return {
                "bar": {"trade_date": 20260105},
                "time": "10:00:00" if len(calls) == 1 else "09:30:00",
            }

        monkeypatch.setattr(intraday, "fetch", fake)
        try:
            feed.heartbeat("000001.SZ")
            feed.heartbeat("000001.SZ")
            assert len(feed.tasks) == 1
            await asyncio.sleep(0.025)
            state = feed.heartbeat("000001.SZ")
            assert state["error"] and state["snapshot"]["time"] == "10:00:00"
            assert state["status"]["last_error"] == "行情时间倒退"
            assert feed.heartbeat("000001.SZ", state["version"])["snapshot"] is None
            await asyncio.wait_for(asyncio.gather(*feed.tasks), timeout=1)
            assert not feed.active
        finally:
            await feed.close()

    asyncio.run(run())


def test_node_failover_and_waf_cooldown(monkeypatch):
    async def run():
        endpoints = (
            ("node-a", "https://a.example"),
            ("node-b", "https://b.example"),
            ("node-c", "https://c.example"),
        )
        feed = intraday.IntradayFeed(
            interval=0.01,
            ttl=0.12,
            endpoints=endpoints,
            jitter=0.0,
            rate_limit_cooldown=10.0,
        )
        seen = []
        # Deterministic shuffle that puts the 501 node first on round 1.
        monkeypatch.setattr(intraday.random, "shuffle", lambda items: None)

        async def fake(client, symbol, url):
            seen.append(url)
            if url == "https://a.example":
                raise http_error(501, url)
            return {"bar": {"trade_date": 20260105}, "time": "10:00:00"}

        monkeypatch.setattr(intraday, "fetch", fake)
        try:
            feed.heartbeat("600129.SH")
            await asyncio.sleep(0.035)
            state = feed.heartbeat("600129.SH")
            assert not state["error"]
            assert state["snapshot"]["time"] == "10:00:00"
            assert state["status"]["state"] == "ok"
            assert state["status"]["node"] == "node-b"
            assert state["status"]["healthy_nodes"] == 2
            assert state["status"]["total_nodes"] == 3
            nodes = {n["name"]: n for n in state["status"]["nodes"]}
            assert nodes["node-a"]["state"] == "cooldown"
            assert nodes["node-a"]["cooldown"] > 0
            assert "501" in nodes["node-a"]["error"]
            assert nodes["node-b"]["state"] == "ok"
            # Blocked node-a was only attempted once and stayed in cooldown afterwards.
            assert seen.count("https://a.example") == 1
            assert seen.count("https://b.example") >= 2
        finally:
            await feed.close()

    asyncio.run(run())


def test_backoff_jitter_and_expiry_during_backoff(monkeypatch):
    async def run():
        endpoints = (
            ("node-a", "https://a.example"),
            ("node-b", "https://b.example"),
        )
        feed = intraday.IntradayFeed(
            interval=0.05,
            ttl=0.08,
            endpoints=endpoints,
            jitter=0.25,
            max_backoff=5.0,
            rate_limit_cooldown=2.0,
        )
        calls = 0

        async def fake(client, symbol, url):
            nonlocal calls
            calls += 1
            raise http_error(501, url)

        monkeypatch.setattr(intraday, "fetch", fake)
        try:
            feed.heartbeat("600129.SH")
            await asyncio.sleep(0.02)
            state = feed.heartbeat("600129.SH")
            assert state["error"]
            assert state["status"]["state"] == "backoff"
            assert state["status"]["failures"] == 1
            assert state["status"]["healthy_nodes"] == 0
            assert state["status"]["retry_in"] > 0
            assert "501" in state["status"]["last_error"]
            # Even while backing off for seconds, stopping heartbeats must expire promptly.
            await asyncio.wait_for(asyncio.gather(*feed.tasks), timeout=0.5)
            assert not feed.active
            assert calls == 2
        finally:
            await feed.close()

    asyncio.run(run())


def test_random_node_distribution(monkeypatch):
    feed = intraday.IntradayFeed(
        interval=1.0,
        endpoints=(
            ("node-a", "https://a.example"),
            ("node-b", "https://b.example"),
            ("node-c", "https://c.example"),
        ),
        jitter=0.3,
    )
    first_picks = {feed._candidates(0.0)[0].name for _ in range(40)}
    assert len(first_picks) > 1
    delays = {round(feed._jittered(1.0), 4) for _ in range(20)}
    assert len(delays) > 1
    assert all(0.7 <= d <= 1.3 for d in delays)
    asyncio.run(feed.close())


def test_shanghai_sessions_and_calendar_refresh(tmp_path):
    from datetime import datetime

    from stockfarm.services.realtime.session import MarketHours
    from stockfarm.storage.backends.sqlite import connection, initialize_databases

    initialize_databases(tmp_path)
    path = tmp_path / "metadata.db"
    hours = MarketHours(path)

    async def run():
        async def opened(timestamp):
            return await hours.is_open(datetime.fromisoformat(timestamp))

        # Workday fallback before the calendar has arrived. Inputs are UTC.
        assert not await opened("2026-12-11T01:14:59Z")
        assert await opened("2026-12-11T01:15:00Z")
        assert await opened("2026-12-11T03:29:59Z")
        assert not await opened("2026-12-11T03:30:00Z")
        assert not await opened("2026-12-11T04:59:59Z")
        assert await opened("2026-12-11T05:00:00Z")
        assert not await opened("2026-12-11T07:00:00Z")
        assert not await opened("2026-12-13T02:00:00Z")
        assert await opened("2026-10-01T02:00:00Z")
        with connection(path) as db, db:
            db.execute("""INSERT INTO trading_calendar(exchange,trade_date,is_open)
                        VALUES ('SH',20261001,0)""")
        assert not await opened("2026-10-01T02:01:00Z")

    asyncio.run(run())


def test_detail_polls_during_closed_session(monkeypatch):
    async def run():
        feed = intraday.IntradayFeed(interval=0.05, ttl=0.25, jitter=0.0)
        fetched = asyncio.Queue()

        async def fake(*args):
            fetched.put_nowait(feed.closed)
            return {"bar": {"trade_date": 20261211}, "time": "15:00:00"}

        monkeypatch.setattr(intraday, "fetch", fake)
        symbol = "000001.SH"
        try:
            feed.closed = True
            state = feed.heartbeat(symbol)
            assert state["status"]["state"] == "connecting"
            assert await asyncio.wait_for(fetched.get(), timeout=0.5) is True
            state = feed.heartbeat(symbol)
            assert state["source"] == "tencent"
            assert state["snapshot"]["time"] == "15:00:00"
            sub = feed.active[symbol]
            assert 0 < sub.next_attempt - intraday.monotonic() <= feed.interval
            await asyncio.wait_for(asyncio.gather(*feed.tasks), timeout=0.5)
            assert not feed.active
        finally:
            await feed.close()

    asyncio.run(run())


class FakeMarket:
    def __init__(self):
        self.manual = False

    async def close(self):
        pass

    def set_manual(self, enabled):
        self.manual = enabled

    def summary(self):
        return {"manual": self.manual, "paused": not self.manual, "alive": True}


def test_override_controls_market_process_only_when_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    opened = False

    async def session():
        return opened

    override = "/api/intraday/override?enabled="
    with TestClient(app) as client:
        monkeypatch.setattr(app.state.market_hours, "is_open", session)
        app.state.market = fake = FakeMarket()
        state = client.post(override + "true").json()
        assert state["manual"] and not state["paused"] and fake.manual
        assert not client.post(override + "false").json()["manual"]
        opened = True
        assert client.post(override + "true").status_code == 409
        resident = client.get("/api/processes/history?performance=true").json()
        assert resident["resident"]["market"]["alive"]
        assert resident["resident"]["intraday"]["closed"] is False


def test_collector_manual_override_resets_at_open():
    async def run():
        c = collector.MarketCollector()
        c._session(True)
        assert c.paused
        c.set_manual(True)
        assert c.manual and not c.paused
        c._session(False)
        assert not c.manual and not c.paused
        c.set_manual(True)
        assert not c.manual
        await c.close()

    asyncio.run(run())


def test_fetch_batch_parses_quotes_and_skips_suspended():
    from stockfarm.providers.tencent.intraday import BATCH_SIZE, fetch_batch

    q = [""] * 49
    q[2:7] = ["600000", "10.2", "10", "10.1", "12"]
    q[30] = "20261211143000"
    q[33:35] = ["10.3", "10"]
    q[37:39] = ["1.2", "2"]
    q[47:49] = ["11", "9"]
    valid_line = f'v_sh600000="1~浦发银行~{"~".join(q[2:])}";'
    suspended = ["000001", "0.00", "10.00", "0.00", "0"] + [""] * 34
    suspended[28] = "20261211143000"
    suspended_line = f'v_sz000001="51~平安银行~{"~".join(suspended)}";'
    payload = (valid_line + "\n" + suspended_line).encode("gbk")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "qt.gtimg.cn"
        assert request.url.path == "/q=sh600000,sz000001"
        return httpx.Response(200, content=payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await fetch_batch(
                client, ["600000.SH", "000001.SZ"], "qt.gtimg.cn"
            )
            assert list(result) == ["600000.SH"]
            bar = result["600000.SH"]["bar"]
            assert (
                bar["close"],
                bar["volume"],
                bar["limit_up"],
                bar["limit_down"],
            ) == (
                10.2,
                1200,
                11.0,
                9.0,
            )
            with pytest.raises(ValueError, match="invalid batch size"):
                await fetch_batch(client, [], "qt.gtimg.cn")
            with pytest.raises(ValueError, match="invalid batch size"):
                await fetch_batch(
                    client,
                    [f"{i:06d}.SH" for i in range(BATCH_SIZE + 1)],
                    "qt.gtimg.cn",
                )

    asyncio.run(run())


def test_market_pool_rotation_and_reload():
    from stockfarm.services.realtime.market import MarketPool

    pool = MarketPool(batch_size=2)
    pool.reload(["000001.SZ", "000002.SZ", "600000.SH", "600004.SH", "600006.SH"])
    assert pool.batch() == ["000001.SZ", "000002.SZ"]
    assert pool.batch() == ["600000.SH", "600004.SH"]
    pool.snapshots["000001.SZ"] = {"time": "10:00:00", "bar": {"trade_date": 20261211}}
    pool.snapshots["600006.SH"] = {"time": "10:00:00", "bar": {"trade_date": 20261211}}
    # Reload removes delisted 000001.SZ and appends new 600009.SH without resetting position.
    pool.reload(["000002.SZ", "600000.SH", "600004.SH", "600006.SH", "600009.SH"])
    assert "000001.SZ" not in pool.snapshots
    assert "600006.SH" in pool.snapshots
    assert pool.batch() == ["600006.SH", "000002.SZ"]
    assert pool.batch() == ["600000.SH", "600004.SH"]
    assert pool.batch() == ["600009.SH", "600006.SH"]


def test_market_batch_qps_and_detail_isolation(monkeypatch):
    async def run():
        clock_interval = 0.08
        feed = intraday.IntradayFeed(
            interval=0.01,
            ttl=0.5,
            endpoints=(("node-a", "https://node-a"), ("node-b", "https://node-b")),
            jitter=0.0,
            rate_limit_cooldown=10.0,
        )
        market = collector.MarketCollector(
            batch_endpoints=("node-a", "node-b"),
            batch_size=2,
            clock_interval=clock_interval,
            jitter=0.0,
            rate_limit_cooldown=10.0,
        )
        symbol = "600000.SH"
        market.market.reload([symbol, "600004.SH", "600006.SH"])
        batch_calls = []
        detail_calls = []
        batch_snapshot = {
            "time": "10:00:00",
            "bar": {"trade_date": 20261211, "close": 10.2},
        }
        detail_snapshot = {
            "time": "09:59:00",
            "bar": {"trade_date": 20261211, "close": 10.1},
            "points": [{"time": "0959", "price": 10.1, "volume": 100, "average": 10.1}],
        }

        async def fake_batch(client, symbols, host):
            batch_calls.append((host, collector.monotonic()))
            if host == "node-b":
                raise http_error(501, f"https://{host}/q=...")
            return {s: batch_snapshot for s in symbols}

        async def fake_detail(client, requested, url):
            assert requested == symbol
            detail_calls.append((url, intraday.monotonic()))
            if url == "https://node-a":
                raise http_error(429, url)
            return detail_snapshot

        async def wait_for_count(calls, count):
            async with asyncio.timeout(1):
                while len(calls) < count:
                    await asyncio.sleep(0.005)

        monkeypatch.setattr(intraday.random, "shuffle", lambda items: None)
        monkeypatch.setattr(collector, "fetch_batch", fake_batch)
        monkeypatch.setattr(intraday, "fetch", fake_detail)
        try:
            market.start()
            await wait_for_count(batch_calls, 4)
            assert [host for host, _ in batch_calls[:4]] == [
                "node-a",
                "node-b",
                "node-a",
                "node-a",
            ]
            assert market.market.snapshots[symbol] == batch_snapshot
            initial = feed.heartbeat(symbol)
            assert initial["snapshot"] is None and initial["source"] is None

            await wait_for_count(detail_calls, 4)
            state = feed.heartbeat(symbol)
            assert state["snapshot"] == detail_snapshot
            assert market.market.snapshots[symbol] == batch_snapshot
            assert [url for url, _ in detail_calls[:4]] == [
                "https://node-a",
                "https://node-b",
                "https://node-b",
                "https://node-b",
            ]
            detail_nodes = {n["name"]: n for n in state["status"]["nodes"]}
            assert detail_nodes["node-a"]["state"] == "cooldown"
            assert "429" in detail_nodes["node-a"]["error"]
            assert detail_nodes["node-b"]["state"] == "ok"
            success_times = [ts for _, ts in detail_calls[1:]]
            assert min(b - a for a, b in pairwise(success_times)) < clock_interval

            await wait_for_count(batch_calls, 5)
            assert batch_calls[4][0] == "node-a"
            for (_, prev), (_, curr) in pairwise(batch_calls):
                assert curr - prev >= clock_interval * 0.8
            summary = market.summary()["market"]
            assert summary["qps"] == 1
            assert summary["batch_size"] == 2
            assert summary["size"] == summary["cached"] == 3
            assert summary["healthy_nodes"] == 1
            assert summary["total_nodes"] == 2
            nodes = {n["name"]: n for n in summary["nodes"]}
            assert nodes["node-a"]["state"] == "ok"
            assert nodes["node-b"]["state"] == "cooldown"
            assert "501" in nodes["node-b"]["error"]

            market._session(True)
            paused_count = len(batch_calls)
            detail_count = len(detail_calls)
            await asyncio.sleep(clock_interval * 2)
            assert len(batch_calls) == paused_count
            assert len(detail_calls) > detail_count
        finally:
            await market.close()
            await feed.close()

    asyncio.run(run())


def test_market_process_runs_separately_and_stops(tmp_path, monkeypatch):
    import os

    from stockfarm.services.realtime.process import MarketProcess
    from stockfarm.storage.backends.sqlite import initialize_databases

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    initialize_databases()

    async def run():
        handle = MarketProcess()
        await handle.start()
        try:
            async with asyncio.timeout(15):
                while not handle.summary()["alive"]:
                    await asyncio.sleep(0.05)
            state = handle.summary()
            assert state["pid"] not in (None, os.getpid())
            assert {"closed", "manual", "paused", "market"} <= state.keys()
            process = handle.process
        finally:
            await handle.close()
        assert process.returncode is not None
        assert not handle.summary()["alive"]

    asyncio.run(run())


def test_snapshots_are_stored_per_trading_day(tmp_path):
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories.snapshots import intraday as store

    initialize_databases(tmp_path)
    path = tmp_path / "snapshots.db"

    def snap(day, time, price):
        return {
            "time": time,
            "bar": {"trade_date": day},
            "points": [{"time": time, "price": price}],
        }

    store.save(path, {"000001.SZ": (snap(20261210, "15:00:00", 1), 1)})
    store.save(path, {"000001.SZ": (snap(20261211, "10:00:00", 2), 2)})
    store.save(path, {"000001.SZ": (snap(20261211, "10:01:00", 3), 3)})
    # An older write must not replace a newer minute on the same day.
    store.save(path, {"000001.SZ": (snap(20261211, "09:59:00", 9), 4)})
    assert store.load(path, "000001.SZ", 20261210)["points"][0]["price"] == 1
    assert store.load(path, "000001.SZ", 20261211)["points"][0]["price"] == 3
    assert store.load(path, "000001.SZ")["bar"]["trade_date"] == 20261211
    assert store.load(path, "000002.SZ") is None


def test_star_market_volume_and_legacy_snapshot(tmp_path):
    import json
    import sqlite3

    from stockfarm.storage.repositories.snapshots import intraday as snapshots

    code = "sh688001"
    q = [""] * 39
    q[2:7] = ["688001", "10", "10", "10", "1200"]
    q[30] = "20260105130100"
    q[33:35] = ["10", "10"]
    q[37:39] = ["1.2", "2"]
    series = {"date": "20260105", "data": ["0930 10 1000 10000", "1301 10 1200 12000"]}
    result = parse({"data": {code: {"qt": {code: q}, "data": series}}}, code)
    assert result["bar"]["volume"] == 1200
    assert [p["volume"] for p in result["points"]] == [1000, 200]
    assert result["points"][-1]["average"] == 10
    path = tmp_path / "snapshots.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE intraday_days(symbol,trade_date,payload)")
        db.execute(
            "INSERT INTO intraday_days VALUES ('688001.SH',20260105,?)",
            (json.dumps(result),),
        )
    assert snapshots.load(path, "688001.SH") == result
    result["bar"]["volume"] *= 100
    for point in result["points"]:
        point["volume"] *= 100
        point["average"] /= 100
    with sqlite3.connect(path) as db:
        db.execute("UPDATE intraday_days SET payload=?", (json.dumps(result),))
    fixed = snapshots.load(path, "688001.SH")
    assert fixed["bar"]["volume"] == 1200
    assert fixed["points"][-1]["average"] == 10


def test_market_minutes_survive_restart(tmp_path):
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories import minutes

    initialize_databases(tmp_path)
    path = tmp_path / "intraday.db"
    symbol = "600000.SH"

    def put(day, t, price):
        minutes.save(
            path,
            {
                symbol: {
                    "time": t,
                    "bar": {
                        "trade_date": day,
                        "close": price,
                        "volume": 200,
                        "turnover": 2010.25,
                    },
                }
            },
            100,
        )

    put(20260105, "09:31:10", 10)
    put(20260105, "09:31:50", 11)
    put(20260105, "09:32:01", 12)
    put(20260106, "09:30:01", 13)
    put(20260105, "09:31:30", 9)
    initialize_databases(tmp_path)
    h = minutes.history(path, symbol, 20260105)
    assert h["days"] == [20260106, 20260105]
    assert [p["price"] for p in h["points"]] == [11, 12]
    assert h["points"][0]["cumulative_turnover"] == 2010.25
    assert minutes.latest(path, [symbol])[symbol]["bar"]["close"] == 13


def test_market_uses_resident_writer(tmp_path, monkeypatch):
    import sys

    from stockfarm.services.processes.writes import WriteQueue
    from stockfarm.services.realtime.process import MarketProcess
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories import minutes

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    initialize_databases(tmp_path)
    script = """
import sys
from stockfarm.services.realtime import collector
from stockfarm.workers.realtime.market import main
async def opened(self):
    return True
async def fetch(*args):
    return {"600000.SH": {"time":"09:31:10", "bar": {
        "trade_date":20260105, "close":int(sys.argv[1]), "volume":200, "turnover":2000}}}
collector.MarketHours.is_open = opened
collector.market_symbols = lambda path: ["600000.SH"]
collector.fetch_batch = fetch
main()
"""

    async def check():
        writes = WriteQueue()
        await writes.start()
        market = MarketProcess(writes=writes)
        path = tmp_path / "intraday.db"
        try:
            for price in (10, 11):
                if price == 11:
                    writes.process.kill()
                    await writes.process.wait()
                    async with asyncio.timeout(5):
                        while not writes.status()["pid"]:
                            await asyncio.sleep(0.05)
                market.command = (sys.executable, "-u", "-c", script, str(price))
                writer = writes.process
                await market.start()
                async with asyncio.timeout(6):
                    while True:
                        points = minutes.history(path, "600000.SH", 20260105)["points"]
                        if points and points[0]["price"] == price:
                            break
                        await asyncio.sleep(0.05)
                assert writes.process is writer
                assert writer.pid != market.process.pid
                await market.close()
        finally:
            await market.close()
            await writes.close()

    asyncio.run(check())


def test_priority_process_tracks_foreground_and_groups(tmp_path, monkeypatch):
    import sqlite3
    from types import SimpleNamespace

    from stockfarm.services.realtime.process import MarketProcess
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories.watchlists import priority_symbols, save

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    initialize_databases(tmp_path)
    with sqlite3.connect(tmp_path / "user.db") as db:
        save(db, 0, 20200101, {"600000.SH": "A"})
        save(db, -1, 20200101, {"600001.SH": "B"})
    watched, indices = priority_symbols(tmp_path)
    assert watched == {"600000.SH"}
    assert len(indices) == 8 and "000300.SH" in indices

    async def check():
        feed = SimpleNamespace(
            active={
                s: SimpleNamespace(expires=monotonic() + 30)
                for s in ("600000.SH", "600002.SH")
            }
        )
        script = """
from stockfarm.services.realtime.session import MarketHours
from stockfarm.workers.realtime.market import main
async def closed(self):
    return False
MarketHours.is_open = closed
main()
"""
        import sys

        handle = MarketProcess((sys.executable, "-c", script, "--priority"), feed=feed)
        await handle.start()
        try:
            async with asyncio.timeout(8):
                while not handle.status or handle.status["market"]["size"] != 10:
                    await asyncio.sleep(0.05)
                assert handle.status["sources"]["foreground"] == 2
                assert handle.status["market"]["qps"] == 1
                feed.active["600002.SH"].expires = monotonic() - 1
                with sqlite3.connect(tmp_path / "user.db") as db:
                    save(db, 0, 20200101, {})
                while handle.status["sources"] != {
                    "watchlist": 0,
                    "indices": 8,
                    "foreground": 1,
                }:
                    await asyncio.sleep(0.05)
                assert handle.status["market"]["size"] == 9
        finally:
            await handle.close()

    asyncio.run(check())
