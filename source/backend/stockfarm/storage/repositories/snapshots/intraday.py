"""Local cache of the latest validated minute snapshot per symbol."""

import json
from pathlib import Path

from stockfarm.storage.backends.sqlite import connection


def load(path: Path, symbol: str) -> dict | None:
    with connection(path) as db:
        row = db.execute(
            "SELECT payload FROM intraday_latest WHERE symbol = ?", (symbol,)
        ).fetchone()
    return json.loads(row[0]) if row else None


def save(path: Path, entries: dict[str, tuple[dict, int]]) -> None:
    with connection(path) as db, db:
        db.executemany(
            """INSERT INTO intraday_latest
               (symbol, trade_date, quote_time, updated_at, payload)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(symbol) DO UPDATE SET trade_date = excluded.trade_date,
                   quote_time = excluded.quote_time, updated_at = excluded.updated_at,
                   payload = excluded.payload
               WHERE (excluded.trade_date, excluded.quote_time, excluded.updated_at) >=
                     (intraday_latest.trade_date, intraday_latest.quote_time,
                      intraday_latest.updated_at)""",
            (
                (
                    symbol,
                    data["bar"]["trade_date"],
                    data["time"],
                    updated_at,
                    json.dumps(data, separators=(",", ":"), allow_nan=False),
                )
                for symbol, (data, updated_at) in entries.items()
            ),
        )
