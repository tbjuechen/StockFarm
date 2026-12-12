"""Publish a complete metadata snapshot in one SQLite transaction."""

import sqlite3
from time import time_ns

from stockfarm.services.metadata.snapshot import Snapshot
from stockfarm.storage.backends.sqlite import connection


def latest(db):
    rows = db.execute("""
        SELECT dataset, record_count, version, effective_date, last_sync_at
        FROM metadata_versions WHERE source='baostock'
        AND version=(SELECT MAX(version) FROM metadata_versions WHERE source='baostock')
    """).fetchall()
    if not rows:
        return None
    _, _, version, day, synced = rows[0]
    return {
        "version": version,
        "trade_date": day,
        "synced_at": synced,
        "counts": {row[0]: row[1] for row in rows},
    }


def current(path):
    with connection(path) as db:
        return latest(db)


def publish(path, snapshot: Snapshot, *, before_commit=None, run_id=None):
    counts = snapshot.counts()
    now = time_ns() // 1_000_000
    with connection(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        old = latest(db)
        if old:
            if snapshot.effective_date < old["trade_date"]:
                raise ValueError("Refusing to publish an older trading day")
            for key, prior in old["counts"].items():
                if counts[key] < prior * 0.9:
                    raise ValueError(
                        f"Abnormal drop in {key}: {prior} to {counts[key]}"
                    )
        version = old["version"] + 1 if old else 1
        db.execute(
            """INSERT INTO data_sources(code,name,last_success_at)
            VALUES ('baostock','BaoStock',?)
            ON CONFLICT(code) DO UPDATE SET last_success_at=excluded.last_success_at,
            last_error=NULL""",
            (now,),
        )
        db.execute(
            "INSERT OR IGNORE INTO data_sources(code,name) VALUES ('tencent','腾讯财经')"
        )
        db.executemany(
            """INSERT INTO trading_calendar VALUES (?,?,?,?,?)
            ON CONFLICT(exchange,trade_date) DO UPDATE SET
            is_open=excluded.is_open,prev_trade_date=excluded.prev_trade_date,
            next_trade_date=excluded.next_trade_date""",
            snapshot.calendar,
        )
        db.executemany(
            """INSERT INTO instruments
            (symbol,code,exchange,name,industry,list_date,delist_date,status,asset_type,updated_at)
            VALUES (?,?,?,?,?,?,?,?,'STOCK',?)
            ON CONFLICT(symbol) DO UPDATE SET name=excluded.name,
            industry=COALESCE(excluded.industry,instruments.industry),
            list_date=excluded.list_date,delist_date=excluded.delist_date,
            status=excluded.status,updated_at=excluded.updated_at""",
            ((*values, now) for values in snapshot.instruments.values()),
        )
        ids = {
            f"{ex.lower()}.{code}": pk
            for pk, ex, code in db.execute(
                "SELECT id,exchange,code FROM instruments WHERE asset_type='STOCK'"
            )
        }
        db.executemany(
            """INSERT INTO instrument_mappings VALUES (?,?,?)
            ON CONFLICT(instrument_id,source) DO UPDATE SET source_symbol=excluded.source_symbol""",
            (
                (ids[key], source, symbol)
                for key in snapshot.instruments
                for source, symbol in (
                    ("baostock", key),
                    ("tencent", key.replace(".", "")),
                )
            ),
        )
        db.executemany(
            """INSERT INTO instrument_status(instrument_id,trade_date,is_trading)
            VALUES (?,?,?) ON CONFLICT(instrument_id,trade_date)
            DO UPDATE SET is_trading=excluded.is_trading""",
            (
                (ids[key], snapshot.effective_date, value)
                for key, value in snapshot.trading.items()
            ),
        )
        db.executemany(
            """INSERT INTO metadata_versions
            (dataset,source,version,record_count,effective_date,last_sync_at,run_id)
            VALUES (?,'baostock',?,?,?,?,?)""",
            (
                (key, version, count, snapshot.effective_date, now, run_id)
                for key, count in counts.items()
            ),
        )

        if before_commit is not None:
            before_commit()


def list_instruments(path, limit, offset, include_delisted):
    with connection(path) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """
            SELECT i.id, i.symbol, i.name, i.industry, i.list_date, i.delist_date,
                   i.status, s.trade_date, s.is_trading
            FROM instruments i LEFT JOIN instrument_status s ON s.instrument_id=i.id
                AND s.trade_date=(SELECT effective_date FROM metadata_versions
                    WHERE source='baostock' AND dataset='instrument_status'
                    ORDER BY version DESC LIMIT 1)
            WHERE i.asset_type='STOCK' AND (? OR i.status='LISTED')
            ORDER BY i.symbol LIMIT ? OFFSET ?
        """,
            (include_delisted, limit, offset),
        )
        return [dict(row) for row in rows]
