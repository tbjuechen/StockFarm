"""Minute series per symbol and trading day, written by the foreground feed."""

import json
from pathlib import Path

from stockfarm.storage.backends.sqlite import connection


def load(path: Path, symbol: str, trade_date: int | None = None) -> dict | None:
    """Return the given day's series, or the most recent stored day."""
    with connection(path) as db:
        if trade_date is None:
            row = db.execute(
                "SELECT payload FROM intraday_days WHERE symbol = ?"
                " ORDER BY trade_date DESC LIMIT 1",
                (symbol,),
            ).fetchone()
        else:
            row = db.execute(
                "SELECT payload FROM intraday_days WHERE symbol = ? AND trade_date = ?",
                (symbol, trade_date),
            ).fetchone()
    if not row:
        return None
    snapshot = json.loads(row[0])
    # Legacy STAR snapshots multiplied shares by 100. Only repair when
    # the implied price confirms the scale, leaving stored history untouched.
    if symbol.startswith(("688", "689")) and symbol.endswith(".SH"):
        bar = snapshot["bar"]
        volume = bar.get("volume")
        if volume and bar.get("turnover") and bar.get("close"):
            implied = bar["turnover"] / volume
            if 0.005 < implied / bar["close"] < 0.02:
                bar["volume"] //= 100
                for point in snapshot["points"]:
                    point["volume"] //= 100
                    if point.get("average") is not None:
                        point["average"] *= 100
    return snapshot


def save(path: Path, entries: dict[str, tuple[dict, int]]) -> None:
    with connection(path) as db, db:
        db.executemany(
            """INSERT INTO intraday_days
               (symbol, trade_date, quote_time, updated_at, payload)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(symbol, trade_date) DO UPDATE SET
                   quote_time = excluded.quote_time,
                   updated_at = excluded.updated_at,
                   payload = excluded.payload
               WHERE (excluded.quote_time, excluded.updated_at) >=
                     (intraday_days.quote_time, intraday_days.updated_at)""",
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
