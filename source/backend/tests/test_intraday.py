import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.providers.tencent.intraday import parse
from stockfarm.services.realtime import intraday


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
        assert body["status"]["total_nodes"] == 3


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


def test_manual_closed_session_slows_polling_and_resumes(monkeypatch):
    async def run():
        feed = intraday.IntradayFeed(jitter=0)
        fetched = asyncio.Event()
        calls = []

        async def fake(*args):
            calls.append(1)
            fetched.set()
            return {"bar": {"trade_date": 20261211}, "time": "15:00:00"}

        monkeypatch.setattr(intraday, "fetch", fake)
        symbol = "000001.SH"
        try:
            assert feed.heartbeat(symbol, closed=True)["status"]["state"] == "paused"
            await asyncio.sleep(0.02)
            assert not calls
            feed.set_manual(True)
            await asyncio.wait_for(fetched.wait(), timeout=1)
            fetched.clear()
            sub = feed.active[symbol]
            deadline = sub.next_attempt
            assert 9 < deadline - intraday.monotonic() <= 10
            for _ in range(3):
                state = feed.heartbeat(symbol, closed=True)
                assert state["snapshot"]["time"] == "15:00:00"
                assert sub.next_attempt == deadline
                assert 0 < sub.expires - intraday.monotonic() <= 6
            assert len(calls) == 1
            feed.heartbeat(symbol, closed=False)
            await asyncio.wait_for(fetched.wait(), timeout=1)
            assert len(calls) == 2
            assert not feed.manual
            assert 0 < sub.next_attempt - intraday.monotonic() <= 1
        finally:
            await feed.close()

    asyncio.run(run())


def test_manual_closed_poll_expires_before_next_request(monkeypatch):
    async def run():
        feed = intraday.IntradayFeed(ttl=0.05)
        calls = []

        async def fake(*args):
            calls.append(1)
            return {"bar": {"trade_date": 20261211}, "time": "15:00:00"}

        monkeypatch.setattr(intraday, "fetch", fake)
        try:
            feed.heartbeat("000001.SH", closed=True)
            feed.set_manual(True)
            await asyncio.wait_for(asyncio.gather(*feed.tasks), timeout=0.5)
            assert len(calls) == 1 and not feed.active
        finally:
            await feed.close()

    asyncio.run(run())


def test_global_pause_manual_resume_and_open_reset(tmp_path, monkeypatch):
    import time

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    calls = []
    opened = False

    async def session():
        return opened

    async def fetch(client, symbol, url):
        calls.append(symbol)
        return {"bar": {"trade_date": 20261211}, "time": "15:00:00"}

    monkeypatch.setattr(intraday, "fetch", fetch)
    heartbeat = "/api/intraday/000001.SH/heartbeat"
    override = "/api/intraday/override?enabled="
    with TestClient(app) as client:
        monkeypatch.setattr(app.state.market_hours, "is_open", session)

        def resident():
            return client.get("/api/processes/history?performance=true").json()[
                "resident"
            ]

        def wait_for_count(n):
            deadline = time.monotonic() + 1
            while len(calls) < n:
                assert time.monotonic() < deadline
                time.sleep(0.005)

        state = resident()
        assert state["writer"]["pid"] != state["api_pid"]
        assert state["intraday"]["paused"]
        for _ in range(3):
            assert client.post(heartbeat).json()["status"]["state"] == "paused"
        assert resident()["intraday"]["symbols"] == 1 and calls == []
        assert client.post(override + "true").json()["interval"] == 10
        wait_for_count(1)
        assert resident()["intraday"]["last_success_at"]
        assert client.post(override + "false").json()["paused"]
        assert client.post(heartbeat).json()["snapshot"]["time"] == "15:00:00"
        assert len(calls) == 1
        client.post(override + "true")
        wait_for_count(2)
        opened = True
        assert not resident()["intraday"]["manual"]
        wait_for_count(3)
        assert client.post(override + "true").status_code == 409
        opened = False
        assert client.post(heartbeat).json()["status"]["state"] == "paused"
        assert resident()["intraday"]["paused"]


def test_closed_no_requests_and_subscription_expires(monkeypatch):
    async def run():
        feed = intraday.IntradayFeed(ttl=0.03)

        async def unexpected(*args):
            pytest.fail("paused subscription fetched data")

        monkeypatch.setattr(intraday, "fetch", unexpected)
        try:
            feed.heartbeat("000001.SH", closed=True)
            await asyncio.wait_for(asyncio.gather(*feed.tasks), timeout=0.5)
            assert not feed.active
        finally:
            await feed.close()

    asyncio.run(run())
