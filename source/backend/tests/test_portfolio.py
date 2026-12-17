import numpy as np
from test_intervals import _seed_stocks, connection, upsert_snapshot
from stockfarm.services.backtest.grouping import load_group_panel
from stockfarm.services.backtest.cross_section import preprocess, rolling_ic


def test_quarter(tmp_path):
    path, ids = _seed_stocks(tmp_path)
    with connection(path) as db, db:
        upsert_snapshot(
            db, "sw2021", 20250102, {ids["600000.SH"]: ("银行", "A", "B")}, "test"
        )
    p = load_group_panel(tmp_path, [20240101, 20240401])
    assert p.approximate and "非 PIT" in p.note
    assert list(p.labels[:, p.slots["600000.SH"]]) == [0, 0]
    with connection(path) as db:
        assert db.execute("select count(*) from industry_membership").fetchone() == (1,)


def test_cutoff():
    assert rolling_ic(np.array([1.0, 2.0, -10.0, -20.0]), 3, 2, 1) == (1.5, 3.0)
    np.testing.assert_allclose(
        preprocess(
            [1, 2, 3, 4, 6], groups=np.array([0, 0, 0, 1, 2]), neutralize="industry"
        ),
        [-1, 0, 1, -1, 1],
    )
