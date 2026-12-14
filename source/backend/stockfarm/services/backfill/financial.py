"""Plan financial windows and validate the complete page set before writing."""

from datetime import date

from stockfarm.providers.eastmoney.f10 import PAGE_SIZE, TABLES


def plan(db, start, end, current_year, fingerprint, full):
    completed = (
        set()
        if full
        else set(
            db.execute(
                """SELECT year,dataset FROM financial_imports
        WHERE universe_hash=? AND year<?""",
                (fingerprint, current_year - 1),
            )
        )
    )
    return [
        (year, table)
        for year in range(end, start - 1, -1)
        for table in TABLES
        if (year, table) not in completed
    ]


def day(value):
    return int(date.fromisoformat(value[:10]).strftime("%Y%m%d")) if value else None


def normalize(year, table, pages, symbols):
    count = pages[0]["count"]
    size = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    if len(pages) != size or count < 0:
        raise ValueError("F10 分页数不匹配")
    seen = set()
    rows = []
    for i, page in enumerate(pages):
        if (
            page["count"] != count
            or page["pages"] != size
            or len(page["data"]) != min(PAGE_SIZE, count - i * PAGE_SIZE)
        ):
            raise ValueError("F10 分页内容变化，请重新同步")
        for row in page["data"]:
            symbol = row["SECUCODE"]
            period = day(row["REPORT_DATE"])
            if (
                not symbol
                or not period
                or period // 10000 != year
                or (symbol, period) in seen
            ):
                raise ValueError(f"{table} 日期或证券重复异常 {symbol} {period}")
            seen.add((symbol, period))
            if symbol not in symbols:
                continue
            if row.get("CURRENCY") not in ("CNY", None):
                raise ValueError(f"{symbol} 币种异常")
            rows.append(
                (
                    symbol,
                    period,
                    day(row.get("NOTICE_DATE")),
                    day(row.get("UPDATE_DATE")),
                    row,
                )
            )
    return count, rows
