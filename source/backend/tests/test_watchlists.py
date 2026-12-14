import pytest
from fastapi.testclient import TestClient
from test_daily import seed

from stockfarm.main import app
from stockfarm.providers import csindex


def test_groups(tmp_path, monkeypatch):
    seed(tmp_path)
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    url = "/api/watchlists"
    with TestClient(app) as c:
        assert len(c.get(url).json()) == 5
        gid = c.post(url, json={"name": "观察"}).json()["id"]
        assert c.post(url, json={"name": "观察"}).status_code == 409
        item = f"{url}/{gid}/items/600000.SH"
        for _ in range(2):
            assert c.put(item).status_code == 200

        def group(day=""):
            return next(
                g for g in c.get(f"{url}?group={gid}{day}").json() if g["id"] == gid
            )

        assert group()["count"] == 1
        assert group("&as_of=2000-01-01")["day"] is None
        assert c.delete(item).status_code == 200
        assert group()["count"] == 0
        gid = -1
        assert c.put(f"{url}/-1/items/600000.SH").status_code == 400
        for date, symbol in [(20200101, "600000.SH"), (20210101, "000001.SZ")]:
            monkeypatch.setattr(
                csindex, "fetch", lambda code, d=date, s=symbol: (d, {s: "样本"})
            )
            assert c.post(url + "/-1/refresh").status_code == 200
        assert group("&as_of=2020-06-01")["items"][0]["symbol"] == "600000.SH"
        assert group()["items"][0]["symbol"] == "000001.SZ"


def test_incomplete_index():
    with pytest.raises(ValueError):
        csindex.parse("000300", [])


def test_quote_cutoff(tmp_path):
    from stockfarm.storage.backends.sqlite import connection
    from stockfarm.storage.repositories.watchlists import quotes

    seed(tmp_path)
    with connection(tmp_path / "metadata.db") as db:
        iid = db.execute(
            "SELECT id FROM instruments WHERE symbol='600000.SH'"
        ).fetchone()[0]
    with connection(tmp_path / "daily.db") as db, db:
        for day, close in [(20260105, 110000), (20260106, 120000)]:
            db.execute(
                """INSERT INTO bars_1d(instrument_id,trade_date,open,high,low,close,prev_close,volume,amount,turnover_rate,is_final,source,available_at,updated_at)
            VALUES(?,?,100000,120000,90000,?,100000,100,110000,0.03,1,'baostock',1,1)""",
                (iid, day, close),
            )
    items = [{"symbol": "600000.SH"}, {"symbol": "000001.SZ"}]
    assert quotes(tmp_path, items, 20260104) is None
    assert quotes(tmp_path, items, 20260105) == 20260105
    q = items[0]["quote"]
    assert (q["price"], q["pct"], q["rate"], q["amount"], q["line"]) == (
        11,
        10,
        3,
        1100,
        [11],
    )
    assert "quote" not in items[1]
