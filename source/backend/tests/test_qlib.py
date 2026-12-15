import io
import json
import sqlite3
import tarfile
from struct import pack

import pytest

from stockfarm.providers.qlib.cache import prepare
from stockfarm.providers.qlib.releases import BASIC, PACKS, digest

DAY = "2026-12-10"
NEXT = "2026-12-11"
CAL = (DAY + "\n").encode()
FACTOR = "features/sh600000/factor.day.bin"


def bundle(folder, name, prefix, content):
    folder.mkdir(parents=True, exist_ok=True)
    content["checksums.sha256"] = "".join(
        f"{digest(data)}  {key}\n" for key, data in content.items()
    ).encode()
    with tarfile.open(folder / (name + ".tar.gz"), "w:gz") as z:
        for key, data in content.items():
            item = tarfile.TarInfo(prefix + "/" + key)
            item.size = len(data)
            z.addfile(item, io.BytesIO(data))


def full(folder, raw=CAL, hash_override=None):
    n = len(raw.splitlines())
    market = {
        "calendars/day.txt": raw,
        FACTOR: pack("<ff", 0, 0.5) + pack("<f", 0.6) * (n - 1),
    }
    bundle(folder, PACKS[0], "qlib_bin", market)
    features = {
        f"features/sh600000/{key}.day.bin": pack("<f", 0) + pack("<f", i + 1) * n
        for i, key in enumerate(BASIC)
    }
    features["manifest.json"] = json.dumps(
        {
            "dataset": "daily_basic",
            "features": BASIC,
            "files": list(features),
            "base_calendar_sha256": hash_override or digest(raw),
            "base_calendar_count": n,
            "base_calendar_end": folder.name,
            "source_max_date": folder.name,
        }
    ).encode()
    bundle(folder, PACKS[1], "daily_basic", features)


def delta(folder, broken=False):
    for name, dataset, key, old, value in [
        (PACKS[0], "market", FACTOR, 0.5, 0.6),
        (PACKS[1], "daily_basic", "features/sh600000/pe_ttm.day.bin", 5.0, 8.0),
    ]:
        prior = pack("<ff", 0, old)
        tail = pack("<f", value)
        info = {
            "dataset": dataset,
            "release_tag": NEXT,
            "base_release_tag": DAY,
            "calendar_before_sha256": digest(CAL),
            "calendar_after_sha256": digest(CAL + (NEXT + "\n").encode()),
            "calendar_after_count": 2,
            "calendar_append": [NEXT],
            "files": [
                {
                    "operation": "append",
                    "path": key,
                    "expected_old_sha256": digest(prior),
                    "new_sha256": "bad"
                    if broken and dataset == "daily_basic"
                    else digest(prior + tail),
                    "payload_offset": 0,
                    "payload_size": 4,
                }
            ],
        }
        bundle(
            folder,
            name + "_delta",
            dataset + "_delta",
            {"manifest.json": json.dumps(info).encode(), "payloads.bin": tail},
        )


def test_release_pair_and_delta(tmp_path, monkeypatch):
    cache = sqlite3.connect(":memory:")

    def load(tag):
        monkeypatch.setenv("STOCKFARM_QLIB_DIR", str(tmp_path / tag))
        return prepare(cache, tmp_path, tag, print, print)

    full(tmp_path / DAY, hash_override="wrong")
    with pytest.raises(ValueError):
        load(DAY)
    full(tmp_path / DAY)
    assert load(DAY) == ([20261210], DAY)
    delta(tmp_path / NEXT, broken=True)
    with pytest.raises(FileNotFoundError):
        load(NEXT)
    assert cache.execute("SELECT tag FROM release").fetchone() == (DAY,)
    assert cache.execute(
        "SELECT length(data) FROM series WHERE field='factor'"
    ).fetchone() == (8,)
    delta(tmp_path / NEXT)
    assert load(NEXT) == ([20261210, 20261211], DAY)
    assert load(NEXT) == ([20261210, 20261211], DAY)
    assert cache.execute("SELECT data FROM series WHERE field='pe_ttm'").fetchone() == (
        pack("<fff", 0, 5, 8),
    )
    cache.close()


def test_qlib_batch_chart_and_resume(tmp_path, monkeypatch):
    from test_archive import fixture
    from test_daily import seed

    from stockfarm.storage.repositories.bars.archive import equities
    from stockfarm.storage.repositories.bars.daily import chart_data, plan, store
    from stockfarm.storage.repositories.bars.qlib import import_group
    from stockfarm.workers.backfill import archive

    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    fixture(tmp_path / "local.zip")
    monkeypatch.setenv("STOCKFARM_TDX_ZIP", str(tmp_path / "local.zip"))
    monkeypatch.setattr(archive, "authorize", lambda: None)
    archive.main(DAY, NEXT, "incremental")
    cache = sqlite3.connect(":memory:")
    full(tmp_path / DAY)
    delta(tmp_path / NEXT)
    with store(tmp_path) as db:
        stocks = equities(db, 20261210, 20261211)

        def load(tag, authorize=lambda: None):
            monkeypatch.setenv("STOCKFARM_QLIB_DIR", str(tmp_path / tag))
            days, base = prepare(cache, tmp_path, tag, print, print)
            return import_group(
                db,
                cache,
                ["600000.SH"],
                stocks,
                days,
                20261210,
                20261211,
                base,
                tag,
                False,
                authorize,
            )

        def updates():
            return db.execute(
                "SELECT count(*) FROM change_log WHERE dataset='qlib'"
            ).fetchone()[0]

        assert load(DAY) == (1, 1, 0)
        assert updates() == 1
        assert not chart_data(tmp_path, "600000.SH")["adjustment_ready"]

        def cancel():
            raise RuntimeError("cancel")

        with pytest.raises(RuntimeError, match="cancel"):
            load(NEXT, cancel)
        assert db.execute("SELECT COUNT(*) FROM qlib_daily").fetchone() == (1,)
        assert updates() == 1
        assert load(NEXT) == (1, 1, 0)
        assert load(NEXT) == (0, 0, 1)
        assert updates() == 2
        quote = chart_data(tmp_path, "600000.SH")
        assert quote["adjustment_ready"] and quote["factor_source"] == "qlib"
        assert quote["factors"][0]["back_adjust_factor"] == pytest.approx(1.2)
        first, last = quote["bars"]
        assert first["total_mv"] == 140000 and first["turnover_rate"] == 0.01
        assert last["pe_ttm"] == 8 and last["total_mv"] is None
        assert len(plan(db, 20261210, 20261211).days) == 2
        with db:
            db.execute("UPDATE bars_1d SET pe_ttm=-9")
            db.execute(
                "UPDATE qlib_daily SET factor_base=20261211 WHERE trade_date=20261211"
            )
        quote = chart_data(tmp_path, "600000.SH")
        assert quote["bars"][0]["pe_ttm"] == -9
        assert not quote["adjustment_ready"]
    cache.close()


def test_pipeline_offline(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_archive import fixture, seed
    from test_daily import FAKE_FACTORS, ROWS
    from test_processes import wait_state

    from stockfarm.main import app
    from stockfarm.providers.baostock.daily import FIELDS
    from stockfarm.storage.repositories.bars.daily import (
        plan,
        store,
    )

    seed(tmp_path)
    fixture(tmp_path / "local.zip")
    full(tmp_path / NEXT, CAL + (NEXT + "\n").encode())
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_TDX_ZIP", str(tmp_path / "local.zip"))
    monkeypatch.setenv("STOCKFARM_QLIB_DIR", str(tmp_path / NEXT))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    (tmp_path / "baostock.py").write_text("raise AssertionError('unexpected SDK call')")
    with TestClient(app) as client:
        for expected in (2, 0):
            assert client.post("/api/daily/pipeline/bootstrap").status_code == 202
            run = wait_state(client, "succeeded")
            assert run["transfers"]["4"]["factors"] == expected
            assert (
                client.get("/api/daily/bars/600000.SH").json()["factor_source"]
                == "qlib"
            )
        with store(tmp_path) as db:
            day = 20261211
            assert len(plan(db, 20261210, day).days) == 2
        (tmp_path / "baostock.py").write_text(f"""
{FAKE_FACTORS}
class Market(Factors):
    fields={FIELDS.split()!r}
    def __init__(self):self.data={ROWS!r}
def login():return Market()
def logout():pass
def query_daily_history_k_AStock(date):
    assert date=="2026-12-11"
    return Market()
""")
        assert client.post("/api/daily/pipeline/update").status_code == 202
        run = wait_state(client, "succeeded")
        assert run["transfers"]["1"]["bars"] == 1
        with store(tmp_path) as db:
            assert not plan(db, day, day).days
            assert plan(db, 20261210, day).days == [20261210]
        assert client.post("/api/daily/pipeline/update").status_code == 202
        assert "4" not in wait_state(client, "succeeded")["transfers"]
        assert (
            client.post(
                "/api/daily/backfill",
                json={"source": "qlib", "start": NEXT, "end": NEXT, "mode": "full"},
            ).status_code
            == 202
        )
        assert wait_state(client, "succeeded")["transfers"]["1"]["records"] == 1


def test_empty_pipeline_metadata_commit(tmp_path, monkeypatch):
    from test_metadata import sample

    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories.instruments.metadata import current
    from stockfarm.workers.backfill import qlib
    from stockfarm.workers.metadata import download

    initialize_databases(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_RUN_ID", "empty")
    calls = []
    monkeypatch.setattr(download, "download", lambda *_: sample())
    monkeypatch.setattr(qlib.daily, "authorize", lambda: calls.append("commit"))
    monkeypatch.setattr(qlib.archive, "main", lambda *args, **kw: calls.append(args))
    assert qlib.prices(tmp_path, "bootstrap", 20261212) == (20261210, 20261211)
    assert current(tmp_path / "metadata.db")["full_sync_at"]
    assert calls == ["commit", (DAY, NEXT, "incremental")]


def test_invalid_cached_pair_can_be_retried(tmp_path, monkeypatch):
    from contextlib import closing

    monkeypatch.delenv("STOCKFARM_QLIB_DIR", raising=False)
    folder = tmp_path / "qlib" / DAY
    full(folder, hash_override="wrong")
    with closing(sqlite3.connect(":memory:")) as cache:
        with pytest.raises(ValueError):
            prepare(cache, tmp_path, DAY, print, print)
        assert not list(folder.glob("*.tar.gz"))
        full(folder)
        assert prepare(cache, tmp_path, DAY, print, print) == ([20261210], DAY)
