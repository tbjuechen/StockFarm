"""Isolated factor calculation. The supervisor grants a single final commit."""

import json
import sys

from stockfarm.services.factors.engine import BatchPanel, compute, preview, publish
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
        print('SF_EVENT {"kind":"commit"}', flush=True)
        if sys.stdin.readline().strip() != "COMMIT":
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
    except (ValueError, RuntimeError, KeyError, OSError) as exc:
        print(str(exc), flush=True)
        sys.exit(1)
