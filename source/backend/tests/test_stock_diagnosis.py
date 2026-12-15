import numpy as np
from fastapi.testclient import TestClient

from benchmarks.pipeline import run, sample
from stockfarm.main import app
from stockfarm.services.factors import diagnosis
from stockfarm.services.factors.diagnosis import composite, evaluate, for_bucket
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories import watchlists
from stockfarm.storage.repositories.bars.daily import store


def test_direction_and_excess():
    x = np.tile(np.arange(30, dtype=float), (200, 1))
    prices = (1 + x / 10000) ** np.arange(200)[:, None]
    for sign in [1, -1]:
        result = for_bucket(evaluate(x * sign, prices, list(range(200)), 1), 5)
        assert result["direction"] == sign
        assert result["score"] == 3
        assert all(result["same"]) and all(result["matches"])
        assert result["signal"] == ("偏多" if sign == 1 else "偏空")
        assert result["segments"][0]["start"] == 120
    assert evaluate(x, prices, list(range(200)), 60) is None
    assert evaluate(x * 0, prices, list(range(200)), 1) is None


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
        assert r.json()["missing"] == 1 and not r.json()["items"]
        report = c.post(url).json()
        assert report["filled"] == 1

        def forbidden(*args):
            raise AssertionError("read must not recompute")

        with monkeypatch.context() as patch:
            patch.setattr(diagnosis, "panel", forbidden)
            patch.setattr(diagnosis, "evaluate", forbidden)
            assert c.post(url).json()["filled"] == 0
            assert (
                c.get(url.replace("600000", "600001") + "?horizon=10").json()["items"][
                    0
                ]["test"]["observations"]
                == 23
            )
            assert c.get(url + "?page=1").json()["summary"] == report["summary"]

        assert report["count"] == 32
        assert report["total"] == 1
        (move,) = report["items"]
        assert move["key"] == "move"
        assert move["value"] is not None
        assert len(move["test"]["segments"]) == 8
        assert move["test"]["observations"] == 47
        assert c.get(url + "?pool=top2000").json()["count"] == 0
        outside = c.post(url + f"?pool={gid}").json()
        assert outside["count"] == 1 and outside["items"][0]["value"] is None
        with connection(tmp_path / "user.db") as db, db:
            watchlists.save(db, gid, days[-2], {"600000.SH": "changed"})
        changed = c.get(url + f"?pool={gid}").json()
        assert changed["missing"] == 1 and not changed["items"]
        assert c.get(url).json()["missing"] == 0
        with reg.catalog(tmp_path, True) as db:
            db.execute("DELETE FROM diagnosis_results WHERE pool='all' AND key='move'")
        partial = c.get(url).json()
        assert partial["missing"] == 1 and partial["summary"] is None
        assert c.post(url).json()["filled"] == 1
        assert c.get(url + "?horizon=0").status_code == 409

        with reg.catalog(tmp_path, True) as db:
            db.execute("UPDATE factors SET archived=1 WHERE key='entry'")
        no_price = c.post(url).json()
        assert "adj_open" in no_price["message"]
        assert no_price["items"][0]["test"] is None
        assert no_price["items"][0]["value"] == move["value"]
        with reg.catalog(tmp_path, True) as db:
            db.execute("UPDATE factor_releases SET cursor='{}'")
        stale = c.get(url).json()
        assert stale["skipped"] == 1 and not stale["items"]


def test_majority_and_quality_weights():
    def item(avg, hits, score):
        result = for_bucket(
            {
                "win_rates": [0.5],
                "groups": [avg],
                "score": score,
                "segments": [{"means": [avg if i < hits else -avg]} for i in range(8)],
            },
            1,
        )
        return {"test": result}

    rows = [item(0.002, 5, 0), item(-0.001, 6, 2), item(1, 4, 3), item(1, 8, None)]
    result = composite(rows)
    assert result["positive"] == result["negative"] == 1
    np.testing.assert_allclose(result["weighted_excess"], (0.002 * 5 - 0.001 * 18) / 23)
    assert composite(rows[2:])["weighted_excess"] is None
    np.testing.assert_allclose(
        composite([rows[0]] * 12 + [rows[1]])["weighted_excess"],
        (0.002 * 60 - 0.001 * 18) / 78,
    )
    assert composite([item(0.003, 5, 0), item(-0.002, 5, 0)])["weighted_excess"] > 0
    assert composite([item(0.002, 5, 0), item(-0.002, 5, 0)])["weighted_excess"] == 0


def test_equal_weight_groups():
    # Unequal group sizes, so the benchmark must weight each stock equally.
    x = np.tile(np.arange(31, dtype=float), (200, 1))
    prices = (1 + x / 10000) ** np.arange(200)[:, None]
    result = evaluate(x, prices, list(range(200)), 1)
    np.testing.assert_allclose(
        result["groups"],
        (np.array([3, 9.5, 15.5, 21.5, 27.5]) - 15) / 10000,
        atol=1e-12,
    )


def test_market_cap_tag(tmp_path):
    days = sample(tmp_path, 501, 3)
    with store(tmp_path) as db, db:
        db.execute(
            "INSERT INTO qlib_daily(instrument_id,trade_date,total_mv,factor_base) SELECT id,?,id,1 FROM meta.instruments",
            (days[-2],),
        )
        mapping = dict(db.execute("SELECT symbol,id FROM meta.instruments"))
        _, stamp, members = diagnosis.universe(
            tmp_path, db, "top500", days[-2], mapping
        )
        assert stamp == days[-2] and len(members) == 500 and "600000.SH" not in members
        assert not diagnosis.universe(tmp_path, db, "top500", days[-1], mapping)[2]


def test_index_snapshot_dates(tmp_path, monkeypatch):
    days = sample(tmp_path, 2, 3)
    monkeypatch.setattr(watchlists, "today", lambda: days[-1])
    with connection(tmp_path / "user.db") as db, db:
        assert (
            db.execute(
                "SELECT id FROM watchlist_groups WHERE index_code='000906'"
            ).fetchone()[0]
            == -5
        )
        watchlists.save(db, -1, days[-1], {"600001.SH": "new"})
        watchlists.save(db, 0, days[-1], {"600001.SH": "new"})
    mapping = {"600000.SH": 0, "600001.SH": 1}
    assert not diagnosis.universe(tmp_path, None, "0", days[1], mapping)[2]
    assert diagnosis.universe(tmp_path, None, "-1", days[1], mapping)[1:] == (
        days[-1],
        ["600001.SH"],
    )
    with connection(tmp_path / "user.db") as db, db:
        watchlists.save(db, -1, days[0], {"600000.SH": "old"})
    assert diagnosis.universe(tmp_path, None, "-1", days[1], mapping)[1:] == (
        days[0],
        ["600000.SH"],
    )
