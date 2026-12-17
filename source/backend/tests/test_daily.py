import pytest
from test_metadata import sample

from stockfarm.services.backfill.daily import normalize
from stockfarm.services.metadata.snapshot import normalize as snapshot
from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories.bars.daily import plan, save_day, store, universe
from stockfarm.storage.repositories.instruments.metadata import publish

FAKE_FACTORS = """
class Factors:
    error_code="0"
    fields="code dividOperateDate foreAdjustFactor backAdjustFactor adjustFactor".split()
    per_page_count="2000"
    cur_row_num=0
    def __init__(self,code,day):
        self.data=[(code,day,"0.9","1.5","1.1")] if code=="sh.600000" and day=="2026-12-11" else []
    def next(self):return self.cur_row_num<len(self.data)
    def get_row_data(self):
        self.cur_row_num+=1
        return self.data[self.cur_row_num-1]
def query_daily_adjust_factor(date):return Factors("sh.600000",date)
def query_adjust_factor(code,start_date,end_date):return Factors(code,end_date)
"""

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
        "-0.512345",
        "-5.4321",
        "0",
        "",
        "1.2",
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
            save_day(db, day, "a", *data, abort, factors=[])
        assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (0,)
        save_day(db, day, "a", *data, lambda: None, factors=[])
        with pytest.raises(RuntimeError):
            save_day(db, day, "b", *data, abort, factors=[])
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
    from stockfarm.providers.baostock.daily import FIELDS

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_BACKFILL_RETRY_SECONDS", "0")
    (tmp_path / "baostock.py").write_text(f"""
{FAKE_FACTORS}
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
        run = wait_state(
            client, "2026-12-11 已提交 · 日 K 1 条 · 停牌 1 只 · 因子 1 条"
        )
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
    from stockfarm.providers.baostock.daily import FIELDS

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_BACKFILL_RETRY_SECONDS", "0")
    (tmp_path / "baostock.py").write_text(f"""
{FAKE_FACTORS}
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
            if len(list(root.glob("[0-9]*")))>=2:break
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
        assert result["transfers"]["1"]["requests"] == 4
        assert result["transfers"]["1"]["factors"] == 1
        with store(tmp_path) as db, db:
            db.execute(
                "UPDATE meta.instruments SET list_date=20261210 WHERE symbol='600000.SH'"
            )
        assert client.get("/api/daily/bars/600000.SH").json()["adjustment_ready"]
        assert (
            client.get("/api/daily/bars/600000.SH").json()["factors"][0][
                "back_adjust_factor"
            ]
            == 1.5
        )
        saved = result["transfers"]["2" if strategy == "stock" else "1"]
        assert (saved["rows"], saved["bars"], saved["suspended"]) == (2, 2, 2)
        assert client.post("/api/daily/plan", json=payload).json()["pending"] == 0
        assert not list(tmp_path.glob("backfill-*.db"))


def test_stock_job_spans_all_years():
    from stockfarm.storage.repositories.bars.stocks import stock_plan

    jobs, _, _ = stock_plan(
        None,
        [20261211, 20200102, 19991231, 19901219],
        [("sh.600000", 1, 19991110, None)],
        True,
    )
    assert jobs == [("sh.600000", 19991231, 20261211)]


def test_stock_batches_resume_and_tail(tmp_path, monkeypatch):
    from stockfarm.workers.backfill import daily

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_RUN_ID", "test")
    day = 20261211
    with store(tmp_path) as db:
        with db:
            for i in range(12):
                db.execute(
                    """INSERT INTO meta.instruments(symbol,code,exchange,name,asset_type,list_date,status,updated_at)
                    VALUES(?,?,'SH','甲','STOCK',20000101,'LISTED',1)""",
                    (f"6010{i:02}.SH", f"6010{i:02}"),
                )
        stocks = [
            (f"sh.{code}", pk, 20000101, None)
            for code, pk in db.execute(
                "SELECT code,id FROM meta.instruments WHERE code LIKE '6010%'"
            )
        ]

        def count():
            with store(tmp_path) as other:
                return other.execute("SELECT count(*) FROM bars_1d").fetchone()[0]

        def stream(jobs, workers, metrics):
            for key, _, _ in jobs:
                yield key, ([(ROWS[0][0], key, *ROWS[0][2:])], [])

        def interrupt(jobs, workers, metrics):
            for i, row in enumerate(stream(jobs, workers, metrics)):
                if i == 9:
                    assert count() == 0
                if i == 10:
                    assert count() == 10
                yield row
            raise RuntimeError("interrupted")

        monkeypatch.setattr(daily, "download", interrupt)
        monkeypatch.setattr(daily, "authorize", lambda: None)
        with pytest.raises(RuntimeError, match="interrupted"):
            daily.by_stock(db, False, [day], stocks, 2)
        assert count() == 10 and plan(db, day, day)[0] == [day]

        def resume(jobs, workers, metrics):
            assert len(jobs) == 2 and metrics["reused"] == 10
            yield from stream(jobs, workers, metrics)

        monkeypatch.setattr(daily, "download", resume)
        daily.by_stock(db, False, [day], stocks, 2)
        assert count() == 12 and plan(db, day, day)[1]["bars"] == 12
        monkeypatch.setattr(daily, "download", stream)

        def abort():
            raise RuntimeError("cancel")

        monkeypatch.setattr(daily, "authorize", abort)
        with pytest.raises(RuntimeError, match="cancel"):
            daily.by_stock(db, True, [day], stocks, 2)
        assert count() == 12 and plan(db, day, day)[1]["bars"] == 12


def test_chart_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from stockfarm.main import app

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with store(tmp_path) as db:
        for day in [20261211, 20261210]:
            raw = [(f"2026-12-{day % 100}", *r[1:]) for r in ROWS]
            save_day(
                db,
                day,
                "sample",
                *normalize(day, raw, universe(db)),
                lambda: None,
                factors=[],
            )
        with db:
            db.execute("UPDATE bars_1d SET is_final=0 WHERE trade_date=20261210")
    with TestClient(app) as client:
        for q in ["甲", "600000", "sh600000"]:
            assert (
                client.get("/api/daily/search", params={"q": q}).json()[0]["symbol"]
                == "600000.SH"
            )
        url = "/api/daily/bars/"
        assert client.get(url + "missing").status_code == 404
        assert client.get(url + "000001.SZ").json()["bars"] == []
        result = client.get(url + "600000.sh").json()
        (bar,) = result["bars"]
        assert [
            bar[k]
            for k in (
                "adjust_flag",
                "trade_status",
                "is_st",
                "pct_chg",
                "pe_ttm",
                "pb_mrq",
                "ps_ttm",
                "pcf_ncf_ttm",
            )
        ] == [3, 1, 1, -0.512345, -5.4321, 0, None, 1.2]
        assert (
            bar["trade_date"],
            bar["open"],
            bar["volume"],
            bar["turnover"],
            bar["turnover_rate"],
        ) == (20261211, 10.1234, 120, 1234.57, 0.015)


def test_sync_one_stock(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_processes import wait_state

    from stockfarm.main import app
    from stockfarm.providers.baostock.daily import FIELDS

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_BACKFILL_RETRY_SECONDS", "0")
    (tmp_path / "baostock.py").write_text(f"""
{FAKE_FACTORS}
class Result:
    error_code="0"
    fields={FIELDS.split()!r}
    per_page_count="2000"
    cur_row_num=0
    def next(self): return self.cur_row_num<len(self.data)
    def get_row_data(self):
        self.cur_row_num+=1
        return self.data[self.cur_row_num-1]
def login():return Result()
def logout():pass
def query_history_k_data_plus(code,fields,start,end,freq,adjust):
    result=Result()
    if code=="sh.000001":
        assert fields.split(",")==result.fields
        result.fields=fields.split(",")
        result.data=[(day,code,*{ROWS[0][2:]!r}) for day in [start,end]]
        return result
    assert code=="sh.600000"
    result.data=[(day,*{ROWS[0][1:]!r}) for day in [start,end]]
    return result
""")
    with store(tmp_path) as db:
        save_day(
            db,
            20261211,
            "prior",
            *normalize(20261211, ROWS, universe(db)),
            lambda: None,
            factors=[],
        )
    with TestClient(app) as client:
        assert client.post("/api/daily/sync/unknown").status_code == 404
        assert client.post("/api/daily/sync/600000.SH").status_code == 202
        run = wait_state(client, "succeeded")
        assert run["options"]["symbol"] == "600000.SH"
        assert run["transfers"]["1"]["requests"] == 2
        assert len(client.get("/api/daily/bars/600000.SH").json()["bars"]) == 2
        with store(tmp_path) as db:
            assert plan(db, 20261210, 20261211)[0] == [20261210]
            assert db.execute(
                "SELECT count(*) FROM meta.instrument_status"
            ).fetchone() == (3,)

        assert {
            r["symbol"] for r in client.get("/api/daily/search?q=000001").json()
        } == {"000001.SH", "000001.SZ"}
        assert client.post("/api/daily/sync/000001.SH").status_code == 202
        assert wait_state(client, "succeeded")["options"]["symbol"] == "000001.SH"
        with store(tmp_path) as db:
            assert plan(db, 20261210, 20261211)[0] == [20261210]
            assert db.execute(
                "SELECT count(*) FROM meta.instrument_status"
            ).fetchone() == (3,)
            save_day(
                db,
                20261211,
                "refresh",
                *normalize(20261211, ROWS, universe(db)),
                lambda: None,
                factors=[],
            )
        index = client.get("/api/daily/bars/000001.SH").json()
        assert index["name"] == "上证指数" and index["asset_type"] == "INDEX"
        assert len(index["bars"]) == 2
        assert not client.get("/api/daily/bars/000001.SZ").json()["bars"]


def test_index_rejects_partial_download_and_skips_invalid_ohlc():
    from stockfarm.services.backfill.daily import normalize_index

    dates = {20261210, 20261211}
    valid = ("2026-12-11", "sh.000001", *ROWS[0][2:])
    inconsistent = ("2026-12-10", "sh.000001", "12", *valid[3:])
    bars, skipped = normalize_index(7, [inconsistent, valid], dates)
    assert skipped == ["2026-12-10"]
    assert [b[:2] for b in bars] == [(7, 20261211)]


def test_index_skips_unparseable_amount():
    from stockfarm.services.backfill.daily import normalize_index

    bad = list(ROWS[0])
    bad[8] = "not-a-number"
    invalid = ("2026-12-10", "sh.000001", *bad[2:])
    valid = ("2026-12-11", "sh.000001", *ROWS[0][2:])
    bars, skipped = normalize_index(7, [invalid, valid], {20261210, 20261211})
    assert skipped == ["2026-12-10"]
    assert [b[:2] for b in bars] == [(7, 20261211)]


def test_blank_volume_and_amount_treated_as_suspended(tmp_path):
    from stockfarm.services.backfill.daily import normalize_stock
    from stockfarm.storage.repositories.bars.daily import save_batch
    from stockfarm.storage.repositories.bars.stocks import stock_plan

    seed(tmp_path)
    dates = {20261210, 20261211}
    blank_day = (
        "2026-12-10",
        "sh.600000",
        "4.4900",
        "4.4900",
        "4.4900",
        "4.4900",
        "4.4900",
        "",
        "",
        "3",
        "",
        "1",
        "0",
        "",
        "",
        "",
        "",
        "",
    )
    normal_day = ROWS[0]
    with store(tmp_path) as db:
        pk = db.execute(
            "SELECT id FROM meta.instruments WHERE symbol='600000.SH'"
        ).fetchone()[0]
        bars, statuses = normalize_stock(
            "sh.600000", pk, [blank_day, normal_day], dates, 20261210, 20261211, 2
        )
        assert [b[1] for b in bars] == [20261211]
        assert [s[:4] for s in statuses] == [(pk, 20261210, 0, 0), (pk, 20261211, 1, 1)]
        save_batch(db, [(bars, statuses)], lambda: None, factor_sets=[])
        jobs, _, _ = stock_plan(
            db, [20261211, 20261210], [("sh.600000", pk, 20261210, None)], False
        )
        assert jobs == []

    half_blank = (
        "2026-12-10",
        "sh.600000",
        "4.4900",
        "4.4900",
        "4.4900",
        "4.4900",
        "4.4900",
        "100",
        "",
        "3",
        "",
        "1",
        "0",
    )
    with pytest.raises((ValueError, ArithmeticError)):
        normalize_stock("sh.600000", 1, [half_blank], {20261210}, 20261210, 20261210, 1)


def test_pool_fetch_reconnects_and_retries(monkeypatch):
    import sys
    import types

    from stockfarm.providers.baostock.daily import FIELDS
    from stockfarm.workers.backfill import pool

    class Lock:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class Counter:
        value = 0

        def get_lock(self):
            return Lock()

    events = []
    calls = 0

    class Result:
        error_code = "0"
        fields = FIELDS.split()
        per_page_count = "1"
        cur_row_num = 0

        def __init__(self, rows, incomplete=False):
            self.data = rows
            self.per_page_count = "1" if incomplete else "2000"

        def next(self):
            return self.cur_row_num < len(self.data)

        def get_row_data(self):
            self.cur_row_num += 1
            return self.data[self.cur_row_num - 1]

    fake_bs = types.ModuleType("baostock")
    fake_bs.login = lambda: (events.append("login"), Result([]))[1]
    fake_bs.logout = lambda: events.append("logout")

    def query(code, fields, start, end, freq, adjust):
        nonlocal calls
        calls += 1
        return Result([ROWS[0]], incomplete=(calls == 1))

    factor_calls = 0

    def factors(**kwargs):
        nonlocal factor_calls
        factor_calls += 1
        if factor_calls == 1:
            raise TimeoutError()
        r = Result([])
        r.fields = [
            "code",
            "dividOperateDate",
            "foreAdjustFactor",
            "backAdjustFactor",
            "adjustFactor",
        ]
        return r

    fake_bs.query_adjust_factor = factors
    fake_bs.query_history_k_data_plus = query
    monkeypatch.setitem(sys.modules, "baostock", fake_bs)
    monkeypatch.setattr(pool, "requests", Counter(), raising=False)

    rows, events_rows = pool.fetch(
        pool.DownloadJob("sh.600000", "2026-12-11", "2026-12-11"),
        attempts=3,
        retry_base=0,
    )
    assert len(rows) == 1 and not events_rows
    assert calls == 2
    assert factor_calls == 2
    assert events == ["logout", "login"] * 2


def test_download_isolates_single_stock_failure_and_allows_resume(
    tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient
    from test_processes import wait_state

    from stockfarm.main import app
    from stockfarm.providers.baostock.daily import FIELDS

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_BACKFILL_RETRY_SECONDS", "0")
    (tmp_path / "baostock.py").write_text(f"""
{FAKE_FACTORS}
import pathlib
root = pathlib.Path(__file__).parent
class Result:
    error_code="0"
    fields={FIELDS.split()!r}
    per_page_count="2000"
    cur_row_num=0
    def __init__(self, rows, incomplete=False):
        self.data = rows
        self.per_page_count = "1" if incomplete else "2000"
    def next(self): return self.cur_row_num < len(self.data)
    def get_row_data(self):
        self.cur_row_num += 1
        return self.data[self.cur_row_num - 1]
def login(): return Result([])
def logout(): pass
def query_history_k_data_plus(code, fields, start, end, freq, adjust):
    if code == "sz.000001" and not (root / "recover").exists():
        return Result([("2026-12-11", code, *{ROWS[1][2:]!r})], incomplete=True)
    row = {ROWS[0]!r} if code == "sh.600000" else {ROWS[1]!r}
    return Result([(day, *row[1:]) for day in [start, end]])
""")
    payload = {
        "strategy": "stock",
        "workers": 1,
        "start": "2026-12-10",
        "end": "2026-12-11",
    }
    with TestClient(app) as client:
        assert client.post("/api/daily/backfill", json=payload).status_code == 202
        failed = wait_state(client, "failed")
        assert failed["transfers"]["1"]["failed"] == 1
        assert failed["transfers"]["1"]["committed"] == 1
        # The succeeded stock is persisted, while the day checkpoint stays incomplete.
        assert len(client.get("/api/daily/bars/600000.SH").json()["bars"]) == 2
        assert client.post("/api/daily/plan", json=payload).json()["pending"] == 2

        (tmp_path / "recover").touch()
        assert client.post("/api/daily/backfill", json=payload).status_code == 202
        succeeded = wait_state(client, "succeeded")
        assert succeeded["transfers"]["1"]["reused"] == 1
        assert succeeded["transfers"]["1"]["committed"] == 1
        assert client.post("/api/daily/plan", json=payload).json()["pending"] == 0


def test_legacy_coverage_and_suspension_corrections(tmp_path):
    import json

    from stockfarm.storage.repositories.bars.daily import save_batch
    from stockfarm.storage.repositories.bars.stocks import stock_plan

    seed(tmp_path)
    day = 20261211
    with store(tmp_path) as db:
        stocks = universe(db)
        stock = next(s for s in stocks if s[0] == "sh.600000")
        save_day(
            db, day, "sample", *normalize(day, ROWS, stocks), lambda: None, factors=[]
        )
        raw = json.loads(
            db.execute("SELECT source_row FROM daily_suspensions").fetchone()[0]
        )
        assert (
            len(raw) == 18 and raw["tradestatus"] == "0" and raw["peTTM"] == "-5.4321"
        )
        with db:
            db.execute("UPDATE daily_imports SET fields_complete=0")
            db.execute("UPDATE bars_1d SET adjust_flag=NULL")
        assert plan(db, day, day)[0] == [day]
        assert len(stock_plan(db, [day], [stock], False)[0]) == 1
        updated = (*ROWS[0][:13], "", "", "", "", "")
        save_batch(
            db, [normalize(day, [updated], [stock])], lambda: None, factor_sets=[]
        )
        assert stock_plan(db, [day], [stock], False)[0] == []
        assert db.execute("SELECT pe_ttm FROM bars_1d").fetchone() == (None,)
        suspended = (*updated[:11], "0", *updated[12:])
        save_batch(
            db, [normalize(day, [suspended], [stock])], lambda: None, factor_sets=[]
        )
        assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (0,)
        save_batch(
            db, [normalize(day, [updated], [stock])], lambda: None, factor_sets=[]
        )
        assert db.execute("SELECT count(*) FROM daily_suspensions").fetchone() == (1,)


def test_factor_validation_and_paired_rollback(tmp_path):
    from stockfarm.services.backfill.factors import normalize_factors
    from stockfarm.storage.repositories.bars.daily import save_batch
    from stockfarm.storage.repositories.bars.stocks import stock_plan

    seed(tmp_path)
    day = 20261211
    with store(tmp_path) as db:
        stocks = universe(db)
        stock = next(s for s in stocks if s[0] == "sh.600000")
        code, pk = stock[:2]
        event = (code, "2026-12-11", "0.987654", "1.2", "1.04")
        ids = {code: pk}
        factors = normalize_factors([event], ids, day, day, code)
        for invalid in (
            [event, event],
            [(code, "2026-12-10", *event[2:])],
            [(*event[:-1], "nan")],
            [("sz.000001", *event[1:])],
        ):
            with pytest.raises(ValueError):
                normalize_factors(invalid, ids, day, day, code)
        data = normalize(day, ROWS, stocks)

        def abort():
            raise RuntimeError("cancel")

        with pytest.raises(RuntimeError):
            save_day(db, day, "aborted", *data, abort, factors=factors)
        assert not db.execute("SELECT 1 FROM adjustment_factors").fetchone()
        save_day(db, day, "first", *data, lambda: None, factors=factors)
        with pytest.raises(RuntimeError):
            save_batch(db, [data], abort, factor_sets=[(pk, day, day, [])])
        assert db.execute(
            "SELECT back_adjust_factor FROM adjustment_factors"
        ).fetchall() == [(1.2,)]
        with db:
            db.execute("UPDATE bars_1d SET factors_checked=0")
        assert stock_plan(db, [day], [stock], False)[0]
        save_day(db, day, "next", *data, lambda: None, factors=[])
        assert not db.execute("SELECT 1 FROM adjustment_factors").fetchone()
        assert not stock_plan(db, [day], [stock], False)[0]


def test_stock_incremental_preserves_factors_between_missing_dates(
    tmp_path, monkeypatch
):
    from stockfarm.workers.backfill import daily

    seed(tmp_path)
    with store(tmp_path) as db:
        stock = next(s for s in universe(db) if s[0] == "sh.600000")
        code, pk = stock[:2]
        with db:
            db.execute(
                "INSERT INTO adjustment_factors VALUES(?,20261210,1,1.2,1,1)", (pk,)
            )

        def stream(*args):
            rows = [
                (date, *ROWS[0][1:])
                for date in ["2026-12-09", "2026-12-10", "2026-12-11"]
            ]
            yield (
                code,
                (
                    rows,
                    [
                        (code, "2026-12-10", "1", "99", "1"),
                        (code, "2026-12-11", "1", "2", "1"),
                    ],
                ),
            )

        monkeypatch.setattr(daily, "download", stream)
        monkeypatch.setattr(daily, "authorize", lambda: None)
        monkeypatch.setenv("STOCKFARM_RUN_ID", "sparse")
        daily.by_stock(db, False, [20261211, 20261209], [stock], 1)
        assert db.execute(
            "SELECT ex_date,back_adjust_factor FROM adjustment_factors ORDER BY ex_date"
        ).fetchall() == [(20261210, 1.2), (20261211, 2)]


def test_named_bar_bindings_ignore_provider_column_order(tmp_path):
    from stockfarm.providers.baostock.daily import FIELDS
    from stockfarm.providers.baostock.metadata import read_rows
    from stockfarm.services.backfill.daily import DailyBar

    class Result:
        fields = FIELDS.split()[::-1]
        data = (ROWS[0][::-1],)
        per_page_count = 2000
        error_code = "0"
        cur_row_num = 0

        def next(self):
            return self.cur_row_num < len(self.data)

        def get_row_data(self):
            self.cur_row_num += 1
            return self.data[self.cur_row_num - 1]

    seed(tmp_path)
    with store(tmp_path) as db:
        rows = read_rows(Result(), FIELDS)
        bars, statuses = normalize(20261211, [*rows, ROWS[1]], universe(db))
        (bar,) = bars
        assert bar.open == 101234 and bar.prev_close == 90000 and bar.amount == 123457
        assert bar.ps_ttm is None and bar.pcf_ncf_ttm == 1.2
        save_day(db, 20261211, "named", bars, statuses, lambda: None, factors=[])
        # Select by the named model's fields independently of physical column order.
        assert (
            db.execute(
                "SELECT " + ", ".join(DailyBar._fields) + " FROM bars_1d"
            ).fetchone()
            == bar
        )
    broken = Result()
    broken.data = [("short",)]
    with pytest.raises(ValueError, match="Incomplete BaoStock row"):
        read_rows(broken, FIELDS)


def test_list_date_delisting_and_scoped_rows(tmp_path):
    from stockfarm.storage.repositories.bars.daily import target_stock, trading_bounds

    seed(tmp_path)
    with store(tmp_path) as db:
        stock = target_stock(db, "000002.SZ")
        assert stock.source_symbol == "sz.000002"
        assert stock.delist_date == 20200101
        assert trading_bounds(db, 20261212, stock) == (None, None)
        recent = stock._replace(list_date=20261210, delist_date=20261211)
        assert trading_bounds(db, 20261212, recent) == (20261210, 20261210)
        assert trading_bounds(db, 20261210) == (20261210, 20261210)
        assert target_stock(db, "unknown") is None
        assert plan(db, 20261210, 20261211).summary["pending"] == 2
        assert db.row_factory is None


def test_resume_batches_many_stock_reads(tmp_path):
    from stockfarm.services.backfill.daily import StockSpec
    from stockfarm.storage.backends.sqlite.activity import counts
    from stockfarm.storage.repositories.bars.stocks import stock_plan

    seed(tmp_path)
    with store(tmp_path) as db:
        stocks = [
            StockSpec(f"sh.{600000 + i}", 100 + i, 20261210, None) for i in range(513)
        ]
        before = counts()
        result = stock_plan(db, [20261211, 20261210], stocks, False)
        assert counts()[0] - before[0] == 3
        assert len(result.jobs) == 513
        assert result.specs["sh.600000"].expected == 2


@pytest.mark.parametrize("bad", ["Infinity", "-Infinity", "NaN", "-1", "1e9999"])
def test_reject_nonfinite_turnover_rate(tmp_path, bad):
    seed(tmp_path)
    rows = [list(row) for row in ROWS]
    rows[0][10] = bad
    with store(tmp_path) as db, pytest.raises(ValueError):
        normalize(20261211, rows, universe(db))


def test_backfill_resource_limits():
    from pydantic import ValidationError

    from stockfarm.services.backfill.options import DailyBackfill, FinancialBackfill

    for workers in (0, 9, 10000, True):
        with pytest.raises(ValidationError):
            DailyBackfill(start="2000-01-01", end="2026-12-15", workers=workers)
    for options in ({"workers": 17}, {"qps": 21}, {"qps": float("inf")}):
        with pytest.raises(ValidationError):
            FinancialBackfill(end=2026, **options)


def test_stock_backfill_empty_plan_does_not_download(monkeypatch):
    from stockfarm.workers.backfill import daily

    monkeypatch.setattr(
        daily, "download", lambda *args: pytest.fail("empty plan downloaded")
    )
    daily.by_stock(None, False, [], [], 1)
