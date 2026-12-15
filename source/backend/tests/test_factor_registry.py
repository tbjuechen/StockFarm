import pytest

from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories.factors import (
    catalog,
    describe,
    register,
    remove,
    slots,
)


def test_bindings_and_slots(tmp_path):
    initialize_databases(tmp_path)
    with catalog(tmp_path, True) as db:
        assert slots(db, ["B", "C"]) == {"B": 0, "C": 1}
        assert slots(db, ["A", "B"]) == {"B": 0, "C": 1, "A": 2}
        first = register(db, "ret5", "收益", "RET(close,5)", {}, request_key="a")
        assert (
            register(db, "ret5", "收益", "RET(close,5)", {}, request_key="a") == first
        )
        with pytest.raises(ValueError, match="幂等"):
            register(db, "ret5", "收益", "close", {}, request_key="a")
        db.execute("UPDATE factors SET default_version_id=?", (first["version_id"],))
        summary = describe(db, "rank(ma(ret5,20))")
        assert summary["history"] == 24 and summary["cross"]
        second = register(db, "score", "排名", "rank(ma(ret5,20))", summary["bindings"])
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='score'",
            (second["version_id"],),
        )
        with pytest.raises(ValueError, match="循环"):
            describe(db, "score", "ret5")
        with pytest.raises(ValueError, match="下游"):
            remove(db, "ret5")
