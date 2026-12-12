import asyncio
from datetime import datetime
from threading import Event

from fastapi.testclient import TestClient
from test_metadata import sample

from stockfarm.main import app
from stockfarm.services.metadata.snapshot import normalize
from stockfarm.storage.repositories.instruments.metadata import publish
from stockfarm.workers.metadata import scheduler


def test_startup_refresh_and_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "1")
    started = Event()
    calls = []

    async def download(path, manager, run):
        calls.append(path)
        started.set()
        if len(calls) == 1:
            while not release.is_set():
                await asyncio.sleep(0.01)
            publish(path, normalize(*sample()))
            run.finish("succeeded", "ok")
        else:
            raise ValueError("unavailable")

    release = Event()
    monkeypatch.setattr(scheduler, "run_download", download)
    with TestClient(app) as client:
        assert started.wait(2)
        assert client.get("/api/health").is_success
        assert client.post("/api/metadata/refresh").status_code == 409
        release.set()
        result = wait_for_idle(client)
        assert result["snapshot"]["version"] == 1
        assert len(client.get("/api/metadata/instruments").json()) == 2
        assert (
            len(client.get("/api/metadata/instruments?include_delisted=true").json())
            == 3
        )
        assert client.post("/api/metadata/refresh").status_code == 202
        result = wait_for_idle(client)
        assert result["error"] == "unavailable"
        assert result["snapshot"]["version"] == 1
    with TestClient(app) as client:
        assert client.get("/api/metadata/status").json()["snapshot"]["version"] == 1
        assert len(calls) == 2


def wait_for_idle(client):
    for _ in range(100):
        state = client.get("/api/metadata/status").json()
        if not state["running"]:
            return state
    raise AssertionError("refresh did not finish")


def test_schedule():
    morning = datetime(2026, 12, 11, 8, 0, tzinfo=scheduler.SHANGHAI)
    snapshot = {"synced_at": int(morning.timestamp() * 1000)}
    assert scheduler.next_delay(None, morning) == 0
    assert scheduler.next_delay(snapshot, morning) == 1800
    assert scheduler.next_delay(snapshot, morning.replace(hour=9)) == 0
