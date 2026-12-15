import numpy as np
from fastapi.testclient import TestClient

from benchmarks.pipeline import run, sample
from stockfarm.main import app
from stockfarm.services.factors.diagnosis import evaluate
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories import watchlists
from stockfarm.storage.repositories.bars.daily import store


def test_direction_and_excess():
    x = np.tile(np.arange(30, dtype=float), (200, 1))
    prices = (1 + x / 10000) ** np.arange(200)[:, None]
    for sign in [1, -1]:
        result = evaluate(x * sign, prices, list(range(200)), 1, 4)
        assert result["direction"] == sign
        assert result["score"] == 3
        assert all(result["same"]) and all(result["matches"])
        assert result["signal"] == ("偏多" if sign == 1 else "偏空")
        assert result["segments"][0]["start"] == 120
    assert evaluate(x, prices, list(range(200)), 60, 0) is None
    assert evaluate(x * 0, prices, list(range(200)), 1, 0) is None


def test_stock_diagnosis(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    url = "/api/factors/diagnosis/stock/600000.SH"
    days = sample(tmp_path, 32, 600)
    with store(tmp_path) as db, db:
        db.execute("UPDATE bars_1d SET open=close")
    with connection(tmp_path / "user.db") as db, db:
        gid = db.execute("SELECT id FROM watchlist_groups LIMIT 1").fetchone()[0]
        watchlists.save(db, gid, days[-2], {"600001.SH": "test"})
    for key, formula in [
        ("move", "RET(adj_close,5)"),
        ("entry", "adj_open"),
        ("avg", "MA(adj_close,5)"),
    ]:
        with reg.catalog(tmp_path, True) as db:
            info = reg.register(db, key, key, formula, {})
        run(tmp_path, info["job_id"])
    with TestClient(app) as c:
        r = c.get(url)
        assert r.status_code == 200, r.text
        report = r.json()
        assert report["count"] == 32
        avg, move = report["items"]
        assert avg["percentile"] is None
        assert avg["description_only"] and avg["test"] is None
        assert move["value"] == move["history"][-1]
        assert len(move["test"]["segments"]) == 8
        assert move["test"]["observations"] == 47
        assert c.get(url + "?pool=top2000").json()["count"] == 0
        outside = c.get(url + f"?pool={gid}").json()
        assert outside["count"] == 1 and outside["items"][0]["value"] is None
        assert c.get(url + "?horizon=0").status_code == 409

        with reg.catalog(tmp_path, True) as db:
            db.execute("UPDATE factors SET archived=1 WHERE key='entry'")
        no_price = c.get(url).json()
        assert "adj_open" in no_price["message"]
        assert no_price["items"][1]["test"] is None
        assert no_price["items"][1]["value"] == move["value"]
        with reg.catalog(tmp_path, True) as db:
            db.execute("UPDATE factor_releases SET cursor='{}'")
        stale = c.get(url).json()
        assert stale["skipped"] == 2 and not stale["items"]
