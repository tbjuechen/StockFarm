"""Task-local F10 writer. Only batch descriptors cross the pipe."""

import json
import sqlite3
import sys
import zlib
from pathlib import Path

from stockfarm.providers.eastmoney.f10 import page_file
from stockfarm.services.backfill.financial import normalize
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.financial import publish


def clear(cache, year, table):
    for suffix in ("z", "tmp"):
        for path in cache.glob(f"{year}-{table}-*.{suffix}"):
            path.unlink(missing_ok=True)


def authorize():
    print("commit", flush=True)
    if sys.stdin.readline() != "COMMIT\n":
        raise RuntimeError("财务批次未获提交许可")


def write_batch(db, cache, symbols, fingerprint, run_id, year, table, size):
    try:
        pages = [
            json.loads(zlib.decompress(page_file(cache, table, year, i).read_bytes()))
            for i in range(1, size + 1)
        ]
        count, rows = normalize(year, table, pages, symbols)
        changed = publish(db, year, table, fingerprint, count, rows, run_id, authorize)
    except (KeyError, TypeError, ValueError, zlib.error, sqlite3.IntegrityError):
        clear(cache, year, table)
        raise
    clear(cache, year, table)
    return count, len(rows), changed


def main():
    root, symbols, fingerprint, run_id = json.loads(input())
    root = Path(root)
    symbols = set(symbols)
    with connection(root / "financial.db") as db:
        while line := sys.stdin.readline():
            result = write_batch(
                db,
                root / "f10" / "pages",
                symbols,
                fingerprint,
                run_id,
                *json.loads(line),
            )
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
