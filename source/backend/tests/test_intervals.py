"""Tests for schema 19 historical index member and industry membership repositories."""

import pytest

from stockfarm.storage.backends.sqlite import (
    VERSION,
    connection,
    initialize_databases,
)
from stockfarm.storage.repositories.instruments.industries import (
    import_pit_intervals,
    industry_as_of,
    industry_summary,
    upsert_snapshot,
)
from stockfarm.storage.repositories.instruments.members import (
    extend_index_snapshot,
    index_coverage,
    members_as_of,
    merge_intervals,
    replace_index_intervals,
)


def _seed_stocks(tmp_path):
    initialize_databases(tmp_path)
    meta = tmp_path / "metadata.db"
    with connection(meta) as db, db:
        db.executemany(
            """INSERT INTO instruments
            (symbol, exchange, code, name, asset_type, status, list_date, updated_at)
            VALUES (?, ?, ?, ?, 'STOCK', 'LISTED', 20050101, 1)""",
            [
                ("600000.SH", "SH", "600000", "浦发银行"),
                ("000001.SZ", "SZ", "000001", "平安银行"),
                ("000002.SZ", "SZ", "000002", "万科A"),
            ],
        )
        db.executemany(
            "INSERT INTO trading_calendar (exchange, trade_date, is_open) VALUES ('SH', ?, 1)",
            [(20250102,), (20250103,), (20250106,), (20250107,), (20250108,)],
        )
        ids = dict(db.execute("SELECT symbol, id FROM instruments").fetchall())
    return meta, ids


def test_schema_19_initialized(tmp_path):
    initialize_databases(tmp_path)
    with connection(tmp_path / "metadata.db") as db:
        assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
        tables = {
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table'"
            ).fetchall()
        }
        assert {"index_member_intervals", "industry_membership"} <= tables


def test_merge_intervals_calendar_and_holiday():
    open_days = [20250102, 20250103, 20250106, 20250107, 20250115]
    # Weekend gap 01-03 -> 01-06 merges via open_days; real gap 01-07 -> 01-15 stays split if skipped
    spans = [(20250102, 20250103), (20250106, 20250107), (20250120, 20250125)]
    assert merge_intervals(spans, open_days) == [
        (20250102, 20250107),
        (20250120, 20250125),
    ]


def test_index_member_intervals_replace_and_extend(tmp_path):
    meta, ids = _seed_stocks(tmp_path)
    with connection(meta) as db:
        count = replace_index_intervals(
            db,
            "000300.SH",
            [
                (ids["600000.SH"], 20250102, 20250103),
                (ids["600000.SH"], 20250106, 20250107),
                (ids["000001.SZ"], 20250102, 20250107),
            ],
            "qlib",
        )
        assert count == 2
        assert [s for _, s in members_as_of(db, "000300.SH", 20250106)] == [
            "000001.SZ",
            "600000.SH",
        ]

        # Official CSI snapshot on 20250108 keeps 600000.SH, drops 000001.SZ, adds 000002.SZ
        delta = extend_index_snapshot(
            db, "000300.SH", 20250108, [ids["600000.SH"], ids["000002.SZ"]], "csindex"
        )
        assert delta == {"extended": 1, "added": 1, "removed": 1}
        assert [s for _, s in members_as_of(db, "000300.SH", 20250107)] == [
            "000001.SZ",
            "600000.SH",
        ]
        assert [s for _, s in members_as_of(db, "000300.SH", 20250108)] == [
            "000002.SZ",
            "600000.SH",
        ]

        # Older snapshot must not shrink end_date
        noop = extend_index_snapshot(
            db, "000300.SH", 20250106, [ids["000001.SZ"]], "csindex"
        )
        assert noop == {"extended": 0, "added": 0, "removed": 0}

        cov = index_coverage(db)
        assert cov["000300.SH"]["first_date"] == 20250102
        assert cov["000300.SH"]["last_date"] == 20250108
        assert cov["000300.SH"]["active_count"] == 2


def test_industry_snapshot_and_pit_import(tmp_path):
    meta, ids = _seed_stocks(tmp_path)
    with connection(meta) as db:
        res1 = upsert_snapshot(
            db,
            "sw2021",
            20250102,
            {
                ids["600000.SH"]: ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ"),
                ids["000002.SZ"]: ("房地产", "房地产开发", "住宅开发"),
            },
            "eastmoney",
        )
        assert res1 == {"inserted": 2, "changed": 0, "unchanged": 0}
        # Strict PIT mode returns nothing for initial snapshots
        assert industry_as_of(db, "sw2021", 20250102, allow_snapshot=False) == {}
        # Snapshot mode returns both with is_pit=False
        approx = industry_as_of(db, "sw2021", 20200101, allow_snapshot=True)
        assert approx[ids["600000.SH"]] == ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ", False)

        # Observed transition on 20250106 records a PIT change
        res2 = upsert_snapshot(
            db,
            "sw2021",
            20250106,
            {
                ids["600000.SH"]: ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ"),
                ids["000002.SZ"]: ("建筑装饰", "基础建设", ""),
            },
            "eastmoney",
        )
        assert res2 == {"inserted": 0, "changed": 1, "unchanged": 1}
        pit = industry_as_of(db, "sw2021", 20250106, allow_snapshot=False)
        assert pit == {ids["000002.SZ"]: ("建筑装饰", "基础建设", "", True)}

        # PIT CSV import validates overlaps
        with pytest.raises(ValueError, match="重叠"):
            import_pit_intervals(
                db,
                "sw2021",
                [
                    (ids["600000.SH"], "银行", "", "", 20100101, 20201231),
                    (ids["600000.SH"], "非银金融", "", "", 20200601, None),
                ],
                "csv",
            )

        imported = import_pit_intervals(
            db,
            "sw2021",
            [
                (ids["600000.SH"], "银行", "", "", 20100101, None),
                (ids["000002.SZ"], "房地产", "", "", 20100101, 20221231),
                (ids["000002.SZ"], "建筑装饰", "", "", 20230101, None),
            ],
            "csv",
        )
        assert imported == 3
        assert industry_as_of(db, "sw2021", 20220601) == {
            ids["600000.SH"]: ("银行", "", "", True),
            ids["000002.SZ"]: ("房地产", "", "", True),
        }
        assert industry_as_of(db, "sw2021", 20230601) == {
            ids["600000.SH"]: ("银行", "", "", True),
            ids["000002.SZ"]: ("建筑装饰", "", "", True),
        }
        summary = industry_summary(db)
        assert summary[0]["scheme"] == "sw2021"
        assert summary[0]["pit_ready"] is True
        assert summary[0]["pit_stocks"] == 2


def test_same_day_constituent_correction(tmp_path):
    path, ids = _seed_stocks(tmp_path)
    with connection(path) as db:
        extend_index_snapshot(db, "000300.SH", 20250102, ids.values(), "csindex")
        extend_index_snapshot(db, "000300.SH", 20250103, ids.values(), "csindex")
        extend_index_snapshot(db, "000300.SH", 20250103, [ids["600000.SH"]], "csindex")
        assert len(members_as_of(db, "000300.SH", 20250102)) == 3
        assert members_as_of(db, "000300.SH", 20250103) == [
            (ids["600000.SH"], "600000.SH")
        ]
