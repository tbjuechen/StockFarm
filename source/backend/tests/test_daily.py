import pytest
from test_metadata import sample

from stockfarm.services.backfill.daily import normalize
from stockfarm.services.metadata.snapshot import normalize as snapshot
from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories.bars.daily import plan, save_day, store, universe
from stockfarm.storage.repositories.instruments.metadata import publish

ROWS = [
    (
        "2026-12-11",
        code,
        "10.1234",
        "11",
        "9",
        "10",
        "9",
        "120",
        "1234.567",
        "3",
        "1.5",
        trading,
        "1",
    )
    for code, trading in [("sh.600000", "1"), ("sz.000001", "0")]
]


def seed(root):
    initialize_databases(root)
    publish(root / "metadata.db", snapshot(*sample()))


def test_resume(tmp_path):
    seed(tmp_path)
    day = 20261211

    def abort():
        raise RuntimeError("cancel")

    with store(tmp_path) as db:
        assert plan(db, 20261210, 20261212)[0] == [day, 20261210]
        data = normalize(day, ROWS, universe(db))
        for rows in ([], ROWS[:1], ROWS * 2):
            with pytest.raises(ValueError):
                normalize(day, rows, universe(db))
        with pytest.raises(RuntimeError):
            save_day(db, day, "a", *data, abort)
        assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (0,)
        save_day(db, day, "a", *data, lambda: None)
        with pytest.raises(RuntimeError):
            save_day(db, day, "b", *data, abort)
    with store(tmp_path) as db:
        assert db.execute(
            "SELECT open,volume,amount,turnover_rate FROM bars_1d"
        ).fetchall() == [(101234, 120, 123457, 0.015)]
        assert db.execute(
            "SELECT sum(is_st) FROM meta.instrument_status"
        ).fetchone() == (2,)
        assert plan(db, 20261210, 20261212)[0] == [20261210]
        assert plan(db, day, day, True)[0] == [day]
        db.execute("DELETE FROM meta.status_imports")
        assert plan(db, day, day)[0] == [day]


def test_daily_process_resume(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_processes import wait_state

    from stockfarm.main import app
    from stockfarm.services.backfill.daily import FIELDS

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    (tmp_path / "baostock.py").write_text(f"""
import time
class Result:
    error_code="0"
    fields={FIELDS.split()!r}
    per_page_count="20000"
    data={ROWS!r}
    cur_row_num=0
    def next(self):
        return self.cur_row_num<len(self.data)
    def get_row_data(self):
        self.cur_row_num+=1
        return self.data[self.cur_row_num-1]
def login():return Result()
def logout():pass
def query_daily_history_k_AStock(date):
    if date=="2026-12-10":time.sleep(60)
    return Result()
""")
    payload = {"start": "2026-12-10", "end": "2026-12-11", "workers": 2}
    url = "/api/daily/backfill"
    with TestClient(app) as client:
        assert client.post(url, json={**payload, "workers": 0}).status_code == 422
        assert client.post(url, json=payload).json()["pending"] == 2
        run = wait_state(client, "2026-12-11 已提交 · 日 K 1 条 · 停牌 1 只")
        assert client.post(url, json=payload).status_code == 409
        assert client.post("/api/metadata/refresh").status_code == 409
        assert client.post("/api/processes/" + run["id"] + "/cancel").status_code == 202
        wait_state(client, "cancelled")
    with TestClient(app) as client:
        assert client.post("/api/daily/plan", json=payload).json()["pending"] == 1
        payload["start"] = payload["end"]
        assert client.post(url, json=payload).status_code == 409
        assert client.post(url, json={**payload, "mode": "full"}).status_code == 202
        assert wait_state(client, "succeeded")["transfers"]["1"]["bars"] == 1


@pytest.mark.parametrize("strategy", ["day", "stock"])
def test_two_download_workers(tmp_path, monkeypatch, strategy):
    from fastapi.testclient import TestClient
    from test_processes import wait_state

    from stockfarm.main import app
    from stockfarm.services.backfill.daily import FIELDS

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    (tmp_path / "baostock.py").write_text(f"""
import os,time,pathlib
root=pathlib.Path(__file__).parent
class Result:
    error_code="0"
    fields={FIELDS.split()!r}
    per_page_count="2000"
    cur_row_num=0
    def __init__(self,rows):
        self.data=rows
        (root/str(os.getpid())).touch()
        for i in range(100):
            if len(list(root.glob("[0-9]*")))==2:break
            time.sleep(.01)
        else: raise RuntimeError("workers did not overlap")
    def next(self):return self.cur_row_num<len(self.data)
    def get_row_data(self):
        self.cur_row_num+=1
        return self.data[self.cur_row_num-1]
def login():return type("Login",(),dict(error_code="0"))
def logout():pass
def query_daily_history_k_AStock(date):
    return Result([(date,*r[1:]) for r in {ROWS!r}])
def query_history_k_data_plus(code,fields,start,end,freq,adjust):
    assert freq=="d" and adjust=="3"
    return Result([(date,*r[1:]) for r in {ROWS!r} if r[1]==code for date in [start,end]])
""")
    with TestClient(app) as client:
        payload = {
            "strategy": strategy,
            "workers": 2,
            "start": "2026-12-10",
            "end": "2026-12-11",
        }
        assert client.post("/api/daily/backfill", json=payload).status_code == 202
        result = wait_state(client, "succeeded")
        assert result["transfers"]["1"]["requests"] == 2
        saved = result["transfers"]["2" if strategy == "stock" else "1"]
        assert (saved["rows"], saved["bars"], saved["suspended"]) == (2, 2, 2)
        assert client.post("/api/daily/plan", json=payload).json()["pending"] == 0
        assert not list(tmp_path.glob("backfill-*.db"))


def test_spool_survives_interruption(tmp_path):
    from stockfarm.storage.repositories.bars.staging import (
        outstanding,
        read_day,
        save_stock,
        staging,
    )

    seed(tmp_path)
    day = 20261211
    with store(tmp_path) as db:
        stocks = universe(db)
    with pytest.raises(RuntimeError), staging(tmp_path, "a", "b", True) as stage:
        save_stock(stage, ROWS[0][1], ROWS[:1], {day})
        raise RuntimeError("interrupted")
    with staging(tmp_path, "a", "b", False) as stage:
        assert [x[0] for x in outstanding(stage, [day], stocks)] == ["sz.000001"]
        assert list(read_day(stage, day)) == [list(ROWS[0])]


def test_stock_job_spans_all_years(tmp_path, monkeypatch):
    from stockfarm.workers.backfill import daily

    jobs = []

    def capture(stage, days, planned, workers, metrics):
        assert metrics["total"] == 1 and metrics["unit"] == "stock"
        jobs.extend(planned)
        raise RuntimeError("plan only")

    monkeypatch.setattr(daily, "download_stocks", capture)
    with pytest.raises(RuntimeError, match="plan only"):
        daily.by_stock(
            None,
            tmp_path,
            "1990-12-19",
            "2026-12-11",
            True,
            [20261211, 20200102, 19991231, 19901219],
            [("sh.600000", 1, 19991110, None)],
            2,
        )
    assert jobs == [("sh.600000", "1999-12-31", "2026-12-11")]
