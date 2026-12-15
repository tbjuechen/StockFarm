import pytest
from test_factor_market import populate

from stockfarm.services.factors.engine import compute, preview, publish
from stockfarm.services.factors.results import collect, values
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import changed


def start(root, job):
    with reg.catalog(root, True) as db:
        db.execute(
            "UPDATE factor_jobs SET state='running',run_id=? WHERE id=?",
            (reg.uid(), job),
        )
    return compute(root, job)


def test_results_and_publication(tmp_path):
    populate(tmp_path)
    formula = "MA(close,2)"
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "avg", "均线", formula, {})
    plan = start(tmp_path, job["job_id"])
    version = job["version_id"]
    with pytest.raises(ValueError):
        values(tmp_path, "avg", version_id=version)
    first = publish(tmp_path, plan)
    symbol = "600000.SH"
    assert (
        values(tmp_path, "avg", symbol)["items"]
        == preview(tmp_path, formula, symbol)["items"]
    )
    with reg.catalog(tmp_path, True) as db:
        dep = reg.register(db, "score", "排名", "rank(avg)", {"avg": version})
    publish(tmp_path, start(tmp_path, dep["job_id"]))
    assert values(tmp_path, "score")["items"][0]["value"] == 0.5
    assert preview(tmp_path, "rank(avg)", symbol)["items"][-1]["value"] == 0.5
    with reg.catalog(tmp_path, True) as db:
        other = reg.enqueue(db, version, "full")
    stale = start(tmp_path, other)
    with store(tmp_path) as db, db:
        db.execute("UPDATE bars_1d SET close=110000 WHERE trade_date=20261211")
        changed(db, "prices", 20261211, 20261211)
    with pytest.raises(ValueError, match="行情已变化"):
        publish(tmp_path, stale)
    assert values(tmp_path, "avg")["release_id"] == first
    publish(tmp_path, start(tmp_path, other))
    assert values(tmp_path, "avg")["items"][0]["value"] == 10.5
    assert collect(tmp_path, True)["bytes"] > 0
    assert values(tmp_path, "avg", release_id=first)["items"][0]["value"] == 10
