import asyncio

import pytest
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.providers.tencent.intraday import parse
from stockfarm.services.realtime import intraday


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
    assert result["bar"]["turnover"] == 12000
    assert result["bar"]["turnover_rate"] == 0.02
    assert result["bar"]["volume"] == 1200
    a, b = result["points"]
    assert (a["volume"], b["volume"], a["average"]) == (1000, 200, 10.1)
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
        assert (
            client.post("/api/intraday/000001.SH/heartbeat").json()["snapshot"] is None
        )


def test_shared_polling_and_expiry(monkeypatch):
    async def run():
        feed = intraday.IntradayFeed(interval=0.01, ttl=0.06)
        calls = []

        async def fake(client, symbol):
            calls.append(symbol)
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
            assert feed.heartbeat("000001.SZ", state["version"])["snapshot"] is None
            await asyncio.wait_for(asyncio.gather(*feed.tasks), timeout=1)
            assert not feed.active
        finally:
            await feed.close()

    asyncio.run(run())
