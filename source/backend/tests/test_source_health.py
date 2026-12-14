import asyncio

import httpx
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.services import source_health as health


def test_health_and_cached_probes(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("STOCKFARM_QLIB_DIR", raising=False)
    monkeypatch.delenv("STOCKFARM_TDX_ZIP", raising=False)
    calls = []

    async def send(self, request):
        calls.append(request.url.path)
        if request.url.host == "datacenter.eastmoney.com":
            assert request.url.params["pageSize"] == "1"
            return httpx.Response(
                200,
                json={
                    "result": {
                        "data": [
                            {
                                "SECUCODE": "600000.SH",
                                "REPORT_DATE": "2026-09-30 00:00:00",
                            }
                        ]
                    }
                },
            )
        if request.url.path.endswith("000300cons.xls"):
            return httpx.Response(206, content=bytes.fromhex("d0cf11e0"))
        if request.url.path.endswith("/latest"):
            return httpx.Response(302, headers={"location": "/tag/2026-12-11"})
        if request.method == "HEAD":
            return httpx.Response(200)
        assert request.headers["Range"] == "bytes=0-3"
        return httpx.Response(
            206,
            content=b"PK\x03\x04" if request.url.path.endswith(".zip") else b"\x1f\x8b",
        )

    async def quote(client, symbol, url):
        if url == health.ENDPOINTS[0][1]:
            raise TimeoutError
        return {"bar": {"trade_date": 20261211}}

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(health, "fetch", quote)
    with TestClient(app) as client:

        def read():
            response = client.get("/api/metadata/sources/health")
            return {r["code"]: r for r in response.json()}

        data = read()
        assert data["baostock"]["state"] == "unknown"
        assert all(
            data[c]["state"] == "ok"
            for c in ("tencent", "tdx", "qlib", "eastmoney", "csindex")
        )
        assert "2026-12-11" in data["qlib"]["detail"]
        assert health.ENDPOINTS[1][0] in data["tencent"]["detail"]
        run = app.state.processes.register(
            "metadata", "manual", ["login"], ("industries",)
        )
        assert read()["baostock"]["state"] == "busy"
        run.log("RuntimeError: BaoStock 10001011: denied")
        run.finish("failed", "failed")
        assert read()["baostock"]["state"] == "restricted"
        assert len(calls) == 7
        assert client.get("/api/metadata/sources").json()["total"] == 0


def test_local_pairs_and_timeout(tmp_path, monkeypatch):
    folder = tmp_path / "2026-12-11"
    folder.mkdir()
    monkeypatch.setenv("STOCKFARM_QLIB_DIR", str(folder))
    monkeypatch.setenv("STOCKFARM_TDX_ZIP", str(folder / "missing"))

    async def test():
        async def timeout():
            raise TimeoutError

        assert (await health.check("tencent", timeout())).state == "error"
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(403))
        ) as client:
            assert (await health.check("tdx", health.tdx(client))).state == "error"
            monkeypatch.delenv("STOCKFARM_TDX_ZIP")
            assert (await health.check("tdx", health.tdx(client))).state == "restricted"
            for pack in health.PACKS:
                assert (
                    await health.check("qlib", health.qlib(client))
                ).state == "error"
                (folder / (pack + ".tar.gz")).write_bytes(b"\x1f\x8b")
            assert (await health.check("qlib", health.qlib(client))).state == "ok"

    asyncio.run(test())


def test_concurrent_readers_share_checks(monkeypatch):
    calls = []

    async def probe(client):
        calls.append(1)
        await asyncio.sleep(0)
        return "ok"

    for name in ("tencent", "tdx", "qlib", "eastmoney", "csindex"):
        monkeypatch.setattr(health, name, probe)
    monkeypatch.setattr(health, "baostock", lambda _: None)

    async def run():
        clock = 1000
        monkeypatch.setattr(health, "monotonic", lambda: clock)
        service = health.SourceHealth(None)
        await asyncio.gather(service.snapshot(), service.snapshot())
        assert len(calls) == 5
        clock += 299
        await service.snapshot()
        assert len(calls) == 5
        clock += 1
        await service.snapshot()
        assert len(calls) == 10
        await asyncio.gather(service.snapshot(True), service.snapshot(True))
        assert len(calls) == 15

    asyncio.run(run())
