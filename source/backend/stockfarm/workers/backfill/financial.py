"""Bounded F10 network concurrency; one atomic publication per year and table."""

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import datetime

import httpx

from stockfarm.providers.eastmoney.f10 import Client, cached_page
from stockfarm.services.backfill.financial import plan
from stockfarm.storage.backends.sqlite import connection, data_directory
from stockfarm.storage.repositories.financial import universe
from stockfarm.workers.backfill.daily import authorize
from stockfarm.workers.backfill.financial_writer import clear
from stockfarm.workers.metadata.download import progress
from stockfarm.workers.metadata.scheduler import SHANGHAI


@contextmanager
def writer(root, symbols, fingerprint, run_id):
    with subprocess.Popen(
        [sys.executable, "-m", "stockfarm.workers.backfill.financial_writer"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as child:
        try:
            print(
                json.dumps([str(root), list(symbols), fingerprint, run_id]),
                file=child.stdin,
                flush=True,
            )
            print(
                "SF_EVENT",
                json.dumps({"kind": "financial_writer", "pid": child.pid}),
                flush=True,
            )
            yield child
            child.stdin.close()
            if child.wait():
                raise RuntimeError("财务写入进程异常退出")
        finally:
            if child.poll() is None:
                child.kill()


def dispatch(
    jobs,
    workers,
    pool,
    relay,
    client,
    cache,
    full,
    submit_batch,
    metrics,
    report,
    output,
):
    """One worker per annual report, with bounded read-ahead for the writer."""
    remaining = iter(jobs)
    downloads = set()
    writes = set()
    stopped = threading.Event()

    def download(year, table):
        if full:
            clear(cache, year, table)
        label = f"{year} · {table}"
        page = size = 1
        while page <= size:
            if stopped.is_set():
                return
            data = cached_page(client, cache, table, year, page)
            if page == 1:
                size = max(1, data["pages"])
            del data
            with output:
                metrics["pages"] += 1
                metrics["cursor"] = label
                if page == size:
                    report(f"{label} · 下载完成，等待写入")
                elif metrics["pages"] % 5 == 0:
                    report(f"{label} · 已读 {page}/{size} 页")
            page += 1
        return year, table, size

    try:
        while True:
            # Keep at most one extra worker-sized wave queued for the single writer.
            while len(downloads) < workers and len(writes) <= workers:
                job = next(remaining, None)
                if job is None:
                    break
                downloads.add(pool.submit(download, *job))
            if not downloads and not writes:
                return
            finished, _ = wait(downloads | writes, return_when=FIRST_COMPLETED)
            for task in finished & writes:
                writes.remove(task)
                task.result()
            for task in finished & downloads:
                downloads.remove(task)
                writes.add(relay.submit(submit_batch, *task.result()))
    finally:
        stopped.set()
        for task in downloads | writes:
            task.cancel()


def sync(root, start, end, full, qps, workers, run_id):
    from stockfarm.services.backfill.options import FinancialBackfill

    FinancialBackfill(start=start, end=end, qps=qps, workers=workers)
    symbols, fingerprint = universe(root)
    cache = root / "f10" / "pages"
    cache.mkdir(parents=True, exist_ok=True)
    current = datetime.now(SHANGHAI).year
    with (
        connection(root / "financial.db") as db,
        httpx.Client(timeout=40) as http,
        ThreadPoolExecutor(workers) as pool,
    ):
        client = Client(http, qps)
        jobs = plan(db, start, end, current, fingerprint, full)
        metrics = {
            "rows": 0,
            "pages": 0,
            "records": 0,
            "committed": 0,
            "total": len(jobs),
        }

        output = threading.RLock()

        def report(message):
            with output:
                metrics["requests"] = client.requests
                progress(1, message, transfer=metrics)

        report(f"待处理 {len(jobs)} 个年度报表批次")
        if jobs:
            with (
                writer(root, symbols, fingerprint, run_id) as child,
                ThreadPoolExecutor(1) as relay,
            ):

                def submit_batch(year, table, size):
                    print(json.dumps([year, table, size]), file=child.stdin, flush=True)
                    if child.stdout.readline() != "commit\n":
                        raise RuntimeError(f"{year} {table} 财务写入失败")
                    with output:
                        authorize()
                    print("COMMIT", file=child.stdin, flush=True)
                    receipt = child.stdout.readline()
                    if not receipt:
                        raise RuntimeError(f"{year} {table} 财务写进程未返回提交回执")
                    count, matched, changed = json.loads(receipt)
                    with output:
                        metrics["rows"] += 1
                        metrics["records"] += matched
                        metrics["committed"] += changed
                    report(
                        f"{year} · {table} · 匹配 {matched:,} 条，新写 {changed:,} 条"
                        if count
                        else f"{year} · {table} · 来源无记录"
                    )

                dispatch(
                    jobs,
                    workers,
                    pool,
                    relay,
                    client,
                    cache,
                    full,
                    submit_batch,
                    metrics,
                    report,
                    output,
                )
        progress(2, f"财务回补完成 · 新写 {metrics['committed']:,} 条")


if __name__ == "__main__":
    start, end, mode, qps, workers = sys.argv[1:]
    sync(
        data_directory(),
        int(start),
        int(end),
        mode == "full",
        float(qps),
        int(workers),
        os.environ["STOCKFARM_RUN_ID"],
    )
