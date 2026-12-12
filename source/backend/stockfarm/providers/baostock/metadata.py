"""BaoStock transport. Run in a dedicated process: the SDK owns global socket state."""

from datetime import date, timedelta


def check(result):
    if result.error_code != "0":
        raise RuntimeError(f"BaoStock {result.error_code}: {result.error_msg}")


def read_rows(result, fields):
    check(result)
    columns = [result.fields.index(field) for field in fields.split()]
    rows = []
    while result.next():
        row = result.get_row_data()
        rows.append(tuple(row[i].strip() for i in columns))
    check(result)
    # The SDK can return False on a socket failure without setting error_code.
    if result.data and len(result.data) == int(result.per_page_count):
        raise RuntimeError("Incomplete BaoStock page")
    return rows


def download(today: date):
    import socket

    import baostock as bs
    import baostock.common.contants as settings

    socket.setdefaulttimeout(40)
    settings.BAOSTOCK_PER_PAGE_COUNT = 500
    check(bs.login())
    try:
        calendar = read_rows(
            bs.query_trade_dates(start_date="1990-12-19", end_date=today.isoformat()),
            "calendar_date is_trading_day",
        )
        if not calendar or calendar[-1][0] != today.isoformat():
            raise ValueError("Trading calendar does not cover today")
        basics = read_rows(
            bs.query_stock_basic(), "code code_name ipoDate outDate type status"
        )
        days = [day for day, flag in calendar if flag == "1"]
        for day in reversed(days[-2:]):
            if today - date.fromisoformat(day) > timedelta(days=20):
                raise ValueError("Trading calendar is stale")
            stocks = read_rows(bs.query_all_stock(day=day), "code tradeStatus")
            if stocks:
                break
        else:
            raise ValueError("No published trading status")
        industries = read_rows(bs.query_stock_industry(), "code industry")
        return calendar, basics, day, stocks, industries
    finally:
        bs.logout()
