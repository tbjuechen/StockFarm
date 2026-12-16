"""Initialize local daily tables from a validated, private SFK extraction."""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from stockfarm.storage.backends.sqlite import (
    CHANGE_TABLES,
    TABLES,
    initialize_databases,
)

DAILY_TABLES = TABLES["daily"] - CHANGE_TABLES


def copy_rows(db, target, source, table, *, replace=False):
    # All names come from the local schema. Never interpolate archive values.
    columns = [row[1] for row in db.execute(f"PRAGMA {target}.table_info({table})")]
    fields = [f's."{name}"' for name in columns]
    join = ""
    if "instrument_id" in columns:
        fields[columns.index("instrument_id")] = "ids.local_id"
        # A missing mapping must fail the NOT NULL constraint, never drop a bar.
        join = "LEFT JOIN temp.ids ON ids.source_id=s.instrument_id"
    action = "INSERT OR REPLACE" if replace else "INSERT"
    db.execute(
        f"{action} INTO {target}.{table} SELECT {','.join(fields)} FROM {source}.{table} s {join}"
    )


def load_tables(db, replace):
    if not replace and any(
        db.execute(f"SELECT 1 FROM main.{name} LIMIT 1").fetchone()
        for name in DAILY_TABLES
    ):
        raise ValueError("已有日线数据，确认全量覆盖请使用 --replace")
    newer = db.execute("""SELECT COALESCE((SELECT max(effective_date) FROM meta.metadata_versions),0)
        > COALESCE((SELECT max(effective_date) FROM catalog.metadata_versions),0)""").fetchone()[
        0
    ]
    columns = [
        row[1]
        for row in db.execute("PRAGMA meta.table_info(instruments)")
        if row[1] != "id"
    ]
    fields = ",".join(columns)
    conflict = (
        "DO NOTHING"
        if newer
        else "DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in columns)
    )
    db.execute(f"""INSERT INTO meta.instruments ({fields}) SELECT {fields} FROM catalog.instruments WHERE true
        ON CONFLICT(symbol) {conflict}""")
    db.execute(
        "CREATE TEMP TABLE ids(source_id INTEGER PRIMARY KEY, local_id INTEGER NOT NULL UNIQUE)"
    )
    db.execute("""INSERT INTO ids SELECT s.id, t.id FROM catalog.instruments s
        LEFT JOIN meta.instruments t USING(symbol)""")
    db.execute(
        "INSERT OR IGNORE INTO meta.data_sources SELECT * FROM catalog.data_sources"
    )
    copy_rows(db, "meta", "catalog", "instrument_mappings", replace=True)
    if newer:
        db.execute(
            "INSERT OR IGNORE INTO meta.trading_calendar SELECT * FROM catalog.trading_calendar"
        )
        db.execute(
            "DELETE FROM meta.instrument_status WHERE trade_date <= (SELECT max(trade_date) FROM catalog.instrument_status)"
        )
    else:
        for table in ("trading_calendar", "metadata_versions"):
            db.execute(f"DELETE FROM meta.{table}")
            copy_rows(db, "meta", "catalog", table)
        db.execute("DELETE FROM meta.instrument_status")
    db.execute("DELETE FROM meta.status_imports")
    copy_rows(db, "meta", "catalog", "status_imports")
    copy_rows(db, "meta", "catalog", "instrument_status")
    for table in sorted(DAILY_TABLES):
        db.execute(f"DELETE FROM main.{table}")
        copy_rows(db, "main", "quotes", table)


def initialize_market(
    extracted: Path, root: Path, *, replace=False, before_commit=None
):
    initialize_databases(root)
    with closing(sqlite3.connect(root / "daily.db", uri=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("ATTACH DATABASE ? AS meta", (str(root / "metadata.db"),))
        try:
            # Rollback journals give attached files a shared super-journal on crash.
            for schema in ("main", "meta"):
                if (
                    db.execute(f"PRAGMA {schema}.journal_mode=DELETE").fetchone()[0]
                    != "delete"
                ):
                    raise RuntimeError("请停服后再初始化")
                db.execute(f"PRAGMA {schema}.synchronous=FULL")
                db.execute(f"PRAGMA {schema}.cache_size=-131072")
            for schema, name in (("quotes", "daily.db"), ("catalog", "metadata.db")):
                uri = (extracted / name).resolve().as_uri() + "?immutable=1"
                db.execute(f"ATTACH DATABASE ? AS {schema}", (uri,))
            with db:
                db.execute("BEGIN EXCLUSIVE")
                load_tables(db, replace)
                for schema in ("main", "meta"):
                    db.execute(
                        f"UPDATE {schema}.input_state SET instance=lower(hex(randomblob(16)))"
                    )
                    db.execute(f"DELETE FROM {schema}.change_log")
                if before_commit:
                    before_commit()
        finally:
            original = sys.exc_info()[1]
            errors = []
            for schema in ("main", "meta"):
                try:
                    db.execute(f"PRAGMA {schema}.journal_mode=WAL")
                except sqlite3.Error as exc:
                    errors.append(exc)
            if errors and original is None:
                raise errors[0]
