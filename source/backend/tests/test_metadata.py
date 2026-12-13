import sqlite3

import pytest

from stockfarm.providers.baostock.metadata import read_rows
from stockfarm.services.metadata.snapshot import normalize
from stockfarm.storage.backends.sqlite import connection, initialize_databases
from stockfarm.storage.repositories.instruments.metadata import current, publish


def sample():
    return (
        [("2026-12-10", "1"), ("2026-12-11", "1"), ("2026-12-12", "0")],
        [
            ("sh.600000", "甲", "2000-01-01", "", "1", "1"),
            ("sz.000001", "乙", "2001-02-03", "", "1", "1"),
            ("sz.000002", "丙", "2001-02-03", "2020-01-01", "1", "0"),
            ("sh.000001", "指数", "2000-01-01", "", "2", "1"),
        ],
        "2026-12-11",
        [("sh.600000", "1"), ("sz.000001", "0"), ("sh.000001", "1")],
        [("sh.600000", "银行")],
    )


def test_normalize():
    snapshot = normalize(*sample())
    assert snapshot.calendar[0] == ("SH", 20261210, 1, None, 20261211)
    assert snapshot.calendar[-1] == ("SZ", 20261212, 0, 20261211, None)
    assert snapshot.trading == {"sh.600000": 1, "sz.000001": 0}
    assert snapshot.instruments["sz.000002"].status == "DELISTED"
    assert snapshot.instruments["sz.000002"].delist_date == 20200101
    assert snapshot.instruments["sh.600000"].industry == "银行"
    assert len(snapshot.instruments) == 3


def test_incomplete_responses():
    data = sample()
    data[3].pop(1)
    with pytest.raises(ValueError, match="coverage"):
        normalize(*data)
    data = sample()
    data[0][0] = ("2026-12-09", "1")
    with pytest.raises(ValueError, match="Discontinuous"):
        normalize(*data)


def test_page_failure():
    class Interrupted:
        fields = ("code",)
        error_code = "0"
        error_msg = "session expired"

        def next(self):
            self.error_code = "1"
            return False

    with pytest.raises(RuntimeError, match="session expired"):
        read_rows(Interrupted(), "code")


def test_repeat_and_protect_version(tmp_path):
    path = initialize_databases(tmp_path)[0]
    snapshot = normalize(*sample())
    publish(path, snapshot)
    publish(path, snapshot)
    assert current(path)["version"] == 2
    with connection(path) as db:
        assert db.execute("SELECT COUNT(*) FROM instruments").fetchone() == (3,)
        assert db.execute("SELECT COUNT(*) FROM instrument_status").fetchone() == (2,)
        assert db.execute("SELECT COUNT(*) FROM instrument_mappings").fetchone() == (6,)
        assert db.execute(
            "SELECT id FROM instruments WHERE symbol='600000.SH'"
        ).fetchone() == (1,)
    snapshot.trading.pop("sz.000001")
    with pytest.raises(ValueError, match="Abnormal drop"):
        publish(path, snapshot)
    assert current(path)["version"] == 2


def test_database_failure_is_atomic(tmp_path):
    path = initialize_databases(tmp_path)[0]
    snapshot = normalize(*sample())
    publish(path, snapshot)
    snapshot.trading["sh.600000"] = 3
    snapshot.instruments["sh.600000"] = snapshot.instruments["sh.600000"]._replace(
        name="改名"
    )
    with pytest.raises(sqlite3.IntegrityError):
        publish(path, snapshot)
    with connection(path) as db:
        assert db.execute(
            "SELECT name FROM instruments WHERE symbol='600000.SH'"
        ).fetchone() == ("甲",)
    assert current(path)["version"] == 1


def test_reports_each_page_before_requesting_next():
    from stockfarm.providers.baostock.metadata import fetch_pages
    from stockfarm.services.processes.manager import Run

    run = Run("test", "manual", ["login", "stocks"])

    class Result:
        fields = ("code",)
        error_code = "0"
        cur_row_num = 0
        per_page_count = 2
        data = (("sh.600001",), ("sh.600002",))
        page = 1

        def next(self):
            if self.cur_row_num < len(self.data):
                return True
            if self.page == 2:
                return False
            assert run.transfers[1]["rows"] == 2
            assert run.transfers[1]["total"] is None
            self.page = 2
            self.cur_row_num = 0
            self.data = (("sz.000001",),)
            return True

        def get_row_data(self):
            self.cur_row_num += 1
            return self.data[self.cur_row_num - 1]

    def emit(step, message, **metrics):
        run.progress({"step": step, "message": message, **metrics})

    fetch_pages(Result, "code", emit, 1, "证券资料")
    stats = run.summary()["transfers"][1]
    assert stats["pages"] == 2
    assert stats["rows"] == stats["total"] == 3
    assert stats["cursor"] == "sz.000001"
    assert stats["finished_at"] >= stats["received_at"]


def test_partial_sync_keeps_dense_event_positions():
    from stockfarm.services.metadata.selection import (
        MetadataStep,
        selected_steps,
        stages,
    )

    selected = ("instruments", "industries")
    steps = selected_steps(selected)
    assert steps == [
        MetadataStep.LOGIN,
        MetadataStep.INSTRUMENTS,
        MetadataStep.INDUSTRIES,
        MetadataStep.VALIDATE,
        MetadataStep.WRITE,
        MetadataStep.COMMIT,
    ]
    assert stages(selected) == ["登录", "证券资料", "行业分类", "校验", "写入", "提交"]
