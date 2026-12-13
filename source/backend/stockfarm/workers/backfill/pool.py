"""Each spawned downloader owns its BaoStock session. Only the parent writes SQLite."""

import atexit
import multiprocessing
import os
import random
import socket
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from contextlib import suppress
from datetime import date
from time import monotonic

from stockfarm.providers.baostock.metadata import check, read_rows
from stockfarm.services.backfill.daily import FIELDS, INDEX_CODE
from stockfarm.services.backfill.factors import FACTOR_FIELDS
from stockfarm.workers.metadata.download import progress

FETCH_ATTEMPTS = 3
RETRY_BASE_SECONDS = float(os.getenv("STOCKFARM_BACKFILL_RETRY_SECONDS", "1.5"))
RETRYABLE_ERRORS = (
    RuntimeError,
    OSError,
    TimeoutError,
    ValueError,
    KeyError,
    IndexError,
    AttributeError,
)


def iso(day):
    return date.fromisoformat(str(day)).isoformat()


def _safe_logout(bs):
    with suppress(Exception):
        bs.logout()


def connect(counter):
    import baostock as bs

    global requests
    requests = counter
    socket.setdefaulttimeout(90)
    if key := os.getenv("STOCKFARM_BAOSTOCK_API_KEY"):
        bs.set_API_key(key)
    check(bs.login())
    atexit.register(_safe_logout, bs)


def count_request():
    with requests.get_lock():
        requests.value += 1


def _fetch_once(bs, job, factors):
    key, start, end = job
    count_request()
    if factors:
        result = (
            bs.query_adjust_factor(code=key, start_date=start, end_date=end)
            if start
            else bs.query_daily_adjust_factor(date=key)
        )
    elif start:
        result = bs.query_history_k_data_plus(
            key, FIELDS.replace(" ", ","), start, end, "d", "3"
        )
    else:
        result = bs.query_daily_history_k_AStock(date=key)

    def page(*_):
        if len(result.data) == int(result.per_page_count):
            count_request()

    return read_rows(result, FACTOR_FIELDS if factors else FIELDS, page)


def fetch(job, attempts=FETCH_ATTEMPTS, retry_base=RETRY_BASE_SECONDS):
    import baostock as bs

    rows = _retry(bs, job, False, attempts, retry_base)
    if job[0] == INDEX_CODE:
        return rows, []
    # A transient failure of the second request must not re-download thousands of candles.
    factors = _retry(bs, job, True, attempts, retry_base)
    return rows, factors


def _retry(bs, job, factors, attempts, retry_base):
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            return _fetch_once(bs, job, factors)
        except RETRYABLE_ERRORS as exc:
            last_error = exc
            if attempt >= attempts:
                break
            _safe_logout(bs)
            if retry_base > 0:
                time.sleep(retry_base * attempt * random.uniform(0.8, 1.2))
            with suppress(Exception):
                check(bs.login())
    kind = "复权因子" if factors else "日 K"
    raise RuntimeError(f"{kind}下载失败 · {last_error}") from last_error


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
    consecutive_failures = 0
    abort_limit = max(size * 2, 8)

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
                except BrokenProcessPool as exc:
                    raise RuntimeError(f"{key} 下载失败 · {exc}") from exc
                except Exception as exc:
                    metrics["pages"] += 1
                    metrics["failed"] += 1
                    consecutive_failures += 1
                    report(f"{key} 下载失败 · {exc}", key)
                    if consecutive_failures >= abort_limit:
                        raise RuntimeError(
                            f"连续 {consecutive_failures} 项下载失败，已中止回补 · {exc}"
                        ) from exc
                    continue
                consecutive_failures = 0
                yield key, rows
                report(metrics.pop("message"), key)
