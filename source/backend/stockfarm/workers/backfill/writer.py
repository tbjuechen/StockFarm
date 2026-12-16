"""One transaction per batch. Only local StockFarm subprocess pipes carry batches."""

import io
import json
import os
import pickle
import sqlite3
import sys

from stockfarm.workers.pipe import write_all
from collections import Counter
from contextlib import closing
from pathlib import Path

from stockfarm.providers.tdx.archive import PriceRow
from stockfarm.services.backfill.daily import DailyBar, Quotes, Status
from stockfarm.services.backfill.factors import AdjustmentFactor, FactorSet
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.backends.sqlite.activity import counts
from stockfarm.storage.repositories import minutes
from stockfarm.storage.repositories.bars.archive import (
    Equity,
    configure_import,
    save_prices,
)
from stockfarm.storage.repositories.bars.daily import save_batch, save_day, store
from stockfarm.storage.repositories.bars.qlib import import_group
from stockfarm.storage.repositories.bars.stocks import Coverage

_TYPES = {
    (cls.__module__, cls.__name__): cls
    for cls in (
        PriceRow,
        Equity,
        DailyBar,
        Quotes,
        Status,
        AdjustmentFactor,
        FactorSet,
        Coverage,
        Counter,
    )
}


class BatchReader(pickle.Unpickler):
    def find_class(self, module, name):
        return _TYPES[module, name]


def submit(db, operation, *args, authorize, cache=None, **kwargs):
    """Block only the submitting worker, with at most one outstanding batch per run."""
    if os.getenv("STOCKFARM_WRITER_PIPE") != "1":
        return apply(db, operation, args, kwargs, authorize, cache)
    data = pickle.dumps((operation, args, kwargs), protocol=5)
    print("SF_EVENT", json.dumps({"kind": "write", "size": len(data)}), flush=True)
    write_all(sys.stdout.buffer, data)
    reply = json.loads(sys.stdin.readline())
    if "error" in reply:
        if reply.get("integrity"):
            raise sqlite3.IntegrityError(reply["error"])
        raise RuntimeError(reply["error"])
    return reply["result"]


def apply(db, operation, args, kwargs, authorize, cache):
    if operation == "tdx":
        return save_prices(db, *args, authorize)
    if operation == "qlib":
        return import_group(db, cache, *args, authorize)
    if operation == "day":
        return save_day(db, *args, authorize, **kwargs)
    if operation == "stocks":
        return save_batch(db, *args, authorize, **kwargs)
    if operation == "coverage":
        coverage, run_id = args
        return coverage.finish(db, run_id, authorize)
    raise ValueError("未知写入批次")


def authorize():
    print("COMMIT?", flush=True)
    if sys.stdin.buffer.readline() != b"COMMIT\n":
        raise RuntimeError("未获批次提交许可")


def execute(db, root: Path, raw: bytes):
    operation, args, kwargs = BatchReader(io.BytesIO(raw)).load()
    if operation == "fill_minutes":
        return minutes.fill(root / "intraday.db", *args, authorize=authorize)
    if operation == "minutes":
        return minutes.save(root / "intraday.db", *args, authorize=authorize)
    if operation == "qlib":
        # The producer has already validated and published this cache version.
        uri = (root / "qlib" / "cache.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as cache:
            return apply(db, operation, args, kwargs, authorize, cache)
    return apply(db, operation, args, kwargs, authorize, None)


def main():
    root = data_directory()
    with store(root) as db:
        configure_import(db)
        db.execute("PRAGMA meta.cache_size=-65536")
        while header := sys.stdin.buffer.readline():
            raw = sys.stdin.buffer.read(int(header))
            if len(raw) != int(header):
                break
            reads, writes = counts()
            try:
                reply = {"result": execute(db, root, raw)}
            except (
                sqlite3.Error,
                RuntimeError,
                ValueError,
                ArithmeticError,
                pickle.UnpicklingError,
                EOFError,
                KeyError,
            ) as exc:
                db.rollback()
                reply = {
                    "error": str(exc),
                    "integrity": isinstance(exc, sqlite3.IntegrityError),
                }
            del raw
            r, w = counts()
            reply["sqlite"] = [r - reads, w - writes]
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
