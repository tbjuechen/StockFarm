"""Resumable per-symbol spool. Only validated days are published to daily.db."""

from bisect import bisect_left
from contextlib import contextmanager
from datetime import date

from stockfarm.services.metadata.snapshot import day_number
from stockfarm.storage.backends.sqlite import connection


def stock_ranges(days, stocks):
    dates = sorted(days)
    for code, _, start, end in stocks:
        left = bisect_left(dates, start)
        right = bisect_left(dates, end) if end else len(dates)
        if left < right:
            yield code, dates[left], dates[right - 1]


@contextmanager
def staging(root, start, end, full):
    path = root / f"backfill-{start}-{end}.db"
    with connection(path) as stage:
        stage.execute("PRAGMA cache_size=-32768")
        stage.execute("PRAGMA journal_mode=WAL")
        stage.execute(
            "CREATE TABLE IF NOT EXISTS quotes(day INTEGER, code TEXT, payload TEXT, PRIMARY KEY(day,code)) WITHOUT ROWID"
        )
        stage.execute(
            "CREATE TABLE IF NOT EXISTS ready(code TEXT PRIMARY KEY, first INTEGER,last INTEGER)"
        )
        if full:
            with stage:
                stage.execute("DELETE FROM ready")
                stage.execute("DELETE FROM quotes")
        yield stage
    # Retain temporary data on cancellation or failure.
    path.unlink(missing_ok=True)


def outstanding(stage, days, stocks):
    ready = {
        code: (first, last)
        for code, first, last in stage.execute("SELECT * FROM ready")
    }
    jobs = []
    for code, first, last in stock_ranges(days, stocks):
        if code in ready and ready[code][0] <= first and ready[code][1] >= last:
            continue
        jobs.append(
            (
                code,
                date.fromisoformat(str(first)).isoformat(),
                date.fromisoformat(str(last)).isoformat(),
            )
        )
    return jobs


def save_stock(stage, key, rows, dates):
    records = []
    seen = set()
    for row in rows:
        day = day_number(row[0])
        if row[1] != key or row[9] != "3" or day in seen or any("\t" in v for v in row):
            raise ValueError(f"{key} 返回代码、日期或复权标记异常")
        seen.add(day)
        if day in dates:
            records.append((day, key, "\t".join(row)))
    if not records:
        raise ValueError(f"{key} 未返回所需行情")
    with stage:
        stage.executemany("INSERT OR REPLACE INTO quotes VALUES(?,?,?)", records)
        stage.execute(
            "INSERT OR REPLACE INTO ready VALUES(?,?,?)", (key, min(seen), max(seen))
        )


def read_day(stage, day):
    return (
        payload.split("\t")
        for (payload,) in stage.execute(
            "SELECT payload FROM quotes WHERE day=?", (day,)
        )
    )
