"""Measure the actual SQLite -> adjusted return rank -> published release pipeline."""

import argparse
import tempfile
from datetime import date, timedelta
from pathlib import Path
from time import perf_counter

import psutil

from stockfarm.services.factors.engine import compute, publish
from stockfarm.services.factors.results import values
from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories import factors as registry
from stockfarm.storage.repositories.bars.daily import (
    Checkpoint,
    store,
    write_checkpoints,
)


def sample(root, count, n):
    initialize_databases(root)
    end = date(2026, 12, 29)
    days = []
    d = end
    while len(days) <= n:
        if d.weekday() < 5:
            days.append(int(d.strftime("%Y%m%d")))
        d -= timedelta(days=1)
    days.reverse()
    with store(root) as db, db:
        db.executemany(
            """INSERT INTO meta.instruments(id,symbol,code,exchange,name,asset_type,list_date,status,updated_at)
             VALUES(?,?,?,'SH','合成','STOCK',?,'LISTED',1)""",
            (
                (i, f"{599999 + i}.SH", str(599999 + i), days[0])
                for i in range(1, count + 1)
            ),
        )
        while d < end:
            d += timedelta(days=1)
            db.execute(
                "INSERT INTO meta.trading_calendar(exchange,trade_date,is_open) VALUES('SH',?,?)",
                (int(d.strftime("%Y%m%d")), d.weekday() < 5),
            )
        db.execute(
            """INSERT INTO adjustment_factors SELECT id,?,1,1.1,1.1,1 FROM meta.instruments WHERE id%5=0""",
            (days[len(days) // 2],),
        )
    add(root, days[:-1], count)
    return days


def add(root, days, count):
    with store(root) as db, db:
        db.execute("PRAGMA cache_size=-131072")
        db.execute("CREATE TEMP TABLE dates(d INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO dates VALUES(?)", ((d,) for d in days))
        db.execute("""INSERT INTO bars_1d(instrument_id,trade_date,open,high,low,close,volume,amount,
            is_final,source,available_at,updated_at,adjust_flag,factors_checked)
            SELECT id,d,100000,200000,90000,100000+(id*d)%90000,1000+(id*d)%100000,10000000,1,'baostock',1,1,3,1
            FROM meta.instruments CROSS JOIN dates""")
        write_checkpoints(db, [Checkpoint(d, count, 0) for d in days], "synthetic", 1)


def run(root, job):
    with registry.catalog(root, True) as db:
        db.execute(
            "UPDATE factor_jobs SET run_id=?,state='running' WHERE id=?",
            (registry.uid(), job),
        )
    start = perf_counter()
    plan = compute(root, job)
    publish(root, plan)
    print(
        "published",
        len(plan[3]),
        "months",
        round(perf_counter() - start, 3),
        "s",
        psutil.Process().num_threads(),
        "threads",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stocks", type=int, default=5500)
    parser.add_argument("--days", type=int, default=5000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        start = perf_counter()
        days = sample(root, args.stocks, args.days)
        print("seed", perf_counter() - start, flush=True)
        with registry.catalog(root, True) as db:
            info = registry.register(db, "score", "排名", "RANK(RET(adj_close,20))", {})
        run(root, info["job_id"])
        add(root, days[-1:], args.stocks)
        with registry.catalog(root, True) as db:
            job = registry.enqueue(db, info["version_id"])
        run(root, job)
        for params in ({}, {"symbol": "600000.SH"}):
            timings = []
            for _ in range(21):
                start = perf_counter()
                result = values(root, "score", **params)
                timings.append((perf_counter() - start) * 1000)
                assert result["total"] == (len(days) if params else args.stocks)
            print(
                params, "first ms", timings[0], "warm p95 ms", sorted(timings[1:])[18]
            )
        print(
            "result MB", sum(p.stat().st_size for p in root.glob("factors*/*.db")) / 1e6
        )


if __name__ == "__main__":
    main()
