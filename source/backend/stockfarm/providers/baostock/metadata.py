"""BaoStock transport. Run in a dedicated process: the SDK owns global socket state."""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import NamedTuple

from stockfarm.services.metadata.selection import Dataset, MetadataStep


class MetadataRows(NamedTuple):
    calendar: list[tuple[str, ...]]
    basics: list[tuple[str, ...]]
    day: str
    stocks: list[tuple[str, ...]]
    industries: list[tuple[str, ...]]


def check(result):
    if result.error_code != "0":
        raise RuntimeError(f"BaoStock {result.error_code}: {result.error_msg}")


def read_rows(result, fields: str, on_page=None) -> list[tuple[str, ...]]:
    check(result)
    columns = [result.fields.index(field) for field in fields.split()]
    required = max(columns) + 1
    rows = []
    page = 0
    while result.next():
        row = result.get_row_data()
        if not row or len(row) < required:
            raise ValueError("Incomplete BaoStock row")
        rows.append(
            tuple(row[i].strip() if row[i] is not None else "" for i in columns)
        )
        # Report before next() blocks waiting for the next network page.
        if on_page and result.cur_row_num == len(result.data):
            page += 1
            cursor, *_ = rows[-1]
            on_page(page, len(rows), cursor)
    check(result)
    # The SDK can return False on a socket failure without setting error_code.
    if result.data and len(result.data) == int(result.per_page_count):
        raise RuntimeError("Incomplete BaoStock page")
    return rows


def fetch_pages(query, fields, progress, step, label, total=None):
    progress(step, f"正在下载{label}", transfer={"rows": 0, "pages": 0, "total": total})

    def received(page, rows, cursor):
        progress(
            step,
            f"{label} · 第 {page} 页 · 累计 {rows:,} 条 · {cursor}",
            transfer={"rows": rows, "pages": page, "cursor": cursor, "total": total},
        )

    rows = read_rows(query(), fields, received)
    if rows:
        if total is not None and len(rows) != total:
            raise ValueError(f"{label}应有 {total} 条，实际收到 {len(rows)} 条")
        progress(step, f"{label}下载完成 · {len(rows):,} 条", complete=True)
    return rows


def download(
    today: date, progress, selected: Sequence[Dataset], calendar, basics
) -> MetadataRows:
    import socket

    import baostock as bs
    import baostock.common.contants as settings

    socket.setdefaulttimeout(40)
    settings.BAOSTOCK_PER_PAGE_COUNT = 500
    progress(MetadataStep.LOGIN, "正在连接 BaoStock")
    check(bs.login())
    try:
        stocks, industries, day = [], [], today.isoformat()
        if "trading_calendar" in selected:
            start = date(1990, 12, 19)
            calendar = fetch_pages(
                lambda: bs.query_trade_dates(
                    start_date=start.isoformat(), end_date=today.isoformat()
                ),
                "calendar_date is_trading_day",
                progress,
                MetadataStep.CALENDAR,
                "交易日历",
                (today - start).days + 1,
            )
            last_day, _ = calendar[-1] if calendar else (None, None)
            if last_day != today.isoformat():
                raise ValueError("Trading calendar does not cover today")
        if "instruments" in selected:
            basics = fetch_pages(
                bs.query_stock_basic,
                "code code_name ipoDate outDate type status",
                progress,
                MetadataStep.INSTRUMENTS,
                "证券资料",
            )
        if "instrument_status" in selected:
            days = [day for day, flag in calendar if flag == "1"]
            for day in reversed(days[-2:]):
                if today - date.fromisoformat(day) > timedelta(days=20):
                    raise ValueError("Trading calendar is stale")
                stocks = fetch_pages(
                    lambda day=day: bs.query_all_stock(day=day),
                    "code tradeStatus",
                    progress,
                    MetadataStep.STATUS,
                    f"交易状态 {day}",
                )
                if stocks:
                    break
            else:
                raise ValueError("No published trading status")
        if "industries" in selected:
            industries = fetch_pages(
                bs.query_stock_industry,
                "code industry",
                progress,
                MetadataStep.INDUSTRIES,
                "行业分类",
            )
        return MetadataRows(calendar, basics, day, stocks, industries)
    finally:
        bs.logout()
