"""Read-only views of local metadata for the administration pages."""

import sqlite3
from pathlib import Path

from stockfarm.storage.backends.sqlite import connection


def trading_status(
    path: Path,
    trade_date: int | None,
    trading: bool | None,
    search: str,
    limit: int,
    offset: int,
) -> dict[str, object]:
    with connection(path) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        dates = [
            day
            for (day,) in db.execute(
                """WITH RECURSIVE dates(day) AS (
                    SELECT max(trade_date) FROM instrument_status
                    UNION ALL
                    SELECT (SELECT max(trade_date) FROM instrument_status WHERE trade_date<dates.day)
                    FROM dates WHERE day IS NOT NULL
                ) SELECT day FROM dates WHERE day IS NOT NULL"""
            )
        ]
        day = trade_date or (dates[0] if dates else None)
        params = {
            "day": day,
            "trading": trading,
            "q": search.strip(),
            "limit": limit,
            "offset": offset,
        }
        query = """
            FROM instrument_status s JOIN instruments i ON i.id = s.instrument_id
            WHERE s.trade_date = :day AND (:trading IS NULL OR s.is_trading = :trading)
            AND (INSTR(i.symbol, UPPER(:q)) OR INSTR(i.name, :q))
        """
        total = db.execute("SELECT COUNT(*) " + query, params).fetchone()[0]
        rows = db.execute(
            "SELECT i.symbol, i.name, s.trade_date, s.is_trading "
            + query
            + " ORDER BY i.symbol LIMIT :limit OFFSET :offset",
            params,
        )
        return {"dates": dates, "total": total, "items": [dict(row) for row in rows]}


def industries(path: Path) -> list[dict[str, object]]:
    with connection(path) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT industry, COUNT(*) AS total, SUM(exchange = 'SH') AS sh, SUM(exchange = 'SZ') AS sz
            FROM instruments WHERE asset_type = 'STOCK' AND status = 'LISTED'
            GROUP BY industry ORDER BY industry IS NULL, industry
        """)
        return [dict(row) for row in rows]


def sources(path: Path, limit: int, offset: int) -> dict[str, object]:
    with connection(path) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        providers = db.execute("""
            SELECT d.code, d.name, d.enabled, d.last_success_at, COUNT(m.instrument_id) AS mappings
            FROM data_sources d LEFT JOIN instrument_mappings m ON m.source = d.code
            GROUP BY d.code ORDER BY d.code
        """)
        total = db.execute("SELECT COUNT(*) FROM metadata_versions").fetchone()[0]
        versions = db.execute(
            """
            SELECT source, dataset, version, record_count, effective_date, last_sync_at
            FROM metadata_versions ORDER BY last_sync_at DESC, source, version DESC, dataset
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        return {
            "sources": [dict(row) for row in providers],
            "total": total,
            "versions": [dict(row) for row in versions],
        }


def listed(path: Path, symbol: str) -> bool:
    with connection(path) as db:
        return (
            db.execute(
                """
                SELECT 1 FROM instruments WHERE symbol = ?
                AND asset_type IN ('STOCK', 'INDEX') AND status = 'LISTED'
                """,
                (symbol,),
            ).fetchone()
            is not None
        )


def market_symbols(path: Path) -> list[str]:
    with connection(path) as db:
        return [
            symbol
            for (symbol,) in db.execute("""
            SELECT symbol FROM instruments
            WHERE asset_type='STOCK' AND status='LISTED' AND exchange IN ('SH','SZ')
            ORDER BY symbol
        """)
        ]
