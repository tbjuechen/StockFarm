"""Time serial daily calculation batches with the actual supervisor and job log."""

import argparse
import asyncio
import os
import tempfile
from pathlib import Path
from time import perf_counter

import psutil

from benchmarks.pipeline import add, sample
from stockfarm.services.processes.manager import ProcessManager
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.processes import History
from stockfarm.workers.factors.scheduler import FactorWorker
from stockfarm.workers.metadata.scheduler import MetadataScheduler


async def measure(worker, count, phase):
    task = asyncio.create_task(worker.process_queue())
    peak = threads = 0
    start = perf_counter()
    while not task.done():
        pids = worker.active_pids()
        if pids:
            rss = total_threads = 0
            for pid in pids:
                try:
                    proc = psutil.Process(pid)
                    rss += proc.memory_info().rss
                    total_threads += proc.num_threads()
                except psutil.NoSuchProcess:
                    pass
            peak = max(peak, rss)
            threads = max(threads, total_threads)
        await asyncio.wait([task], timeout=0.03)
    await task
    duration = perf_counter() - start
    with reg.catalog(worker.root) as db:
        rows = list(db.execute("SELECT state,error FROM factor_jobs"))
        assert len(rows) == count * (1 if phase == "full" else 2)
        assert all(r[0] == "succeeded" for r in rows), [
            tuple(r) for r in rows if r[0] != "succeeded"
        ]
    print(
        count,
        phase,
        round(duration, 3),
        "s",
        round(peak / 1e6),
        "MB",
        f"{worker.pool_size}w/{threads}t",
        flush=True,
    )


async def benchmark(root, count, stocks, n):
    os.environ["STOCKFARM_DATA_DIR"] = str(root)
    days = sample(root, stocks, n)
    manager = ProcessManager(History(root / "system.db"))
    worker = FactorWorker(MetadataScheduler(manager))
    worker.auto = True
    try:
        with reg.catalog(root, True) as db:
            for i in range(count):
                expr = f"RANK(RET(adj_close,{20 - i % 20})) + {1 + i // 20}*RET(adj_close,5)"
                reg.register(db, f"score_{i}", "排名", expr, {})
        await measure(worker, count, "full")
        add(root, days[-1:], stocks)
        await measure(worker, count, "daily")
    finally:
        await worker.close_pool()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stocks", type=int, default=5500)
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--counts", type=int, nargs="+", default=[1, 10, 100])
    args = parser.parse_args()
    for size in args.counts:
        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(benchmark(Path(tmp), size, args.stocks, args.days))
