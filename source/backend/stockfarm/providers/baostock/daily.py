"""BaoStock daily wire layout, in read_rows selection order (not SDK response order)."""

from typing import NamedTuple

from .metadata import read_rows

FIELDS = (
    "date code open high low close preclose volume amount adjustflag turn "
    "tradestatus isST pctChg peTTM pbMRQ psTTM pcfNcfTTM"
)
FACTOR_FIELDS = "code dividOperateDate foreAdjustFactor backAdjustFactor adjustFactor"
COLUMNS = FIELDS.split()
# Resolve offsets once. Leave raw rows as plain tuples for efficient worker IPC.
DATE = COLUMNS.index("date")
CODE = COLUMNS.index("code")
ADJUST = COLUMNS.index("adjustflag")
TRADING = COLUMNS.index("tradestatus")
ST = COLUMNS.index("isST")
VOLUME = COLUMNS.index("volume")  # shares
AMOUNT = COLUMNS.index("amount")  # yuan
UNADJUSTED = "3"
RawRow = tuple[str, ...]


class DownloadJob(NamedTuple):
    key: str  # source symbol for a stock range, ISO date for a market day
    start: str | None = None
    end: str | None = None


class DownloadResult(NamedTuple):
    quotes: list[RawRow]
    factors: list[RawRow]


def query_rows(bs, job: DownloadJob, factors: bool, count_request) -> list[RawRow]:
    key, start, end = job
    count_request()
    if factors:
        result = (
            bs.query_adjust_factor(code=key, start_date=start, end_date=end)
            if start
            else bs.query_daily_adjust_factor(date=key)
        )
    elif start:
        result = bs.query_history_k_data_plus(
            key, FIELDS.replace(" ", ","), start, end, "d", UNADJUSTED
        )
    else:
        result = bs.query_daily_history_k_AStock(date=key)

    def page(*_):
        if len(result.data) == int(result.per_page_count):
            count_request()

    return read_rows(result, FACTOR_FIELDS if factors else FIELDS, page)
