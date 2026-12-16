"""Persistent DAG job queue with a resident multi-worker calculation pool."""

import asyncio
import contextvars
import json
import logging
import os
import signal
import sqlite3
import sys
import tempfile
from collections import deque
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from time import monotonic

from stockfarm.services.factors.benchmark import FactorBenchmark
from stockfarm.services.factors.engine import (
    SHARD_MAX_MONTHS,
    RetryableFactorError,
    cursor_matches,
    finalize_sharded_job,
    plan_job,
    publish,
    split_month_shards,
    warm_cache,
)
from stockfarm.services.factors.formula import FIELDS, parse
from stockfarm.services.factors.identity import listings
from stockfarm.services.factors.market import calendar
from stockfarm.services.factors.panel_cache import (
    COMMON_FIELDS,
    CacheCancelledError,
    preview_reader,
)
from stockfarm.services.factors.results import collect
from stockfarm.services.processes.manager import TERMINAL
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import cursor

logger = logging.getLogger("uvicorn.error")
COMMAND = [sys.executable, "-u", "-m", "stockfarm.workers.factors.compute"]
FACTOR_STAGES = ["准备行情缓存", "计算与校验", "发布"]


def max_workers() -> int:
    return max(1, min(16, os.cpu_count() or 4))


def default_workers() -> int:
    raw = os.getenv("STOCKFARM_FACTOR_WORKERS")
    if raw is not None:
        return max(1, min(max_workers(), int(raw)))
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def recover(root):
    with reg.catalog(root, True) as db:
        db.execute("""UPDATE factor_jobs SET state=CASE
            WHEN EXISTS(SELECT 1 FROM factor_releases r WHERE r.run_id=factor_jobs.run_id)
            THEN 'succeeded' ELSE 'queued' END WHERE state IN ('committing','running')""")


def claim_jobs(root, auto, in_flight=frozenset(), limit=1):
    """Select up to `limit` dependency-ready jobs that can execute concurrently."""
    if limit <= 0:
        return [], set(), False
    with reg.catalog(root) as db:
        if not db.execute("SELECT 1 FROM factors LIMIT 1").fetchone():
            return [], set(), False
    with store(root) as market:
        market.execute("BEGIN")
        status = calendar(market)[1]
        if not status["ready"]:
            return [], set(), False
        target = json.dumps(status["input_cursor"])
    with reg.catalog(root, True) as db:
        items = reg.versions(db)
        stale = reg.stale_versions(items, status)
        versions = {v["id"]: v for v in items}
        active = {
            v: j
            for v, j in db.execute(
                "SELECT version_id,id FROM factor_jobs WHERE state IN ('queued','blocked') ORDER BY rowid ASC"
            )
        }
        for version, keep in active.items():
            db.execute(
                "UPDATE factor_jobs SET state='cancelled',error='已由更新任务替代' WHERE version_id=? AND state IN ('queued','blocked') AND id<>?",
                (version, keep),
            )
        chosen_ids: list[str] = []
        chosen_versions: set[str] = set()
        visiting: set[str] = set()
        deps_cache: dict[str, dict[str, str]] = {}

        def deps_of(v):
            if v not in deps_cache:
                deps_cache[v] = reg.dependencies(db, v)
            return deps_cache[v]

        def visit(v):
            if (
                len(chosen_ids) >= limit
                or v in in_flight
                or v in chosen_versions
                or v in visiting
            ):
                return
            job = active.get(v)
            if not job and v not in stale:
                return
            if not job:
                if db.execute(
                    "SELECT 1 FROM factor_jobs WHERE version_id=? AND (target=? OR target IS NULL) AND state IN ('cancelled','failed') AND rowid=(SELECT max(rowid) FROM factor_jobs WHERE version_id=?)",
                    (v, target, v),
                ).fetchone():
                    return
                job = active[v] = reg.enqueue(db, v, target=target)
            visiting.add(v)
            try:
                blocked_by = None
                for dep in deps_of(v).values():
                    if dep in stale or dep in active or dep in in_flight:
                        if blocked_by is None:
                            blocked_by = dep
                        if dep not in in_flight and dep not in chosen_versions:
                            visit(dep)
                if blocked_by is not None:
                    db.execute(
                        "UPDATE factor_jobs SET state='blocked',error=? WHERE id=?",
                        (
                            "等待上游 "
                            + versions[blocked_by]["key"]
                            + (
                                "（上游已失败或取消，请重试上游）"
                                if db.execute(
                                    "SELECT 1 FROM factor_jobs WHERE version_id=? AND state IN ('failed','cancelled') AND rowid=(SELECT max(rowid) FROM factor_jobs WHERE version_id=?)",
                                    (blocked_by, blocked_by),
                                ).fetchone()
                                else ""
                            ),
                            job,
                        ),
                    )
                    return
                if len(chosen_ids) < limit:
                    db.execute(
                        "UPDATE factor_jobs SET target=?,state='queued',error=NULL WHERE id=?",
                        (target, job),
                    )
                    chosen_versions.add(v)
                    chosen_ids.append(job)
            finally:
                visiting.discard(v)

        roots = list(active)
        if auto:
            roots.extend(
                v
                for v, r in versions.items()
                if r["default_version_id"] == v
                and r["auto_update"]
                and not r["archived"]
            )
        for v in roots:
            if len(chosen_ids) >= limit:
                break
            visit(v)

        jobs = [reg.job_info(db, job_id) for job_id in chosen_ids]
        needed_fields: set[str] = set()
        need_force = False
        for job in jobs:
            v = versions[job["version_id"]]
            tree = parse(v["formula"], deps_of(v["id"]))
            needed_fields.update(tree.names.intersection(FIELDS))
            if v["current_release"] and job["mode"] == "full":
                need_force = True
        return jobs, needed_fields, need_force


def next_job(root, auto):
    jobs, _, _ = claim_jobs(root, auto, frozenset(), 1)
    return jobs[0] if jobs else None


async def _shutdown_process(process):
    if process is None or process.returncode is not None:
        return
    with suppress(OSError, AttributeError):
        if process.stdin and not process.stdin.is_closing():
            process.stdin.close()
    try:
        await asyncio.wait_for(process.wait(), 2.0)
        return
    except TimeoutError:
        pass
    with suppress(ProcessLookupError):
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    await process.wait()


class ReaderGate:
    """Writer-preferring read-write gate; thread reads release only after the thread exits."""

    def __init__(self) -> None:
        self._readers = 0
        self._writers = 0
        self._writer_lock = asyncio.Lock()
        self._allow_readers = asyncio.Event()
        self._allow_readers.set()
        self._no_readers = asyncio.Event()
        self._no_readers.set()

    async def _acquire_read(self) -> None:
        while self._writers:
            await self._allow_readers.wait()
        self._readers += 1
        self._no_readers.clear()

    def _release_read(self) -> None:
        self._readers -= 1
        if self._readers == 0:
            self._no_readers.set()

    @asynccontextmanager
    async def read(self):
        await self._acquire_read()
        try:
            yield
        finally:
            self._release_read()

    async def run_read(self, fn, /, *args, serial_lock=None, **kwargs):
        """Keep both permits until thread exit, including when the caller is cancelled."""
        if serial_lock is not None:
            await serial_lock.acquire()
        try:
            await self._acquire_read()
        except BaseException:
            if serial_lock is not None:
                serial_lock.release()
            raise
        loop = asyncio.get_running_loop()
        ctx = contextvars.copy_context()
        cancelled = False

        def release():
            self._release_read()
            if serial_lock is not None:
                serial_lock.release()

        def worker():
            try:
                if cancelled:
                    return None
                return ctx.run(fn, *args, **kwargs)
            finally:
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(release)

        try:
            fut = loop.run_in_executor(None, worker)
        except BaseException:
            release()
            raise
        fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        try:
            return await asyncio.shield(fut)
        except asyncio.CancelledError:
            cancelled = True
            raise

    @asynccontextmanager
    async def exclusive(self):
        self._writers += 1
        self._allow_readers.clear()
        try:
            async with self._writer_lock:
                while self._readers:
                    await self._no_readers.wait()
                yield
        finally:
            self._writers -= 1
            if self._writers == 0:
                self._allow_readers.set()


class FactorWorker:
    def __init__(
        self, scheduler, *, workers: int | None = None, idle_timeout: float = 120.0
    ):
        self.scheduler = scheduler
        self.manager = scheduler.manager
        self.root = scheduler.path.parent
        self.retries = {}
        self.auto = os.getenv("STOCKFARM_FACTOR_AUTO", "1") != "0"
        self.auto_cache = os.getenv("STOCKFARM_FACTOR_CACHE_AUTO", "1") != "0"
        self.pool_config_path = self.root / "factor_pool.json"
        limit = max_workers()
        if workers is not None:
            size = workers
        elif os.getenv("STOCKFARM_FACTOR_WORKERS") is not None:
            size = default_workers()
        else:
            size = self._load_pool_size() or default_workers()
        self.pool_size = max(1, min(limit, size))
        self.idle_timeout = idle_timeout
        self.wake = asyncio.Event()
        self.wake.set()
        self.lock = asyncio.Lock()
        self.readers = ReaderGate()
        self.diagnosis_lock = asyncio.Lock()
        self.publish_lock = asyncio.Lock()
        self.active_runs: dict[str, object] = {}
        self.slot_jobs: dict[int, dict[str, object]] = {}
        self.cache_warming: dict[str, object] | None = None
        self._draining = False
        self._current_override = None
        self._pool: list[asyncio.subprocess.Process | None] = [None] * self.pool_size
        self.previewing = False
        self.benchmark = FactorBenchmark(self)
        self.env = {
            **os.environ,
            "STOCKFARM_DATA_DIR": str(self.root),
            "OPENBLAS_NUM_THREADS": "1",
            "VECLIB_MAXIMUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
        }

    @property
    def current(self):
        if self._current_override is not None:
            return self._current_override
        return next(iter(self.active_runs.values()), None)

    @current.setter
    def current(self, value):
        self._current_override = value

    def has_active(self) -> bool:
        if (
            self._current_override is not None
            and self._current_override.state not in TERMINAL
        ):
            return True
        return any(run.state not in TERMINAL for run in self.active_runs.values())

    def active_pids(self) -> list[int]:
        pids = [
            proc.pid
            for proc in self._pool
            if proc is not None and proc.returncode is None and proc.pid
        ]
        if not pids:
            pids = [
                run.pid
                for run in self.active_runs.values()
                if getattr(run, "pid", None)
            ]
        return pids

    def slot_snapshot(self) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        for idx, proc in enumerate(self._pool):
            alive = proc is not None and proc.returncode is None and bool(proc.pid)
            assigned = self.slot_jobs.get(idx)
            is_bench = assigned is not None and assigned.get("kind") == "benchmark"
            run = (
                self.active_runs.get(str(assigned["job_id"]))
                if assigned is not None and not is_bench
                else None
            )
            stage = str(assigned.get("stage")) if is_bench and assigned else None
            percent = assigned.get("percent") if is_bench and assigned else None
            message = str(assigned.get("message")) if is_bench and assigned else None
            if run is not None:
                stage = (
                    run.stages[run.step]
                    if run.step < len(run.stages)
                    else run.stages[-1]
                    if run.stages
                    else ""
                )
                transfer = run.transfers.get(run.step)
                if run.state in ("succeeded", "committing"):
                    percent = 100.0
                elif transfer and transfer.get("total"):
                    percent = min(
                        100.0,
                        int(transfer["rows"] * 1000 // transfer["total"]) / 10.0,
                    )
                message = run.logs[-1]["message"] if run.logs else ""
                shard_label = assigned.get("shard") if assigned else None
                if shard_label:
                    message = f"分片 {shard_label}" + (
                        f" · {message}" if message else ""
                    )
            items.append(
                {
                    "slot": idx + 1,
                    "pid": proc.pid if alive else None,
                    "alive": alive,
                    "state": "benchmark"
                    if is_bench
                    else "busy"
                    if assigned is not None
                    else "idle"
                    if alive
                    else "stopped",
                    "job_id": assigned["job_id"] if assigned else None,
                    "factor_key": assigned["key"] if assigned else None,
                    "run_id": assigned["run_id"] if assigned else None,
                    "stage": stage,
                    "percent": percent,
                    "message": message,
                }
            )
        return items

    def busy(self):
        s = self.scheduler
        return s.running or s.requested.is_set() or bool(s.jobs.keys() - {"f10"})

    async def _ensure_child(self, slot: int):
        child = self._pool[slot]
        if child is None or child.returncode is not None:
            child = await asyncio.create_subprocess_exec(
                *COMMAND,
                "batch",
                env=self.env,
                start_new_session=os.name == "posix",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            self._pool[slot] = child
        return child

    def _load_pool_size(self) -> int | None:
        try:
            data = json.loads(self.pool_config_path.read_text())
            value = int(data.get("pool_size", 0))
            return value if value >= 1 else None
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    async def resize_pool(self, size: int) -> int:
        limit = max_workers()
        if not 1 <= size <= limit:
            raise ValueError(f"Worker 池大小须在 1 到 {limit} 之间")
        if self.has_active() or self.benchmark.is_running() or self.lock.locked():
            raise ValueError("当前有计算或压测正在进行，请完成后再调整 Worker 池大小")
        async with self.lock:
            if self.has_active() or self.benchmark.is_running():
                raise ValueError(
                    "当前有计算或压测正在进行，请完成后再调整 Worker 池大小"
                )
            current = len(self._pool)
            if size > current:
                self._pool.extend([None] * (size - current))
            elif size < current:
                extra = self._pool[size:]
                self._pool = self._pool[:size]
                await asyncio.gather(*(_shutdown_process(p) for p in extra))
            self.pool_size = size
            self.pool_config_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.pool_config_path.with_suffix(".tmp")
            temp.write_text(json.dumps({"pool_size": size}))
            temp.replace(self.pool_config_path)
            return self.pool_size

    async def close_pool(self):
        procs = list(self._pool)
        self._pool = [None] * self.pool_size
        await asyncio.gather(*(_shutdown_process(p) for p in procs))

    async def preview(self, payload):
        if self.busy():
            raise ValueError("行情正在更新，请稍后试算")
        self.previewing = True
        try:
            process = await asyncio.create_subprocess_exec(
                *COMMAND,
                "preview",
                env=self.env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
            try:
                out, _ = await asyncio.wait_for(
                    process.communicate(json.dumps(payload).encode()), 15
                )
            finally:
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
            if process.returncode:
                raise ValueError(out.decode().strip())
            response = json.loads(out)
            with store(self.root) as db:
                db.execute("BEGIN")
                if self.busy() or response["input_cursor"] != cursor(db):
                    raise ValueError("行情已变化，请重新试算")
            return response
        finally:
            self.previewing = False

    async def drain(self):
        self._draining = True
        try:
            await self.benchmark.cancel()
            for run in list(self.active_runs.values()):
                run.cancel()
            if self._current_override is not None and hasattr(
                self._current_override, "cancel"
            ):
                self._current_override.cancel()
            async with self.lock:
                while self.previewing:
                    await asyncio.sleep(0.05)
                await self.close_pool()
        finally:
            self._draining = False

    def _needs_common_cache(self) -> bool:
        with store(self.root) as market:
            market.execute("BEGIN")
            days, status = calendar(market)
            if not status["ready"] or not days:
                return False
            state = cursor(market)
            active_sec = {s.security for s in listings(market)}
        if not active_sec:
            return False
        with reg.catalog(self.root) as db:
            slots_map = dict(
                db.execute("SELECT security_id,slot_id FROM security_slots")
            )
        if not slots_map or not active_sec.issubset(slots_map):
            return True
        with preview_reader(
            self.root, state, days, max(slots_map.values()) + 1, COMMON_FIELDS
        ) as cached:
            return cached is None

    async def ensure_common_cache(self):
        """Automatically keep the 8 core market fields and adjustments warm in _market.db."""
        if (
            not self.auto_cache
            or self._draining
            or self.busy()
            or self.has_active()
            or self.benchmark.is_running()
        ):
            return
        async with self.lock:
            if (
                self._draining
                or self.busy()
                or self.wake.is_set()
                or self.has_active()
                or self.benchmark.is_running()
            ):
                return
            if not await asyncio.to_thread(self._needs_common_cache):
                return
            self.cache_warming = {
                "done": 0,
                "total": 0,
                "month": None,
                "percent": 0.0,
            }

            def _on_progress(done: int, total: int, month: int | None, _phase: str):
                pct = min(100.0, round(done * 100.0 / total, 1)) if total else 0.0
                self.cache_warming = {
                    "done": done,
                    "total": total,
                    "month": month,
                    "percent": pct,
                }

            def _is_cancelled() -> bool:
                return (
                    self._draining
                    or self.busy()
                    or self.wake.is_set()
                    or self.benchmark.is_running()
                )

            try:
                await asyncio.to_thread(
                    warm_cache,
                    self.root,
                    COMMON_FIELDS,
                    progress=_on_progress,
                    cancelled=_is_cancelled,
                )
            except (CacheCancelledError, RetryableFactorError):
                pass
            except Exception:
                logger.exception("自动预热常用行情缓存失败")
            finally:
                self.cache_warming = None

    async def run(self):
        async with self.lock, self.readers.exclusive():
            await asyncio.to_thread(recover, self.root)
            try:
                await asyncio.to_thread(collect, self.root, True)
            except Exception:
                logger.exception("未完成因子结果清理，保留待删记录供下次重试")
        try:
            while True:
                try:
                    await asyncio.wait_for(self.wake.wait(), self.idle_timeout)
                    self.wake.clear()
                except TimeoutError:
                    async with self.lock:
                        if not self.active_runs and not self.benchmark.is_running():
                            await self.close_pool()
                    continue
                try:
                    await self.process_queue()
                    await self.ensure_common_cache()
                except Exception:
                    logger.exception("因子队列异常")
                    await asyncio.sleep(2)
                    self.wake.set()
        finally:
            await self.close_pool()

    async def process_queue(self):
        """Dispatch dependency-ready jobs across resident workers until the queue drains."""
        async with self.lock:
            in_flight: set[str] = set()
            free_slots: deque[int] = deque(range(self.pool_size))
            running: dict[asyncio.Task, tuple[int, str]] = {}
            try:
                while True:
                    self.wake.clear()
                    if free_slots and not self.busy():
                        jobs, needed_fields, need_force = await asyncio.to_thread(
                            claim_jobs,
                            self.root,
                            self.auto,
                            frozenset(in_flight)
                            | {
                                v
                                for _, until, v in self.retries.values()
                                if until > monotonic()
                            },
                            len(free_slots),
                        )
                        if jobs and not self.busy():
                            sharded = False
                            if self.pool_size > 1 and not running:
                                try:
                                    plan = await asyncio.to_thread(
                                        plan_job, self.root, jobs[0]["job_id"]
                                    )
                                except (
                                    RetryableFactorError,
                                    ValueError,
                                    KeyError,
                                    OSError,
                                    sqlite3.Error,
                                ):
                                    plan = None
                                if (
                                    plan is not None
                                    and len(plan["dirty_months"]) > SHARD_MAX_MONTHS
                                ):
                                    sharded = True
                                    await self.execute_sharded(jobs[0], plan)
                                    continue
                            if sharded:
                                continue
                            # Pre-sync columnar market cache once before fanning out
                            # concurrent read-only workers, avoiding write-lock contention.
                            if needed_fields and (len(jobs) > 1 or need_force):
                                dispatched = await self._warm_cache(
                                    jobs, needed_fields, need_force
                                )
                            else:
                                dispatched = [(job, None) for job in jobs]
                            for index, (job, prepared_run) in enumerate(dispatched):
                                if self.busy():
                                    for rest_job, rest_run in dispatched[index:]:
                                        if rest_run is not None:
                                            await self._abort_prepared(
                                                rest_job,
                                                rest_run,
                                                interrupted=True,
                                                message="行情正在更新，等待重试",
                                            )
                                    break
                                slot = free_slots.popleft()
                                child = await self._ensure_child(slot)
                                in_flight.add(job["version_id"])
                                task = asyncio.create_task(
                                    self.execute(job, child, slot, run=prepared_run)
                                )
                                running[task] = (slot, job["version_id"])
                    delayed = [
                        until
                        for _, until, _ in self.retries.values()
                        if until > monotonic()
                    ]
                    if not running and not delayed:
                        return
                    wake = asyncio.create_task(self.wake.wait())
                    try:
                        done, _ = await asyncio.wait(
                            [*running, wake],
                            return_when=asyncio.FIRST_COMPLETED,
                            timeout=max(0, min(delayed) - monotonic())
                            if delayed
                            else None,
                        )
                        done.discard(wake)
                    finally:
                        wake.cancel()
                        await asyncio.gather(wake, return_exceptions=True)
                    for task in done:
                        slot, version_id = running.pop(task)
                        in_flight.discard(version_id)
                        free_slots.append(slot)
                        with suppress(Exception):
                            task.result()
            except asyncio.CancelledError:
                for task in list(running):
                    task.cancel()
                if running:
                    await asyncio.gather(*running, return_exceptions=True)
                await self.close_pool()
                raise

    def _start_run(self, job):
        with reg.catalog(self.root, True) as db:
            if reg.job_info(db, job["job_id"])["state"] != "queued":
                return None
            run = self.manager.register(
                "因子 · " + job["key"],
                "因子队列",
                list(FACTOR_STAGES),
                ("factor",),
            )
            run.options = {"source": "factor", "job_id": job["job_id"]}
            self.active_runs[job["job_id"]] = run
            db.execute(
                "UPDATE factor_jobs SET run_id=?,state='running' WHERE id=?",
                (run.id, job["job_id"]),
            )
            return run

    def _finalize_run(self, job, run, *, interrupted: bool = False):
        self.active_runs.pop(job["job_id"], None)
        with reg.catalog(self.root, True) as db:
            info = reg.job_info(db, job["job_id"])
            if info["state"] == "succeeded":
                self.retries.pop(job["job_id"], None)
                if run.state != "succeeded":
                    run.finish("succeeded", "已核实因子发布")
            else:
                error = run.error_message or (
                    run.logs[-2]["message"]
                    if len(run.logs) > 1
                    else run.logs[-1]["message"]
                )
                retryable = run.error_code in (
                    "STALE_INPUT",
                    "UPSTREAM_PENDING",
                    "SQLITE_LOCKED",
                )
                state = "failed"
                if run.stop.is_set():
                    state = "cancelled"
                elif interrupted or "offline" in self.scheduler.jobs:
                    state = "queued"
                elif retryable:
                    attempts = self.retries.get(job["job_id"], (0, 0, ""))[0] + 1
                    if attempts <= 3:
                        self.retries[job["job_id"]] = (
                            attempts,
                            monotonic() + 0.5 * 2 ** (attempts - 1),
                            job["version_id"],
                        )
                        state = "queued"
                    else:
                        error = "重试次数已达上限：" + (error or run.error_code)
                if state != "queued":
                    self.retries.pop(job["job_id"], None)
                db.execute(
                    "UPDATE factor_jobs SET state=?,error=? WHERE run_id=?",
                    (state, error if state == "failed" else None, run.id),
                )

    async def _abort_prepared(
        self, job, run, *, interrupted: bool = False, message: str = "任务已停止"
    ):
        try:
            if run.state not in TERMINAL:
                if run.stop.is_set():
                    run.finish("cancelled", "进程已停止，未提交本次数据")
                else:
                    run.finish("failed", message)
            await run.flush_history()
        finally:
            run.defer_history = False
            self._finalize_run(job, run, interrupted=interrupted)

    async def _warm_cache(self, jobs, needed_fields, need_force: bool):
        prepared = []
        for job in jobs:
            run = self._start_run(job)
            if run is not None:
                run.defer_history = True
                run.state = "running"
                prepared.append((job, run))
        if not prepared:
            return []

        loop = asyncio.get_running_loop()
        cancelled_flag = False
        last_sent = 0.0
        flush_task: asyncio.Task | None = None
        flush_again = False

        async def _flush_all():
            nonlocal flush_task, flush_again
            try:
                while True:
                    flush_again = False
                    for _, run in prepared:
                        with suppress(Exception):
                            await run.flush_history()
                    if not flush_again:
                        return
            finally:
                flush_task = None

        def _apply(event: dict[str, object]):
            nonlocal flush_task, flush_again
            if cancelled_flag:
                return
            for _, run in prepared:
                if not run.stop.is_set() and run.state not in TERMINAL:
                    run.progress(event)
            if flush_task is None or flush_task.done():
                flush_task = loop.create_task(_flush_all())
            else:
                flush_again = True

        def _on_cache_progress(done: int, total: int, month: int | None, phase: str):
            nonlocal last_sent
            now = monotonic()
            force = done in (0, 1, total)
            if not force and now - last_sent < 0.25:
                return
            last_sent = now
            message = (
                f"同步行情缓存 · 共 {total} 个月"
                if month is None
                else f"同步行情缓存 {month} · {done}/{total} 个月"
            )
            transfer: dict[str, object] = {
                "rows": done,
                "total": total,
                "unit": "month",
                "phase": phase,
            }
            if month is not None:
                transfer["cursor"] = str(month)
            event: dict[str, object] = {
                "kind": "progress",
                "step": 0,
                "message": message,
                "transfer": transfer,
            }
            if done >= total > 0:
                event["complete"] = True
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(_apply, event)

        def _is_cancelled() -> bool:
            return (
                cancelled_flag
                or self.busy()
                or all(run.stop.is_set() for _, run in prepared)
            )

        full_ids = (
            tuple(j["job_id"] for j, _ in prepared if j["mode"] == "full")
            if need_force
            else ()
        )
        try:
            await asyncio.to_thread(
                warm_cache,
                self.root,
                needed_fields,
                full_ids,
                progress=_on_cache_progress,
                cancelled=_is_cancelled,
            )
        except asyncio.CancelledError:
            cancelled_flag = True
            if flush_task is not None:
                await asyncio.gather(flush_task, return_exceptions=True)
            for job, run in prepared:
                await self._abort_prepared(
                    job, run, interrupted=True, message="服务关闭"
                )
            raise
        except CacheCancelledError:
            cancelled_flag = True
            if flush_task is not None:
                await asyncio.gather(flush_task, return_exceptions=True)
            for job, run in prepared:
                await self._abort_prepared(
                    job,
                    run,
                    interrupted=not run.stop.is_set(),
                    message="行情正在更新，等待重试",
                )
            return []
        except Exception as exc:
            cancelled_flag = True
            if flush_task is not None:
                await asyncio.gather(flush_task, return_exceptions=True)
            code = (
                exc.code
                if isinstance(exc, RetryableFactorError)
                else "SQLITE_LOCKED"
                if isinstance(exc, sqlite3.OperationalError)
                else "ERROR"
            )
            logger.exception("因子行情缓存预热失败")
            for job, run in prepared:
                run.error_code = code
                run.error_message = str(exc)
                await self._abort_prepared(
                    job, run, message=str(exc) or "行情缓存预热失败"
                )
            return []

        if flush_task is not None:
            await asyncio.gather(flush_task, return_exceptions=True)

        ready = []
        for job, run in prepared:
            if run.stop.is_set():
                await self._abort_prepared(job, run)
            elif self.busy():
                await self._abort_prepared(
                    job, run, interrupted=True, message="行情正在更新，等待重试"
                )
            else:
                ready.append((job, run))
        return ready

    async def execute_sharded(self, job, plan):
        """Execute a large factor job across all resident workers via 6-month shards."""
        run = self._start_run(job)
        if run is None:
            return
        plan["job"] = {**plan["job"], "run_id": run.id}
        run.defer_history = True
        run.state = "running"

        loop = asyncio.get_running_loop()
        interrupted = False
        flush_task: asyncio.Task | None = None
        flush_again = False

        async def _flush():
            nonlocal flush_task, flush_again
            try:
                while True:
                    flush_again = False
                    with suppress(Exception):
                        await run.flush_history()
                    if not flush_again:
                        return
            finally:
                flush_task = None

        def _schedule_flush():
            nonlocal flush_task, flush_again
            if flush_task is None or flush_task.done():
                flush_task = loop.create_task(_flush())
            else:
                flush_again = True

        async def _wait_flush():
            if flush_task is not None:
                await asyncio.gather(flush_task, return_exceptions=True)

        # Stage 0: Ensure required market columns are in _market.db once before fanning out.
        if plan["fields"]:
            cache_last_sent = 0.0
            cache_cancelled = False

            def _apply_cache(event: dict[str, object]):
                if not cache_cancelled and not run.stop.is_set():
                    run.progress(event)
                    _schedule_flush()

            def _on_cache(done: int, total: int, month: int | None, phase: str):
                nonlocal cache_last_sent
                now = monotonic()
                if done not in (0, 1, total) and now - cache_last_sent < 0.25:
                    return
                cache_last_sent = now
                msg = (
                    f"同步行情缓存 · 共 {total} 个月"
                    if month is None
                    else f"同步行情缓存 {month} · {done}/{total} 个月"
                )
                transfer: dict[str, object] = {
                    "rows": done,
                    "total": total,
                    "unit": "month",
                    "phase": phase,
                }
                if month is not None:
                    transfer["cursor"] = str(month)
                ev: dict[str, object] = {
                    "kind": "progress",
                    "step": 0,
                    "message": msg,
                    "transfer": transfer,
                }
                if done >= total > 0:
                    ev["complete"] = True
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(_apply_cache, ev)

            try:
                await asyncio.to_thread(
                    warm_cache,
                    self.root,
                    plan["fields"],
                    (job["job_id"],) if plan["force_cache"] else (),
                    progress=_on_cache,
                    cancelled=lambda: (
                        cache_cancelled or run.stop.is_set() or self.busy()
                    ),
                )
            except asyncio.CancelledError:
                cache_cancelled = True
                await _wait_flush()
                await self._abort_prepared(
                    job, run, interrupted=True, message="服务关闭"
                )
                raise
            except CacheCancelledError:
                cache_cancelled = True
                await _wait_flush()
                await self._abort_prepared(
                    job,
                    run,
                    interrupted=not run.stop.is_set(),
                    message="行情正在更新，等待重试",
                )
                return
            except (
                RetryableFactorError,
                ValueError,
                RuntimeError,
                OSError,
                sqlite3.Error,
            ) as exc:
                cache_cancelled = True
                await _wait_flush()
                run.error_code = (
                    exc.code
                    if isinstance(exc, RetryableFactorError)
                    else "SQLITE_LOCKED"
                    if isinstance(exc, sqlite3.OperationalError)
                    else "ERROR"
                )
                run.error_message = str(exc)
                await self._abort_prepared(
                    job, run, message=str(exc) or "行情缓存预热失败"
                )
                return
            await _wait_flush()

        if run.stop.is_set():
            await self._abort_prepared(job, run)
            return
        if self.busy():
            await self._abort_prepared(
                job, run, interrupted=True, message="行情正在更新，等待重试"
            )
            return

        # Stage 1: Dynamic work-stealing across resident workers in <=6-month shards.
        shards = deque(split_month_shards(plan["dirty_months"], SHARD_MAX_MONTHS))
        total_months = len(plan["dirty_months"])
        worker_count = min(self.pool_size, len(shards))
        done_months = 0
        last_sent = 0.0
        shard_manifest: dict[int, tuple[str, dict]] = {}
        first_error: tuple[str, str] | None = None
        active_procs: dict[int, asyncio.subprocess.Process] = {}

        run.progress(
            {
                "kind": "progress",
                "step": 1,
                "message": f"开始并行计算 · 共 {total_months} 个月（{len(shards)} 个分片 · {worker_count} Worker）",
                "transfer": {
                    "rows": 0,
                    "total": total_months,
                    "unit": "month",
                    "phase": "compute",
                },
            }
        )
        _schedule_flush()

        def _report_compute(
            month: int,
            message: str,
            phase: str,
            *,
            force: bool = False,
            complete: bool = False,
        ):
            nonlocal last_sent
            now = monotonic()
            if not force and not complete and now - last_sent < 0.25:
                return
            last_sent = now
            ev: dict[str, object] = {
                "kind": "progress",
                "step": 1,
                "message": message,
                "transfer": {
                    "rows": done_months,
                    "total": total_months,
                    "unit": "month",
                    "cursor": str(month),
                    "phase": phase,
                },
            }
            if complete:
                ev["complete"] = True
            run.progress(ev)
            _schedule_flush()

        async def _consume(slot: int, shard_path: Path):
            nonlocal done_months, first_error
            proc = await self._ensure_child(slot)
            active_procs[slot] = proc
            if run.pid is None:
                run.pid = proc.pid
            assert proc.stdin is not None and proc.stdout is not None
            session_open = False

            async def _read_event():
                nonlocal first_error
                while True:
                    read_task = asyncio.create_task(proc.stdout.readline())
                    stop_task = asyncio.create_task(run.stop.wait())
                    try:
                        await asyncio.wait(
                            [read_task, stop_task],
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if run.stop.is_set():
                            read_task.cancel()
                            await asyncio.gather(read_task, return_exceptions=True)
                            await _shutdown_process(proc)
                            if self._pool[slot] is proc:
                                self._pool[slot] = None
                            return None
                        raw = read_task.result()
                    finally:
                        stop_task.cancel()
                        await asyncio.gather(stop_task, return_exceptions=True)
                    if not raw:
                        await proc.wait()
                        if self._pool[slot] is proc:
                            self._pool[slot] = None
                        if first_error is None:
                            first_error = (
                                "ERROR",
                                f"分片计算进程异常退出 ({proc.returncode})",
                            )
                        return None
                    text = raw.decode(errors="replace").strip()
                    if not text.startswith("SF_EVENT "):
                        continue
                    return json.loads(text.removeprefix("SF_EVENT "))

            try:
                open_payload = {
                    "shard_path": str(shard_path),
                    "spec": {
                        "version_id": plan["version_id"],
                        "formula": plan["formula"],
                        "bindings": plan["bindings"],
                        "state": plan["state"],
                        "upstream": plan["upstream"],
                    },
                }
                proc.stdin.write(
                    (
                        "SHARD_OPEN "
                        + json.dumps(open_payload, ensure_ascii=False)
                        + "\n"
                    ).encode()
                )
                await proc.stdin.drain()
                ready_ev = await _read_event()
                if ready_ev is None:
                    return
                if ready_ev.get("kind") != "session_ready":
                    if first_error is None:
                        first_error = (
                            str(ready_ev.get("code") or "ERROR"),
                            str(ready_ev.get("message") or "分片会话初始化失败"),
                        )
                    return
                session_open = True

                while shards and first_error is None:
                    if run.stop.is_set() or self.busy():
                        break
                    chunk_months = shards.popleft()
                    label = (
                        f"{chunk_months[0]}–{chunk_months[-1]}"
                        if len(chunk_months) > 1
                        else str(chunk_months[0])
                    )
                    self.slot_jobs[slot] = {
                        "job_id": job["job_id"],
                        "key": job["key"],
                        "run_id": run.id,
                        "shard": label,
                    }
                    proc.stdin.write(
                        (
                            "SHARD_RUN " + json.dumps({"months": chunk_months}) + "\n"
                        ).encode()
                    )
                    await proc.stdin.drain()

                    finished_shard = False
                    while True:
                        event = await _read_event()
                        if event is None:
                            return
                        kind = event.get("kind")
                        if kind == "shard_month":
                            done_months += 1
                            m = int(event["month"])
                            _report_compute(
                                m,
                                f"{m} · 已完成 {done_months}/{total_months} 个月",
                                "done",
                                force=done_months in (1, total_months),
                                complete=done_months == total_months,
                            )
                        elif kind == "shard_eval":
                            m = int(event["month"])
                            _report_compute(
                                m,
                                f"{m} · 计算 {event['label']} ({event['done']}/{event['total']} 日) · {done_months}/{total_months} 个月",
                                "compute",
                            )
                        elif kind == "shard_done":
                            for m_str, pair in event["manifest"].items():
                                shard_manifest[int(m_str)] = (pair[0], pair[1])
                            finished_shard = True
                            break
                        elif kind in ("shard_error", "error"):
                            if first_error is None:
                                first_error = (
                                    str(event.get("code") or "ERROR"),
                                    str(event.get("message") or "分片计算失败"),
                                )
                            return
                    if not finished_shard:
                        return
            finally:
                if (
                    session_open
                    and proc.returncode is None
                    and not run.stop.is_set()
                    and proc.stdin is not None
                    and not proc.stdin.is_closing()
                ):
                    try:
                        proc.stdin.write(b"SESSION_END\n")
                        await proc.stdin.drain()
                        while True:
                            raw = await asyncio.wait_for(proc.stdout.readline(), 3.0)
                            if not raw:
                                break
                            line = raw.decode(errors="replace").strip()
                            if (
                                line.startswith("SF_EVENT ")
                                and json.loads(line.removeprefix("SF_EVENT ")).get(
                                    "kind"
                                )
                                == "session_closed"
                            ):
                                break
                    except (OSError, TimeoutError, json.JSONDecodeError):
                        await _shutdown_process(proc)
                        if self._pool[slot] is proc:
                            self._pool[slot] = None
                self.slot_jobs.pop(slot, None)
                active_procs.pop(slot, None)

        try:
            with tempfile.TemporaryDirectory(prefix="stockfarm-shards-") as tmp_dir:
                shard_paths = [
                    Path(tmp_dir) / f"shard_{slot}.db" for slot in range(worker_count)
                ]
                tasks = [
                    asyncio.create_task(_consume(slot, shard_paths[slot]))
                    for slot in range(worker_count)
                ]
                try:
                    await asyncio.gather(*tasks)
                except asyncio.CancelledError:
                    interrupted = True
                    for t in tasks:
                        t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    for slot, proc in list(active_procs.items()):
                        await _shutdown_process(proc)
                        if self._pool[slot] is proc:
                            self._pool[slot] = None
                    raise
                await _wait_flush()

                if run.stop.is_set():
                    run.finish("cancelled", "进程已停止，未提交本次数据")
                    await run.flush_history()
                    return
                if first_error is not None:
                    run.error_code, run.error_message = first_error
                    run.finish("failed", run.error_message)
                    await run.flush_history()
                    return
                if self.busy():
                    run.error_code = "STALE_INPUT"
                    run.error_message = "行情正在更新，等待重算"
                    run.finish("failed", run.error_message)
                    await run.flush_history()
                    return

                # Stage 2: Merge shard DBs and atomically publish under publish_lock.
                async with self.publish_lock:
                    if run.stop.is_set():
                        run.finish("cancelled", "进程已停止，未提交本次数据")
                        await run.flush_history()
                        return
                    if self.busy() or not await asyncio.to_thread(
                        cursor_matches, self.root, plan["state"]
                    ):
                        run.error_code = "STALE_INPUT"
                        run.error_message = "行情已变化，等待重算"
                        run.finish("failed", run.error_message)
                        await run.flush_history()
                        return
                    run.state = "committing"
                    run.step = len(run.stages) - 1
                    run.log("正在合并分片并提交发布")
                    await run.flush_history()
                    with reg.catalog(self.root, True) as db:
                        db.execute(
                            "UPDATE factor_jobs SET state='committing' WHERE run_id=? AND state='running'",
                            (run.id,),
                        )
                    publish_plan = await asyncio.to_thread(
                        finalize_sharded_job,
                        self.root,
                        plan,
                        shard_paths,
                        shard_manifest,
                    )
                    await asyncio.to_thread(publish, self.root, publish_plan)
                    run.finish("succeeded", "事务已提交")
                    await run.flush_history()
        except asyncio.CancelledError:
            interrupted = True
            if run.state not in TERMINAL:
                run.finish("failed", "服务关闭")
                await run.flush_history()
            raise
        except Exception as exc:
            logger.exception("因子分片计算未完成 %s", run.id)
            if run.state not in TERMINAL:
                run.error_code = (
                    exc.code
                    if isinstance(exc, RetryableFactorError)
                    else "SQLITE_LOCKED"
                    if isinstance(exc, sqlite3.OperationalError)
                    else "ERROR"
                )
                run.error_message = str(exc)
                run.finish(
                    "unknown" if run.state == "committing" else "failed",
                    "提交期间进程异常，请核对数据版本"
                    if run.state == "committing"
                    else str(exc) or "分片计算失败",
                )
                await run.flush_history()
        finally:
            await _wait_flush()
            run.defer_history = False
            self._finalize_run(job, run, interrupted=interrupted)

    async def execute(self, job, child, slot: int | None = None, *, run=None):
        if run is None:
            run = self._start_run(job)
            if run is None:
                return
        if slot is not None:
            self.slot_jobs[slot] = {
                "job_id": job["job_id"],
                "key": job["key"],
                "run_id": run.id,
            }
        interrupted = False
        try:
            await self.manager.execute(
                run,
                COMMAND,
                self.env,
                timeout=None,
                session=child,
                can_commit=lambda: not self.busy(),
                commit_lock=self.publish_lock,
            )
        except asyncio.CancelledError:
            interrupted = True
            raise
        except Exception:
            logger.exception("因子计算未完成 %s", run.id)
        finally:
            if slot is not None:
                self.slot_jobs.pop(slot, None)
                if child.returncode is not None:
                    self._pool[slot] = None
            self._finalize_run(job, run, interrupted=interrupted)
