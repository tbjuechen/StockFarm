import json
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event, RLock, get_ident

import httpx
import pytest
from fastapi.testclient import TestClient
from test_daily import seed
from test_processes import wait_state

from stockfarm.main import app
from stockfarm.providers.eastmoney.f10 import TABLES, Client, page_file
from stockfarm.services.backfill.financial import normalize, plan
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.financial import publish, reports, universe
from stockfarm.workers.backfill import financial

ROW = {
    "SECUCODE": "600000.SH",
    "REPORT_DATE": "2020-09-30 00:00:00",
    "NOTICE_DATE": "2020-10-29",
    "UPDATE_DATE": None,
    "CURRENCY": "CNY",
    "ROEJQ": 12.5,
    "OPERATE_INCOME": 123.456,
    "EXTRA": 0,
}


def page(*rows):
    return {"data": rows, "count": len(rows), "pages": 1}


def test_paging_and_empty():
    def get(request):
        p = request.url.params
        assert p["reportName"] == "RPT_F10_FINANCE_GINCOME"
        assert p["sortColumns"] == "REPORT_DATE,SECUCODE"
        return httpx.Response(200, json={"code": 9201, "message": "返回数据为空"})

    with httpx.Client(transport=httpx.MockTransport(get)) as http:
        client = Client(http, 5)
        assert client.fetch("GINCOME", 2020, 1)["count"] == 0
        with pytest.raises(ValueError):
            client.fetch("GINCOME", 2020, 2)
        assert client.requests == 2
    for bad in (
        page(ROW, ROW),
        page(dict(ROW, REPORT_DATE="2021-09-30")),
        dict(page(ROW), count=2),
    ):
        with pytest.raises(ValueError):
            normalize(2020, "GINCOME", [bad], {"600000.SH"})


def test_revision_rollback_and_resume(tmp_path):
    seed(tmp_path)
    symbols, fp = universe(tmp_path)

    def write(row, authorize=lambda: None):
        count, rows = normalize(
            2020, "GINCOME", [page(row, dict(row, SECUCODE="800000.BJ"))], symbols
        )
        assert count == 2 and len(rows) == 1
        return publish(db, 2020, "GINCOME", fp, count, rows, "test", authorize)

    def abort():
        raise RuntimeError("cancel")

    with connection(tmp_path / "financial.db") as db:
        with pytest.raises(RuntimeError):
            write(ROW, abort)
        assert not db.execute("SELECT * FROM financial_imports").fetchall()
        assert write(ROW) == 1
        assert write(ROW) == 0
        updated = dict(ROW, OPERATE_INCOME=456, CURRENCY="USD")
        with pytest.raises(RuntimeError):
            write(updated, abort)
        assert db.execute(
            "SELECT revenue,roe,notice_date FROM financial_reports"
        ).fetchall() == [(12346, 0.125, 20201029)]
        assert write(updated) == 1
        assert db.execute(
            "SELECT is_current FROM financial_reports ORDER BY id"
        ).fetchall() == [(0,), (1,)]
    with connection(tmp_path / "financial.db") as db:
        assert (2020, "GINCOME") not in plan(db, 2020, 2020, 2026, fp, False)
        for year, key, full in [
            (2021, fp, False),
            (2026, "changed", False),
            (2026, fp, True),
        ]:
            assert (2020, "GINCOME") in plan(db, 2020, 2020, year, key, full)
    fields = reports(tmp_path, "600000.SH")["records"]["income"]["fields"]
    assert fields["EXTRA"] == 0
    assert fields["CURRENCY"] == "USD"
    assert fields["OPERATE_INCOME"] == 456


def test_platform_backfill(tmp_path, monkeypatch):
    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    cache = tmp_path / "f10" / "pages"
    cache.mkdir(parents=True)
    for table in TABLES:
        sample = (
            page(dict(ROW, TEMPLATE=table))
            if table.startswith(("B", "G", "MAIN"))
            else page()
        )
        page_file(cache, table, 2020, 1).write_bytes(
            zlib.compress(json.dumps(sample).encode())
        )
    url = "/api/financial/backfill"
    params = {"start": 2020, "end": 2020}
    with TestClient(app) as client:
        assert client.get("/api/financial/reports/600000.SH").json()["periods"] == []
        assert client.post(url, json=dict(params, qps=0)).status_code == 422
        assert client.post(url, json=dict(params, workers=0)).status_code == 422
        assert client.post(url, json=dict(params, end=1990)).status_code == 422
        with connection(tmp_path / "financial.db") as db:
            db.execute("BEGIN IMMEDIATE")
            task = client.post(url, json=dict(params, qps=20, workers=10))
            assert task.status_code == 202
            state = client.get("/api/processes/history").json()
            assert state["financial_busy"] and not state["pipeline_busy"]
            assert not state["busy_sources"]
            # The second batch can download while the first waits for SQLite.
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                run = client.get("/api/processes").json()[0]
                if run["transfers"].get("1", {}).get("pages", 0) >= 3:
                    break
                time.sleep(0.01)
            else:
                pytest.fail("downloads stalled behind the writer")
            assert run["writer_pid"] and run["writer_pid"] != run["pid"]
            assert run["transfers"]["1"]["rows"] == 0
            cancel = f"/api/processes/{task.json()['id']}/cancel"
            assert client.post(cancel).status_code == 202
            wait_state(client, "cancelled")
            db.rollback()
        assert client.get("/api/financial/status").json()["batches"] == 0
        ready = client.get("/api/processes/history").json()["ready"]
        assert ready == {"financial": True, "daily": True}
        # A malformed second batch must not undo the first commit.
        second = page_file(cache, TABLES[1], 2020, 1)
        original = second.read_bytes()
        second.write_bytes(zlib.compress(json.dumps(dict(page(), count=1)).encode()))
        assert client.post(url, json=dict(params, workers=1)).status_code == 202
        wait_state(client, "failed")
        assert client.get("/api/financial/status").json()["batches"] == 1
        second.write_bytes(original)
        task = client.post(url, json=params)
        assert task.status_code == 202
        assert client.post(url, json=params).status_code == 409
        assert client.post("/api/metadata/refresh").status_code == 409
        run = wait_state(client, "succeeded")
        assert run["id"] == task.json()["id"]
        assert run["transfers"]["1"]["rows"] == len(TABLES) - 1
        assert client.get("/api/financial/status").json()["batches"] == len(TABLES)
        body = client.get("/api/financial/reports/600000.sh?period=20200930").json()
        assert body["periods"] == [20200930]
        market = client.get("/api/financial/market?q=600000").json()
        assert market["period"] == 20200930 and market["total"] == 1
        assert market["items"][0]["records"] == body["records"]
        assert client.get("/api/financial/market?offset=1").json()["items"] == []
        assert set(body["records"]) == {"balance", "income", "cashflow", "indicators"}
        assert body["records"]["income"]["dataset"] == "BINCOME"
        assert client.post(url, json=params).status_code == 202
        skipped = wait_state(client, "succeeded")
        assert skipped["transfers"]["1"]["total"] == 0
        assert skipped["writer_pid"] is None


def test_missing_metadata_blocks_backfills(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        state = client.get("/api/processes/history").json()
        assert state["ready"] == {"financial": False, "daily": False}
        assert (
            client.post("/api/financial/backfill", json={"end": 2020}).status_code
            == 409
        )
        assert client.post("/api/daily/pipeline/update").status_code == 409
        for source in ("tdx", "baostock", "qlib"):
            body = {"source": source, "start": "2020-01-01", "end": "2020-01-02"}
            assert client.post("/api/daily/backfill", json=body).status_code == 409


def test_cross_year_downloads_publish_ready_batches_first(monkeypatch, tmp_path):
    slow, fast = (2021, "GINCOME"), (2020, "GBALANCE")
    release = Event()
    writes = []
    seen = []
    threads = set()

    def fetch(client, cache, table, year, page):
        seen.append((year, table, page))
        if (year, table) == slow:
            assert release.wait(3), "slow first page blocked the other year"
            return {"pages": 1}
        threads.add(get_ident())
        return {"pages": 3}

    def publish_ready(year, table, size):
        writes.append((year, table, size))
        release.set()

    monkeypatch.setattr(financial, "cached_page", fetch)
    metrics = {"pages": 0}
    with ThreadPoolExecutor(2) as pool, ThreadPoolExecutor(1) as relay:
        financial.dispatch(
            [slow, fast],
            2,
            pool,
            relay,
            None,
            tmp_path,
            False,
            publish_ready,
            metrics,
            lambda message: None,
            RLock(),
        )
    assert writes == [(*fast, 3), (*slow, 1)]
    assert sorted(seen) == [(*fast, i) for i in range(1, 4)] + [(*slow, 1)]
    assert metrics["pages"] == 4
    assert len(threads) == 1
    assert [p for y, t, p in seen if (y, t) == fast] == [1, 2, 3]


@pytest.mark.parametrize(
    "value,minimum,maximum",
    [
        ("120", 120, 120),
        ("broken", 60, 60),
        ("NaN", 60, 60),
        ("Wed, 16 Dec 2099 04:00:00 GMT", 3600, 3600),
        ("Wed, 16 Dec 2009 04:00:00 GMT", 60, 60),
    ],
)
def test_retry_after_supports_dates_and_invalid_values(value, minimum, maximum):
    from stockfarm.providers.eastmoney.f10 import retry_delay

    assert minimum <= retry_delay(value) <= maximum


def test_f10_throttle_sleeps_without_lock(monkeypatch):
    from stockfarm.providers.eastmoney import f10

    now = [0.0]
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, json={"code": 9201, "message": "返回数据为空"}
            )
        )
    ) as http:
        client = Client(http, 5)
        client.ready = 2

        def sleep(delay):
            assert client.lock.acquire(blocking=False)
            client.lock.release()
            now[0] += delay

        monkeypatch.setattr(f10.time, "monotonic", lambda: now[0])
        monkeypatch.setattr(f10.time, "sleep", sleep)
        assert client.fetch("GINCOME", 2020, 1)["count"] == 0
        assert client.requests == 1


def test_financial_invalid_publish_clears_pages_but_cancel_preserves_them(
    tmp_path, monkeypatch
):
    import sqlite3

    from stockfarm.workers.backfill import financial_writer as writer

    path = page_file(tmp_path, "GINCOME", 2020, 1)
    temporary = path.with_suffix(".tmp")

    def fail(*_):
        raise sqlite3.IntegrityError("invalid row")

    monkeypatch.setattr(writer, "publish", fail)
    monkeypatch.setattr(writer, "normalize", lambda *_: (1, [ROW]))
    path.write_bytes(zlib.compress(json.dumps(page(ROW)).encode()))
    temporary.write_bytes(b"partial")
    with pytest.raises(sqlite3.IntegrityError):
        writer.write_batch(None, tmp_path, set(), "fp", "run", 2020, "GINCOME", 1)
    assert not path.exists() and not temporary.exists()
    path.write_bytes(zlib.compress(json.dumps(page(ROW)).encode()))

    def cancel(*_):
        raise RuntimeError("cancel")

    monkeypatch.setattr(writer, "publish", cancel)
    with pytest.raises(RuntimeError):
        writer.write_batch(None, tmp_path, set(), "fp", "run", 2020, "GINCOME", 1)
    assert path.exists()


def test_financial_period_index_is_used(tmp_path):
    seed(tmp_path)
    with connection(tmp_path / "financial.db") as db:
        plan = db.execute(
            "EXPLAIN QUERY PLAN SELECT DISTINCT symbol FROM financial_reports INDEXED BY financial_by_period WHERE is_current=1 AND report_date=? ORDER BY symbol",
            (20200930,),
        ).fetchall()
    assert any("SEARCH" in row[3] and "financial_by_period" in row[3] for row in plan)
