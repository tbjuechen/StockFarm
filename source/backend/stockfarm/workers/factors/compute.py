"""Isolated factor calculation. The supervisor grants a single final commit."""

import json
import sqlite3
import sys
from pathlib import Path
from time import monotonic

from stockfarm.services.factors.benchmark import (
    BenchmarkSession,
    run_worker_benchmark,
)
from stockfarm.services.factors.engine import (
    BatchPanel,
    RetryableFactorError,
    ShardSession,
    compute,
    compute_shard,
    cursor_matches,
    preview,
    publish,
)
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories import factors as reg


class ProgressReporter:
    """Emit throttled structured progress events without flooding SQLite logs."""

    def __init__(self, interval: float = 0.25):
        self.interval = interval
        self.last_step: int | None = None
        self.last_sent = 0.0

    def __call__(
        self,
        step: int,
        message: str,
        *,
        transfer: dict[str, object] | None = None,
        complete: bool = False,
        force: bool = False,
    ) -> None:
        now = monotonic()
        if (
            not force
            and not complete
            and step == self.last_step
            and now - self.last_sent < self.interval
        ):
            return
        self.last_step = step
        self.last_sent = now
        payload: dict[str, object] = {
            "kind": "progress",
            "step": step,
            "message": message,
        }
        if transfer is not None:
            payload["transfer"] = transfer
        if complete:
            payload["complete"] = True
        print("SF_EVENT", json.dumps(payload, ensure_ascii=False), flush=True)


def main():
    root = data_directory()
    if sys.argv[1] == "preview":
        print(json.dumps(preview(root, **json.load(sys.stdin)), allow_nan=False))
        return
    if sys.argv[1] == "benchmark":
        run_worker_benchmark(root, json.load(sys.stdin))
        return
    batch = BatchPanel()
    shard_session: ShardSession | None = None
    bench_session: BenchmarkSession | None = None

    def close_sessions() -> None:
        nonlocal shard_session, bench_session
        if shard_session is not None:
            shard_session.close()
            shard_session = None
        if bench_session is not None:
            bench_session.close()
            bench_session = None

    try:
        for line in sys.stdin:
            text = line.strip()
            if not text:
                continue
            if text == "SESSION_END":
                close_sessions()
                print('SF_EVENT {"kind":"session_closed"}', flush=True)
                continue
            if text.startswith("BENCH_OPEN "):
                close_sessions()
                try:
                    bench_session = BenchmarkSession(
                        root, json.loads(text.removeprefix("BENCH_OPEN "))
                    )
                    print('SF_EVENT {"kind":"session_ready"}', flush=True)
                except (
                    RetryableFactorError,
                    ValueError,
                    RuntimeError,
                    KeyError,
                    OSError,
                    sqlite3.Error,
                    json.JSONDecodeError,
                ) as exc:
                    close_sessions()
                    print(
                        "SF_EVENT",
                        json.dumps(
                            {"kind": "bench_error", "message": str(exc)},
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                continue
            if text.startswith("BENCH_SHARD "):
                try:
                    if bench_session is None:
                        raise RuntimeError("压测会话未初始化")
                    payload = json.loads(text.removeprefix("BENCH_SHARD "))
                    bench_session.run_shard(
                        [int(m) for m in payload["months"]],
                        emit_month_events=True,
                    )
                except (
                    RetryableFactorError,
                    ValueError,
                    RuntimeError,
                    KeyError,
                    OSError,
                    sqlite3.Error,
                    json.JSONDecodeError,
                ) as exc:
                    print(
                        "SF_EVENT",
                        json.dumps(
                            {"kind": "bench_error", "message": str(exc)},
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                continue
            if text.startswith("SHARD_OPEN "):
                close_sessions()
                try:
                    payload = json.loads(text.removeprefix("SHARD_OPEN "))
                    shard_session = ShardSession(
                        root, payload["spec"], Path(payload["shard_path"])
                    )
                    print('SF_EVENT {"kind":"session_ready"}', flush=True)
                except (
                    RetryableFactorError,
                    ValueError,
                    RuntimeError,
                    KeyError,
                    OSError,
                    sqlite3.Error,
                    json.JSONDecodeError,
                ) as exc:
                    close_sessions()
                    code = (
                        exc.code
                        if isinstance(exc, RetryableFactorError)
                        else "SQLITE_LOCKED"
                        if isinstance(exc, sqlite3.OperationalError)
                        else "ERROR"
                    )
                    print(
                        "SF_EVENT",
                        json.dumps(
                            {"kind": "shard_error", "code": code, "message": str(exc)},
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                continue
            if text.startswith("SHARD_RUN "):
                try:
                    if shard_session is None:
                        raise RuntimeError("分片会话未初始化")
                    payload = json.loads(text.removeprefix("SHARD_RUN "))
                    shard_manifest = shard_session.run_shard(
                        [int(m) for m in payload["months"]],
                        on_month=lambda m: print(
                            "SF_EVENT",
                            json.dumps({"kind": "shard_month", "month": m}),
                            flush=True,
                        ),
                        on_eval=lambda m, label, sd, st: print(
                            "SF_EVENT",
                            json.dumps(
                                {
                                    "kind": "shard_eval",
                                    "month": m,
                                    "label": label,
                                    "done": sd,
                                    "total": st,
                                },
                                ensure_ascii=False,
                            ),
                            flush=True,
                        ),
                    )
                    print(
                        "SF_EVENT",
                        json.dumps(
                            {
                                "kind": "shard_done",
                                "manifest": {
                                    str(m): [block, stats]
                                    for m, (block, stats) in shard_manifest.items()
                                },
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                except (
                    RetryableFactorError,
                    ValueError,
                    RuntimeError,
                    KeyError,
                    OSError,
                    sqlite3.Error,
                    json.JSONDecodeError,
                ) as exc:
                    code = (
                        exc.code
                        if isinstance(exc, RetryableFactorError)
                        else "SQLITE_LOCKED"
                        if isinstance(exc, sqlite3.OperationalError)
                        else "ERROR"
                    )
                    print(
                        "SF_EVENT",
                        json.dumps(
                            {"kind": "shard_error", "code": code, "message": str(exc)},
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                continue
            if text.startswith("BENCH "):
                close_sessions()
                try:
                    run_worker_benchmark(root, json.loads(text.removeprefix("BENCH ")))
                except (
                    RetryableFactorError,
                    ValueError,
                    RuntimeError,
                    KeyError,
                    OSError,
                    sqlite3.Error,
                    json.JSONDecodeError,
                ) as exc:
                    print(
                        "SF_EVENT",
                        json.dumps(
                            {"kind": "bench_error", "message": str(exc)},
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                continue
            if text.startswith("SHARD "):
                close_sessions()
                try:
                    payload = json.loads(text.removeprefix("SHARD "))
                    shard_manifest = compute_shard(
                        root,
                        payload["spec"],
                        Path(payload["shard_path"]),
                        on_month=lambda m: print(
                            "SF_EVENT",
                            json.dumps({"kind": "shard_month", "month": m}),
                            flush=True,
                        ),
                        on_eval=lambda m, label, sd, st: print(
                            "SF_EVENT",
                            json.dumps(
                                {
                                    "kind": "shard_eval",
                                    "month": m,
                                    "label": label,
                                    "done": sd,
                                    "total": st,
                                },
                                ensure_ascii=False,
                            ),
                            flush=True,
                        ),
                    )
                    print(
                        "SF_EVENT",
                        json.dumps(
                            {
                                "kind": "shard_done",
                                "manifest": {
                                    str(m): [block, stats]
                                    for m, (block, stats) in shard_manifest.items()
                                },
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                except (
                    RetryableFactorError,
                    ValueError,
                    RuntimeError,
                    KeyError,
                    OSError,
                    sqlite3.Error,
                    json.JSONDecodeError,
                ) as exc:
                    code = (
                        exc.code
                        if isinstance(exc, RetryableFactorError)
                        else "SQLITE_LOCKED"
                        if isinstance(exc, sqlite3.OperationalError)
                        else "ERROR"
                    )
                    print(
                        "SF_EVENT",
                        json.dumps(
                            {"kind": "shard_error", "code": code, "message": str(exc)},
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                continue
            close_sessions()
            run = text
            with reg.catalog(root) as db:
                job = reg.one(
                    db,
                    "SELECT id FROM factor_jobs WHERE run_id=? AND state='running'",
                    (run,),
                )
            reporter = ProgressReporter()
            result = compute(root, job["id"], batch=batch, on_event=reporter)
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
            print(
                "SF_EVENT", json.dumps({"kind": "published", "run_id": run}), flush=True
            )
    finally:
        close_sessions()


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
