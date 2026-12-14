"""Bounded F10 network concurrency; one atomic publication per year and table."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import httpx

from stockfarm.providers.eastmoney.f10 import Client, cached_page
from stockfarm.services.backfill.financial import normalize, plan
from stockfarm.storage.backends.sqlite import connection, data_directory
from stockfarm.storage.repositories.financial import publish, universe
from stockfarm.workers.backfill.daily import authorize
from stockfarm.workers.metadata.download import progress
from stockfarm.workers.metadata.scheduler import SHANGHAI


def clear(cache, year, table):
    for path in cache.glob(f"{year}-{table}-*.z"):
        path.unlink()


def sync(root, start, end, full, qps, workers, run_id):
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

        def report(message):
            metrics["requests"] = client.requests
            progress(1, message, transfer=metrics)

        report(f"待处理 {len(jobs)} 个年度报表批次")
        for year, table in jobs:
            label = f"{year} · {table}"
            metrics["cursor"] = label

            if full:
                clear(cache, year, table)
            report(f"读取 {label}")
            first = cached_page(client, cache, table, year, 1)
            pages = [first] + [None] * (first["pages"] - 1)
            metrics["pages"] += 1
            futures = {
                pool.submit(cached_page, client, cache, table, year, i): i
                for i in range(2, len(pages) + 1)
            }
            for index, task in enumerate(as_completed(futures), 2):
                try:
                    pages[futures[task] - 1] = task.result()
                except Exception:
                    for pending in futures:
                        pending.cancel()
                    raise
                metrics["pages"] += 1
                if index % 5 == 0:
                    report(f"{label} · 已读 {index}/{len(pages)} 页")
            try:
                count, rows = normalize(year, table, pages, symbols)
            except (KeyError, TypeError, ValueError):
                clear(cache, year, table)
                raise
            changed = publish(
                db, year, table, fingerprint, count, rows, run_id, authorize
            )
            clear(cache, year, table)
            metrics["rows"] += 1
            metrics["records"] += len(rows)
            metrics["committed"] += changed
            report(
                f"{label} · 匹配 {len(rows):,} 条，新写 {changed:,} 条"
                if count
                else f"{label} · 来源无记录"
            )
            del pages, futures, rows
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
