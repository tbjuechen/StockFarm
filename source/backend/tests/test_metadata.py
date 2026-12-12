import pytest

from stockfarm.providers.baostock.metadata import read_rows
from stockfarm.services.metadata.snapshot import normalize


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
    assert snapshot.instruments["sz.000002"][-1] == "DELISTED"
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
