"""SQLite connections and transactional, per-file schema upgrades."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .activity import MeasuredConnection

STORAGE = Path(__file__).resolve().parents[2]
ROOT = STORAGE.parents[3]
MIGRATIONS = STORAGE / "migrations"
VERSION = 20
CHANGE_TABLES = {"input_state", "change_log"}
FIRST_VERSION = {"backtests": 20, "financial": 9, "intraday": 11, "factors": 12}
TABLES = {
    "metadata": CHANGE_TABLES
    | {
        "instruments",
        "trading_calendar",
        "instrument_status",
        "status_imports",
        "data_sources",
        "instrument_mappings",
        "metadata_versions",
        "index_member_intervals",
        "industry_membership",
    },
    "daily": CHANGE_TABLES
    | {
        "bars_1d",
        "daily_imports",
        "daily_suspensions",
        "adjustment_factors",
        "qlib_daily",
        "qlib_imports",
    },
    "system": {
        "process_runs",
        "process_logs",
        "sync_tasks",
        "sync_checkpoints",
        "data_gaps",
        "sync_errors",
    },
    "user": {"watchlist_groups", "watchlist_items", "watchlist_snapshots"},
    "intraday": {"minute_quotes", "latest_quotes"},
    "financial": {"financial_reports", "financial_imports"},
    "factors": {
        "factor_library_settings",
        "factor_correlations",
        "diagnosis_results",
        "diagnosis_exposures",
        "security_slots",
        "factors",
        "factor_versions",
        "factor_dependencies",
        "factor_jobs",
        "factor_releases",
        "coverage_months",
        "release_months",
        "pending_delete",
    },
    "backtests": {
        "strategies",
        "backtest_runs",
        "backtest_series",
        "backtest_trades",
        "backtest_holdings",
    },
}


def data_directory(directory: str | Path | None = None) -> Path:
    """Resolve relative paths against the checkout, regardless of the caller's cwd."""
    selected = directory or os.getenv("STOCKFARM_DATA_DIR") or "data"
    return (ROOT / Path(selected).expanduser()).resolve()


@contextmanager
def connection(path: Path) -> Iterator[MeasuredConnection]:
    with closing(sqlite3.connect(path, timeout=5, factory=MeasuredConnection)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = NORMAL")
        yield db


def _apply(db: sqlite3.Connection, script: Path) -> None:
    # executescript() can implicitly commit the transaction holding our write lock.
    statement = ""
    for line in script.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError(f"Incomplete SQL in {script}")


def _initialize(path: Path) -> None:
    with connection(path) as db:
        if db.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
            raise RuntimeError(f"Cannot enable WAL for {path}")
        with db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= VERSION:
                raise RuntimeError(f"Unsupported schema version {version} in {path}")
            if (
                version == 0
                and db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
                ).fetchone()
            ):
                raise RuntimeError(
                    f"Refusing to overwrite unversioned database: {path}"
                )
            first = FIRST_VERSION.get(path.stem, 1)
            for target in range(max(version + 1, first), VERSION + 1):
                _apply(db, MIGRATIONS / f"{target:03d}" / f"{path.stem}.sql")
                db.execute(f"PRAGMA user_version = {target}")
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_schema WHERE type = 'table'"
                )
            }
            missing = TABLES[path.stem] - tables
            if VERSION < 19:
                missing -= {"index_member_intervals", "industry_membership"}
            if VERSION < 18:
                missing.discard("factor_library_settings")
            if VERSION < 17:
                missing.discard("factor_correlations")
            if VERSION < 16:
                missing -= {"diagnosis_results", "diagnosis_exposures"}
            if VERSION < 12:
                missing -= CHANGE_TABLES
            if missing:
                raise RuntimeError(f"Missing tables in {path}: {sorted(missing)}")


def initialize_databases(directory: str | Path | None = None) -> list[Path]:
    """Create or migrate each database. Completed files are safe to revisit."""
    root = data_directory(directory)
    root.mkdir(parents=True, exist_ok=True)
    paths = [
        root / f"{name}.db" for name in TABLES if FIRST_VERSION.get(name, 1) <= VERSION
    ]
    for path in paths:
        _initialize(path)
    return paths
