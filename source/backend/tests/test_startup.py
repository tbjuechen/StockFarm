import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stockfarm.main import app
from stockfarm.storage.backends.sqlite import connection


def test_api_version_matches_package():
    project = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    )
    assert app.openapi()["info"]["version"] == project["project"]["version"]


def test_first_start_and_restart(tmp_path, monkeypatch):
    root = tmp_path / "data"
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(root))
    assert not root.exists()
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert {p.stem for p in root.glob("*.db")} == {
            "metadata",
            "factors",
            "daily",
            "system",
            "user",
            "financial",
            "intraday",
            "backtests",
        }
        with connection(root / "user.db") as db, db:
            db.execute("INSERT INTO watchlist_groups(name, created_at) VALUES ('A', 1)")

    (root / "daily.db").unlink()
    with TestClient(app):
        with connection(root / "user.db") as db:
            assert db.execute(
                "SELECT name FROM watchlist_groups WHERE id>0"
            ).fetchall() == [("A",)]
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


def test_repeat_index_registration_preserves_sequence(tmp_path):
    from stockfarm.storage.backends.sqlite import connection, initialize_databases
    from stockfarm.storage.repositories.bars.daily import ensure_index

    initialize_databases(tmp_path)

    def sequence():
        with connection(tmp_path / "metadata.db") as db:
            return db.execute(
                "SELECT seq FROM sqlite_sequence WHERE name='instruments'"
            ).fetchone()

    ensure_index(tmp_path)
    first = sequence()
    ensure_index(tmp_path)
    assert first is not None and sequence() == first


@pytest.mark.parametrize(
    "origin,expected",
    [
        ("https://untrusted.example", 403),
        ("null", 403),
        ("http://testserver", 200),
        (None, 200),
        ("http://testserver:invalid", 403),
        ("http://[invalid", 403),
        ("http://testserver:80", 200),
    ],
)
def test_mutations_reject_untrusted_browser_origins(
    tmp_path, monkeypatch, origin, expected
):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        response = client.post(
            "/api/watchlists",
            json={"name": "观察"},
            headers={"Origin": origin} if origin else {},
        )
        assert response.status_code == expected


def test_partial_startup_closes_writer(tmp_path, monkeypatch):
    from stockfarm.services.processes.writes import WriteQueue
    from stockfarm.services.realtime.process import MarketProcess

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "1")
    closed = []
    original_close = WriteQueue.close

    async def close(self):
        closed.append(True)
        await original_close(self)

    async def fail(self):
        raise RuntimeError("collector startup failed")

    monkeypatch.setattr(WriteQueue, "close", close)
    monkeypatch.setattr(MarketProcess, "start", fail)
    with pytest.raises(RuntimeError, match="collector startup failed"), TestClient(app):
        pass
    assert closed
    assert app.state.processes.writes.process is None


@pytest.mark.parametrize(
    "origin,expected",
    [("http://localhost:15173", 200), ("http://untrusted.example:5173", 403)],
)
def test_loopback_development_origins_allow_dynamic_ports(
    tmp_path, monkeypatch, origin, expected
):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert (
            client.post(
                "/api/watchlists", json={"name": "观察"}, headers={"Origin": origin}
            ).status_code
            == expected
        )
