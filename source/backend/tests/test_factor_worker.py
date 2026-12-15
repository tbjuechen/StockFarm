import time

from fastapi.testclient import TestClient
from test_factor_market import populate

from stockfarm.main import app
from stockfarm.services.factors.results import values
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import changed


def wait_for(root, key, old=None):
    end = time.monotonic() + 12
    while time.monotonic() < end:
        with reg.catalog(root) as db:
            info = next(v for v in reg.versions(db) if v["key"] == key)
        if info["state"] == "succeeded" and info["current_release"] != old:
            return info
        assert info["state"] != "failed", info["error"]
        time.sleep(0.03)
    raise AssertionError(info)


def test_recover_auto_update(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_FACTOR_AUTO", "1")
    populate(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        reg.register(db, "avg", "均线", "MA(close,2)", {})
        db.execute("UPDATE factor_jobs SET state='running',run_id='lost'")
    with TestClient(app) as client:
        first = wait_for(tmp_path, "avg")
        assert client.get("/api/processes/" + first["run_id"]).json()["datasets"] == [
            "factor"
        ]
    with reg.catalog(tmp_path, True) as db:
        reg.register(db, "twice", "两倍", "2*avg", reg.defaults(db))
    with store(tmp_path) as db, db:
        db.execute("UPDATE bars_1d SET close=110000 WHERE trade_date=20261211")
        changed(db, "prices", 20261211, 20261211)
    with TestClient(app):
        wait_for(tmp_path, "twice")
        wait_for(tmp_path, "avg", first["current_release"])
        assert values(tmp_path, "twice")["items"][0]["value"] == 21
        assert app.state.processes.history.metadata_result() is None
