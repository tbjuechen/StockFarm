import subprocess
import sys

import psutil
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.services.processes.performance import (
    database_bytes,
    factor_result_bytes,
    process_tree,
    summarize,
)
from stockfarm.storage.backends.sqlite import activity, connection


def test_rates_and_pid_reuse(monkeypatch):
    monkeypatch.setattr(psutil, "cpu_count", lambda: 4)
    before = {
        "time": 10,
        "ticks": 50,
        "idle": 30,
        "memory": 60,
        "memory_total": 8000,
        "rss": 30,
        "usage": {(1, 1): 1, (2, 1): 1, (3, 1): 2},
        "rx": 100,
        "tx": 90,
        "reads": 15,
        "writes": 5,
    }
    after = {
        **before,
        "time": 12,
        "ticks": 58,
        "idle": 36,
        "usage": {(1, 1): 1.2, (2, 1): 1.6, (3, 3): 20},
        "rx": 300,
        "tx": 10,
        "reads": 19,
        "writes": 105,
    }
    assert summarize(before, None)["cpu"] is None
    metrics = summarize(after, before)
    assert metrics["cpu"] == 25 and metrics["service_cpu"] == 10
    assert metrics["rx"] == 100 and metrics["tx"] is None
    assert metrics["reads"] == 2 and metrics["writes"] == 50


def test_child_included():
    with subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"]
    ) as child:
        try:
            usage, rss = process_tree(psutil.Process())
            assert child.pid in {pid for pid, _ in usage}
            assert rss > 0
        finally:
            child.terminate()


def test_sqlite_activity(tmp_path):
    with connection(tmp_path / "sample.db") as db:
        reads, writes = activity.counts()
        db.execute("CREATE TABLE sample(n INTEGER)")
        db.executemany("INSERT INTO sample VALUES (?)", [(1,), (2,)])
        db.execute("UPDATE sample SET n=3")
        db.execute("SELECT * FROM sample").fetchall()
        assert activity.counts() == (reads + 1, writes + 4)


def test_database_bytes(tmp_path):
    path = tmp_path / "daily.db"
    assert database_bytes(path) is None
    path.write_bytes(b"abc")
    assert database_bytes(path) == 3
    (tmp_path / "daily.db-wal").write_bytes(b"de")
    (tmp_path / "daily.db-shm").write_bytes(b"f")
    assert database_bytes(path) == 6


def test_factor_result_bytes(tmp_path):
    directory = tmp_path / "factors"
    assert factor_result_bytes(directory) == 0
    directory.mkdir()
    for name in ("a.db", "a.db-wal", "b.db", "b.db-shm", "ignored.txt"):
        (directory / name).write_bytes(b"12")
    assert factor_result_bytes(directory) == 8


def test_factor_result_bytes_ignores_vanished_file(tmp_path, monkeypatch):
    from stockfarm.services.processes import performance

    directory = tmp_path / "factors"
    directory.mkdir()
    keep = directory / "keep.db"
    gone = directory / "gone.db"
    keep.write_bytes(b"1234")
    gone.write_bytes(b"56")
    real = performance.database_bytes

    def flaky(path):
        if path == gone:
            gone.unlink()
            return real(path)
        return real(path)

    monkeypatch.setattr(performance, "database_bytes", flaky)
    assert factor_result_bytes(directory) == 4


def test_metrics_opt_in_and_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        url = "/api/processes/history"
        assert "performance" not in client.get(url).json()
        first = client.get(url + "?performance=true").json()["performance"]
        assert first["database_bytes"]["system"] > 0
        assert first["processes"] >= 1 and first["rss"] > 0
        assert first == client.get(url + "?performance=true").json()["performance"]


def test_metrics_follow_manager_history_directory(tmp_path, monkeypatch):
    from stockfarm.services.processes.manager import ProcessManager
    from stockfarm.storage.repositories.processes import History

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path / "other"))
    root = tmp_path / "isolated"
    root.mkdir()
    (root / "daily.db").write_bytes(b"isolated")
    manager = ProcessManager(History(root / "system.db"))
    assert manager.performance.snapshot()["database_bytes"]["daily"] == 8
