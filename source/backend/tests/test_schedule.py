import asyncio
from datetime import datetime

from stockfarm.services.processes.manager import ProcessManager
from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories.processes import History
from stockfarm.workers.metadata import scheduler


def test_incremental_schedule(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    initialize_databases(tmp_path)
    history = History(tmp_path / "system.db")
    ready = {"daily": False, "financial": True}
    monkeypatch.setattr(scheduler, "backfill_readiness", lambda path: ready)
    monkeypatch.setattr(scheduler, "trading_day", lambda path, day: day == 20260105)
    now = datetime(2026, 1, 5, 18, 30, tzinfo=scheduler.SHANGHAI)
    monkeypatch.setattr(
        "stockfarm.services.processes.manager.now", lambda: int(now.timestamp() * 1000)
    )
    runs = []
    monkeypatch.setattr(
        scheduler.MetadataScheduler, "launch", lambda self, run: runs.append(run)
    )

    async def check():
        task = scheduler.MetadataScheduler(ProcessManager(history))
        await task.schedule_updates(now)
        ready["daily"] = True
        await task.schedule_updates(now.replace(day=4))
        await task.schedule_updates(now.replace(hour=18, minute=29))
        assert not runs
        task.running = True
        await task.schedule_updates(now)
        task.running = False
        assert not runs
        await task.schedule_updates(now)
        assert (
            len(runs) == 1
            and runs[0].options["start"] == runs[0].options["end"] == "2026-01-05"
        )
        runs[0].finish("cancelled", "cancel")
        task = scheduler.MetadataScheduler(ProcessManager(history))
        await task.schedule_updates(now.replace(hour=21))
        await task.schedule_updates(now.replace(hour=22))
        assert len(runs) == 2
        assert runs[1].options["start"] == "2025" and runs[1].options["end"] == "2026"
        assert [r.options["source"] for r in runs] == ["baostock", "f10"]
        assert all(
            r.trigger == "定时" and r.options["mode"] == "incremental" for r in runs
        )

    asyncio.run(check())


def test_schedule_settings(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from stockfarm.main import app

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    url = "/api/processes/schedule"
    with TestClient(app) as client:
        config = client.get(url).json()["settings"]
        config.update(daily=False, financial_time="22:15")
        assert client.put(url, json=config).is_success
        assert (
            client.put(url, json={**config, "daily_time": "17:00"}).status_code == 422
        )
    with TestClient(app) as client:
        assert client.get(url).json()["settings"] == config
