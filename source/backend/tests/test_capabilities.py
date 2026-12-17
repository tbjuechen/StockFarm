"""Tests for extended GET /api/capabilities readiness summary."""

from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.storage.backends.sqlite import connection, initialize_databases
from stockfarm.storage.repositories.instruments.industries import (
    import_pit_intervals,
    upsert_snapshot,
)
from stockfarm.storage.repositories.instruments.members import replace_index_intervals


def test_capabilities_tracks_index_members_and_industries(tmp_path, monkeypatch):
    initialize_databases(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "0")

    with TestClient(app) as client:
        empty = client.get("/api/capabilities").json()
        assert empty["metadata"]["ready"] is False
        assert empty["historical_index_members"]["ready"] is False
        assert empty["historical_industries"]["ready"] is False
        assert empty["historical_industries"]["snapshot_available"] is False
        assert empty["benchmarks"]["total"] == 7

        with connection(tmp_path / "metadata.db") as db, db:
            db.execute(
                """INSERT INTO instruments
                (symbol, exchange, code, name, asset_type, status, list_date, updated_at)
                VALUES ('600000.SH', 'SH', '600000', '浦发银行', 'STOCK', 'LISTED', 20050101, 1)"""
            )
            pk = db.execute(
                "SELECT id FROM instruments WHERE symbol='600000.SH'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO instrument_mappings (instrument_id, source, source_symbol) VALUES (?, 'baostock', 'sh.600000')",
                (pk,),
            )
            db.execute(
                "INSERT INTO trading_calendar (exchange, trade_date, is_open) VALUES ('SH', 20250102, 1)"
            )

        with connection(tmp_path / "metadata.db") as db:
            replace_index_intervals(db, "000300.SH", [(pk, 20200102, 20250102)], "qlib")
            upsert_snapshot(
                db,
                "sw2021",
                20250102,
                {pk: ("银行", "银行Ⅱ", "股份制银行Ⅲ")},
                "eastmoney",
            )

        snap = client.get("/api/capabilities").json()
        assert snap["metadata"]["ready"] is True
        assert snap["historical_index_members"]["ready"] is True
        assert "000300.SH" in snap["historical_index_members"]["indices"]
        assert snap["historical_industries"]["ready"] is False
        assert snap["historical_industries"]["snapshot_available"] is True
        assert snap["historical_industries"]["snapshot_schemes"] == ["sw2021"]

        with connection(tmp_path / "metadata.db") as db:
            import_pit_intervals(
                db, "sw2021", [(pk, "银行", "", "", 20100101, None)], "csv"
            )

        pit = client.get("/api/capabilities").json()
        assert pit["historical_industries"]["ready"] is True
        assert pit["historical_industries"]["schemes"] == ["sw2021"]
        assert pit["historical_industries"]["disabled_reason"] is None
