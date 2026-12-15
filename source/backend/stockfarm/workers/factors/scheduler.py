"""Persistent job queue with event-driven catch-up and dependency ordering."""

import asyncio
import json
import logging
import os
import sys
from contextlib import suppress

from stockfarm.services.factors.market import calendar
from stockfarm.services.factors.results import collect
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import cursor

logger = logging.getLogger("uvicorn.error")
COMMAND = [sys.executable, "-u", "-m", "stockfarm.workers.factors.compute"]


def recover(root):
    with reg.catalog(root, True) as db:
        db.execute("""UPDATE factor_jobs SET state=CASE
            WHEN EXISTS(SELECT 1 FROM factor_releases r WHERE r.run_id=factor_jobs.run_id)
            THEN 'succeeded' ELSE 'queued' END WHERE state IN ('committing','running')""")


def next_job(root, auto):
    with reg.catalog(root) as db:
        if not db.execute("SELECT 1 FROM factors LIMIT 1").fetchone():
            return None
    with store(root) as market:
        status = calendar(market)[1]
        if not status["ready"]:
            return None
        target = json.dumps(status["input_cursor"])
    with reg.catalog(root, True) as db:
        items = reg.versions(db)
        stale = reg.stale_versions(items, status)
        versions = {v["id"]: v for v in items}
        active = {
            v: j
            for v, j in db.execute(
                "SELECT version_id,id FROM factor_jobs WHERE state IN ('queued','blocked') ORDER BY rowid DESC"
            )
        }

        def visit(v):
            job = active.get(v)
            if not job and v not in stale:
                return None
            if not job:
                if db.execute(
                    "SELECT 1 FROM factor_jobs WHERE version_id=? AND target=? AND state IN ('cancelled','failed') AND rowid=(SELECT max(rowid) FROM factor_jobs WHERE version_id=?)",
                    (v, target, v),
                ).fetchone():
                    return None
                job = active[v] = reg.enqueue(db, v, target=target)
            for dep in reg.dependencies(db, v).values():
                if dep in stale or dep in active:
                    db.execute(
                        "UPDATE factor_jobs SET state='blocked',error=? WHERE id=?",
                        ("等待上游 " + versions[dep]["key"], job),
                    )
                    return visit(dep)
            return job

        roots = list(reversed(active))
        if auto:
            roots.extend(
                v
                for v, r in versions.items()
                if r["default_version_id"] == v
                and r["auto_update"]
                and not r["archived"]
            )
        for v in roots:
            job = visit(v)
            if job:
                db.execute(
                    "UPDATE factor_jobs SET target=?,state='queued',error=NULL WHERE id=?",
                    (target, job),
                )
                return reg.job_info(db, job)
    return None


class FactorWorker:
    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.manager = scheduler.manager
        self.root = scheduler.path.parent
        self.auto = os.getenv("STOCKFARM_FACTOR_AUTO", "1") != "0"
        self.wake = asyncio.Event()
        self.wake.set()
        self.lock = asyncio.Lock()
        self.readers = asyncio.Lock()
        self.current = None
        self.previewing = False
        self.env = {
            **os.environ,
            "STOCKFARM_DATA_DIR": str(self.root),
            "OPENBLAS_NUM_THREADS": "1",
            "VECLIB_MAXIMUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
        }

    def busy(self):
        s = self.scheduler
        return s.running or s.requested.is_set() or bool(s.jobs.keys() - {"f10"})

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
                if self.busy() or response["input_cursor"] != cursor(db):
                    raise ValueError("行情已变化，请重新试算")
            return response
        finally:
            self.previewing = False

    async def drain(self):
        if self.current:
            self.current.cancel()
        async with self.lock:
            while self.previewing:
                await asyncio.sleep(0.05)

    async def run(self):
        async with self.lock, self.readers:
            await asyncio.to_thread(recover, self.root)
            try:
                await asyncio.to_thread(collect, self.root, True)
            except Exception:
                logger.exception("未完成因子结果清理，保留待删记录供下次重试")
        while True:
            await self.wake.wait()
            self.wake.clear()
            try:
                await self.process_queue()
            except Exception:
                logger.exception("因子队列异常")
                await asyncio.sleep(2)
                self.wake.set()

    async def process_queue(self):
        """Reuse a child only until the queue empties or market updates take priority."""
        child = None
        try:
            while not self.busy():
                async with self.lock:
                    job = await asyncio.to_thread(next_job, self.root, self.auto)
                    if not job or self.busy():
                        return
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
                    if self.busy():
                        return
                    await self.execute(job, child)
        finally:
            if child and child.returncode is None:
                child.stdin.close()
                await child.wait()

    async def execute(self, job, child):
        with reg.catalog(self.root, True) as db:
            if reg.job_info(db, job["job_id"])["state"] != "queued":
                return
            run = self.manager.register(
                "因子 · " + job["key"], "因子队列", ["计算与校验", "发布"], ("factor",)
            )
            run.options = {"source": "factor", "job_id": job["job_id"]}
            self.current = run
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
            )
        except asyncio.CancelledError:
            interrupted = True
            raise
        except Exception:
            logger.exception("因子计算未完成 %s", run.id)
        finally:
            self.current = None
            with reg.catalog(self.root, True) as db:
                info = reg.job_info(db, job["job_id"])
                if info["state"] == "succeeded":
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
                    if interrupted or "offline" in self.scheduler.jobs or retryable:
                        state = "queued"
                    elif run.stop.is_set():
                        state = "cancelled"
                    db.execute(
                        "UPDATE factor_jobs SET state=?,error=? WHERE run_id=?",
                        (state, error if state == "failed" else None, run.id),
                    )
