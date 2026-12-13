from struct import pack
from zipfile import ZipFile

import pytest
from test_daily import ROWS, seed

from stockfarm.providers.tdx.archive import members, prices
from stockfarm.services.backfill.daily import normalize
from stockfarm.storage.repositories.bars.archive import equities, save_prices
from stockfarm.storage.repositories.bars.daily import (
    chart_data,
    plan,
    save_day,
    store,
    universe,
)


def record(day=20261211, volume=1400):
    return pack("<IIIIIfII", day, 1020, 1150, 987, 1022, 14567.25, volume, 0)


def fixture(path):
    with ZipFile(path, "w") as z:
        z.writestr(r"sh\lday\sh600000.day", record(20261210) + record())
        z.writestr("vipdoc/sz/lday/sz000001.day", record())
        z.writestr("../sh/lday/sh600001.day", b"bad")


def test_archive_priority_and_rollback(tmp_path):
    seed(tmp_path)
    path = tmp_path / "a.zip"
    fixture(path)
    day = 20261211
    with store(tmp_path) as db, ZipFile(path) as archive:
        stocks = equities(db, day, day)
        files = members(archive)
        assert set(files) == {"600000.SH", "000001.SZ"}
        rows = [
            row
            for symbol, info in files.items()
            for row in prices(
                archive, info, stocks[symbol].instrument_id, {day}, day, None
            )
        ]

        def cancel():
            raise RuntimeError("cancel")

        with pytest.raises(RuntimeError, match="cancel"):
            save_prices(db, rows, False, cancel)
        assert not chart_data(tmp_path, "600000.SH")["bars"]
        assert save_prices(db, rows, False, lambda: None) == 1
        assert save_prices(db, rows, False, lambda: None) == 0
        quote = chart_data(tmp_path, "600000.SH")
        assert not quote["adjustment_ready"]
        (bar,) = quote["bars"]
        assert (
            bar["open"],
            bar["close"],
            bar["volume"],
            bar["turnover"],
            bar["factors_checked"],
        ) == (10.2, 10.22, 1400, 14567.25, 0)
        assert plan(db, day, day).days == [day]
        save_day(
            db,
            day,
            "complete",
            *normalize(day, ROWS, universe(db)),
            lambda: None,
            factors=[],
        )
        assert save_prices(db, rows, True, lambda: None) == 0
        assert chart_data(tmp_path, "600000.SH")["bars"][0]["open"] == 10.1234
        assert not plan(db, day, day).days


@pytest.mark.parametrize("raw", [b"bad", record() + record()])
def test_bad_member(tmp_path, raw):
    with ZipFile(tmp_path / "bad.zip", "w") as z:
        z.writestr("sh/lday/sh600000.day", raw)
        with pytest.raises(ValueError):
            list(prices(z, members(z)["600000.SH"], 1, {20261211}, 19900101, None))


def test_conditional_download_and_corrupt_replacement(tmp_path, monkeypatch):
    import httpx

    from stockfarm.providers.tdx.archive import download

    monkeypatch.delenv("STOCKFARM_TDX_ZIP", raising=False)
    path = tmp_path / "original.zip"
    fixture(path)

    def respond(request):
        if request.headers.get("If-None-Match") == '"one"':
            return httpx.Response(304)
        return httpx.Response(200, content=path.read_bytes(), headers={"ETag": '"one"'})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(httpx, "stream", client.stream)
        events = []

        def report(size, total):
            events.append((size, total))

        target = download(tmp_path, report)
        assert target.read_bytes() == path.read_bytes()
        path.unlink()
        assert download(tmp_path, report) == target
        assert events[-1] == (target.stat().st_size,) * 2
        from zipfile import BadZipFile

        (tmp_path / "hsjday.etag").unlink()
        path.write_bytes(b"broken")
        with pytest.raises(BadZipFile):
            download(tmp_path, report)
        assert target.is_file()


def test_archive_job_offline(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_processes import wait_state

    from stockfarm.main import app

    seed(tmp_path)
    path = tmp_path / "tdx.zip"
    fixture(path)
    monkeypatch.setenv("STOCKFARM_TDX_ZIP", str(path))
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
    body = {
        "source": "tdx",
        "start": "2026-12-10",
        "end": "2026-12-11",
        "strategy": "stock",
    }
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/daily/backfill", json={**body, "source": "invalid"}
            ).status_code
            == 422
        )
        for mode, expected in [("incremental", 2), ("incremental", 0), ("full", 2)]:
            response = client.post("/api/daily/backfill", json={**body, "mode": mode})
            assert response.status_code == 202
            run = wait_state(client, "succeeded")
            assert run["options"]["strategy"] == "archive"
            assert run["transfers"]["0"]["rows"] == path.stat().st_size
            assert run["transfers"]["1"]["bars"] == expected
        assert (
            client.post("/api/daily/plan", json={**body, "source": "baostock"}).json()[
                "pending"
            ]
            == 2
        )

        url = "/api/metadata/calendar?year=2026&month=12"
        first, second, _ = client.get(url + "&exchange=SH").json()["days"]
        assert first["archive_bars"] == 1 and first["expected"] is None
        assert second["archive_bars"] == 1 and second["received"] == 1
        assert client.get(url + "&exchange=SZ").json()["days"][1]["archive_bars"] == 0


def test_batch_checks_both_suspension_sources_and_preserves_commits(tmp_path):
    from stockfarm.providers.tdx.archive import PriceRow
    from stockfarm.storage.repositories.bars.archive import configure_import

    seed(tmp_path)
    with store(tmp_path) as db:
        configure_import(db)
        stocks = equities(db, 20261210, 20261211)
        sh = stocks["600000.SH"].instrument_id
        sz = stocks["000001.SZ"].instrument_id
        with db:
            db.execute(
                """INSERT INTO daily_suspensions
                    (instrument_id, trade_date, source_row, updated_at)
                    VALUES (?, 20261210, '[]', 1)""",
                (sh,),
            )
        rows = [
            PriceRow(pk, day, 100, 120, 90, 105, 1000, 1100)
            for pk in (sh, sz)
            for day in (20261210, 20261211)
        ]
        # SH is suspended only in daily.db, SZ only in metadata.db.
        assert save_prices(db, rows, False, lambda: None) == 2
        changed = [row._replace(close=110) for row in rows]

        def cancel():
            raise RuntimeError("cancel")

        with pytest.raises(RuntimeError, match="cancel"):
            save_prices(db, changed, True, cancel)

    with store(tmp_path) as db:
        configure_import(db)
        assert save_prices(db, changed, False, lambda: None) == 0
        query = "SELECT instrument_id, trade_date, close FROM bars_1d"
        assert set(db.execute(query)) == {(sh, 20261211, 105), (sz, 20261210, 105)}
        assert save_prices(db, changed, True, lambda: None) == 2
        assert set(db.execute(query)) == {(sh, 20261211, 110), (sz, 20261210, 110)}
        assert len(plan(db, 20261210, 20261211).days) == 2
