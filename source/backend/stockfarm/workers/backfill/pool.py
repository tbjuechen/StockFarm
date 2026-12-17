"""Each spawned downloader owns its BaoStock session. Only the parent writes SQLite."""

import atexit
import multiprocessing
import os
import random
import socket
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from contextlib import suppress
from datetime import date
from time import monotonic

from stockfarm.providers.baostock.daily import (
    DownloadJob,
    DownloadResult,
    RawRow,
    query_rows,
)
from stockfarm.providers.baostock.metadata import check
from stockfarm.services.backfill.daily import INDEX_CODES
from stockfarm.services.processes.progress import DOWNLOAD, TransferMetrics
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


def iso(day: int) -> str:
    return date.fromisoformat(str(day)).isoformat()


def _safe_logout(bs):
    with suppress(Exception):
        bs.logout()


def connect(counter):
    # SDK output from spawned downloaders must never enter the parent's frames.
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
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


def fetch(
    job: DownloadJob,
    attempts: int = FETCH_ATTEMPTS,
    retry_base: float = RETRY_BASE_SECONDS,
) -> DownloadResult:
    import baostock as bs

    rows = _retry(bs, job, False, attempts, retry_base)
    if job.key in INDEX_CODES:
        return DownloadResult(rows, [])
    # A transient failure of the second request must not re-download thousands of candles.
    factors = _retry(bs, job, True, attempts, retry_base)
    return DownloadResult(rows, factors)


def _retry(
    bs, job: DownloadJob, factors: bool, attempts: int, retry_base: float
) -> list[RawRow]:
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            return query_rows(bs, job, factors, count_request)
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


def download(
    jobs: Sequence[DownloadJob],
    workers: int,
    metrics: TransferMetrics,
    *,
    report_transfer: bool = True,
    attempts: int = FETCH_ATTEMPTS,
) -> Iterator[tuple[str, DownloadResult]]:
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
        if report_transfer:
            progress(DOWNLOAD, message, transfer=metrics)
        else:
            progress(DOWNLOAD, message)

    with ProcessPoolExecutor(
        size, mp_context=ctx, initializer=connect, initargs=(counter,)
    ) as pool:
        while True:
            while len(pending) < size and (job := next(todo, None)):
                pending[pool.submit(fetch, job, attempts)] = job.key
                report(f"正在下载 {job.key}", job.key)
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
