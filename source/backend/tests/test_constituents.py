"""Tests for lightweight Qlib historical index constituents and bulk CSI refresh."""

import io
import tarfile

from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.providers import csindex
from stockfarm.storage.backends.sqlite import connection, initialize_databases
from stockfarm.storage.repositories.instruments.members import members_as_of


def _make_qlib_delta(folder):
    folder.mkdir(parents=True, exist_ok=True)
    archive_path = folder / "qlib_bin_delta.tar.gz"
    files = {
        "market_delta/instruments/csi300.txt": (
            "SH600000\t2025-01-02\t2025-01-03\n"
            "SH600000\t2025-01-06\t2025-01-07\n"
            "SZ000001\t2025-01-02\t2025-01-07\n"
            "BJ920001\t2025-01-02\t2025-01-07\n"
        ),
        "market_delta/instruments/csi500.txt": ("SZ000002\t2025-01-02\t2025-01-07\n"),
    }
    with tarfile.open(archive_path, "w:gz") as tf:
        for name, text in files.items():
            raw = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    return archive_path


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
        db.executemany(
            "INSERT INTO trading_calendar (exchange, trade_date, is_open) VALUES ('SH', ?, 1)",
            [(20250102,), (20250103,), (20250106,), (20250107,), (20250108,)],
        )


def test_qlib_constituents_requires_stocks(tmp_path, monkeypatch):
    initialize_databases(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "0")
    with TestClient(app) as client:
        res = client.post("/api/metadata/index-members/import-qlib")
        assert res.status_code == 409


def test_qlib_constituents_and_bulk_csi_refresh(tmp_path, monkeypatch):
    _seed_stocks(tmp_path)
    qlib_dir = tmp_path / "2025-01-07"
    _make_qlib_delta(qlib_dir)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_QLIB_DIR", str(qlib_dir))
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "0")

    def fake_fetch(code):
        if code == "000300":
            return 20250108, {"600000.SH": "浦发银行", "000002.SZ": "万科A"}
        return 20250108, {"000001.SZ": "平安银行"}

    monkeypatch.setattr(csindex, "fetch", fake_fetch)

    with TestClient(app) as client:
        res = client.post("/api/metadata/index-members/import-qlib")
        assert res.status_code == 200
        body = res.json()
        assert body["tag"] == "2025-01-07"
        assert body["imported"]["000300.SH"]["intervals"] == 2
        assert body["coverage"]["000300.SH"]["last_date"] == 20250107
        assert body["coverage"]["000905.SH"]["active_count"] == 1

        # Bulk CSI refresh updates all 5 built-in indices and extends metadata intervals
        bulk = client.post("/api/watchlists/refresh-indices")
        assert bulk.status_code == 200
        data = bulk.json()
        assert data["total"] == 5
        assert data["succeeded"] == 5
        assert data["failed"] == 0
        assert client.post("/api/metadata/index-members/import-qlib").is_success

        cov = client.get("/api/metadata/index-members").json()
        assert cov["000300.SH"]["first_date"] == 20250102
        assert cov["000300.SH"]["last_date"] == 20250108
        assert cov["000300.SH"]["active_count"] == 2
        assert cov["000016.SH"]["last_date"] == 20250108

    with connection(tmp_path / "metadata.db") as db:
        assert [s for _, s in members_as_of(db, "000300.SH", 20250106)] == [
            "000001.SZ",
            "600000.SH",
        ]
        assert [s for _, s in members_as_of(db, "000300.SH", 20250108)] == [
            "000002.SZ",
            "600000.SH",
        ]
