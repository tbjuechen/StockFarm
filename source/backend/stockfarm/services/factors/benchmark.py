"""Live worker load telemetry and isolated temporary factor benchmarks."""

import asyncio
import json
import os
import signal
import sqlite3
import tempfile
import time
from bisect import bisect_left
from collections import deque
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, perf_counter
from uuid import uuid4

import psutil
import zstandard as zstd

from stockfarm.services.processes.performance import database_bytes
from stockfarm.storage.repositories import factors as registry
from stockfarm.storage.repositories import tiles
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import cursor

from . import panel_cache
from .calculate import evaluate
from .engine import SHARD_MAX_MONTHS, SlidingPanel, split_month_shards
from .formula import FIELDS, parse
from .identity import listings
from .market import Market, calendar, checked_days


@dataclass(frozen=True)
class BenchmarkTemplate:
    id: str
    level: str
    name: str
    formula: str
    description: str

    def serialize(self) -> dict[str, object]:
        tree = parse(self.formula)
        return {
            "id": self.id,
            "level": self.level,
            "name": self.name,
            "formula": self.formula,
            "description": self.description,
            "history": tree.history,
            "fields": sorted(tree.names.intersection(FIELDS)),
            "cross": tree.cross,
        }


TEMPLATES: dict[str, BenchmarkTemplate] = {
    t.id: t
    for t in (
        BenchmarkTemplate(
            id="light",
            level="轻度",
            name="轻度 · 20 日滞后动量",
            formula="RET(adj_close, 20)",
            description="纯向量化滞后收益率，低 CPU 占用，用于测量行情读取、解压与分块写盘基线。",
        ),
        BenchmarkTemplate(
            id="medium",
            level="中度",
            name="中度 · 双均线偏离截面排名",
            formula="RANK(MA(adj_close, 20) / MA(adj_close, 60) - 1)",
            description="20/60 日滚动均线叠加全市场截面排名，代表典型量价截面因子的综合负载。",
        ),
        BenchmarkTemplate(
            id="heavy",
            level="重度",
            name="重度 · 双层 60 日量价相关时序排名",
            formula="RANK(TS_RANK(CORR(RET(adj_close, 1), volume, 60), 60))",
            description="60 日量价滚动相关再套 60 日时序排名与截面排名，高 CPU 密集型极限压测。",
        ),
    )
}


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _emit(payload: dict[str, object]) -> None:
    print("SF_EVENT", json.dumps(payload, ensure_ascii=False), flush=True)


class BenchmarkSession:
    """Reusable read-only handles and compressor for one benchmark run in a worker."""

    def __init__(self, root: Path, payload: dict[str, object]):
        self.root = root
        self.formula = str(payload["formula"])
        self.include_write = bool(payload.get("include_write", True))
        self.use_cache = bool(payload.get("use_cache", True))
        self.temp_dir = Path(str(payload["temp_dir"]))
        self.shard_path = payload.get("shard_path")
        self.tree = parse(self.formula)
        self.fields = self.tree.names.intersection(FIELDS)
        self._stack = ExitStack()
        self.cached = None
        self.reader = None
        self.cache_hit = False
        self.out = None
        self.compressor = zstd.ZstdCompressor(level=1, threads=0)
        self._panel = SlidingPanel(self.tree.history)
        self._shards_written = 0
        try:
            with store(root) as market:
                market.execute("BEGIN")
                self.days = checked_days(market)
                state = cursor(market)
                active_sec = {s.security for s in listings(market)}
            self.groups: dict[int, list[int]] = {}
            for d in self.days:
                self.groups.setdefault(d // 100, []).append(d)
            all_months = list(self.groups.keys())
            self.month_pos = {m: idx for idx, m in enumerate(all_months)}

            slots_map = None
            with suppress(sqlite3.Error, OSError), registry.catalog(root) as db:
                slots_map = dict(
                    db.execute("SELECT security_id,slot_id FROM security_slots")
                )
            if self.use_cache and slots_map and active_sec.issubset(slots_map):
                candidate = self._stack.enter_context(
                    panel_cache.preview_reader(
                        root, state, self.days, max(slots_map.values()) + 1, self.fields
                    )
                )
                if candidate is not None:
                    self.cached = candidate
                    self.cache_hit = True
            if self.cached is None:
                market = self._stack.enter_context(store(root))
                market.execute("PRAGMA cache_size=-131072")
                market.execute("BEGIN")
                self.reader = Market(
                    market, self.days, self.fields, slots=slots_map or None
                )
            if self.include_write:
                if self.shard_path:
                    self.out = self._stack.enter_context(
                        tiles.blocks_at(
                            Path(str(self.shard_path)), True, ephemeral=True
                        )
                    )
                else:
                    self.out = self._stack.enter_context(
                        tiles.blocks_at(
                            tiles.path(self.temp_dir, registry.uid()),
                            True,
                            ephemeral=True,
                        )
                    )
        except BaseException:
            self._stack.close()
            raise

    def run_shard(
        self,
        target_months: list[int],
        *,
        emit_month_events: bool = True,
    ) -> dict[str, object]:
        total_start = perf_counter()
        read_s = 0.0
        eval_s = 0.0
        write_s = 0.0
        total_days = 0
        stocks = 0
        total = len(target_months)
        self._panel.reset()
        previous_idx: int | None = None
        last_sent = 0.0

        def _maybe_report(done: int, month: int, phase: str, force: bool = False):
            nonlocal last_sent
            now = monotonic()
            if not force and now - last_sent < 0.2:
                return
            last_sent = now
            _emit(
                {
                    "kind": "bench_progress",
                    "done": done,
                    "total": total,
                    "month": month,
                    "phase": phase,
                }
            )

        if self.out is not None and self._shards_written >= 8:
            with self.out:
                self.out.execute("DELETE FROM tiles")
            self._shards_written = 0

        batch_direct = (
            self.cached is None
            and len(target_months) > 1
            and all(
                self.month_pos[target_months[i]]
                == self.month_pos[target_months[i - 1]] + 1
                for i in range(1, len(target_months))
            )
        )
        shard_inputs = None
        shard_mask = None
        offset = 0
        if batch_direct:
            first_dates = self.groups[target_months[0]]
            first = bisect_left(self.days, first_dates[0])
            prefix = self.days[max(0, first - self.tree.history) : first]
            shard_days = list(prefix)
            for m in target_months:
                shard_days.extend(self.groups[m])
            t0 = perf_counter()
            shard_inputs, shard_mask = self.reader.read(shard_days)
            read_s += perf_counter() - t0
            stocks = shard_mask.shape[1]
            offset = len(prefix)

        with self.out if self.out is not None else ExitStack():
            for count, month in enumerate(target_months, 1):
                dates = self.groups[month]
                pos = self.month_pos[month]
                if batch_direct:
                    assert shard_inputs is not None and shard_mask is not None
                    hi = offset + len(dates)
                    lo = max(0, offset - self.tree.history)
                    tail_inputs = {
                        k: (v[lo:hi], w[lo:hi]) for k, (v, w) in shard_inputs.items()
                    }
                    tail_mask = shard_mask[lo:hi]
                    offset = hi
                else:
                    continuous = previous_idx is not None and pos == previous_idx + 1
                    chunk = dates
                    if not continuous:
                        first = bisect_left(self.days, dates[0])
                        chunk = (
                            self.days[max(0, first - self.tree.history) : first] + dates
                        )

                    t0 = perf_counter()
                    if self.cached is not None:
                        inputs, mask = self.cached.read(chunk)
                    else:
                        inputs, mask = self.reader.read(chunk)
                    tail_inputs, tail_mask = self._panel.push(
                        inputs, mask, continuous=continuous
                    )
                    read_s += perf_counter() - t0
                    stocks = mask.shape[1]

                eval_start = len(tail_mask) - len(dates)
                t1 = perf_counter()
                values, why = evaluate(
                    self.tree,
                    tail_inputs,
                    tail_mask,
                    start=eval_start,
                    trim=True,
                    progress=lambda label, sd, st, _c=count - 1, _m=month: (
                        _maybe_report(_c, _m, f"计算 {label} ({sd}/{st})")
                    ),
                )
                eval_s += perf_counter() - t1

                t2 = perf_counter()
                stats = tiles.summary(dates, values, why, tail_mask[-len(dates) :])
                if self.out is not None:
                    block = registry.uid()
                    tiles.save(
                        self.out,
                        block,
                        stats,
                        values,
                        why,
                        compressor=self.compressor,
                        commit=False,
                    )
                    tiles.verify(self.out, block, stats)
                write_s += perf_counter() - t2

                total_days += len(dates)
                previous_idx = pos
                if emit_month_events:
                    _emit({"kind": "bench_month", "month": month})
                else:
                    _maybe_report(count, month, "已完成", force=count in (1, total))

        if self.out is not None:
            self._shards_written += 1

        result = {
            "kind": "bench_result",
            "cache_hit": self.cache_hit,
            "months": len(target_months),
            "days": total_days,
            "stocks": stocks,
            "read_ms": round(read_s * 1000, 1),
            "eval_ms": round(eval_s * 1000, 1),
            "write_ms": round(write_s * 1000, 1),
            "total_ms": round((perf_counter() - total_start) * 1000, 1),
        }
        _emit(result)
        return result

    def close(self) -> None:
        self._stack.close()


def run_worker_benchmark(root: Path, payload: dict[str, object]) -> dict[str, object]:
    """Execute one isolated benchmark pass (full or 6-month shard) in a worker."""
    session = BenchmarkSession(root, payload)
    try:
        month_limit = int(payload.get("months") or 0)
        explicit_months = payload.get("months_list")
        all_months = list(session.groups.keys())
        if explicit_months is not None:
            target_months = [
                int(m) for m in explicit_months if int(m) in session.groups
            ]
        else:
            target_months = (
                all_months[-month_limit:]
                if month_limit > 0 and len(all_months) > month_limit
                else all_months
            )
            _emit(
                {
                    "kind": "bench_progress",
                    "done": 0,
                    "total": len(target_months),
                    "month": target_months[0] if target_months else None,
                    "phase": "准备数据",
                }
            )
        return session.run_shard(
            target_months, emit_month_events=explicit_months is not None
        )
    finally:
        session.close()


class ProcessSampler:
    """Non-blocking per-PID CPU% and RSS sampler backed by monotonic deltas."""

    def __init__(self) -> None:
        self._prev: dict[tuple[int, float], tuple[float, float, float | None]] = {}

    def sample(self, pids: list[int]) -> dict[int, dict[str, object]]:
        now = monotonic()
        result: dict[int, dict[str, object]] = {}
        seen: set[tuple[int, float]] = set()
        for pid in dict.fromkeys(pids):
            try:
                proc = psutil.Process(pid)
                with proc.oneshot():
                    key = (pid, proc.create_time())
                    cpu_times = proc.cpu_times()
                    cpu_total = cpu_times.user + cpu_times.system
                    rss = proc.memory_info().rss
                    threads = proc.num_threads()
            except (psutil.Error, OSError):
                continue
            seen.add(key)
            prev = self._prev.get(key)
            cpu_pct: float | None = prev[2] if prev is not None else None
            if prev is not None:
                dt = now - prev[0]
                if dt >= 0.15:
                    cpu_pct = round(max(0.0, (cpu_total - prev[1]) / dt * 100.0), 1)
                    self._prev[key] = (now, cpu_total, cpu_pct)
            else:
                self._prev[key] = (now, cpu_total, None)
            result[pid] = {
                "cpu_percent": cpu_pct,
                "rss": rss,
                "threads": threads,
            }
        # Prune exited process keys to prevent unbounded growth.
        for key in list(self._prev):
            if key not in seen and now - self._prev[key][0] > 30:
                self._prev.pop(key, None)
        return result


def cache_status(
    root: Path, *, warming: dict[str, object] | None = None
) -> dict[str, object]:
    """Read-only summary of the shared columnar panel cache (_market.db)."""
    common_fields = list(panel_cache.COMMON_BASE_FIELDS)
    cache_file = panel_cache.path(root)
    if not cache_file.exists():
        return {
            "exists": False,
            "bytes": 0,
            "fresh": False,
            "months": 0,
            "mult_ready_months": 0,
            "fields": [],
            "common_fields": common_fields,
            "missing_common_fields": common_fields,
            "common_ready": False,
            "warming": warming,
            "width": 0,
        }
    size = database_bytes(cache_file) or 0
    info: dict[str, object] = {
        "exists": True,
        "bytes": size,
        "fresh": False,
        "months": 0,
        "mult_ready_months": 0,
        "fields": [],
        "common_fields": common_fields,
        "missing_common_fields": common_fields,
        "common_ready": False,
        "warming": warming,
        "width": 0,
    }
    try:
        with panel_cache._connect(root, write=False) as db:
            meta = db.execute(
                "SELECT cursor,first_date,last_date,width FROM meta WHERE singleton=1"
            ).fetchone()
            months_count = db.execute("SELECT count(*) FROM months").fetchone()[0]
            mult_ready = db.execute(
                "SELECT count(*) FROM months WHERE mult_ready=1 AND mult_zstd IS NOT NULL"
            ).fetchone()[0]
            cached_fields = [
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT field FROM fields ORDER BY field"
                )
            ]
            field_counts = dict(
                db.execute("SELECT field, count(*) FROM fields GROUP BY field")
            )
            missing_common = [
                f
                for f in common_fields
                if months_count == 0 or field_counts.get(f, 0) < months_count
            ]
            fresh = False
            if meta:
                with store(root) as market:
                    market.execute("BEGIN")
                    fresh = meta[0] == json.dumps(cursor(market))
            info.update(
                fresh=fresh,
                months=months_count,
                mult_ready_months=mult_ready,
                fields=cached_fields,
                missing_common_fields=missing_common,
                common_ready=bool(
                    fresh
                    and months_count > 0
                    and mult_ready >= months_count
                    and not missing_common
                ),
                width=meta[3] if meta else 0,
            )
    except (ValueError, sqlite3.Error, OSError):
        pass
    return info


def queue_status(root: Path) -> dict[str, int]:
    counts = {"running": 0, "queued": 0, "blocked": 0, "committing": 0, "failed": 0}
    try:
        with registry.catalog(root) as db:
            for state, total in db.execute(
                """SELECT j.state, count(*) FROM factor_jobs j
                WHERE j.rowid IN (SELECT max(rowid) FROM factor_jobs GROUP BY version_id)
                GROUP BY j.state"""
            ):
                if state in counts:
                    counts[state] = total
    except (sqlite3.Error, OSError):
        pass
    return counts


async def _kill_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    with suppress(ProcessLookupError, OSError):
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    with suppress(Exception):
        await proc.wait()


class FactorBenchmark:
    """Manage live worker telemetry and one active temporary benchmark run."""

    def __init__(self, worker) -> None:
        self.worker = worker
        self.sampler = ProcessSampler()
        self.active: dict[str, object] | None = None
        self.history: deque[dict[str, object]] = deque(maxlen=10)
        self._task: asyncio.Task | None = None
        self._procs: list[tuple[int, asyncio.subprocess.Process]] = []
        self._cancel_event: asyncio.Event | None = None

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def snapshot(self) -> dict[str, object]:
        slots = self.worker.slot_snapshot()
        pids = [s["pid"] for s in slots if s.get("pid") and s.get("alive")]
        metrics = self.sampler.sample(pids)
        for slot in slots:
            pid = slot.get("pid")
            stat = metrics.get(pid) if pid else None
            slot["cpu_percent"] = stat["cpu_percent"] if stat else None
            slot["rss"] = stat["rss"] if stat else None
            slot["threads"] = stat["threads"] if stat else None

        active_copy = None
        if self.active is not None:
            active_copy = {
                **self.active,
                "elapsed_ms": max(0, _now_ms() - int(self.active["started_at"])),
            }

        perf = self.worker.manager.performance.snapshot()
        return {
            "system": {
                "cpu_count": os.cpu_count() or 1,
                "cpu": perf.get("cpu") if perf else None,
                "memory": perf.get("memory") if perf else None,
                "memory_total": perf.get("memory_total") if perf else None,
                "service_cpu": perf.get("service_cpu") if perf else None,
                "service_rss": perf.get("rss") if perf else None,
            },
            "pool": {
                "pool_size": self.worker.pool_size,
                "max_pool_size": max(1, min(16, os.cpu_count() or 4)),
                "idle_timeout": self.worker.idle_timeout,
                "auto": self.worker.auto,
                "busy": self.worker.busy(),
                "slots": slots,
            },
            "queue": queue_status(self.worker.root),
            "cache": cache_status(self.worker.root, warming=self.worker.cache_warming),
            "templates": [t.serialize() for t in TEMPLATES.values()],
            "active": active_copy,
            "history": list(self.history),
        }

    async def start(
        self,
        template_id: str,
        *,
        months: int = 12,
        factor_count: int = 1,
        include_write: bool = True,
        use_cache: bool = True,
    ) -> dict[str, object]:
        if template_id not in TEMPLATES:
            raise ValueError("未知压测模板")
        if months not in (0, 12, 36, 60):
            raise ValueError("历史范围仅支持 12、36、60 个月或全历史")
        if not 1 <= factor_count <= 100:
            raise ValueError("压测因子数量须在 1 到 100 之间")
        if self.is_running():
            raise ValueError("已有压测正在运行，请等待完成或先停止")
        if self.worker.has_active():
            raise ValueError("常驻 Worker 正在执行因子队列，请等待当前任务完成后再压测")
        if self.worker.busy():
            raise ValueError("行情正在更新，请稍后再试")
        with store(self.worker.root) as db:
            db.execute("BEGIN")
            status = calendar(db)[1]
            if not status["ready"]:
                raise ValueError(status["message"])

        tpl = TEMPLATES[template_id]
        run_id = uuid4().hex[:12]
        started_at = _now_ms()
        self._cancel_event = asyncio.Event()
        self.active = {
            "id": run_id,
            "state": "running",
            "template_id": tpl.id,
            "template_name": tpl.name,
            "level": tpl.level,
            "formula": tpl.formula,
            "months": months,
            "factor_count": factor_count,
            "done_factors": 0,
            "total_months": 0,
            "done_months": 0,
            "total_shards": 0,
            "done_shards": 0,
            "pool_workers": self.worker.pool_size,
            "include_write": include_write,
            "use_cache": use_cache,
            "started_at": started_at,
            "overall_percent": 0.0,
            "peak_rss": 0,
            "peak_cpu": 0.0,
        }
        self._task = asyncio.create_task(
            self._run_suite(
                tpl,
                months,
                factor_count,
                include_write,
                use_cache,
                run_id,
                started_at,
            )
        )
        return self.snapshot()

    async def cancel(self) -> dict[str, object]:
        if self._cancel_event is not None:
            self._cancel_event.set()
        for slot, proc in list(self._procs):
            await _kill_process(proc)
            if self.worker._pool[slot] is proc:
                self.worker._pool[slot] = None
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        return self.snapshot()

    async def _run_suite(
        self,
        tpl: BenchmarkTemplate,
        months: int,
        factor_count: int,
        include_write: bool,
        use_cache: bool,
        run_id: str,
        started_at: int,
    ) -> None:
        started_perf = perf_counter()
        peak_rss = 0
        peak_cpu = 0.0
        shard_results: list[dict[str, object]] = []
        error_msg = ""
        cancelled = False

        def _plan_target_months() -> list[int]:
            with store(self.worker.root) as market:
                market.execute("BEGIN")
                days = checked_days(market)
            all_months = sorted({d // 100 for d in days})
            return (
                all_months[-months:]
                if months > 0 and len(all_months) > months
                else all_months
            )

        async def _monitor():
            nonlocal peak_rss, peak_cpu
            while True:
                pids = [p.pid for _, p in self._procs if p.returncode is None and p.pid]
                if pids:
                    stats = self.sampler.sample(pids)
                    rss_sum = sum(int(s["rss"]) for s in stats.values())
                    cpu_sum = sum(
                        float(s["cpu_percent"])
                        for s in stats.values()
                        if s["cpu_percent"] is not None
                    )
                    peak_rss = max(peak_rss, rss_sum)
                    peak_cpu = max(peak_cpu, round(cpu_sum, 1))
                    if self.active is not None:
                        self.active["peak_rss"] = peak_rss
                        self.active["peak_cpu"] = peak_cpu
                await asyncio.sleep(0.25)

        monitor_task: asyncio.Task | None = None
        try:
            async with self.worker.lock, self.worker.readers.read():
                target_months = await asyncio.to_thread(_plan_target_months)
                per_factor_shards = split_month_shards(target_months, SHARD_MAX_MONTHS)
                shards_per_factor = len(per_factor_shards)
                shards: deque[tuple[int, list[int]]] = deque(
                    (f_idx, chunk)
                    for f_idx in range(1, factor_count + 1)
                    for chunk in per_factor_shards
                )
                total_shards = len(shards)
                total_months = len(target_months) * factor_count
                active_workers = max(1, min(self.worker.pool_size, total_shards))
                done_months = 0
                done_shards = 0
                done_factors = 0
                factor_remaining = dict.fromkeys(
                    range(1, factor_count + 1), shards_per_factor
                )
                if self.active is not None:
                    self.active["total_months"] = total_months
                    self.active["total_shards"] = total_shards
                    self.active["pool_workers"] = active_workers

                def _update_overall() -> None:
                    if self.active is not None and total_months > 0:
                        self.active["done_months"] = done_months
                        self.active["done_shards"] = done_shards
                        self.active["done_factors"] = done_factors
                        self.active["overall_percent"] = min(
                            100.0, round(done_months * 100.0 / total_months, 1)
                        )

                async def _consume(slot: int, tmp_dir: str, shard_path: Path) -> None:
                    nonlocal done_months, done_shards, done_factors
                    proc = await self.worker._ensure_child(slot)
                    self._procs.append((slot, proc))
                    assert proc.stdin is not None and proc.stdout is not None
                    session_open = False
                    try:
                        open_payload = {
                            "formula": tpl.formula,
                            "months": months,
                            "include_write": include_write,
                            "use_cache": use_cache,
                            "temp_dir": tmp_dir,
                            "shard_path": str(shard_path),
                            "worker_index": slot,
                        }
                        proc.stdin.write(
                            (
                                "BENCH_OPEN "
                                + json.dumps(open_payload, ensure_ascii=False)
                                + "\n"
                            ).encode()
                        )
                        await proc.stdin.drain()
                        opened = False
                        open_error = ""
                        async for raw in proc.stdout:
                            text = raw.decode(errors="replace").strip()
                            if not text.startswith("SF_EVENT "):
                                if text:
                                    open_error = text
                                continue
                            event = json.loads(text.removeprefix("SF_EVENT "))
                            kind = event.get("kind")
                            if kind == "session_ready":
                                opened = True
                                break
                            if kind in ("bench_error", "error"):
                                open_error = str(
                                    event.get("message") or "压测会话初始化失败"
                                )
                                break
                        if not opened:
                            raise RuntimeError(open_error or "压测会话初始化失败")
                        session_open = True

                        while shards:
                            if (
                                self._cancel_event is not None
                                and self._cancel_event.is_set()
                            ):
                                break
                            factor_idx, chunk_months = shards.popleft()
                            span = (
                                f"{chunk_months[0]}–{chunk_months[-1]}"
                                if len(chunk_months) > 1
                                else str(chunk_months[0])
                            )
                            factor_label = (
                                f"{tpl.level} #{factor_idx}/{factor_count}"
                                if factor_count > 1
                                else tpl.name
                            )
                            self.worker.slot_jobs[slot] = {
                                "kind": "benchmark",
                                "job_id": run_id,
                                "key": factor_label,
                                "run_id": run_id,
                                "stage": f"分片 {span}",
                                "percent": self.active["overall_percent"]
                                if self.active is not None
                                else 0.0,
                                "message": f"已完成 {done_factors}/{factor_count} 因子 · {done_months}/{total_months} 月",
                            }
                            proc.stdin.write(
                                (
                                    "BENCH_SHARD "
                                    + json.dumps({"months": chunk_months})
                                    + "\n"
                                ).encode()
                            )
                            await proc.stdin.drain()

                            outcome: dict[str, object] | None = None
                            last_error = ""
                            async for raw in proc.stdout:
                                text = raw.decode(errors="replace").strip()
                                if not text.startswith("SF_EVENT "):
                                    if text:
                                        last_error = text
                                    continue
                                event = json.loads(text.removeprefix("SF_EVENT "))
                                kind = event.get("kind")
                                if kind == "bench_month" and self.active is not None:
                                    done_months += 1
                                    _update_overall()
                                    job_slot = self.worker.slot_jobs.get(slot)
                                    if job_slot is not None:
                                        job_slot["percent"] = self.active[
                                            "overall_percent"
                                        ]
                                        job_slot["message"] = (
                                            f"{event.get('month')} · {done_factors}/{factor_count} 因子 ({done_months}/{total_months} 月)"
                                        )
                                elif kind == "bench_result":
                                    outcome = event
                                    break
                                elif kind in ("bench_error", "error"):
                                    last_error = str(
                                        event.get("message") or "压测执行失败"
                                    )
                                    break
                            if outcome is None:
                                if proc.returncode is None and last_error:
                                    raise RuntimeError(last_error)
                                code = await proc.wait()
                                if self.worker._pool[slot] is proc:
                                    self.worker._pool[slot] = None
                                raise RuntimeError(
                                    last_error or f"压测子进程退出码 {code}"
                                )
                            shard_results.append(outcome)
                            done_shards += 1
                            factor_remaining[factor_idx] -= 1
                            if factor_remaining[factor_idx] == 0:
                                done_factors += 1
                            _update_overall()
                    finally:
                        if (
                            session_open
                            and proc.returncode is None
                            and not (
                                self._cancel_event is not None
                                and self._cancel_event.is_set()
                            )
                            and proc.stdin is not None
                            and not proc.stdin.is_closing()
                        ):
                            try:
                                proc.stdin.write(b"SESSION_END\n")
                                await proc.stdin.drain()
                                while True:
                                    raw = await asyncio.wait_for(
                                        proc.stdout.readline(), 3.0
                                    )
                                    if not raw:
                                        break
                                    line = raw.decode(errors="replace").strip()
                                    if (
                                        line.startswith("SF_EVENT ")
                                        and json.loads(
                                            line.removeprefix("SF_EVENT ")
                                        ).get("kind")
                                        == "session_closed"
                                    ):
                                        break
                            except (OSError, TimeoutError, json.JSONDecodeError):
                                await _kill_process(proc)
                                if self.worker._pool[slot] is proc:
                                    self.worker._pool[slot] = None
                        self.worker.slot_jobs.pop(slot, None)
                        if (
                            proc.returncode is not None
                            and self.worker._pool[slot] is proc
                        ):
                            self.worker._pool[slot] = None

                with tempfile.TemporaryDirectory(prefix="stockfarm-bench-") as tmp_dir:
                    shard_paths = [
                        Path(tmp_dir) / f"shard_{i}.db" for i in range(active_workers)
                    ]
                    monitor_task = asyncio.create_task(_monitor())
                    worker_tasks = [
                        asyncio.create_task(_consume(i, tmp_dir, shard_paths[i]))
                        for i in range(active_workers)
                    ]
                    await asyncio.gather(*worker_tasks)
        except asyncio.CancelledError:
            cancelled = True
            for slot, proc in list(self._procs):
                await _kill_process(proc)
                if self.worker._pool[slot] is proc:
                    self.worker._pool[slot] = None
        except (
            RuntimeError,
            ValueError,
            OSError,
            sqlite3.Error,
            json.JSONDecodeError,
        ) as exc:
            error_msg = str(exc) or "压测执行失败"
            for slot, proc in list(self._procs):
                await _kill_process(proc)
                if self.worker._pool[slot] is proc:
                    self.worker._pool[slot] = None
        finally:
            if monitor_task is not None:
                monitor_task.cancel()
                await asyncio.gather(monitor_task, return_exceptions=True)
            for slot in range(self.worker.pool_size):
                if (
                    self.worker.slot_jobs.get(slot, {}).get("kind") == "benchmark"
                    and self.worker.slot_jobs.get(slot, {}).get("job_id") == run_id
                ):
                    self.worker.slot_jobs.pop(slot, None)
            self._procs.clear()
            duration_s = max(0.001, perf_counter() - started_perf)
            duration_ms = round(duration_s * 1000, 1)
            finished_at = _now_ms()
            if shard_results and not cancelled and not error_msg:
                actual_months = sum(int(r["months"]) for r in shard_results)
                days_count = sum(int(r["days"]) for r in shard_results)
                stocks_count = max(int(r["stocks"]) for r in shard_results)
                sum_read = sum(float(r["read_ms"]) for r in shard_results)
                sum_eval = sum(float(r["eval_ms"]) for r in shard_results)
                sum_write = sum(float(r["write_ms"]) for r in shard_results)
                denom = max(1, min(self.worker.pool_size, len(shard_results)))
                read_ms = round(sum_read / denom, 1)
                eval_ms = round(sum_eval / denom, 1)
                write_ms = round(sum_write / denom, 1)
                total_cells = days_count * stocks_count
                record = {
                    "id": run_id,
                    "state": "succeeded",
                    "template_id": tpl.id,
                    "template_name": tpl.name,
                    "level": tpl.level,
                    "formula": tpl.formula,
                    "months": months,
                    "factor_count": factor_count,
                    "pool_workers": min(self.worker.pool_size, len(shard_results)),
                    "actual_months": actual_months,
                    "days": days_count,
                    "stocks": stocks_count,
                    "include_write": include_write,
                    "use_cache": use_cache,
                    "cache_hit": all(bool(r["cache_hit"]) for r in shard_results),
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_ms": duration_ms,
                    "read_ms": read_ms,
                    "eval_ms": eval_ms,
                    "write_ms": write_ms,
                    "factors_per_sec": round(factor_count / duration_s, 2),
                    "months_per_sec": round(actual_months / duration_s, 1),
                    "kcells_per_sec": round(total_cells / duration_s / 1000.0, 1),
                    "peak_rss": peak_rss,
                    "peak_cpu": peak_cpu,
                    "error": None,
                }
            else:
                record = {
                    "id": run_id,
                    "state": "cancelled" if cancelled else "failed",
                    "template_id": tpl.id,
                    "template_name": tpl.name,
                    "level": tpl.level,
                    "formula": tpl.formula,
                    "months": months,
                    "factor_count": factor_count,
                    "pool_workers": self.worker.pool_size,
                    "actual_months": 0,
                    "days": 0,
                    "stocks": 0,
                    "include_write": include_write,
                    "use_cache": use_cache,
                    "cache_hit": False,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_ms": duration_ms,
                    "read_ms": 0.0,
                    "eval_ms": 0.0,
                    "write_ms": 0.0,
                    "factors_per_sec": 0.0,
                    "months_per_sec": 0.0,
                    "kcells_per_sec": 0.0,
                    "peak_rss": peak_rss,
                    "peak_cpu": peak_cpu,
                    "error": "已手动停止" if cancelled else error_msg,
                }
            self.history.appendleft(record)
            self.active = None
            if self.worker.auto_cache:
                self.worker.wake.set()
