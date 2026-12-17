"""Tests for Eastmoney industry snapshot sync and PIT industry CSV import."""

from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.services.metadata.industries import sync as industry_sync
from stockfarm.storage.backends.sqlite import connection, initialize_databases
from stockfarm.storage.repositories.instruments.industries import industry_as_of


def _seed_stocks(tmp_path):
    initialize_databases(tmp_path)
    with connection(tmp_path / "metadata.db") as db, db:
        db.executemany(
            """INSERT INTO instruments
            (symbol, exchange, code, name, asset_type, status, list_date, updated_at)
            VALUES (?, ?, ?, ?, 'STOCK', 'LISTED', 20050101, 1)""",
            [
                ("600000.SH", "SH", "600000", "浦发银行"),
                ("000001.SZ", "SZ", "000001", "平安银行"),
                ("000002.SZ", "SZ", "000002", "万科A"),
            ],
        )


def test_eastmoney_industry_sync_and_pit_csv_import(tmp_path, monkeypatch):
    _seed_stocks(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "0")

    monkeypatch.setattr(
        industry_sync,
        "fetch_industries",
        lambda: {
            "sw2021": {
                "600000.SH": ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ"),
                "000001.SZ": ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ"),
                "000002.SZ": ("房地产", "房地产开发", "住宅开发"),
                "999999.SH": ("未知", "", ""),
            },
            "em2016": {
                "600000.SH": ("金融", "银行", "股份制与城商行"),
                "000002.SZ": ("房地产", "房地产开发", "房地产开发"),
            },
        },
    )

    with TestClient(app) as client:
        res = client.post("/api/metadata/industries/sync-eastmoney")
        assert res.status_code == 200
        body = res.json()
        assert body["synced"]["sw2021"]["matched"] == 3
        assert body["synced"]["sw2021"]["unmatched"] == 1
        assert body["synced"]["em2016"]["matched"] == 2

        summary = client.get("/api/metadata/industries/summary").json()
        sw = next(item for item in summary if item["scheme"] == "sw2021")
        assert sw["pit_ready"] is False
        assert sw["snapshot_stocks"] == 3

        # Import PIT CSV (Tushare-like headers ts_code, l1_name, in_date, out_date)
        csv_text = (
            "ts_code,l1_name,l2_name,in_date,out_date\n"
            "600000.SH,银行,股份制银行Ⅱ,2010-01-01,\n"
            "000002.SZ,房地产,房地产开发,20100101,20221231\n"
            "000002.SZ,建筑装饰,基础建设,20230101,\n"
        )
        imp = client.post(
            "/api/metadata/industries/import",
            json={"csv": csv_text, "scheme": "sw2021", "replace": True},
        )
        assert imp.status_code == 200
        assert imp.json()["imported"] == {"sw2021": 3}

        summary2 = client.get("/api/metadata/industries/summary").json()
        sw2 = next(item for item in summary2 if item["scheme"] == "sw2021")
        assert sw2["pit_ready"] is True
        assert sw2["pit_stocks"] == 2

        # Invalid CSV returns 422
        bad = client.post(
            "/api/metadata/industries/import",
            json={"csv": "foo,bar\n1,2\n", "scheme": "sw2021"},
        )
        assert bad.status_code == 422

    with connection(tmp_path / "metadata.db") as db:
        ids = dict(db.execute("SELECT symbol, id FROM instruments"))
        assert industry_as_of(db, "sw2021", 20220601)[ids["000002.SZ"]][0] == "房地产"
        assert industry_as_of(db, "sw2021", 20230601)[ids["000002.SZ"]][0] == "建筑装饰"


def test_pit_import_atomic_across_schemes(tmp_path):
    import pytest

    _seed_stocks(tmp_path)
    header = "symbol,scheme,level1,start_date,end_date\n"
    first = "600000.SH,sw2021,银行,20250101,\n"
    second = "000001.SZ,em2016,金融,20250101,\n"
    with pytest.raises(ValueError, match="重叠"):
        industry_sync.import_industry_csv(tmp_path, header + first + second + second)
    with connection(tmp_path / "metadata.db") as db:
        assert db.execute("select count(*) from industry_membership").fetchone() == (0,)
    industry_sync.import_industry_csv(tmp_path, header + first)
    with pytest.raises(ValueError, match="重叠"):
        industry_sync.import_industry_csv(
            tmp_path, header + first.replace("20250101", "20250201"), replace=False
        )
