import asyncio
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.storage.backends.sqlite import connection
from stockfarm.workers.metadata import scheduler

WORKER = """
import sqlite3, sys, time
from stockfarm.workers.metadata.download import progress, authorize
if sys.argv[2] == "download":
    progress(2, "starting download", transfer={"rows": 0, "pages": 0, "total": None})
    progress(2, "received page", transfer={"rows": 500, "pages": 1, "total": None, "cursor": "sh.600000"})
    time.sleep(60)
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("INSERT INTO data_sources(code, name) VALUES ('test', 'test')")
    progress(6, "inside transaction")
    if sys.argv[2] == "block":
        time.sleep(60)
    authorize()
    if sys.argv[2] == "commit":
        time.sleep(0.2)
"""


def launch(monkeypatch, tmp_path, mode):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))

    async def start(path, manager, run):
        await manager.execute(
            run,
            [sys.executable, "-u", "-c", WORKER, str(path), mode],
            os.environ.copy(),
        )

    monkeypatch.setattr(scheduler, "run_download", start)


def wait_state(client, state):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        runs = client.get("/api/processes").json()
        if runs and (runs[0]["state"] == state or runs[0]["last"] == state):
            return runs[0]
        time.sleep(0.01)
    pytest.fail(f"Expected {state}: {runs}")


def test_cancel_blocking_worker_rolls_back(tmp_path, monkeypatch):
    launch(monkeypatch, tmp_path, "block")
    with TestClient(app) as client:
        assert client.post("/api/metadata/refresh").status_code == 202
        run = wait_state(client, "inside transaction")
        url = "/api/processes/" + run["id"]
        assert client.get(url).json()["logs"][-1]["message"] == "inside transaction"
        assert client.post(url + "/cancel").status_code == 202
        wait_state(client, "cancelled")
        assert client.post(url + "/cancel").status_code == 409
        assert client.post("/api/processes/123/cancel").status_code == 404
        with connection(tmp_path / "metadata.db") as db:
            db.execute("BEGIN IMMEDIATE")
            assert db.execute("SELECT code FROM data_sources").fetchall() == [
                ("baostock",)
            ]


def test_commit_authorization_wins(tmp_path, monkeypatch):
    launch(monkeypatch, tmp_path, "commit")
    with TestClient(app) as client:
        client.post("/api/metadata/refresh")
        run = wait_state(client, "committing")
        assert client.post("/api/processes/" + run["id"] + "/cancel").status_code == 409
        wait_state(client, "succeeded")
        with connection(tmp_path / "metadata.db") as db:
            assert db.execute("SELECT code FROM data_sources").fetchall() == [
                ("baostock",),
                ("test",),
            ]


def test_cancel_download_preserves_last_page(tmp_path, monkeypatch):
    launch(monkeypatch, tmp_path, "download")
    with TestClient(app) as client:
        client.post("/api/metadata/refresh")
        run = wait_state(client, "received page")
        url = "/api/processes/" + run["id"]
        stats = run["transfers"]["2"]
        assert stats["rows"] == 500 and stats["pages"] == 1
        assert stats["cursor"] == "sh.600000" and stats["total"] is None
        assert stats["received_at"] >= stats["started_at"]
        assert client.post(url + "/cancel").status_code == 202
        wait_state(client, "cancelled")
        assert client.get(url).json()["transfers"]["2"] == stats


def test_restart_history_and_recovery(tmp_path, monkeypatch):
    launch(monkeypatch, tmp_path, "block")
    with TestClient(app) as client:
        client.post("/api/metadata/refresh")
        run = wait_state(client, "inside transaction")
        url = "/api/processes/" + run["id"]
        client.post(url + "/cancel")
        wait_state(client, "cancelled")
        prior = client.get(url).json()
        orphan = app.state.processes.register("test", "自动", ["test"])
    with TestClient(app) as client:
        assert client.get(url).json() == prior
        assert client.post(url + "/cancel").status_code == 409
        page = client.get("/api/processes/history?scope=finished&limit=1").json()
        assert page["active"] == 0 and page["total"] == 2
        assert page["items"][0]["id"] == orphan.id
        assert page["items"][0]["state"] == "failed"
        assert (
            client.get("/api/processes/history?offset=1").json()["items"][0]["id"]
            == run["id"]
        )


def test_recovery_checks_commits_in_batches(tmp_path):
    from stockfarm.services.processes.manager import Run
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.backends.sqlite.activity import counts
    from stockfarm.storage.repositories.processes import History, append

    initialize_databases(tmp_path)
    history = History(tmp_path / "system.db")
    runs = [Run("test", "手动", ["提交"]) for _ in range(257)]
    with connection(history.path) as db, db:
        for run in runs:
            run.state = "committing"
            append(db, run.summary(), [])
    with connection(tmp_path / "metadata.db") as db, db:
        db.execute("INSERT INTO data_sources(code, name) VALUES ('test', 'test')")
        db.execute(
            """
            INSERT INTO metadata_versions
                (dataset, source, version, record_count, effective_date, last_sync_at, run_id)
            VALUES ('instruments', 'test', 1, 1, 20261211, 1, ?)
        """,
            (runs[-1].id,),
        )
    before, _ = counts()
    history.recover()
    after, _ = counts()
    assert after - before == 3
    assert history.detail(runs[-1].id)["state"] == "succeeded"
    assert history.detail(runs[0].id)["state"] == "unknown"


def test_shutdown_waits_for_authorized_commit(tmp_path, monkeypatch):
    launch(monkeypatch, tmp_path, "commit")
    with TestClient(app) as client:
        client.post("/api/metadata/refresh")
        run = wait_state(client, "committing")
    with connection(tmp_path / "metadata.db") as db:
        assert db.execute("SELECT code FROM data_sources").fetchall() == [
            ("baostock",),
            ("test",),
        ]
    result = app.state.processes.history.detail(run["id"])
    assert result["state"] == "succeeded"


def test_deferred_history_keeps_loop_responsive_and_snapshots_stable(
    tmp_path, monkeypatch
):
    from threading import Event, get_ident

    from stockfarm.services.processes.manager import Run
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories.processes import History

    initialize_databases(tmp_path)
    history = History(tmp_path / "system.db")
    run = Run("test", "手动", ["下载"], history)
    run.defer_history = True
    entered, release = Event(), Event()
    original = history.record_many
    threads = []
    snapshots = []

    def slow(records):
        threads.append(get_ident())
        snapshots.extend(summary for summary, _ in records)
        entered.set()
        assert release.wait(3)
        original(records)

    monkeypatch.setattr(history, "record_many", slow)

    async def check():
        run.progress({"step": 1, "message": "first", "transfer": {"rows": 1}})
        first = asyncio.create_task(run.flush_history())
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert threads[0] != get_ident()
            run.progress({"step": 1, "message": "second", "transfer": {"rows": 2}})
            assert snapshots[0]["transfers"][1]["rows"] == 1
            assert run.pending_history[0][0]["transfers"][1]["rows"] == 2
            # A cancelled waiter still owns the write until its transaction ends.
            first.cancel()
            await asyncio.sleep(0)
            assert not first.done()
            second = asyncio.create_task(run.flush_history())
            await asyncio.sleep(0)
            assert not second.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
        saved = history.detail(run.id)
        assert saved["transfers"]["1"]["rows"] == 2
        assert [entry["message"] for entry in saved["logs"]] == [
            "任务已创建",
            "first",
            "second",
        ]
        assert not run.pending_history

    asyncio.run(check())


def test_failed_deferred_history_can_retry_without_duplicates(tmp_path, monkeypatch):
    from stockfarm.services.processes.manager import Run
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories.processes import History

    initialize_databases(tmp_path)
    history = History(tmp_path / "system.db")
    run = Run("test", "手动", ["下载"], history)
    run.defer_history = True
    run.log("first")
    original = history.record_many

    def fail(records):
        with connection(history.path) as db, db:
            from stockfarm.storage.repositories.processes import append

            append(db, records[0][0], [records[0][1]])
            raise OSError("disk unavailable")

    async def check():
        monkeypatch.setattr(history, "record_many", fail)
        with pytest.raises(OSError, match="disk unavailable"):
            await run.flush_history()
        assert len(run.pending_history) == 1
        run.log("second")
        monkeypatch.setattr(history, "record_many", original)
        await run.flush_history()
        assert [entry["message"] for entry in history.detail(run.id)["logs"]] == [
            "任务已创建",
            "first",
            "second",
        ]

    asyncio.run(check())
