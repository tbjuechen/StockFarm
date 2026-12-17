from fastapi.testclient import TestClient
from test_factor_market import populate
from test_factor_worker import wait_for

from stockfarm.main import app

URL = "/api/factors"


def test_empty_and_invalid(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app) as c:
        assert not c.get(URL + "/readiness").json()["ready"]
        assert (
            c.post(URL + "/validate", json={"formula": "RET(close,20)"}).json()[
                "history"
            ]
            == 20
        )
        assert (
            c.post(URL + "/preview", json={"formula": "REF(close,-1)"}).status_code
            == 422
        )
        assert c.post(URL + "/preview", json={"formula": "close"}).status_code == 409
        assert c.get(URL + "/unknown").status_code == 404


def test_benchmark_factor_detail_does_not_conflict_with_status(tmp_path):
    from types import SimpleNamespace

    from fastapi import FastAPI

    from stockfarm.api.factors import router
    from stockfarm.storage.backends.sqlite import initialize_databases
    from stockfarm.storage.repositories import factors as reg

    initialize_databases(tmp_path)
    with reg.catalog(tmp_path, True) as db:
        version = reg.register(db, "benchmark", "基准因子", "close", {})["version_id"]
        reg.register(
            db,
            "child",
            "下游",
            "benchmark",
            {"benchmark": version},
            preserve={"benchmark": version},
        )
    isolated = FastAPI()
    isolated.include_router(router)
    snapshot = {"active": None, "history": []}
    isolated.state.factors = SimpleNamespace(
        root=tmp_path, benchmark=SimpleNamespace(snapshot=lambda: snapshot)
    )
    with TestClient(isolated) as client:
        response = client.get(URL + "/benchmark")
        assert response.status_code == 200
        data = response.json()
        assert data["versions"][0]["id"] == version
        assert data["references"][0]["key"] == "child"
        assert data["dependents"] == data["references"]
        assert client.get(URL + "/benchmark/status").json() == snapshot
        assert client.get(URL + "/child").json()["references"] == []
        assert client.get(URL + "/unknown").status_code == 404


def test_api(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with TestClient(app) as c:
        payload = {"key": "momentum", "formula": "RET(close,1)", "name": "动量"}
        headers = {"Idempotency-Key": "add"}
        initial = c.post(URL + "/preview", json=payload | {"symbol": "600000.SH"})
        assert initial.status_code == 200, initial.text
        r = c.post(URL, json=payload, headers=headers)
        assert r.status_code == 202, r.text
        first = wait_for(tmp_path, "momentum")
        assert (
            c.post(URL, json=payload, headers=headers).json()["job_id"]
            == r.json()["job_id"]
        )
        assert (
            c.get(URL + "/momentum/values?symbol=600000.SH").json()["items"]
            == initial.json()["items"]
        )
        assert c.get(URL).json()["items"][0]["coverage"]["valid"] == 1
        score = {
            "key": "score",
            "formula": "rank(momentum)",
            "name": "排名",
            "bindings": {"momentum": first["id"]},
        }
        assert (
            c.post(URL, json=score, headers={"Idempotency-Key": "score"}).status_code
            == 202
        )
        wait_for(tmp_path, "score")
        graph = c.get(URL + "/score/topology").json()
        dependency = next(n for n in graph["nodes"] if n.get("key") == "momentum")
        assert dependency["label"] == "动量"
        assert dependency["version_id"] == first["id"]
        assert dependency["status"] == "normal"
        assert not any(n["type"] == "field" for n in graph["nodes"])
        assert all("reference_count" not in n for n in graph["nodes"])
        ids = {n["id"] for n in graph["nodes"]}
        assert all(e["source"] in ids and e["target"] in ids for e in graph["edges"])
        catalog = c.get(URL + "/catalog").json()
        assert catalog["operator_references"]["rank"] == ["score"]
        assert catalog["references"]["close"] == ["momentum"]
        assert c.get(URL + "/momentum").json()["references"][0]["key"] == "score"
        assert c.delete(URL + "/momentum").status_code == 409
        assert (
            c.post(
                URL + "/momentum/versions",
                json=payload | {"base": first["id"], "formula": "close"},
                headers={"Idempotency-Key": "update"},
            ).status_code
            == 202
        )
        wait_for(tmp_path, "momentum", first["current_release"])
        assert (
            c.post(URL + "/momentum/upgrade-dependents", json=["score"]).status_code
            == 202
        )
        wait_for(tmp_path, "score")
        assert c.get(URL + "/score/values").json()["items"][0]["value"] == 0.5
        assert c.patch(URL + "/score", json={"auto_update": False}).status_code == 200
        assert c.delete(URL + "/score").status_code == 200
        assert c.delete(URL + "/momentum").status_code == 200
        assert c.get(URL).json()["items"] == []


def test_api_guards_and_dedup(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_FACTOR_AUTO", "0")
    populate(tmp_path)
    with TestClient(app) as c:
        base = {"key": "base", "formula": "close", "name": "基础"}
        r = c.post(URL, json=base, headers={"Idempotency-Key": "b1"})
        assert r.status_code == 202
        first = wait_for(tmp_path, "base")
        child = {
            "key": "child",
            "formula": "base * 2",
            "name": "派生",
            "bindings": {"base": first["id"]},
        }
        assert (
            c.post(URL, json=child, headers={"Idempotency-Key": "c1"}).status_code
            == 202
        )
        wait_for(tmp_path, "child")
        assert (
            c.post(
                URL + "/base/versions",
                json=base | {"base": first["id"], "formula": "open"},
                headers={"Idempotency-Key": "b2"},
            ).status_code
            == 202
        )
        wait_for(tmp_path, "base", first["current_release"])
        assert c.patch(URL + "/child", json={"archived": True}).status_code == 200
        assert (
            c.post(URL + "/base/upgrade-dependents", json=["child"]).status_code == 409
        )
        app.state.factors.current = SimpleNamespace(state="committing")
        try:
            assert c.post(URL + "/maintenance/gc").status_code == 409
            assert c.delete(URL + "/child").status_code == 409
            j1 = c.post(URL + "/child/jobs", json={"mode": "incremental"})
            j2 = c.post(URL + "/child/jobs", json={"mode": "full"})
            assert j1.status_code == 202 and j2.status_code == 202
            assert j1.json()["job_id"] == j2.json()["job_id"]
            assert j2.json()["mode"] == "full"
        finally:
            app.state.factors.current = None


def test_derived_field_reference(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with TestClient(app) as c:
        rule = {"key": "field_vwap", "name": "成交均价", "formula": "amount / volume"}
        assert (
            c.post(URL, json=rule, headers={"Idempotency-Key": "vwap"}).status_code
            == 202
        )
        first = wait_for(tmp_path, "field_vwap")
        query = {"formula": "close / field_vwap - 1", "symbol": "600000.SH"}
        result = c.post(URL + "/preview", json=query).json()
        assert result["bindings"] == {"field_vwap": first["id"]}
        assert abs(result["items"][-1]["value"] - (10 / (1234.57 / 120) - 1)) < 1e-10


def test_operator_catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with TestClient(app) as c:
        path = URL + "/catalog/operators"
        rule = {"label": "偏离", "source": "def bias(x,n): return x / MA(x,n) - 1"}
        for src in (
            "def Ma(x): return x",
            "def bad(x): return x.mean()",
            "def bad(x): return open(x)",
        ):
            assert c.post(path, json=rule | {"source": src}).status_code == 422
        assert c.post(path, json=rule).status_code == 200
        assert c.post(path, json=rule).status_code == 409
        assert c.get(URL + "/catalog").json()["custom"]["bias"]["params"] == ["x", "n"]
        payload = {"formula": "BIAS(close,2)", "symbol": "600000.SH"}
        assert c.post(URL + "/preview", json=payload).json()["items"][-1]["value"] == 0
        assert (
            c.post(
                path,
                json=rule
                | {
                    "base": rule["source"],
                    "source": "def bias(x,n): return DELTA(x,n)",
                },
            ).status_code
            == 200
        )
        assert c.post(URL + "/validate", json=payload).json()["history"] == 2


def test_registered_python_operators(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with TestClient(app) as c:
        catalog = c.get(URL + "/catalog").json()
        assert set(catalog["system"]) == set(catalog["operators"])
        assert "np.mean" in catalog["system"]["ma"]["source"]
        path = URL + "/catalog/operators"
        rule = {
            "label": "测试",
            "source": 'def signal(close, volume, n):\n    """test"""\n    avg = MA(close,n)\n    ratio = close / avg\n    return ratio * volume',
        }
        assert c.post(path, json=rule).status_code == 200
        payload = {"formula": "SIGNAL(close,volume,2)", "symbol": "600000.SH"}
        result = c.post(URL + "/preview", json=payload).json()
        assert result["history"] == 1 and result["items"][-1]["value"] == 120
        for statement in (
            "import os",
            "a = x.mean()",
            "a = b",
            "x = 3",
            "a = open(x)",
            "a = x[0]",
        ):
            assert (
                c.post(
                    path,
                    json=rule
                    | {"source": f"def bad(x):\n    {statement}\n    return x"},
                ).status_code
                == 422
            )


def test_numpy_operator(tmp_path, monkeypatch):
    import math

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with TestClient(app) as c:
        path = URL + "/catalog/operators"

        def save(expr):
            return c.post(
                path,
                json={
                    "label": "有符号对数",
                    "source": "def signed_log(x): return " + expr,
                },
            )

        for expr in (
            "np.mean(x)",
            "np.log(x,x)",
            "np.abs(x,out=x)",
            "np.linalg.norm(x)",
            "np.load(x)",
        ):
            assert save(expr).status_code == 422
        assert save("np.sign(x)*np.log1p(np.abs(x))").status_code == 200
        result = c.post(
            URL + "/preview",
            json={"symbol": "600000.SH", "formula": "signed_log(np.clip(-close,-5,5))"},
        ).json()
        assert math.isclose(result["items"][-1]["value"], -math.log1p(5))
        # Small float constants unparse to scientific notation (e.g. 1e-05).
        assert (
            c.post(
                path,
                json={
                    "label": "防除零",
                    "source": "def safe_div(x, y): return x / (y + 0.00001)",
                },
            ).status_code
            == 200
        )
        assert (
            c.post(
                URL + "/validate", json={"formula": "safe_div(close, open)"}
            ).status_code
            == 200
        )
        # Reserved name np cannot be used as custom operator or factor key.
        assert (
            c.post(
                path,
                json={"label": "冲突", "source": "def np(x): return x"},
            ).status_code
            == 422
        )
        assert (
            c.post(
                URL + "/validate", json={"key": "np", "formula": "close"}
            ).status_code
            == 422
        )
        # Deep nested operator expansion hits global node bound.
        assert (
            c.post(
                path,
                json={
                    "label": "膨胀",
                    "source": "def quad(x): return x + x + x + x",
                },
            ).status_code
            == 200
        )
        assert (
            c.post(
                URL + "/validate",
                json={"formula": "quad(quad(quad(quad(quad(close)))))"},
            ).status_code
            == 422
        )
        # Delete custom operator cleanly.
        assert c.delete(path + "/safe_div").status_code == 200
        assert c.delete(path + "/safe_div").status_code == 404


def test_short_operator_name_can_be_removed_after_publication(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    populate(tmp_path)
    with TestClient(app) as client:
        path = URL + "/catalog/operators"
        assert (
            client.post(
                path, json={"label": "标识", "source": "def c(x): return x"}
            ).status_code
            == 200
        )
        for key in ("one", "two"):
            response = client.post(
                URL,
                json={"key": key, "name": key, "formula": "c(close)"},
                headers={"Idempotency-Key": key},
            )
            assert response.status_code == 202
            wait_for(tmp_path, key)
        assert client.delete(path + "/c").status_code == 200
        assert (
            client.get(URL + "/one/values?symbol=600000.SH").json()["items"][-1][
                "value"
            ]
            == 10
        )
        assert (
            client.post(URL + "/validate", json={"formula": "c(close)"}).status_code
            == 422
        )


def test_factor_benchmark_endpoints_and_isolation(tmp_path, monkeypatch):
    import time

    from benchmarks.pipeline import sample
    from stockfarm.services.factors.engine import warm_cache
    from stockfarm.storage.repositories import factors as reg

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_FACTOR_CACHE_AUTO", "0")
    sample(tmp_path, 4, 200)

    with TestClient(app) as client:
        snap = client.get(URL + "/benchmark/status")
        assert snap.status_code == 200
        body = snap.json()
        assert [t["id"] for t in body["templates"]] == ["light", "medium", "heavy"]
        assert len(body["pool"]["slots"]) == body["pool"]["pool_size"]
        assert body["cache"]["exists"] is False
        assert body["cache"]["common_ready"] is False
        assert body["active"] is None

        # Resize the resident pool via PUT /api/factors/benchmark/pool.
        resized = client.put(URL + "/benchmark/pool", json={"pool_size": 2})
        assert resized.status_code == 200
        assert resized.json()["pool"]["pool_size"] == 2
        assert len(resized.json()["pool"]["slots"]) == 2

        # Run a light benchmark simulating 4 factors across the 2-worker resident pool.
        started = client.post(
            URL + "/benchmark/run",
            json={
                "template_id": "light",
                "months": 12,
                "factor_count": 4,
                "include_write": True,
            },
        )
        assert started.status_code == 202
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            cur = client.get(URL + "/benchmark/status").json()
            if cur["active"] is None and cur["history"]:
                break
            time.sleep(0.05)
        assert cur["active"] is None and cur["history"]
        first = cur["history"][0]
        assert first["state"] == "succeeded"
        assert first["template_id"] == "light"
        assert first["factor_count"] == 4
        assert first["pool_workers"] == 2
        assert first["cache_hit"] is False
        assert first["actual_months"] >= 36
        assert first["stocks"] == 4
        assert first["duration_ms"] > 0
        # Resident worker slots remain alive and idle after benchmark for reuse.
        first_pids = [s["pid"] for s in cur["pool"]["slots"][:2]]
        assert all(pid is not None for pid in first_pids)
        assert all(s["state"] == "idle" for s in cur["pool"]["slots"][:2])

        # Ensure benchmark never polluted real factors.db.
        with reg.catalog(tmp_path) as db:
            assert db.execute("SELECT count(*) FROM factors").fetchone()[0] == 0

        # Warm the shared cache and run heavy benchmark; cache_hit should become True
        # and slot 1 should reuse the same resident worker PID.
        warm_cache(tmp_path, {"adj_close", "volume"})
        res2 = client.post(
            URL + "/benchmark/run",
            json={
                "template_id": "heavy",
                "months": 12,
                "factor_count": 1,
                "include_write": False,
            },
        )
        assert res2.status_code == 202
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            cur = client.get(URL + "/benchmark/status").json()
            if cur["active"] is None and len(cur["history"]) >= 2:
                break
            time.sleep(0.05)
        second = cur["history"][0]
        assert second["state"] == "succeeded"
        assert second["template_id"] == "heavy"
        assert second["factor_count"] == 1
        assert second["cache_hit"] is True
        assert second["use_cache"] is True
        assert cur["pool"]["slots"][0]["pid"] == first_pids[0]
        assert cur["cache"]["exists"] is True and cur["cache"]["fresh"] is True

        # Explicitly disabling cache must bypass _market.db even when fresh.
        res3 = client.post(
            URL + "/benchmark/run",
            json={
                "template_id": "light",
                "months": 12,
                "factor_count": 1,
                "include_write": False,
                "use_cache": False,
            },
        )
        assert res3.status_code == 202
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            cur = client.get(URL + "/benchmark/status").json()
            if cur["active"] is None and len(cur["history"]) >= 3:
                break
            time.sleep(0.05)
        third = cur["history"][0]
        assert third["state"] == "succeeded"
        assert third["use_cache"] is False
        assert third["cache_hit"] is False
        assert cur["cache"]["fresh"] is True

        # Cancel when idle is safe and returns snapshot.
        assert client.post(URL + "/benchmark/cancel").status_code == 202


def test_factor_worker_auto_warms_common_8_fields(tmp_path, monkeypatch):
    import time

    from benchmarks.pipeline import sample

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_FACTOR_CACHE_AUTO", "1")
    sample(tmp_path, 4, 70)

    with TestClient(app) as client:
        deadline = time.monotonic() + 15
        snap = None
        while time.monotonic() < deadline:
            snap = client.get(URL + "/benchmark/status").json()
            if snap["cache"]["common_ready"]:
                break
            time.sleep(0.05)
        assert snap is not None
        assert snap["cache"]["common_ready"] is True
        assert snap["cache"]["missing_common_fields"] == []
        assert snap["cache"]["mult_ready_months"] == snap["cache"]["months"]
        assert snap["cache"]["months"] >= 3


def test_operator_debug_endpoint_runs_system_and_unsaved_custom_draft(
    tmp_path, monkeypatch
):
    from benchmarks.pipeline import sample

    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STOCKFARM_FACTOR_CACHE_AUTO", "0")
    sample(tmp_path, 4, 80)

    with TestClient(app) as client:
        # 1. Debug a system rolling operator on one stock's full history.
        res = client.post(
            URL + "/catalog/operators/debug",
            json={
                "symbol": "600000.SH",
                "operator": "MA",
                "fields": ["adj_close"],
                "window": 10,
                "limit_days": 0,
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["operator"] == "MA"
        assert body["expanded"] == "MA(adj_close, 10)"
        assert body["total_days"] == 80
        assert body["valid_days"] == 71
        assert body["eval_stocks"] == 1
        assert body["iterations"] >= 1
        assert body["days_per_sec"] > 0
        assert body["kcells_per_sec"] > 0
        assert body["stats"] is not None
        assert len(body["items"]) == 20

        # 2. Debug an unsaved custom Python operator draft (must not persist it).
        draft = "def my_bias(x, n):\n    avg = MA(x, n)\n    return x / avg - 1\n"
        res2 = client.post(
            URL + "/catalog/operators/debug",
            json={
                "symbol": "600000.SH",
                "source": draft,
                "fields": ["adj_close"],
                "window": 5,
                "limit_days": 0,
            },
        )
        assert res2.status_code == 200
        body2 = res2.json()
        assert body2["operator"] == "MY_BIAS"
        assert "MA(adj_close, 5)" in body2["expanded"]
        assert body2["valid_days"] == 76
        catalog = client.get(URL + "/catalog").json()
        assert "my_bias" not in catalog["custom"]

        # 3. Debug a cross-sectional system operator (computes across all stocks).
        res3 = client.post(
            URL + "/catalog/operators/debug",
            json={
                "symbol": "600000.SH",
                "operator": "RANK",
                "fields": ["adj_close"],
                "limit_days": 250,
            },
        )
        assert res3.status_code == 200
        body3 = res3.json()
        assert body3["cross"] is True
        assert body3["eval_stocks"] == 4
        assert body3["valid_days"] == 80

        # 4. Syntax error in draft returns 422.
        bad = client.post(
            URL + "/catalog/operators/debug",
            json={"symbol": "600000.SH", "source": "def bad(x): pass"},
        )
        assert bad.status_code == 422
