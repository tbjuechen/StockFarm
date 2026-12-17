"""Publish a complete metadata snapshot in one SQLite transaction."""

import sqlite3
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from time import time_ns
from typing import TypedDict
from zoneinfo import ZoneInfo

from stockfarm.services.metadata.selection import ALL, Dataset
from stockfarm.services.metadata.snapshot import Snapshot
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.changes import changed


class MetadataSummary(TypedDict):
    version: int
    trade_date: int | None
    synced_at: int
    full_sync_at: int | None
    counts: dict[str, int]


def backfill_readiness(path: Path) -> dict[str, bool]:
    with connection(path) as db:
        stocks, mappings, calendar = db.execute("""
            SELECT EXISTS(SELECT 1 FROM instruments WHERE asset_type='STOCK'),
                   EXISTS(SELECT 1 FROM instrument_mappings m JOIN instruments i ON i.id=m.instrument_id WHERE m.source='baostock' AND i.asset_type='STOCK'),
                   EXISTS(SELECT 1 FROM trading_calendar WHERE exchange='SH' AND is_open=1)
        """).fetchone()
    return {"financial": bool(stocks), "daily": bool(stocks and mappings and calendar)}


def missing_dependencies(path: Path, selected: Sequence[Dataset]) -> list[str]:
    missing = []
    with connection(path) as db:
        if (
            "instruments" not in selected
            and set(selected)
            & {
                "instrument_status",
                "industries",
            }
            and not db.execute(
                "SELECT 1 FROM instruments WHERE asset_type = 'STOCK' LIMIT 1"
            ).fetchone()
        ):
            missing.append("证券资料")
        if "instrument_status" in selected and "trading_calendar" not in selected:
            today = int(datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d"))
            if not db.execute(
                "SELECT 1 FROM trading_calendar WHERE exchange = 'SH' AND trade_date = ?",
                (today,),
            ).fetchone():
                missing.append("交易日历")
    return missing


def references(
    path: Path, selected: Sequence[Dataset]
) -> tuple[list[tuple[str, str]], list[tuple[str, str, str, str, str, str]]]:
    calendar, basics = [], []
    with connection(path) as db:
        if "instrument_status" in selected and "trading_calendar" not in selected:
            calendar = [
                (date.fromisoformat(str(day)).isoformat(), str(flag))
                for day, flag in db.execute(
                    "SELECT trade_date, is_open FROM trading_calendar WHERE exchange = 'SH' ORDER BY trade_date"
                )
            ]
        if "instruments" not in selected and set(selected) & {
            "instrument_status",
            "industries",
        }:
            basics = [
                (
                    f"{ex.lower()}.{code}",
                    name,
                    str(ipo),
                    str(out or ""),
                    "1",
                    str(listed),
                )
                for ex, code, name, ipo, out, listed in db.execute(
                    "SELECT exchange, code, name, list_date, delist_date, status = 'LISTED' FROM instruments WHERE asset_type = 'STOCK'"
                )
            ]
    return calendar, basics


def latest(db: sqlite3.Connection) -> MetadataSummary | None:
    cursor = db.execute("""
        SELECT dataset, record_count, version, effective_date, last_sync_at FROM metadata_versions
        WHERE source = 'baostock' AND (dataset, version) IN (
            SELECT dataset, MAX(version) FROM metadata_versions
            WHERE source = 'baostock' GROUP BY dataset
        )
    """)
    cursor.row_factory = sqlite3.Row
    rows = cursor.fetchall()
    if not rows:
        return None
    full_sync = db.execute(
        """
        SELECT MAX(stamp) FROM (
            SELECT MAX(last_sync_at) AS stamp FROM metadata_versions
            WHERE source = 'baostock'
            GROUP BY version HAVING COUNT(*) = ?
        )
        """,
        (len(ALL),),
    ).fetchone()[0]
    return {
        "version": max(row["version"] for row in rows),
        "trade_date": next(
            (
                row["effective_date"]
                for row in rows
                if row["dataset"] == "instrument_status"
            ),
            None,
        ),
        "synced_at": max(row["last_sync_at"] for row in rows),
        "full_sync_at": full_sync,
        "counts": {row["dataset"]: row["record_count"] for row in rows},
    }


def current(path: Path) -> MetadataSummary | None:
    with connection(path) as db:
        return latest(db)


def publish(
    path: Path,
    snapshot: Snapshot,
    *,
    before_commit: Callable[[], None] | None = None,
    run_id: str | None = None,
    selected: Sequence[Dataset] = ALL,
) -> None:
    counts = {k: v for k, v in snapshot.counts().items() if k in selected}
    now = time_ns() // 1_000_000
    with connection(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        old = latest(db)
        if old:
            if (
                "instrument_status" in selected
                and old["trade_date"]
                and snapshot.effective_date < old["trade_date"]
            ):
                raise ValueError("Refusing to publish an older trading day")
            for key, prior in old["counts"].items():
                if key in counts and counts[key] < prior * 0.9:
                    raise ValueError(
                        f"Abnormal drop in {key}: {prior} to {counts[key]}"
                    )
        version = old["version"] + 1 if old else 1
        db.execute(
            """
            INSERT INTO data_sources(code, name, last_success_at)
            VALUES ('baostock', 'BaoStock', ?)
            ON CONFLICT (code) DO UPDATE SET
                last_success_at = excluded.last_success_at,
                last_error = NULL
            """,
            (now,),
        )
        db.execute(
            "INSERT OR IGNORE INTO data_sources(code, name) VALUES ('tencent', '腾讯财经')"
        )
        db.executemany(
            """
            INSERT INTO trading_calendar
                (exchange, trade_date, is_open, prev_trade_date, next_trade_date)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (exchange, trade_date) DO UPDATE SET
                is_open = excluded.is_open, prev_trade_date = excluded.prev_trade_date,
                next_trade_date = excluded.next_trade_date
            """,
            snapshot.calendar if "trading_calendar" in selected else [],
        )
        if "instruments" in selected:
            db.executemany(
                """
                INSERT INTO instruments
                    (symbol, code, exchange, name, industry, list_date, delist_date, status, board, asset_type, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'STOCK', ?)
                ON CONFLICT (symbol) DO UPDATE SET
                    name = excluded.name,
                    industry = COALESCE(excluded.industry, instruments.industry),
                    list_date = excluded.list_date, delist_date = excluded.delist_date,
                    board = excluded.board, status = excluded.status, updated_at = excluded.updated_at
                """,
                ((*values, now) for values in snapshot.instruments.values()),
            )
        ids = {
            f"{ex.lower()}.{code}": pk
            for pk, ex, code in db.execute(
                "SELECT id, exchange, code FROM instruments WHERE asset_type = 'STOCK'"
            )
        }
        if "instruments" in selected:
            db.executemany(
                """
                INSERT INTO instrument_mappings (instrument_id, source, source_symbol)
                VALUES (?, ?, ?)
                ON CONFLICT (instrument_id, source) DO UPDATE SET
                    source_symbol = excluded.source_symbol
                """,
                (
                    (ids[key], source, symbol)
                    for key in snapshot.instruments
                    for source, symbol in (
                        ("baostock", key),
                        ("tencent", key.replace(".", "")),
                    )
                ),
            )
        elif "industries" in selected:
            db.executemany(
                "UPDATE instruments SET industry = ?, updated_at = ? WHERE id = ?",
                (
                    (row.industry, now, ids[key])
                    for key, row in snapshot.instruments.items()
                    if row.industry
                ),
            )
        if "instrument_status" in selected:
            existing = dict(
                db.execute(
                    "SELECT instrument_id,is_trading FROM instrument_status WHERE trade_date=?",
                    (snapshot.effective_date,),
                )
            )
            if any(
                existing.get(ids[key]) != value
                for key, value in snapshot.trading.items()
            ):
                changed(db, "status", snapshot.effective_date, snapshot.effective_date)
        db.executemany(
            """
            INSERT INTO instrument_status(instrument_id, trade_date, is_trading)
            VALUES (?, ?, ?)
            ON CONFLICT (instrument_id, trade_date)
            DO UPDATE SET is_trading = excluded.is_trading
            """,
            (
                (ids[key], snapshot.effective_date, value)
                for key, value in snapshot.trading.items()
                if "instrument_status" in selected
            ),
        )
        db.executemany(
            """
            INSERT INTO metadata_versions
                (dataset, source, version, record_count, effective_date, last_sync_at, run_id)
            VALUES (?, 'baostock', ?, ?, ?, ?, ?)
            """,
            (
                (key, version, count, snapshot.effective_date, now, run_id)
                for key, count in counts.items()
            ),
        )

        if before_commit is not None:
            before_commit()


def list_instruments(
    path: Path, limit: int, offset: int, include_delisted: bool
) -> list[dict[str, object]]:
    with connection(path) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """
            SELECT i.id, i.symbol, i.name, i.industry, i.list_date, i.delist_date,
                   i.status, s.trade_date, s.is_trading
            FROM instruments AS i
            LEFT JOIN instrument_status AS s ON s.instrument_id = i.id
                AND s.trade_date = (SELECT effective_date FROM metadata_versions
                    WHERE source = 'baostock' AND dataset = 'instrument_status'
                    ORDER BY version DESC LIMIT 1)
            WHERE i.asset_type = 'STOCK' AND (? OR i.status = 'LISTED')
            ORDER BY i.symbol LIMIT ? OFFSET ?
            """,
            (include_delisted, limit, offset),
        )
        return [dict(row) for row in rows]
