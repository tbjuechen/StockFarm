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
