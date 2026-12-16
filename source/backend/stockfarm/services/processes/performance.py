"""On-demand samples shared by all viewers of the process page."""

import os
from pathlib import Path
from threading import Lock
from time import monotonic

import psutil

from stockfarm.storage.backends.sqlite import TABLES, data_directory
from stockfarm.storage.backends.sqlite.activity import counts


def database_bytes(path: Path) -> int | None:
    try:
        size = path.stat().st_size
        for suffix in ("-wal", "-shm"):
            try:
                size += path.with_name(path.name + suffix).stat().st_size
            except FileNotFoundError:
                continue
        return size
    except OSError:
        return None


def factor_result_bytes(directory: Path) -> int | None:
    total = 0
    try:
        for path in directory.iterdir():
            if path.suffix == ".db" and path.is_file():
                size = database_bytes(path)
                if size is None:
                    if not path.exists():
                        continue
                    return None
                total += size
    except FileNotFoundError:
        return 0
    except OSError:
        return None
    return total


def process_tree(root):
    usage = {}
    rss = 0
    try:
        children = root.children(recursive=True)
    except (psutil.Error, OSError):
        children = []
    for proc in [root, *children]:
        try:
            with proc.oneshot():
                key = (proc.pid, proc.create_time())
                cpu = proc.cpu_times()
                rss += proc.memory_info().rss
                usage[key] = cpu.user + cpu.system
        except (psutil.Error, OSError):
            continue  # A download process may disappear during sampling.
    return usage, rss


def sample():
    cpu = psutil.cpu_times()
    total = sum(cpu) - getattr(cpu, "guest", 0) - getattr(cpu, "guest_nice", 0)
    idle = cpu.idle + getattr(cpu, "iowait", 0)
    mem = psutil.virtual_memory()
    net = psutil.net_io_counters()
    usage, rss = process_tree(psutil.Process(os.getpid()))
    reads, writes = counts()
    return {
        "time": monotonic(),
        "ticks": total,
        "idle": idle,
        "memory": mem.percent,
        "memory_total": mem.total,
        "rss": rss,
        "usage": usage,
        "rx": net.bytes_recv if net else None,
        "tx": net.bytes_sent if net else None,
        "reads": reads,
        "writes": writes,
    }


def summarize(now, prior):
    result = {key: now[key] for key in ("memory", "memory_total", "rss")}
    result.update(
        processes=len(now["usage"]),
        cpu=None,
        service_cpu=None,
        rx=None,
        tx=None,
        reads=None,
        writes=None,
    )
    if prior is None:
        return result
    seconds = now["time"] - prior["time"]
    ticks = now["ticks"] - prior["ticks"]
    if ticks > 0:
        result["cpu"] = round(
            min(100, max(0, 100 * (1 - (now["idle"] - prior["idle"]) / ticks))), 1
        )
    consumed = sum(
        max(0, value - prior["usage"].get(key, value))
        for key, value in now["usage"].items()
    )
    result["service_cpu"] = round(
        min(100, 100 * consumed / seconds / (psutil.cpu_count() or 1)), 2
    )
    for key in ("rx", "tx", "reads", "writes"):
        if now[key] is not None and prior[key] is not None and now[key] >= prior[key]:
            result[key] = round((now[key] - prior[key]) / seconds, 1)
    return result


class Performance:
    def __init__(self, root: Path | None = None):
        self.root = root if root is not None else data_directory()
        self.lock = Lock()
        self.previous = None
        self.latest = None

    def snapshot(self):
        with self.lock:
            if self.previous and monotonic() - self.previous["time"] < 0.9:
                return self.latest
            try:
                current = sample()
                previous = self.previous
                if previous and current["time"] - previous["time"] > 5:
                    previous = None
                self.latest = summarize(current, previous)
                root = self.root
                self.latest["database_bytes"] = {
                    name: database_bytes(root / f"{name}.db") for name in TABLES
                }
                results = factor_result_bytes(root / "factors")
                sizes = self.latest["database_bytes"]
                catalog = sizes["factors"]
                sizes["factors"] = (
                    catalog + results
                    if catalog is not None and results is not None
                    else None
                )
                self.latest["factor_result_bytes"] = results
                self.previous = current
                return self.latest
            except (psutil.Error, OSError, NotImplementedError):
                return None
