"""Read a month from the local calendar and measure confirmed daily bars."""

import sqlite3
from calendar import monthrange
from pathlib import Path

from stockfarm.storage.backends.sqlite import connection


def read_month(path: Path, year: int, month: int, exchange: str) -> dict[str, object]:
    base = year * 10000 + month * 100
    with connection(path) as db:
        db.row_factory = sqlite3.Row
        db.execute("ATTACH DATABASE ? AS daily", (str(path.with_name("daily.db")),))
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        bounds = db.execute(
            """
            SELECT MIN(trade_date) AS first, MAX(trade_date) AS last
            FROM trading_calendar WHERE exchange = ?
            """,
            (exchange,),
        ).fetchone()
        days = db.execute(
            """
            SELECT c.trade_date, c.is_open, c.prev_trade_date, c.next_trade_date,
                   (SELECT COUNT(*) FROM instruments a WHERE a.asset_type = 'STOCK'
                     AND a.exchange = c.exchange AND a.list_date<=c.trade_date
                     AND (a.delist_date IS NULL OR a.delist_date>c.trade_date)) AS listed,
                   (SELECT COUNT(*) FROM daily.bars_1d AS q
                    JOIN instruments AS a ON a.id = q.instrument_id
                    WHERE q.trade_date = c.trade_date AND q.source = 'tdx' AND q.is_final = 1
                      AND a.exchange = c.exchange AND a.asset_type = 'STOCK') AS archive_bars,
                   COUNT(i.id) AS known_status,
                   COUNT(CASE WHEN i.id IS NOT NULL AND s.is_trading = 1 THEN 1 END) AS expected,
                   COUNT(b.instrument_id) AS received
            FROM trading_calendar c
            LEFT JOIN instrument_status s ON c.is_open = 1 AND s.trade_date = c.trade_date
            LEFT JOIN instruments i ON i.id = s.instrument_id
                 AND i.exchange = c.exchange AND i.asset_type = 'STOCK'
            LEFT JOIN daily.bars_1d b ON b.instrument_id = i.id
                 AND b.trade_date = c.trade_date AND b.is_final = 1 AND s.is_trading = 1
            WHERE c.exchange = ? AND c.trade_date BETWEEN ? AND ?
            GROUP BY c.trade_date ORDER BY c.trade_date
            """,
            (exchange, base + 1, base + monthrange(year, month)[1]),
        )
        result = []
        for row in days:
            day = dict(row)
            day["unknown_status"] = (
                max(0, day.pop("listed") - day["known_status"]) if day["is_open"] else 0
            )
            if not day["known_status"]:
                day.update(expected=None, received=None)
            result.append(day)
        return {"exchange": exchange, **dict(bounds), "days": result}


def trading_day(path: Path, day: int) -> bool | None:
    """SH and SZ share the imported trading calendar. A missing date is unknown."""
    with connection(path) as db:
        row = db.execute(
            "SELECT is_open FROM trading_calendar WHERE exchange = 'SH' AND trade_date = ?",
            (day,),
        ).fetchone()
    return bool(row[0]) if row else None
