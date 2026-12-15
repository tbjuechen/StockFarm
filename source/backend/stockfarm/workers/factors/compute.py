"""Isolated factor calculation. The supervisor grants a single final commit."""

import json
import sqlite3
import sys

from stockfarm.services.factors.engine import (
    BatchPanel,
    RetryableFactorError,
    compute,
    cursor_matches,
    preview,
    publish,
)
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories import factors as reg


def progress(done, total, month):
    print(
        "SF_EVENT",
        json.dumps(
            {
                "kind": "progress",
                "step": 1,
                "message": f"{month} · 已校验 {done}/{total} 个月",
            }
        ),
        flush=True,
    )


def main():
    root = data_directory()
    if sys.argv[1] == "preview":
        print(json.dumps(preview(root, **json.load(sys.stdin)), allow_nan=False))
        return
    batch = BatchPanel()
    for line in sys.stdin:
        run = line.strip()
        with reg.catalog(root) as db:
            job = reg.one(
                db,
                "SELECT id FROM factor_jobs WHERE run_id=? AND state='running'",
                (run,),
            )
        result = compute(root, job["id"], progress, batch)
        if not cursor_matches(root, result[1]):
            raise RetryableFactorError("STALE_INPUT", "行情已变化，等待重算")
        print('SF_EVENT {"kind":"commit"}', flush=True)
        decision = sys.stdin.readline().strip()
        if decision == "RETRY":
            raise RetryableFactorError("STALE_INPUT", "行情正在更新，等待重算")
        if decision != "COMMIT":
            raise RuntimeError("未获发布许可")
        with reg.catalog(root, True) as db:
            db.execute(
                "UPDATE factor_jobs SET state='committing' WHERE run_id=? AND state='running'",
                (run,),
            )
        publish(root, result)
        del result
        print("SF_EVENT", json.dumps({"kind": "published", "run_id": run}), flush=True)


if __name__ == "__main__":
    try:
        main()
    except (
        RetryableFactorError,
        ValueError,
        RuntimeError,
        KeyError,
        OSError,
        sqlite3.Error,
    ) as exc:
        if len(sys.argv) > 1 and sys.argv[1] == "preview":
            print(str(exc), flush=True)
        else:
            code = (
                exc.code
                if isinstance(exc, RetryableFactorError)
                else "SQLITE_LOCKED"
                if isinstance(exc, sqlite3.OperationalError)
                else "ERROR"
            )
            print(
                "SF_EVENT",
                json.dumps({"kind": "error", "code": code, "message": str(exc)}),
                flush=True,
            )
        sys.exit(1)
