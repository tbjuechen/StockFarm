import time

from fastapi.testclient import TestClient
from test_daily import ROWS
from test_factor_market import populate
from test_factor_worker import wait_for

from stockfarm.main import app
from stockfarm.services.backfill.daily import normalize_index
from stockfarm.storage.repositories.bars.daily import (
    ensure_indices,
    save_batch,
    store,
    target_stock,
)

URL = "/api/backtests"


def fixture(root):
    populate(root)
    ensure_indices(root)
    with store(root) as db:
        stock = target_stock(db, "000300.SH")
        for d in (20261210, 20261211):
            row = (f"2026-12-{d % 100}", "sh.000300", *ROWS[0][2:])
            bars, _ = normalize_index(stock.instrument_id, [row], {d}, code="sh.000300")
            save_batch(db, [(bars, [])], lambda: None, factor_sets=[])


def publish(c, root):
    for key in ("value1", "value2"):
        r = c.post(
            "/api/factors",
            json={"key": key, "formula": "close", "name": key},
            headers={"Idempotency-Key": key},
        )
        assert r.status_code == 202, r.text
        wait_for(root, key)


def test_run(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
    fixture(tmp_path)
    with TestClient(app) as c:
        publish(c, tmp_path)
        sdk = c.get(URL + "/sdk").json()
        assert sdk["python"].startswith("3.12")
        assert "history_days" in sdk["requirements"]
        validated = c.post(
            URL + "/validate",
            json={
                "code": 'STRATEGY_REQUIREMENTS = {"history_days": 2}\n'
                'def on_bar(ctx): return ctx.factor("value1")'
            },
        ).json()
        assert validated["valid"]
        assert validated["requirements"]["history_days"] == 2
        form = {"factors": [{"key": "value1"}, {"key": "value2"}]}
        cfg = {
            "execution": {"start_date": 20261210, "end_date": 20261211},
            "form": form,
            "universe": {"exclude_new_days": 0, "exclude_st": False},
        }

        def run(code="", state="succeeded", timeout=120):
            cfg["execution"]["timeout"] = timeout
            response = c.post(
                URL + "/strategies",
                json={
                    "name": "sample",
                    "mode": "python" if code else "form",
                    "config": cfg,
                    "code": code,
                },
            )
            assert response.status_code == 200, response.text
            sid = response.json()["id"]
            res = c.post(URL + "/runs", json={"strategy_id": sid})
            assert res.status_code == 202, res.text
            url = URL + "/runs/" + res.json()["run_id"]
            if state == "cancelled":
                assert c.post(url + "/cancel").is_success
            for _ in range(200):
                data = c.get(url).json()
                if data["state"] not in ("running", "queued"):
                    break
                time.sleep(0.05)
            assert data["state"] == state, data["error"]
            if state == "failed":
                return data["error"]
            if state == "cancelled":
                return
            assert c.get(url + "/trades").json()["total"] > 0
            return sid, c.get(url + "/series").json()["nav"]

        sid, nav = run()
        code = c.post(URL + "/generate-code", json={"form": form}).json()["code"]
        python_sid, python_nav = run(code)
        assert python_nav == nav
        res = c.post(f"{URL}/strategies/{sid}/picks")
        assert res.is_success, res.text
        symbols = [r["symbol"] for r in res.json()["picks"]]
        assert symbols
        full = c.post(f"{URL}/strategies/{python_sid}/picks")
        assert full.is_success, full.text

        def weights(response):
            return {r["symbol"]: r["target_weight"] for r in response.json()["picks"]}

        assert weights(res) == weights(full)
        body = {"group_name": "demo", "symbols": symbols}
        push = URL + "/picks/push-watchlist"
        gid = c.post(push, json=body).json()["group_id"]
        assert c.post(push, json=body | {"mode": "replace", "group_id": gid}).json()[
            "count"
        ] == len(symbols)
        assert c.post(push, json=body | {"group_id": -1}).status_code == 400
        assert "禁止导入" in run("import sqlite3", "failed")
        assert "SyntaxError" in run("def broken(", "failed")
        assert "20261210" in run("def on_bar(ctx): return 1/0", "failed")
        loop = "def on_bar(ctx):\n    while True: pass"
        assert "超时" in run(loop, "failed", 1)
        run(loop, "cancelled")
        history = c.get(URL + "/runs", params={"strategy_id": sid}).json()
        assert history["total"] == 1
        rid = history["items"][0]["id"]
        assert c.delete(f"{URL}/strategies/{sid}").is_success
        saved = c.get(f"{URL}/runs/{rid}").json()
        assert saved["strategy_id"] is None
        assert saved["params_snapshot"]["releases"]["value1"]["release_id"]
        assert c.delete(f"{URL}/runs/{rid}").is_success
        assert c.get(f"{URL}/runs/{rid}").status_code == 404


def test_failure_without_logs():
    from types import SimpleNamespace

    from stockfarm.api.backtests import failure_message

    run = SimpleNamespace(error_message=None, logs=[])
    assert failure_message(run) == "回测中断"
    run.error_message = "已取消"
    assert failure_message(run) == "已取消"


def test_python_requirements_are_parsed_and_validated():
    from stockfarm.services.backtest.python_runner import dependencies

    code = """STRATEGY_REQUIREMENTS = {
        "factors": ["momentum"], "benchmarks": ["000905.SH"],
        "history_days": 252, "market_cap": True,
        "industries": ["sw2021"], "price_fields": ["volume"],
    }
def on_bar(ctx):
        return ctx.factor("momentum")"""
    keys, indices, dynamic, requirements = dependencies(code)
    assert keys == {"momentum"}
    assert indices == {"000905.SH"}
    assert not dynamic
    assert requirements["history_days"] == 252
    assert requirements["price_fields"] == ["volume"]

    keys, _, _, inferred = dependencies(
        "STRATEGY_REQUIREMENTS = {}\ndef on_rebalance(ctx):\n"
        '    return ctx.factor("momentum", neutralize="industry_size", '
        'industry_scheme="em2016")'
    )
    assert keys == {"momentum"}
    assert inferred["market_cap"] and inferred["neutralize_size"]
    assert inferred["industries"] == ["em2016"]

    import pytest

    with pytest.raises(ValueError, match="history_days"):
        dependencies(
            'STRATEGY_REQUIREMENTS = {"history_days": 0}\ndef on_bar(ctx): pass'
        )


def test_python_context_rejects_history_beyond_declaration():
    from types import SimpleNamespace

    import numpy as np
    import pytest

    from stockfarm.services.backtest.python_runner import StrategyContext

    data = SimpleNamespace(
        days=[20261210, 20261211, 20261212],
        symbols=("600000.SH",),
        index={"600000.SH": 0},
        mask=np.ones((3, 1), dtype=bool),
        prices={"adj_close": np.ones((3, 1))},
        caps={},
        factors={},
        bench={},
        groups={},
        group_names={},
        horizon=1,
        history_floor=20261210,
        history_limit=2,
    )
    ctx = StrategyContext(data, 2, False, {}, 1, 1, [], {})
    with pytest.raises(ValueError, match="超过声明的 2 日"):
        ctx.price(window=3)


def test_signal_filters_are_not_execution_rejections(tmp_path):
    from stockfarm.services.backtest.simulation import Strategy, simulate, snapshot

    fixture(tmp_path)
    strategy = Strategy(
        name="filter",
        mode="python",
        config={
            "execution": {"start_date": 20261210, "end_date": 20261211},
            "universe": {
                "exclude_new_days": 0,
                "exclude_st": False,
                "min_amount": 2000,
            },
        },
        code='def on_bar(ctx): return {"600000.SH":0.4, "000001.SZ":0.6}',
    )

    def run(selecting):
        return simulate(
            tmp_path, snapshot(tmp_path, strategy, selecting=selecting), lambda *_: None
        )

    result = run(False)
    assert not result["trades"]
    assert "20261210 选股过滤 600000.SH LOW_LIQUIDITY" in result["logs"]
    assert "20261210 选股过滤 000001.SZ SUSPENDED" in result["logs"]
    picks = run(True)
    assert not picks["picks"]
    assert {r["reason"] for r in picks["filtered_out"]} >= {
        "LOW_LIQUIDITY",
        "SUSPENDED",
    }


def test_picks_replay_only_when_holdings_matter(tmp_path):
    from stockfarm.services.backtest.simulation import Params, load

    fixture(tmp_path)
    params = Params(
        execution={"start_date": 20261210, "end_date": 20261211},
        form={"factors": [{"key": "value1"}]},
    )
    snap = {
        "mode": "form",
        "selecting": True,
        "indices": ["000300.SH"],
        "config": {},
        "releases": {},
        "code": "",
    }
    assert load(tmp_path, snap, params, set()).days == [20261211]
    params.form.selection.buffer_n = 2
    assert load(tmp_path, snap, params, set()).days == [20261210, 20261211]
    params.form.selection.buffer_n = None
    snap["mode"] = "python"
    assert load(tmp_path, snap, params, set()).days == [20261210, 20261211]


def test_signal_to_execution_audit(tmp_path):
    from stockfarm.services.backtest.simulation import Strategy, simulate, snapshot

    fixture(tmp_path)
    with store(tmp_path) as db, db:
        db.execute("""UPDATE bars_1d SET is_st=(trade_date=20261211)
            WHERE instrument_id=(SELECT id FROM meta.instruments WHERE symbol='600000.SH')""")
    strategy = Strategy(
        name="overnight",
        mode="python",
        config={
            "execution": {"start_date": 20261210, "end_date": 20261211},
            "universe": {"exclude_new_days": 0},
        },
        code='def on_bar(ctx): return {"600000.SH":0.5, "000001.SZ":0.5}',
    )
    result = simulate(tmp_path, snapshot(tmp_path, strategy), lambda *_: None)
    assert "20261210 选股过滤 000001.SZ SUSPENDED" in result["logs"]
    (order,) = result["trades"]
    assert (order["signal_date"], order["trade_date"]) == (20261210, 20261211)
    assert (order["symbol"], order["action"], order["reason"]) == (
        "600000.SH",
        "BUY_REJECTED",
        "IS_ST",
    )
