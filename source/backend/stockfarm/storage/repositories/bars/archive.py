"""Import price-only bars without claiming a complete market checkpoint."""

from collections.abc import Callable, Iterable
from sqlite3 import Connection
from time import time_ns
from typing import NamedTuple

from stockfarm.providers.tdx.archive import PriceRow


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


def save_prices(
    db: Connection, rows: Iterable[PriceRow], full: bool, authorize: Callable[[], None]
) -> int:
    stamp = time_ns() // 1_000_000
    with db:
        db.execute("BEGIN IMMEDIATE")
        # A confirmed suspension or a richer source always wins, even on a full reimport.
        cursor = db.executemany(
            """
            INSERT INTO bars_1d
                (instrument_id, trade_date, open, high, low, close, volume, amount,
                 is_final, source, available_at, updated_at, adjust_flag, factors_checked)
            SELECT ?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, 1, 'tdx', ?9, ?9, 3, 0
            WHERE NOT EXISTS (
                SELECT 1 FROM daily_suspensions WHERE instrument_id = ?1 AND trade_date = ?2
            ) AND NOT EXISTS (
                SELECT 1 FROM meta.instrument_status
                WHERE instrument_id = ?1 AND trade_date = ?2 AND is_trading = 0
            )
            ON CONFLICT (instrument_id, trade_date) DO UPDATE SET
                open = excluded.open, high = excluded.high, low = excluded.low,
                close = excluded.close, volume = excluded.volume, amount = excluded.amount,
                updated_at = excluded.updated_at
            WHERE ?10 AND bars_1d.source = 'tdx'
        """,
            (row + (stamp, full) for row in rows),
        )
        authorize()
        return cursor.rowcount
