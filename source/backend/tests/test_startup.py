import pytest
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.storage.backends.sqlite import connection


def test_first_start_and_restart(tmp_path, monkeypatch):
    root = tmp_path / "data"
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(root))
    assert not root.exists()
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert {p.stem for p in root.glob("*.db")} == {
            "metadata",
            "daily",
            "system",
            "user",
        }
        with connection(root / "user.db") as db, db:
            db.execute("INSERT INTO watchlist_groups(name, created_at) VALUES ('A', 1)")

    (root / "daily.db").unlink()
    with TestClient(app):
        with connection(root / "user.db") as db:
            assert db.execute("SELECT name FROM watchlist_groups").fetchall() == [
                ("A",)
            ]
        assert (root / "daily.db").is_file()
        with connection(root / "daily.db") as db:
            assert db.execute("SELECT count(*) FROM bars_1d").fetchone() == (0,)


def test_incompatible_database_stops_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with connection(tmp_path / "metadata.db") as db:
        db.execute("PRAGMA user_version = 99")
    with (
        pytest.raises(RuntimeError, match="Unsupported schema version"),
        TestClient(app),
    ):
        pytest.fail("Startup succeeded with an incompatible schema")
