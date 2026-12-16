"""Single-event-loop supervisor. Only backend code can register worker commands."""

import asyncio
import json
import os
import signal
import time
from collections import deque
from copy import deepcopy
from uuid import uuid4

from stockfarm.storage.backends.sqlite import activity

from .performance import Performance
from .progress import (
    DIRECT_DONE,
    DOWNLOAD,
    PIPELINE_DONE,
    PIPELINE_IMPORT,
    RECONCILE,
    RECONCILED_DONE,
    TransferMetrics,
)
from .writes import WriteQueue

TERMINAL = {"succeeded", "cancelled", "failed", "unknown"}


def now():
    return time.time_ns() // 1_000_000


class Run:
    def __init__(self, name, trigger, stages, history=None, datasets=()):
        self.history = history
        self.id = uuid4().hex
        self.name = name
        self.trigger = trigger
        self.stages = stages
        self.datasets = datasets
        self.options = {}
        self.started_at = now()
        self.finished_at = None
        self.pid = None
        self.writer_pid = None
        self.state = "starting"
        self.step = 0
        self.transfers: dict[int, TransferMetrics] = {}
        self.logs = deque(maxlen=500)
        self.error_code = None
        self.error_message = None
        self.stop = asyncio.Event()
        self.defer_history = False
        self.pending_history = []
        self.history_lock = asyncio.Lock()
        self.log("任务已创建")

    def log(self, message, level="info", stamp=None):
        self.logs.append({"time": stamp or now(), "level": level, "message": message})
        if self.history:
            if self.defer_history:
                self.pending_history.append((deepcopy(self.summary()), self.logs[-1]))
            else:
                self.history.record(self.summary(), self.logs[-1])

    async def flush_history(self):
        async with self.history_lock:
            if not self.pending_history:
                return
            records, self.pending_history = self.pending_history, []
            write = asyncio.create_task(
                asyncio.to_thread(self.history.record_many, records)
            )
            cancelled = None
            # Keep ordering and ownership until the transaction has actually ended.
            while not write.done():
                try:
                    await asyncio.wait({write})
                except asyncio.CancelledError as exc:
                    cancelled = exc
            try:
                write.result()
            except Exception:
                self.pending_history[:0] = records
                raise
            if cancelled is not None:
                raise cancelled

    def summary(self):
        return {
            "id": self.id,
            "name": self.name,
            "trigger": self.trigger,
            "pid": self.pid,
            "writer_pid": self.writer_pid,
            "state": self.state,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "step": self.step,
            "stages": self.stages,
            "datasets": self.datasets,
            "options": self.options,
            "transfers": self.transfers,
            "last": self.logs[-1]["message"],
        }

    def progress(self, event):
        self.step = event["step"]
        stamp = now()
        if "transfer" in event:
            metric = event["transfer"]
            if self.step not in self.transfers:
                self.transfers[self.step] = {"started_at": stamp, **metric}
            else:
                current = self.transfers[self.step]
                current.update(metric, received_at=stamp)
        if event.get("complete") and self.step in self.transfers:
            current = self.transfers[self.step]
            current.update(finished_at=stamp, total=current["rows"])

        self.log(event["message"], stamp=stamp)

    def cancel(self):
        if self.state in TERMINAL or self.state == "committing":
            return False
        if not self.stop.is_set():
            self.state = "cancelling"
            self.log("已收到取消请求，等待进程退出", "warning")
            self.stop.set()
        return True

    def finish(self, state, message):
        self.state = state
        self.finished_at = now()
        if state == "succeeded":
            self.step = len(self.stages)
        self.log(message, "error" if state in {"failed", "unknown"} else "info")


class ProcessManager:
    def __init__(self, history):
        self.history = history
        self.runs = {}
        self.performance = Performance(history.path.parent)
        self.writes = WriteQueue()

    def register(self, name, trigger, stages, datasets=()):
        finished = [key for key, run in self.runs.items() if run.state in TERMINAL]
        for key in finished[:-99]:
            del self.runs[key]
        run = Run(name, trigger, stages, self.history, datasets)
        self.runs[run.id] = run
        return run

    async def execute(
        self,
        run,
        command,
        env,
        timeout=600,
        *,
        session=None,
        can_commit=None,
        commit_lock=None,
    ):
        process = session
        diagnostics = None
        watching = None
        deferred_cancel = None
        run.defer_history = True
        try:
            if session is not None:
                process.stdin.write((run.id + "\n").encode())
                await process.stdin.drain()
            else:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    env=env,
                    start_new_session=os.name == "posix",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            if session is None:
                diagnostics = asyncio.create_task(_diagnostics(process, run))
            run.pid = process.pid
            if not run.stop.is_set():
                run.state = "running"
            run.log(f"进程已启动 · PID {run.pid}")
            await run.flush_history()
            watching = asyncio.create_task(
                _watch(process, run, self.writes, can_commit, commit_lock)
            )
            try:
                completed = await asyncio.wait_for(asyncio.shield(watching), timeout)
            except asyncio.CancelledError as exc:
                if run.state != "committing":
                    raise
                # Keep consuming the authorized receipt during application shutdown.
                completed = await asyncio.wait_for(asyncio.shield(watching), 5)
                deferred_cancel = exc
            if session is not None and not run.stop.is_set() and completed != run.id:
                raise RuntimeError("子进程未确认任务结果")
            daily = run.datasets == ("bars_1d",)
            financial = run.datasets == ("financial",)
            if run.stop.is_set():
                run.finish(
                    "cancelled",
                    "进程已停止，已提交的数据保留"
                    if daily or financial
                    else "进程已停止，未提交本次数据",
                )
            elif financial:
                metric = run.transfers.get(1, {})
                if (
                    process.returncode
                    or run.step != 2
                    or metric.get("rows") != metric.get("total")
                ):
                    raise RuntimeError("财务回补中断，已提交批次保留，请查看日志")
                run.finish(
                    "succeeded",
                    f"财务回补完成 · 匹配 {metric['records']:,} 条，新写 {metric['committed']:,} 条",
                )
            elif daily:
                reconcile = run.options.get(
                    "strategy"
                ) == "stock" and not run.options.get("symbol")
                source = run.options.get("source")
                combined = source == "bootstrap"
                step = (
                    PIPELINE_IMPORT
                    if combined
                    else RECONCILE
                    if reconcile
                    else DOWNLOAD
                )
                done = (
                    PIPELINE_DONE
                    if combined
                    else RECONCILED_DONE
                    if reconcile
                    else DIRECT_DONE
                )
                metric = run.transfers.get(step, {})
                if (
                    process.returncode
                    or run.step != done
                    or (combined or source == "qlib")
                    and not metric.get("release")
                    or metric.get("rows") != metric.get("total")
                ):
                    raise RuntimeError("回补未完成，已提交的数据保留，请查看日志")
                run.finish(
                    "succeeded",
                    f"Qlib {metric['release']} · 新写因子 {metric['factors']:,} 条 · 指标 {metric['records']:,} 条 · 未匹配 {metric['missing']} 只"
                    if combined or source == "qlib"
                    else f"整包已写入 {metric['bars']:,} 条日 K · 未匹配 {metric['missing']} 只"
                    if run.options.get("source") == "tdx"
                    else f"{run.options['symbol']} 日 K 已同步"
                    if run.options.get("symbol")
                    else "股票已分批入库，交易日已核对"
                    if run.options.get("strategy") == "stock"
                    else "已按交易日提交",
                )
            elif process.returncode or run.state != "committing":
                raise RuntimeError(f"进程退出码 {process.returncode}，未确认提交结果")
            else:
                run.finish("succeeded", "事务已提交")
        except (Exception, asyncio.CancelledError) as exc:
            if watching is not None and not watching.done():
                watching.cancel()
                await asyncio.gather(watching, return_exceptions=True)
            if process and process.returncode is None:
                await _terminate(process)
            if run.state == "committing":
                run.finish("unknown", "提交期间进程异常，请核对数据版本")
            else:
                run.finish(
                    "failed",
                    "下载超时"
                    if isinstance(exc, TimeoutError)
                    else str(exc) or "服务关闭",
                )
            raise

        finally:
            if diagnostics is not None:
                diagnostics.cancel()
                await asyncio.gather(diagnostics, return_exceptions=True)
            try:
                await run.flush_history()
            finally:
                run.defer_history = False
        if deferred_cancel is not None:
            raise deferred_cancel


async def _diagnostics(process, run):
    async for raw in process.stderr:
        if message := raw.decode(errors="replace").strip():
            run.log(message)
            await run.flush_history()


async def _terminate(process):
    if process.returncode is None:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
    if process.stdin:
        process.stdin.close()
    await process.stdout.read()
    await process.wait()


async def _watch(process, run, writes, can_commit=None, commit_lock=None):
    reader = asyncio.create_task(_read(process, run, writes, can_commit, commit_lock))
    cancel = asyncio.create_task(run.stop.wait())
    try:
        await asyncio.wait([reader, cancel], return_when=asyncio.FIRST_COMPLETED)
        if run.stop.is_set():
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await _terminate(process)
        else:
            return await reader
    finally:
        reader.cancel()
        cancel.cancel()
        await asyncio.gather(reader, cancel, return_exceptions=True)


async def _read(process, run, writes, can_commit=None, commit_lock=None):
    reads = changes = 0
    locked = False
    try:
        async for raw in process.stdout:
            try:
                text = raw.decode(errors="replace").strip()
                if not text.startswith("SF_EVENT "):
                    if text:
                        run.log(text)
                    continue
                event = json.loads(text.removeprefix("SF_EVENT "))
                if run.stop.is_set():
                    continue
                if event["kind"] == "published":
                    if run.state != "committing" or event.get("run_id") != run.id:
                        raise RuntimeError("无效的发布确认")
                    return run.id
                if event["kind"] == "error":
                    run.error_code = event.get("code")
                    run.error_message = event.get("message")
                    run.log(run.error_message or "执行失败", "error")
                    continue
                if event["kind"] == "financial_writer":
                    run.writer_pid = event["pid"]
                elif event["kind"] == "write":
                    await writes.relay(run, process, event["size"])
                elif event["kind"] in ("commit", "day_commit"):
                    if run.state != "running":
                        raise RuntimeError("Invalid commit request")
                    if event["kind"] == "commit" and commit_lock is not None:
                        await commit_lock.acquire()
                        locked = True
                        if run.stop.is_set():
                            continue
                    if (
                        event["kind"] == "commit"
                        and can_commit is not None
                        and not can_commit()
                    ):
                        process.stdin.write(b"RETRY\n")
                        await process.stdin.drain()
                        if locked:
                            commit_lock.release()
                            locked = False
                        continue
                    # No await between checking cancellation and granting the commit.
                    if event["kind"] == "commit":
                        run.state = "committing"
                        if run.datasets == ("factor",):
                            run.step = len(run.stages) - 1
                        run.log("已授权提交，等待数据库确认")
                    process.stdin.write(b"COMMIT\n")
                    await process.stdin.drain()
                else:
                    if "sqlite" in event:
                        r, w = event["sqlite"]
                        activity.add(r - reads, w - changes)
                        reads, changes = r, w
                    run.progress(event)
            finally:
                await run.flush_history()
        await process.wait()
    finally:
        if locked:
            commit_lock.release()
