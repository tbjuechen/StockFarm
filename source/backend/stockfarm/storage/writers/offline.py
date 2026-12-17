"""Initialize local daily tables from a validated, private SFK extraction."""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from stockfarm.services.metadata.selection import ALL
from stockfarm.storage.backends.sqlite import (
    CHANGE_TABLES,
    TABLES,
    initialize_databases,
)

DAILY_TABLES = TABLES["daily"] - CHANGE_TABLES


def copy_rows(db, target, source, table, *, replace=False, ignore=False):
    # All names come from the local schema. Never interpolate archive values.
    columns = [row[1] for row in db.execute(f"PRAGMA {target}.table_info({table})")]
    fields = [f's."{name}"' for name in columns]
    join = ""
    if "instrument_id" in columns:
        fields[columns.index("instrument_id")] = "ids.local_id"
        # A missing mapping must fail the NOT NULL constraint, never drop a bar.
        join = "LEFT JOIN temp.ids ON ids.source_id=s.instrument_id"
    action = "INSERT OR REPLACE" if replace else "INSERT"
    conflict = " WHERE true ON CONFLICT DO NOTHING" if ignore else ""
    db.execute(
        f"{action} INTO {target}.{table} SELECT {','.join(fields)} FROM {source}.{table} s {join}{conflict}"
    )


def latest_versions(db, schema):
    versions = {}
    for dataset in ALL:
        row = db.execute(
            f"""SELECT version, record_count, effective_date, last_sync_at, checksum, run_id
                FROM {schema}.metadata_versions
                WHERE dataset=? AND source='baostock' ORDER BY version DESC LIMIT 1""",
            (dataset,),
        ).fetchone()
        if row is not None:
            versions[(dataset, "baostock")] = row
    return versions


def merge_versions(db, local, incoming, preserved):
    # Separate version namespaces prevent unrelated partial syncs from becoming
    # an apparent full sync. Repeated imports do not append identical versions.
    offset = max((values[0] for values in local.values()), default=0)
    for key, values in incoming.items():
        if key[0] in preserved or local.get(key, ())[1:] == values[1:]:
            continue
        db.execute(
            """INSERT INTO meta.metadata_versions
                (dataset,source,version,record_count,effective_date,last_sync_at,checksum,run_id)
                SELECT dataset,source,version+?,record_count,effective_date,last_sync_at,checksum,run_id
                FROM catalog.metadata_versions WHERE dataset=? AND source=?""",
            (offset, *key),
        )


def load_tables(db, replace):
    if not replace and any(
        db.execute(f"SELECT 1 FROM main.{name} LIMIT 1").fetchone()
        for name in DAILY_TABLES
    ):
        raise ValueError("已有日线数据，确认全量覆盖请使用 --replace")
    local = latest_versions(db, "meta")
    incoming = latest_versions(db, "catalog")
    preserved = {
        dataset
        for (dataset, source), values in local.items()
        if source == "baostock"
        and values[2] > incoming.get((dataset, source), (0, 0, 0))[2]
    }
    columns = [
        row[1]
        for row in db.execute("PRAGMA meta.table_info(instruments)")
        if row[1] != "id"
    ]
    fields = ",".join(columns)
    updates = [
        f"{column}=excluded.{column}"
        for column in columns
        if column != "updated_at"
        and ("industries" if column == "industry" else "instruments") not in preserved
    ]
    if updates:
        updates.append("updated_at=max(instruments.updated_at,excluded.updated_at)")
    conflict = "DO UPDATE SET " + ",".join(updates) if updates else "DO NOTHING"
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
    copy_rows(
        db,
        "meta",
        "catalog",
        "instrument_mappings",
        replace="instruments" not in preserved,
        ignore="instruments" in preserved,
    )
    if "trading_calendar" in preserved:
        db.execute(
            "INSERT OR IGNORE INTO meta.trading_calendar SELECT * FROM catalog.trading_calendar"
        )
    else:
        db.execute("DELETE FROM meta.trading_calendar")
        copy_rows(db, "meta", "catalog", "trading_calendar")
    if "instrument_status" in preserved:
        db.execute(
            "DELETE FROM meta.instrument_status WHERE trade_date <= (SELECT max(trade_date) FROM catalog.instrument_status)"
        )
    else:
        db.execute("DELETE FROM meta.instrument_status")
    merge_versions(db, local, incoming, preserved)
    db.execute("DELETE FROM meta.status_imports")
    copy_rows(db, "meta", "catalog", "status_imports")
    copy_rows(db, "meta", "catalog", "instrument_status")
    for extra in ("index_member_intervals", "industry_membership"):
        if (
            not db.execute(f"SELECT 1 FROM meta.{extra} LIMIT 1").fetchone()
            and db.execute(f"SELECT 1 FROM catalog.{extra} LIMIT 1").fetchone()
        ):
            copy_rows(db, "meta", "catalog", extra, ignore=True)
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
