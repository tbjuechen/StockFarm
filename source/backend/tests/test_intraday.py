import asyncio
from itertools import pairwise
from time import monotonic

import httpx
import pytest
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.providers.tencent.intraday import parse
from stockfarm.services.realtime import collector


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

    with TestClient(app) as client:
        assert client.post("/api/intraday/000001.SZ/heartbeat").status_code == 404
        body = client.post("/api/intraday/000001.SH/heartbeat").json()
        assert body["snapshot"] is None
        assert body["source"] is None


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
        assert await opened("2026-12-11T03:30:05Z")
        assert not await opened("2026-12-11T03:31:00Z")
        assert not await opened("2026-12-11T04:59:59Z")
        assert await opened("2026-12-11T05:00:00Z")
        assert await opened("2026-12-11T07:00:05Z")
        assert not await opened("2026-12-11T07:02:00Z")
        assert not await opened("2026-12-13T02:00:00Z")
        assert await opened("2026-10-01T02:00:00Z")
        with connection(path) as db, db:
            db.execute("""INSERT INTO trading_calendar(exchange,trade_date,is_open)
                        VALUES ('SH',20261001,0)""")
        assert not await opened("2026-10-01T02:01:00Z")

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


def test_market_batch_qps_and_cooldown(monkeypatch):
    async def run():
        clock_interval = 0.08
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
        batch_snapshot = {
            "time": "10:00:00",
            "bar": {"trade_date": 20261211, "close": 10.2},
        }

        async def fake_batch(client, symbols, host):
            batch_calls.append((host, collector.monotonic()))
            if host == "node-b":
                raise http_error(501, f"https://{host}/q=...")
            return {s: batch_snapshot for s in symbols}

        async def wait_for_count(calls, count):
            async with asyncio.timeout(1):
                while len(calls) < count:
                    await asyncio.sleep(0.005)

        monkeypatch.setattr(collector, "fetch_batch", fake_batch)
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
            await asyncio.sleep(clock_interval * 2)
            assert len(batch_calls) == paused_count
        finally:
            await market.close()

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


def test_star_market_volume():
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
from stockfarm.services.realtime import repair
repair.today = lambda: 20260105
async def full(*args):
    return {"bar":{"trade_date":20260105},"points":[
        {"time":"0930","volume":100,"price":9,"turnover":900}]}
repair.fetch = full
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
                        if [p["price"] for p in points] == [9, price]:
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
    assert len(indices) == 9 and {"000300.SH", "000906.SH"} <= indices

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
                while not handle.status or handle.status["market"]["size"] != 11:
                    await asyncio.sleep(0.05)
                assert handle.status["sources"]["foreground"] == 2
                assert handle.status["market"]["qps"] == 1
                feed.active["600002.SH"].expires = monotonic() - 1
                with sqlite3.connect(tmp_path / "user.db") as db:
                    save(db, 0, 20200101, {})
                while handle.status["sources"] != {
                    "watchlist": 0,
                    "indices": 9,
                    "foreground": 1,
                }:
                    await asyncio.sleep(0.05)
                assert handle.status["market"]["size"] == 10
        finally:
            await handle.close()

    asyncio.run(check())


def test_heartbeat_local_repair_and_expiry(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from stockfarm.services.realtime import repair
    from stockfarm.storage.repositories import minutes

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "0")
    monkeypatch.setattr(repair, "today", lambda: 20260105)
    symbol = "000001.SH"
    path = tmp_path / "intraday.db"
    url = f"/api/intraday/{symbol}/heartbeat"
    batch = {
        symbol: {
            "time": "09:32:15",
            "bar": {
                "trade_date": 20260105,
                "volume": 300,
                "close": 12,
                "turnover": 3300,
            },
        }
    }
    points = [
        {"time": f"093{i}", "volume": 100, "price": 10 + i, "turnover": 1000 * (i + 1)}
        for i in range(3)
    ]

    async def fetch(*args):
        return {"bar": {"trade_date": 20260105}, "points": points}

    async def submit(*args):
        minutes.fill(path, *args)

    monkeypatch.setattr(repair, "fetch", fetch)
    with TestClient(app) as client:
        assert not (tmp_path / "snapshots.db").exists()
        minutes.save(path, batch, 10)
        first = client.post(url).json()
        assert first["source"] == "local"
        query = url + "?version=" + first["version"]
        assert client.post(query).json()["snapshot"] is None
        job = repair.MinuteRepair(path, submit)
        job.enqueue(batch)
        asyncio.run(job.step(SimpleNamespace(paused=False, client=None)))
        job.enqueue(batch)
        assert not job.pending
        assert not minutes.missing(path, symbol, 20260105, 932)
        data = client.post(query).json()
        assert data["version"] != first["version"]
        assert [p["volume"] for p in data["snapshot"]["points"]] == [100, 100, 100]
        points[0]["price"] = 1
        minutes.fill(path, symbol, 20260105, points, 11)
        assert client.post(url).json() == data
        assert len(app.state.feed.active) == 1
        app.state.feed.active[symbol].expires = 0
        assert app.state.feed.summary()["symbols"] == 0
    with TestClient(app) as client:
        assert client.post(url).json() == data


def test_repair_prioritizes_foreground_advances_checked_and_covers_1500(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from stockfarm.services.realtime import repair
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories import minutes

    initialize_databases(tmp_path)
    path = tmp_path / "intraday.db"
    monkeypatch.setattr(repair, "today", lambda: 20260105)
    calls = []

    async def fake_fetch(client, symbol, url):
        calls.append(symbol)
        if symbol == "600001.SH":
            # Source omits 0930 (e.g. no call-auction trade) so 0930 stays absent.
            return {
                "bar": {"trade_date": 20260105},
                "points": [
                    {"time": "0931", "volume": 100, "price": 10, "turnover": 1000}
                ],
            }
        return {
            "bar": {"trade_date": 20260105},
            "points": [
                {"time": "0930", "volume": 100, "price": 10, "turnover": 1000},
                {"time": "1500", "volume": 200, "price": 11, "turnover": 3200},
            ],
        }

    async def submit(*args):
        minutes.fill(path, *args)

    monkeypatch.setattr(repair, "fetch", fake_fetch)
    # Priority collector also enables repair for foreground/watchlist symbols.
    priority = collector.MarketCollector(
        tmp_path / "metadata.db", submit_repair=submit, priority=True
    )
    assert priority.repair is not None

    job = repair.MinuteRepair(path, submit)
    job.clock = repair.RequestClock(0.0)
    batch = {
        "600001.SH": {
            "time": "09:32:00",
            "bar": {
                "trade_date": 20260105,
                "volume": 100,
                "close": 10,
                "turnover": 1000,
            },
        },
        "600002.SH": {
            "time": "15:00:03",
            "bar": {
                "trade_date": 20260105,
                "volume": 300,
                "close": 11,
                "turnover": 3200,
            },
        },
    }
    job.enqueue(batch, urgent={"600002.SH"})
    ctx = SimpleNamespace(paused=False, client=None)
    # Foreground symbol 600002.SH runs first and fills the 1500 closing minute.
    asyncio.run(job.step(ctx))
    assert calls == ["600002.SH"]
    times = [p["time"] for p in minutes.history(path, "600002.SH", 20260105)["points"]]
    assert "1500" in times
    # Second symbol runs and advances checked even though 0930 was not returned.
    asyncio.run(job.step(ctx))
    assert calls == ["600002.SH", "600001.SH"]
    job.retry.clear()
    job.enqueue(batch)
    assert not job.pending


def test_repair_backfills_previous_session_after_midnight(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from stockfarm.services.realtime import repair
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories import minutes

    initialize_databases(tmp_path)
    path = tmp_path / "intraday.db"
    # Local clock is past midnight on 2026-12-16, while closed quotes are from 2026-12-15.
    monkeypatch.setattr(repair, "today", lambda: 20261216)

    async def fake_fetch(client, symbol, url):
        return {
            "bar": {"trade_date": 20261215},
            "points": [
                {"time": "0930", "volume": 100, "price": 3615.52, "turnover": 10000},
                {"time": "1500", "volume": 200, "price": 3627.56, "turnover": 30000},
            ],
        }

    async def submit(*args):
        minutes.fill(path, *args)

    monkeypatch.setattr(repair, "fetch", fake_fetch)
    job = repair.MinuteRepair(path, submit)
    job.clock = repair.RequestClock(0.0)
    closed_batch = {
        "000001.SH": {
            "time": "16:14:27",
            "bar": {
                "trade_date": 20261215,
                "volume": 300,
                "close": 3627.56,
                "turnover": 30000,
            },
        }
    }
    job.enqueue(closed_batch, urgent={"000001.SH"})
    assert list(job.pending.items()) == [("000001.SH", 1501)]
    asyncio.run(job.step(SimpleNamespace(paused=False, client=None)))
    times = [p["time"] for p in minutes.history(path, "000001.SH", 20261215)["points"]]
    assert times == ["0930", "1500"]
    # Advancing to the next trading session resets state and ignores stale dates.
    next_batch = {
        "000001.SH": {
            "time": "09:31:10",
            "bar": {
                "trade_date": 20261216,
                "volume": 50,
                "close": 3630.0,
                "turnover": 5000,
            },
        },
        "600000.SH": {
            "time": "15:00:00",
            "bar": {
                "trade_date": 20261215,
                "volume": 100,
                "close": 10.0,
                "turnover": 1000,
            },
        },
    }
    job.enqueue(next_batch)
    assert job.day == 20261216
    assert list(job.pending.items()) == [("000001.SH", 931)]


def test_batch_gbk_name_keeps_field_offsets():
    from stockfarm.providers.tencent.intraday import fetch_batch

    quote = [""] * 39
    quote[1] = "硚口"
    quote[2:7] = ["000001", "10.2", "10", "10.1", "12"]
    quote[30] = "20260105130100"
    quote[33:35] = ["10.3", "10"]
    quote[37:39] = ["1.2", "2"]
    raw = ('v_sz000001="' + "~".join(quote) + '";').encode("gb18030")
    assert b"~" in "硚".encode("gb18030")

    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=raw))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await fetch_batch(client, ["000001.SZ"], "qt.gtimg.cn")
        assert result["000001.SZ"]["bar"]["close"] == 10.2

    asyncio.run(run())


def test_repair_source_lag_retries_without_advancing_past_coverage(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from stockfarm.services.realtime import repair
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories import minutes

    initialize_databases(tmp_path)
    path = tmp_path / "intraday.db"
    monkeypatch.setattr(repair, "today", lambda: 20260105)

    async def fetch(*args):
        return {
            "bar": {"trade_date": 20260105},
            "points": [{"time": "0930", "volume": 100, "price": 10, "turnover": 1000}],
        }

    async def submit(*args):
        minutes.fill(path, *args)

    monkeypatch.setattr(repair, "fetch", fetch)
    job = repair.MinuteRepair(path, submit)
    job.clock = repair.RequestClock(0)
    batch = {"600000.SH": {"time": "09:32:00", "bar": {"trade_date": 20260105}}}
    job.enqueue(batch)
    asyncio.run(job.step(SimpleNamespace(paused=False, client=None)))
    assert job.checked["600000.SH"] == 931
    assert 0 < job.retry["600000.SH"] - monotonic() <= 5
    job.retry.clear()
    job.enqueue(batch)
    assert job.pending == {"600000.SH": 932}
