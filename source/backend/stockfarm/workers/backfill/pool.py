"""Each spawned downloader owns its BaoStock session. Only the parent writes SQLite."""

import atexit
import multiprocessing
import os
import socket
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import date
from time import monotonic

from stockfarm.providers.baostock.metadata import check, read_rows
from stockfarm.services.backfill.daily import FIELDS, INDEX_CODE, INDEX_FIELDS
from stockfarm.workers.metadata.download import progress


def iso(day):
    return date.fromisoformat(str(day)).isoformat()


def connect(counter):
    import baostock as bs

    global requests
    requests = counter
    socket.setdefaulttimeout(90)
    if key := os.getenv("STOCKFARM_BAOSTOCK_API_KEY"):
        bs.set_API_key(key)
    check(bs.login())
    atexit.register(bs.logout)


def count_request():
    with requests.get_lock():
        requests.value += 1


def fetch(job):
    import baostock as bs

    key, start, end = job
    count_request()
    if not start:
        return read_rows(bs.query_daily_history_k_AStock(date=key), FIELDS)
    fields = INDEX_FIELDS if key == INDEX_CODE else FIELDS
    result = bs.query_history_k_data_plus(
        key, fields.replace(" ", ","), start, end, "d", "3"
    )

    def page(*_):
        if len(result.data) == int(result.per_page_count):
            count_request()

    return read_rows(result, fields, page)


def download(jobs, workers, metrics):
    """Bound outstanding results to one batch per worker, consume in completion order."""
    if not jobs:
        return
    ctx = multiprocessing.get_context("spawn")
    counter = ctx.Value("q", metrics.get("requests", 0))
    size = min(workers, len(jobs))
    pending = {}
    todo = iter(jobs)
    started = monotonic() - metrics.get("download_ms", 0) / 1000

    def report(message, key):
        metrics.update(
            cursor=key,
            active=list(pending.values()),
            requests=counter.value,
            download_ms=round((monotonic() - started) * 1000),
        )
        progress(1, message, transfer=metrics)

    with ProcessPoolExecutor(
        size, mp_context=ctx, initializer=connect, initargs=(counter,)
    ) as pool:
        while True:
            while len(pending) < size and (job := next(todo, None)):
                pending[pool.submit(fetch, job)] = job[0]
                report(f"正在下载 {job[0]}", job[0])
            if not pending:
                break
            done, _ = wait(pending, timeout=2, return_when=FIRST_COMPLETED)
            if not done and counter.value != metrics.get("requests"):
                report(
                    f"已发起 {counter.value} 次行情请求",
                    next(iter(pending.values())),
                )
            for future in done:
                key = pending.pop(future)
                try:
                    rows = future.result()
                except Exception as exc:
                    raise RuntimeError(f"{key} 下载失败 · {exc}") from exc
                yield key, rows
                report(metrics.pop("message"), key)
