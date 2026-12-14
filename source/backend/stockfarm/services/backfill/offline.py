"""Read a completed BaoStock Parquet download into a new StockFarm directory."""

import hashlib
import json
from datetime import date
from pathlib import Path
from time import time_ns

from stockfarm.providers.baostock.daily import COLUMNS, FACTOR_FIELDS
from stockfarm.services.backfill.daily import normalize
from stockfarm.services.backfill.factors import normalize_factors
from stockfarm.services.metadata import snapshot
from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories.bars.daily import (
    Checkpoint,
    store,
    universe,
    write_checkpoints,
    write_factors,
    write_quotes,
)
from stockfarm.storage.repositories.instruments.metadata import publish

BATCH_DAYS = 25


def rows(path: Path, fields: list[str]) -> list[tuple[str, ...]]:
    import pyarrow.parquet as pq

    with pq.ParquetFile(path) as source:
        table = source.read(columns=fields, use_threads=False)
    return list(
        zip(
            *(
                [value.strip() if value else "" for value in table[name].to_pylist()]
                for name in fields
            ),
            strict=True,
        )
    )


def metadata(root: Path, end: str) -> snapshot.Snapshot:
    def read(name, columns):
        return rows(root / "metadata" / f"{name}.parquet", columns.split())

    return snapshot.normalize(
        read("trade_dates", "calendar_date is_trading_day"),
        read("stock_basic", "code code_name ipoDate outDate type status"),
        end,
        read("all_stock", "code tradeStatus"),
        read("stock_industry", "code industry"),
    )


def inventory(root: Path, info: dict, data: snapshot.Snapshot):
    start, end = snapshot.day_number(info["start"]), snapshot.day_number(info["end"])
    days = [
        c.trade_date
        for c in data.calendar
        if c.exchange == "SH" and c.is_open and start <= c.trade_date <= end
    ]
    if (
        not days
        or days[0] != start
        or days[-1] != end
        or info["state"] not in ("complete", "review")
        or not len(days) == info["complete_days"] == info["total_days"]
    ):
        raise ValueError("下载进度与交易日历不一致")
    result = []
    for day in days:
        iso = date.fromisoformat(str(day)).isoformat()
        part = Path(iso[:4]) / iso
        marker = json.loads((root / "checks" / part.with_suffix(".json")).read_bytes())
        if marker["date"] != iso or marker["unknown"] or marker["invalid_factors"]:
            raise ValueError(f"{iso} 证券或因子异常")
        files = [
            root / name / part.with_suffix(".parquet") for name in ("daily", "factors")
        ]
        for path in files:
            if not path.is_file():
                raise FileNotFoundError(path)
        result.append((day, marker, *files))
    for key, total in (("rows", "daily_rows"), ("events", "factor_rows")):
        if sum(item[1][key] for item in result) != info[total]:
            raise ValueError(f"{total} 总数不一致")
    return result


def unpack_day(item, stocks, ids):
    day, marker, daily, factors = item
    quotes = rows(daily, COLUMNS)
    events = rows(factors, FACTOR_FIELDS.split())
    if len(quotes) != marker["rows"] or len(events) != marker["events"]:
        raise ValueError(f"{day} 行数不一致")
    missing = set(marker["missing"])
    if missing:
        expected = {
            s.source_symbol
            for s in stocks
            if s.list_date <= day and (not s.delist_date or day < s.delist_date)
        }
        if missing != expected - {row[1] for row in quotes}:
            raise ValueError(f"{day} 缺失清单不一致")
        stocks = [s for s in stocks if s.source_symbol not in missing]
    return normalize(day, quotes, stocks), normalize_factors(events, ids, day, day)


def convert(root: Path, target: Path):
    """Resume only the same immutable input. Never merge with a live installation."""
    if target.exists():
        raise FileExistsError(target)
    progress = (root / "progress.json").read_bytes()
    info = json.loads(progress)
    data = metadata(root, info["end"])
    items = inventory(root, info, data)
    digest = hashlib.sha256(progress)
    for path in sorted((root / "metadata").glob("*.parquet")):
        digest.update(path.read_bytes())
    for _, marker, daily, factors in items:
        digest.update(json.dumps(marker, sort_keys=True).encode())
        for path in (daily, factors):
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    run = digest.hexdigest()
    work = target.with_name(target.name + ".partial")
    identity = work / "source.sha256"
    if work.exists():
        if identity.read_text() != run:
            raise ValueError("未完成目录与本次来源不一致")
    else:
        work.mkdir(parents=True)
        identity.write_text(run)
    initialize_databases(work)
    with store(work) as db:
        if not db.execute("SELECT 1 FROM meta.metadata_versions LIMIT 1").fetchone():
            publish(work / "metadata.db", data, run_id=run)
        stocks = universe(db)
        ids = {s.source_symbol: s.instrument_id for s in stocks}
        done = {
            r[0]
            for r in db.execute(
                """SELECT trade_date FROM daily_imports
            JOIN meta.status_imports USING(trade_date,run_id) WHERE run_id=?""",
                (run,),
            )
        }
        for schema in ("main", "meta"):
            db.execute(f"PRAGMA {schema}.cache_size=-131072")
        for offset in range(0, len(items), BATCH_DAYS):
            batch = items[offset : offset + BATCH_DAYS]
            with db:
                db.execute("BEGIN IMMEDIATE")
                for item in batch:
                    day, marker, *_ = item
                    if day in done:
                        continue
                    (bars, statuses), factors = unpack_day(item, stocks, ids)
                    stamp = time_ns() // 1_000_000
                    db.execute("DELETE FROM adjustment_factors WHERE ex_date=?", (day,))
                    write_factors(db, factors, stamp)
                    write_quotes(db, bars, statuses, stamp)
                    if not marker["missing"]:
                        entry = Checkpoint(day, len(bars), len(statuses) - len(bars))
                        write_checkpoints(db, [entry], run, stamp)
                    else:
                        print(f"{day} 待回补 {marker['missing']}", flush=True)
            index = offset + len(batch)
            if index % 100 == 0 or index == len(items):
                print(f"{index}/{len(items)} {batch[-1][0]}", flush=True)
    work.rename(target)
