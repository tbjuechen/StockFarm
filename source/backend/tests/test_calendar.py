from fastapi.testclient import TestClient
from test_metadata import sample

from stockfarm.main import app
from stockfarm.services.metadata.snapshot import normalize
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.instruments.metadata import publish


def test_calendar(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    url = "/api/metadata/calendar?year=2026&month=12"
    with TestClient(app) as client:
        assert client.get(url).json()["days"] == []
        assert client.get(url + "&exchange=BJ").status_code == 422
        assert client.get(url.replace("month=12", "month=13")).status_code == 422
        publish(tmp_path / "metadata.db", normalize(*sample()))
        data = client.get(url).json()
        assert data["first"] == 20261210 and data["last"] == 20261212
        unknown, opened, closed = data["days"]
        assert unknown["unknown_status"] == 1 and opened["unknown_status"] == 0
        assert unknown["is_open"] and unknown["expected"] is None
        assert closed["prev_trade_date"] == 20261211 and not closed["is_open"]
        assert opened["expected"] == 1 and opened["received"] == 0
        suspended = client.get(url + "&exchange=SZ").json()["days"][1]
        assert suspended["known_status"] == 1 and suspended["expected"] == 0
        with connection(tmp_path / "metadata.db") as db:
            pk = db.execute(
                "SELECT id FROM instruments WHERE symbol='600000.SH'"
            ).fetchone()[0]
        with connection(tmp_path / "daily.db") as db, db:
            db.execute(
                """INSERT INTO bars_1d(instrument_id,trade_date,open,high,low,close,
                         volume,is_final,source,available_at,updated_at)
                         VALUES (?,20261211,1,1,1,1,100,0,'test',1,1)""",
                (pk,),
            )
        assert client.get(url).json()["days"][1]["received"] == 0
        with connection(tmp_path / "daily.db") as db, db:
            db.execute("UPDATE bars_1d SET is_final=1")
        assert client.get(url).json()["days"][1]["received"] == 1
