"""Persistent DAG job queue with a resident multi-worker calculation pool."""

import asyncio
import contextvars
import json
import logging
import os
import signal
import sys
from collections import deque
from contextlib import asynccontextmanager, suppress
from time import monotonic

from stockfarm.services.factors.engine import warm_cache
from stockfarm.services.factors.formula import FIELDS, parse
from stockfarm.services.factors.market import calendar
from stockfarm.services.factors.results import collect
from stockfarm.services.processes.manager import TERMINAL
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import cursor

logger = logging.getLogger("uvicorn.error")
COMMAND = [sys.executable, "-u", "-m", "stockfarm.workers.factors.compute"]


def default_workers() -> int:
    raw = os.getenv("STOCKFARM_FACTOR_WORKERS")
    if raw is not None:
        return max(1, min(8, int(raw)))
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
        self.pool_size = max(
            1, min(8, workers if workers is not None else default_workers())
        )
        self.idle_timeout = idle_timeout
        self.wake = asyncio.Event()
        self.wake.set()
        self.lock = asyncio.Lock()
        self.readers = ReaderGate()
        self.diagnosis_lock = asyncio.Lock()
        self.publish_lock = asyncio.Lock()
        self.active_runs: dict[str, object] = {}
        self._current_override = None
        self._pool: list[asyncio.subprocess.Process | None] = [None] * self.pool_size
        self.previewing = False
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
                        if not self.active_runs:
                            await self.close_pool()
                    continue
                try:
                    await self.process_queue()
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
                            # Pre-sync columnar market cache once before fanning out
                            # concurrent read-only workers, avoiding write-lock contention.
                            if needed_fields and (len(jobs) > 1 or need_force):
                                await asyncio.to_thread(
                                    warm_cache,
                                    self.root,
                                    needed_fields,
                                    tuple(
                                        j["job_id"] for j in jobs if j["mode"] == "full"
                                    )
                                    if need_force
                                    else (),
                                )
                            for job in jobs:
                                if self.busy():
                                    break
                                slot = free_slots.popleft()
                                child = await self._ensure_child(slot)
                                in_flight.add(job["version_id"])
                                task = asyncio.create_task(
                                    self.execute(job, child, slot)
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

    async def execute(self, job, child, slot: int | None = None):
        with reg.catalog(self.root, True) as db:
            if reg.job_info(db, job["job_id"])["state"] != "queued":
                return
            run = self.manager.register(
                "因子 · " + job["key"], "因子队列", ["计算与校验", "发布"], ("factor",)
            )
            run.options = {"source": "factor", "job_id": job["job_id"]}
            self.active_runs[job["job_id"]] = run
            db.execute(
                "UPDATE factor_jobs SET run_id=?,state='running' WHERE id=?",
                (run.id, job["job_id"]),
            )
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
            self.active_runs.pop(job["job_id"], None)
            if slot is not None and child.returncode is not None:
                self._pool[slot] = None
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
