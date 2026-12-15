"""Import price-only bars without claiming a complete market checkpoint."""

from collections.abc import Callable, Sequence
from sqlite3 import Connection
from time import time_ns
from typing import NamedTuple

from stockfarm.providers.tdx.archive import PriceRow
from stockfarm.storage.repositories.changes import changed


class Equity(NamedTuple):
    instrument_id: int
    list_date: int
    delist_date: int | None


def equities(db: Connection, start: int, end: int) -> dict[str, Equity]:
    return {
        symbol: Equity(pk, first, last)
        for symbol, pk, first, last in db.execute(
            """
            SELECT symbol, id, list_date, delist_date FROM meta.instruments
            WHERE asset_type = 'STOCK' AND exchange IN ('SH', 'SZ')
              AND list_date <= ? AND (delist_date IS NULL OR delist_date > ?)
        """,
            (end, start),
        )
    }


def configure_import(db: Connection) -> None:
    # This connection belongs to the archive worker only. Keep the date index
    # pages hot across stocks and amortize WAL checkpoints across commits.
    db.execute("PRAGMA main.cache_size = -65536")
    db.execute("PRAGMA wal_autocheckpoint = 16384")


def _suspensions(db: Connection, rows: Sequence[PriceRow]) -> set[tuple[int, int]]:
    ids = tuple({row.instrument_id for row in rows})
    marks = ", ".join("?" for _ in ids)
    return set(
        db.execute(
            f"""
            SELECT instrument_id, trade_date FROM daily_suspensions
            WHERE instrument_id IN ({marks})
            UNION ALL
            SELECT instrument_id, trade_date FROM meta.instrument_status
            WHERE instrument_id IN ({marks}) AND is_trading = 0
            """,
            ids + ids,
        )
    )


_INSERT = """
    INSERT INTO bars_1d
        (instrument_id, trade_date, open, high, low, close, volume, amount,
         is_final, source, available_at, updated_at, adjust_flag, factors_checked)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'tdx', ?, ?, 3, 0)
    ON CONFLICT (instrument_id, trade_date)
"""
_UPDATE = """
    DO UPDATE SET open = excluded.open, high = excluded.high, low = excluded.low,
               close = excluded.close, volume = excluded.volume, amount = excluded.amount,
               updated_at = excluded.updated_at
    WHERE bars_1d.source = 'tdx'
"""


def save_prices(
    db: Connection, rows: Sequence[PriceRow], full: bool, authorize: Callable[[], None]
) -> int:
    if not rows:
        return 0
    stamp = time_ns() // 1_000_000
    with db:
        db.execute("BEGIN IMMEDIATE")
        # Read both suspension sources under the same write lock as the upsert.
        blocked = _suspensions(db, rows)
        eligible = (
            (row for row in rows if (row.instrument_id, row.trade_date) not in blocked)
            if blocked
            else rows
        )
        cursor = db.executemany(
            _INSERT + (_UPDATE if full else "DO NOTHING"),
            (row + (stamp, stamp) for row in eligible),
        )
        if cursor.rowcount:
            changed(
                db,
                "prices",
                min(row.trade_date for row in rows),
                max(row.trade_date for row in rows),
            )
        authorize()
        return cursor.rowcount
