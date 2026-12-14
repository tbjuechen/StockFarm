import json
import zipfile

import pytest
from test_daily import ROWS, seed
from test_metadata import sample

from stockfarm.offline import export, restore
from stockfarm.providers.baostock.daily import COLUMNS, FACTOR_FIELDS
from stockfarm.services.backfill import offline
from stockfarm.services.backfill.daily import normalize
from stockfarm.storage.repositories.bars.daily import plan, save_day, store, universe


def test_round_trip_with_wal(tmp_path):
    root = tmp_path / "source"
    seed(root)
    path = tmp_path / "data.sfk"
    target = tmp_path / "target"
    with store(root) as db:
        save_day(
            db,
            20261211,
            "test",
            *normalize(20261211, ROWS, universe(db)),
            lambda: None,
            factors=[],
        )
        export(root, path)
    with zipfile.ZipFile(path) as archive:
        assert sorted(archive.namelist()) == [
            "daily.db",
            "manifest.json",
            "metadata.db",
        ]
    restore(path, target)
    with store(target) as db:
        assert plan(db, 20261210, 20261212).days == [20261210]
        assert db.execute("SELECT open,volume,amount FROM bars_1d").fetchall() == [
            (101234, 120, 123457)
        ]
        assert db.execute("SELECT count(*) FROM daily_suspensions").fetchone() == (1,)
    with pytest.raises(FileExistsError):
        export(root, path)
    with pytest.raises(FileExistsError):
        restore(path, target)


@pytest.mark.parametrize("field", ["format", "schema", "sha256"])
def test_invalid_archive_is_never_published(tmp_path, field):
    seed(tmp_path)
    path = tmp_path / "data.sfk"
    export(tmp_path, path)
    bad = tmp_path / "bad.sfk"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(bad, "w") as dest:
        for name in src.namelist():
            content = src.read(name)
            if name == "manifest.json":
                info = json.loads(content)
                info[field] = {"daily.db": "bad"} if field == "sha256" else "bad"
                content = json.dumps(info)
            dest.writestr(name, content)
    with pytest.raises(ValueError):
        restore(bad, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_parquet_resume_and_partial_day(tmp_path, monkeypatch):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    def write(name, columns, values):
        path = tmp_path / (name + ".parquet")
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table(dict(zip(columns, zip(*values), strict=True))), path)

    calendar, basics, end, stocks, industries = sample()
    write("metadata/trade_dates", ["calendar_date", "is_trading_day"], calendar)
    write(
        "metadata/stock_basic",
        ["code", "code_name", "ipoDate", "outDate", "type", "status"],
        basics,
    )
    write("metadata/all_stock", ["code", "tradeStatus"], stocks)
    write("metadata/stock_industry", ["code", "industry"], industries)
    (tmp_path / "progress.json").write_text(
        json.dumps(
            {
                "state": "review",
                "start": "2026-12-10",
                "end": end,
                "complete_days": 2,
                "total_days": 2,
                "daily_rows": 3,
                "factor_rows": 2,
            }
        )
    )
    (tmp_path / "checks/2026").mkdir(parents=True)
    for day, missing in [("2026-12-10", []), (end, ["sz.000001"])]:
        values = [(day, *row[1:]) for row in ROWS if row[1] not in missing]
        write(f"daily/2026/{day}", COLUMNS, values)
        write(
            f"factors/2026/{day}",
            FACTOR_FIELDS.split(),
            [("sh.600000", day, "1", "1", "1")],
        )
        (tmp_path / f"checks/2026/{day}.json").write_text(
            json.dumps(
                {
                    "date": day,
                    "rows": len(values),
                    "events": 1,
                    "unknown": [],
                    "invalid_factors": [],
                    "missing": missing,
                }
            )
        )
    target = tmp_path / "result"
    monkeypatch.setattr(offline, "BATCH_DAYS", 1)
    original = offline.write_quotes

    def interrupt(db, bars, statuses, stamp):
        original(db, bars, statuses, stamp)
        if bars[0].trade_date == 20261211:
            raise RuntimeError("stop")

    with monkeypatch.context() as patch:
        patch.setattr(offline, "write_quotes", interrupt)
        with pytest.raises(RuntimeError, match="stop"):
            offline.convert(tmp_path, target)
    assert not target.exists()
    with store(tmp_path / "result.partial") as db:
        assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM adjustment_factors").fetchone() == (1,)
    progress = tmp_path / "progress.json"
    original_info = progress.read_bytes()
    progress.write_bytes(original_info + b" ")
    with pytest.raises(ValueError, match="来源不一致"):
        offline.convert(tmp_path, target)
    progress.write_bytes(original_info)
    offline.convert(tmp_path, target)
    with pytest.raises(FileExistsError):
        offline.convert(tmp_path, target)
    with store(target) as db:
        assert plan(db, 20261210, 20261212).days == [20261211]
        assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM daily_suspensions").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM adjustment_factors").fetchone() == (2,)
