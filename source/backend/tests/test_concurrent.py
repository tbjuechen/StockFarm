import json
import time
import zlib

import psutil
import pytest
from fastapi.testclient import TestClient
from test_archive import fixture, seed
from test_qlib import CAL, DAY, NEXT, full

from stockfarm.main import app
from stockfarm.providers.eastmoney.f10 import TABLES, page_file
from stockfarm.storage.repositories.bars.daily import store


def wait(client, key, field, value):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        run = client.get("/api/processes/" + key).json()
        if run[field] == value:
            return run
        time.sleep(0.01)
    pytest.fail(str(run))


@pytest.mark.parametrize("cancel", [None, "tdx", "qlib", "crash"])
def test_independent_backfills_share_writer(tmp_path, monkeypatch, cancel):
    seed(tmp_path)
    fixture(tmp_path / "local.zip")
    full(tmp_path / NEXT, CAL + (NEXT + "\n").encode())
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_TDX_ZIP", str(tmp_path / "local.zip"))
    monkeypatch.setenv("STOCKFARM_QLIB_DIR", str(tmp_path / NEXT))
    url = "/api/daily/backfill"

    def start(source):
        return client.post(url, json={"source": source, "start": DAY, "end": NEXT})

    with TestClient(app) as client, store(tmp_path) as db:
        # Hold the writer at BEGIN so both producers are alive deterministically.
        db.execute("BEGIN IMMEDIATE")
        tdx = start("tdx").json()["id"]
        wait(client, tdx, "step", 1)
        end = time.monotonic() + 3
        while not client.get("/api/processes/" + tdx).json()["writer_pid"]:
            assert time.monotonic() < end
            time.sleep(0.01)
        qlib = start("qlib").json()["id"]
        wait(client, qlib, "last", "等待写库进程处理上一批")
        assert start("tdx").status_code == 409
        assert start("qlib").status_code == 409
        assert client.post("/api/daily/pipeline/bootstrap").status_code == 409
        assert client.post("/api/metadata/refresh").status_code == 409
        assert client.get("/api/processes/history").json()["busy_sources"] == [
            "tdx",
            "qlib",
        ]
        if cancel is None:
            cache = tmp_path / "f10" / "pages"
            cache.mkdir(parents=True)
            empty = zlib.compress(
                json.dumps({"count": 0, "pages": 1, "data": []}).encode()
            )
            for table in TABLES:
                page_file(cache, table, 2020, 1).write_bytes(empty)
            response = client.post(
                "/api/financial/backfill", json={"start": 2020, "end": 2020}
            )
            assert response.status_code == 202
            wait(client, response.json()["id"], "state", "succeeded")
        if cancel == "crash":
            pid = client.get("/api/processes/" + tdx).json()["writer_pid"]
            psutil.Process(pid).kill()
            wait(client, tdx, "state", "failed")
            cancel = "tdx"
        elif cancel:
            key = tdx if cancel == "tdx" else qlib
            assert client.post("/api/processes/" + key + "/cancel").status_code == 202
            wait(client, key, "state", "cancelled")
        db.rollback()
        if cancel != "tdx":
            prices = wait(client, tdx, "state", "succeeded")
        if cancel != "qlib":
            features = wait(client, qlib, "state", "succeeded")
        if not cancel:
            assert prices["pid"] != features["pid"]
            assert prices["writer_pid"] == features["writer_pid"]
        assert db.execute("SELECT COUNT(*) FROM bars_1d").fetchone() == (
            0 if cancel == "tdx" else 2,
        )
        assert db.execute("SELECT COUNT(*) FROM qlib_daily").fetchone() == (
            0 if cancel == "qlib" else 2,
        )
        if cancel:
            wait(client, start(cancel).json()["id"], "state", "succeeded")
        assert not client.get("/api/processes/history").json()["busy_sources"]


def test_resident_writer_recovers_without_a_job(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app):
        queue = app.state.processes.writes
        first = queue.status()["pid"]
        assert first and not queue.status()["busy"]
        psutil.Process(first).kill()
        end = time.monotonic() + 4
        while queue.status()["pid"] in (None, first):
            assert time.monotonic() < end
            time.sleep(0.05)
        second = queue.status()["pid"]
        assert psutil.pid_exists(second)
    assert not psutil.pid_exists(second)
