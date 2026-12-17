"""Synthetic storage experiment. Never reads application databases.

Run on a disposable directory with NumPy and either zstandard or PyArrow.
Python 3.10+ is sufficient for this standalone experiment.
"""

import os

for _name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[_name] = "1"

import argparse
import gc
import json
import mmap
import platform
import random
import resource
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import numpy as np


class Codec:
    def __init__(self):
        try:
            import zstandard as zstd

            self.encoder = zstd.ZstdCompressor(level=1)
            self.decoder = zstd.ZstdDecompressor()
            self.provider = "zstandard " + zstd.__version__
            self.compress = self.encoder.compress
            self.decompress = lambda data, size: self.decoder.decompress(
                data, max_output_size=size
            )
        except ImportError:
            import pyarrow as pa

            self.encoder = pa.Codec("zstd", compression_level=1)
            self.provider = "pyarrow " + pa.__version__
            self.compress = lambda data: self.encoder.compress(data).to_pybytes()
            self.decompress = lambda data, size: self.encoder.decompress(
                data, decompressed_size=size, asbytes=True
            )


def synthetic(fields, days, stocks):
    """Quantized prices, integer volumes, and continuous signed factor values."""
    rng = np.random.default_rng(20261218)
    out = np.empty((fields, days, stocks), dtype="<f8")
    base = rng.uniform(5, 100, stocks)
    for field in range(fields):
        if field % 4 in (0, 1):
            returns = rng.normal(0, 0.015, (days, stocks))
            prices = base * np.exp(np.cumsum(returns, axis=0))
            out[field] = np.round(prices, 4)
        elif field % 4 == 2:
            out[field] = rng.integers(100, 10_000_000, (days, stocks))
        else:
            out[field] = rng.normal(0, 1, (days, stocks))
        out[field, rng.random((days, stocks)) < 0.01] = np.nan
    return out


def signature(data):
    finite = np.isfinite(data)
    return [
        int(finite.sum()),
        float(np.sum(data, where=finite, initial=0, dtype=np.float64)),
        float(np.sum(np.square(data), where=finite, initial=0, dtype=np.float64)),
    ]


def assert_signature(actual, expected):
    assert actual[0] == expected[0], (actual, expected)
    np.testing.assert_allclose(actual[1:], expected[1:], rtol=2e-12, atol=1e-5)


def kernel(context, count, lag, kind):
    with np.errstate(divide="ignore", invalid="ignore"):
        returns = context[:, -count:] / context[:, -count - lag : -lag] - 1
    returns[~np.isfinite(returns)] = 0
    scores = returns.mean(axis=0)
    if kind == "rank":
        scores = np.argsort(np.argsort(scores, axis=1), axis=1).astype(np.float64)
    return scores


INDEX_DTYPE = np.dtype([("offset", "<u8"), ("size", "<u8")])


def build(
    root, values, period, width, backend, codec, *, page_size=32768, without_rowid=True
):
    fields, days, stocks = values.shape
    nt = (days + period - 1) // period
    ns = (stocks + width - 1) // width
    index = np.zeros((fields, nt, ns), dtype=INDEX_DTYPE)
    start = time.perf_counter()
    path = root / ("blocks.db" if backend == "sqlite" else "blocks.pack")
    db = None
    if backend == "sqlite":
        db = sqlite3.connect(path)
        db.executescript(
            f"PRAGMA page_size={int(page_size)}; PRAGMA journal_mode=DELETE; "
            "PRAGMA synchronous=FULL; CREATE TABLE blocks("
            "f INTEGER,t INTEGER,s INTEGER,data BLOB,PRIMARY KEY(f,t,s))"
            + (" WITHOUT ROWID;" if without_rowid else ";")
        )
    with path.open("ab" if db is None else "rb") as file:
        for field in range(fields):
            for t in range(nt):
                for s in range(ns):
                    block = values[
                        field,
                        t * period : (t + 1) * period,
                        s * width : (s + 1) * width,
                    ]
                    blob = block.tobytes()
                    if backend != "raw":
                        blob = codec.compress(blob)
                    if db is None:
                        index[field, t, s] = (file.tell(), len(blob))
                        file.write(blob)
                    else:
                        db.execute(
                            "INSERT INTO blocks VALUES(?,?,?,?)", (field, t, s, blob)
                        )
        if db is None:
            file.flush()
            os.fsync(file.fileno())
    if db is not None:
        db.commit()
        db.close()
    np.save(root / "index.npy", index)
    meta = {
        "shape": list(values.shape),
        "period": period,
        "width": width,
        "backend": backend,
    }
    (root / "meta.json").write_text(json.dumps(meta))
    return {
        "build_s": time.perf_counter() - start,
        "data_bytes": path.stat().st_size,
        "index_bytes": (root / "index.npy").stat().st_size,
        "blocks": fields * nt * ns,
    }


class Reader:
    def __init__(self, root, codec, cache_bytes=0):
        self.root = root
        self.meta = json.loads((root / "meta.json").read_text())
        self.fields, self.days, self.stocks = self.meta["shape"]
        self.period, self.width = self.meta["period"], self.meta["width"]
        self.backend = self.meta["backend"]
        self.index = np.load(root / "index.npy")
        self.codec = codec
        self.cache_limit = cache_bytes
        self.cache = OrderedDict()
        self.cache_size = 0
        self.stats = {
            "read_calls": 0,
            "fetched_bytes": 0,
            "decoded_bytes": 0,
            "cache_hits": 0,
        }
        self.file = os.open(
            root / ("blocks.db" if self.backend == "sqlite" else "blocks.pack"),
            os.O_RDONLY,
        )
        self.db = None

    def close(self):
        if self.db is not None:
            self.db.close()
        os.close(self.file)
        self.cache.clear()

    def evict(self):
        """Advisory eviction of this experiment's files only. Never drop_caches."""
        self.cache.clear()
        self.cache_size = 0
        if self.db is not None:
            self.db.close()
            self.db = None
        if hasattr(os, "posix_fadvise"):
            os.posix_fadvise(self.file, 0, 0, os.POSIX_FADV_DONTNEED)

    def fetch(self, keys):
        if not keys:
            return {}
        if self.backend == "sqlite":
            if self.db is None:
                self.db = sqlite3.connect(
                    self.root / "blocks.db", check_same_thread=False
                )
                self.db.execute("PRAGMA cache_size=-2048")
                self.db.execute("PRAGMA mmap_size=0")
            fields = sorted({key[0] for key in keys})
            buckets = sorted({key[2] for key in keys})
            times = [key[1] for key in keys]
            sql = (
                "SELECT f,t,s,data FROM blocks WHERE f IN ("
                + ",".join("?" * len(fields))
                + ") AND t BETWEEN ? AND ? AND s IN ("
                + ",".join("?" * len(buckets))
                + ")"
            )
            rows = self.db.execute(sql, (*fields, min(times), max(times), *buckets))
            result = {(f, t, s): data for f, t, s, data in rows}
            self.stats["read_calls"] += 1
            self.stats["fetched_bytes"] += sum(map(len, result.values()))
            return result
        spans = sorted(
            (int(self.index[key]["offset"]), int(self.index[key]["size"]), key)
            for key in keys
        )
        groups = []
        for offset, size, key in spans:
            if (
                groups
                and offset == groups[-1][1]
                and offset + size - groups[-1][0] <= 4 * 1024**2
            ):
                groups[-1][1] += size
                groups[-1][2].append((offset, size, key))
            else:
                groups.append([offset, offset + size, [(offset, size, key)]])
        result = {}
        for start, end, entries in groups:
            data = os.pread(self.file, end - start, start)
            if len(data) != end - start:
                raise OSError("short read")
            self.stats["read_calls"] += 1
            self.stats["fetched_bytes"] += len(data)
            view = memoryview(data)
            for offset, size, key in entries:
                result[key] = view[offset - start : offset - start + size]
        return result

    def read(self, fields, start, end, symbols=None):
        if not (0 <= start < end <= self.days):
            raise ValueError("invalid date range")
        if symbols is None:
            symbols = np.arange(self.stocks)
        symbols = np.asarray(symbols, dtype=np.int64)
        if (
            symbols.ndim != 1
            or len(symbols) == 0
            or np.any(symbols < 0)
            or np.any(symbols >= self.stocks)
        ):
            raise ValueError("invalid securities")
        buckets = np.unique(symbols // self.width)
        selections = {}
        for bucket in buckets:
            positions = np.flatnonzero(symbols // self.width == bucket)
            selections[int(bucket)] = (positions, symbols[positions] % self.width)
        keys = [
            (field, t, int(s))
            for field in fields
            for t in range(start // self.period, (end - 1) // self.period + 1)
            for s in buckets
        ]
        # Pin hits for this request because decoding misses can evict later hits.
        cached = {key: self.cache[key] for key in keys if key in self.cache}
        payloads = self.fetch([key for key in keys if key not in cached])
        out = np.empty((len(fields), end - start, len(symbols)), dtype="<f8")
        field_positions = {field: i for i, field in enumerate(fields)}
        for key in keys:
            field, t, s = key
            nr = min(self.period, self.days - t * self.period)
            nc = min(self.width, self.stocks - s * self.width)
            if key in cached:
                block = cached.pop(key)
                if key in self.cache:
                    self.cache.move_to_end(key)
                self.stats["cache_hits"] += 1
            else:
                blob = payloads[key]
                size = nr * nc * 8
                buf = (
                    blob if self.backend == "raw" else self.codec.decompress(blob, size)
                )
                block = np.frombuffer(buf, dtype="<f8").reshape(nr, nc)
                self.stats["decoded_bytes"] += size
                if self.cache_limit:
                    # Own only this block's bytes, never an entire coalesced read buffer.
                    if self.backend == "raw":
                        block = block.copy()
                    self.cache[key] = block
                    self.cache_size += block.nbytes
                    while self.cache_size > self.cache_limit and self.cache:
                        _, old = self.cache.popitem(last=False)
                        self.cache_size -= old.nbytes
            first, last = max(start, t * self.period), min(end, (t + 1) * self.period)
            positions, local = selections[s]
            dest = out[field_positions[field], first - start : last - start]
            source = block[first - t * self.period : last - t * self.period]
            if len(positions) == nc and np.array_equal(local, np.arange(nc)):
                dest[:, int(positions[0]) : int(positions[0]) + nc] = source
            else:
                dest[:, positions] = source[:, local]
        return out


def io_bytes():
    try:
        entries = dict(
            line.split(": ") for line in Path("/proc/self/io").read_text().splitlines()
        )
        return int(entries["read_bytes"])
    except FileNotFoundError:
        return 0


def timed(call):
    def rss():
        path = Path("/proc/self/statm")
        return (
            int(path.read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
            if path.exists()
            else 0
        )

    baseline = rss()
    peak = [baseline]
    done = threading.Event()

    def sample():
        while not done.wait(0.01):
            peak[0] = max(peak[0], rss())

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    before_io = io_bytes()
    before_cpu = time.process_time()
    start = time.perf_counter()
    try:
        result = call()
        elapsed = time.perf_counter() - start
        peak[0] = max(peak[0], rss())
    finally:
        done.set()
        sampler.join()
    return result, {
        "seconds": elapsed,
        "cpu_seconds": time.process_time() - before_cpu,
        "disk_read_bytes": io_bytes() - before_io,
        "rss_start_bytes": baseline,
        "rss_peak_bytes": peak[0],
    }


@contextmanager
def opened(root, codec, cache_bytes=0):
    reader = Reader(root, codec, cache_bytes)
    try:
        yield reader
    finally:
        reader.close()


def pipeline(reader, batch, lag, kind, prefetch):
    """Bounded history buffer. Only the producer thread accesses the reader."""
    fields = list(range(reader.fields))
    history = reader.read(fields, 0, lag)
    capacity = lag + batch
    work = np.empty((reader.fields, 2 * capacity, reader.stocks), dtype="<f8")
    work[:, :lag] = history
    work[:, capacity : capacity + lag] = history
    cursor = lag
    del history
    totals = [0, 0.0, 0.0]
    wait_s = compute_s = copy_s = 0.0

    def consume(chunk):
        nonlocal compute_s, copy_s, cursor
        count = chunk.shape[1]
        t0 = time.perf_counter()
        first = min(count, capacity - cursor)
        work[:, cursor : cursor + first] = chunk[:, :first]
        work[:, capacity + cursor : capacity + cursor + first] = chunk[:, :first]
        if first < count:
            work[:, : count - first] = chunk[:, first:]
            work[:, capacity : capacity + count - first] = chunk[:, first:]
        begin = (cursor - lag) % capacity
        context = work[:, begin : begin + lag + count]
        cursor = (cursor + count) % capacity
        copy_s += time.perf_counter() - t0
        t0 = time.perf_counter()
        scores = kernel(context, count, lag, kind)
        compute_s += time.perf_counter() - t0
        # Validation is deliberately outside the compute timer.
        check = signature(scores)
        for i in range(3):
            totals[i] += check[i]

    ranges = [
        (start, min(start + batch, reader.days))
        for start in range(lag, reader.days, batch)
    ]
    if prefetch:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(reader.read, fields, *ranges[0])
            for i in range(len(ranges)):
                t0 = time.perf_counter()
                chunk = future.result()
                wait_s += time.perf_counter() - t0
                if i + 1 < len(ranges):
                    future = pool.submit(reader.read, fields, *ranges[i + 1])
                consume(chunk)
    else:
        for start, end in ranges:
            t0 = time.perf_counter()
            chunk = reader.read(fields, start, end)
            wait_s += time.perf_counter() - t0
            consume(chunk)
    return {
        "signature": totals,
        "wait_s": wait_s,
        "compute_s": compute_s,
        "copy_s": copy_s,
    }


def preloaded_pipeline(reader, batch, lag, kind):
    start = time.perf_counter()
    values = reader.read(list(range(reader.fields)), 0, reader.days)
    wait = time.perf_counter() - start
    totals = [0, 0.0, 0.0]
    compute = 0.0
    for start in range(lag, reader.days, batch):
        end = min(start + batch, reader.days)
        t0 = time.perf_counter()
        scores = kernel(values[:, start - lag : end], end - start, lag, kind)
        compute += time.perf_counter() - t0
        check = signature(scores)
        totals = [a + b for a, b in zip(totals, check)]
    return {"signature": totals, "wait_s": wait, "compute_s": compute, "copy_s": 0.0}


def mapped_pipeline(path, shape, batch, lag, kind):
    """Compute directly on views and release old mapped pages from process RSS."""
    values = np.memmap(path, mode="r", dtype="<f8", shape=shape)
    fields, days, stocks = shape
    page = mmap.PAGESIZE
    row_bytes = stocks * 8
    released = [
        ((f * days * row_bytes + page - 1) // page) * page for f in range(fields)
    ]
    totals = [0, 0.0, 0.0]
    compute = 0.0
    try:
        for start in range(lag, days, batch):
            end = min(start + batch, days)
            t0 = time.perf_counter()
            scores = kernel(values[:, start - lag : end], end - start, lag, kind)
            compute += time.perf_counter() - t0
            check = signature(scores)
            totals = [a + b for a, b in zip(totals, check)]
            if hasattr(values._mmap, "madvise") and hasattr(mmap, "MADV_DONTNEED"):
                for f in range(fields):
                    stop = ((f * days + end - lag) * row_bytes // page) * page
                    if stop > released[f]:
                        values._mmap.madvise(
                            mmap.MADV_DONTNEED, released[f], stop - released[f]
                        )
                        released[f] = stop
    finally:
        values._mmap.close()
    # Page-fault I/O happens inside compute_s. End-to-end time is the comparison.
    return {"signature": totals, "compute_s": compute}


def probe_mmap(args):
    codec = Codec()
    if args.cpus and hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, set(map(int, args.cpus.split(","))))
    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    raw_bytes = args.fields * args.days * args.stocks * 8
    if shutil.disk_usage(root).free < max(2 * raw_bytes, args.reserve_gib * 1024**3):
        raise RuntimeError("insufficient free space for requested reserve")
    report = {
        "environment": environment(codec),
        "parameters": {
            "fields": args.fields,
            "days": args.days,
            "stocks": args.stocks,
            "lag": args.lag,
            "release_old_pages": hasattr(mmap.mmap, "madvise")
            and hasattr(mmap, "MADV_DONTNEED"),
        },
        "measurements": [],
    }
    with tempfile.TemporaryDirectory(prefix="mmap-", dir=root) as folder:
        path = Path(folder) / "values.bin"
        values = synthetic(args.fields, args.days, args.stocks)
        shape = values.shape
        expected = {
            kind: signature(kernel(values, args.days - args.lag, args.lag, kind))
            for kind in args.kernels
        }
        with path.open("wb") as file:
            values.tofile(file)
            file.flush()
            os.fsync(file.fileno())
        del values
        gc.collect()
        jobs = [
            (batch, kind, cold, repeat)
            for batch in args.batches
            for kind in args.kernels
            for cold in (False, True)
            for repeat in range(args.pipeline_repeats)
        ]
        random.Random(31).shuffle(jobs)
        for batch, kind, cold, repeat in jobs:
            with path.open("rb") as file:
                if cold and hasattr(os, "posix_fadvise"):
                    os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                else:
                    for offset in range(0, raw_bytes, 8 * 1024**2):
                        os.pread(
                            file.fileno(), min(8 * 1024**2, raw_bytes - offset), offset
                        )
                result, measure = timed(
                    lambda batch=batch, kind=kind: mapped_pipeline(
                        path, shape, batch, args.lag, kind
                    )
                )
                assert_signature(result.pop("signature"), expected[kind])
                report["measurements"].append(
                    dict(
                        batch=batch,
                        kind=kind,
                        cold_advised=cold,
                        repeat=repeat,
                        raw_bytes=raw_bytes,
                        **result,
                        **measure,
                    )
                )
        Path(args.output).write_text(json.dumps(report, indent=2))
    return report


def queries(fields, days, stocks):
    end = min(days, 252)
    return {
        "full_scan": (list(range(fields)), 0, days, None),
        "one_day": (
            list(dict.fromkeys([0, fields - 1])),
            days // 2,
            days // 2 + 1,
            None,
        ),
        "single_stock": ([0], 0, days, np.array([stocks // 2])),
        "small_pool": (
            list(dict.fromkeys([0, fields - 1])),
            0,
            end,
            np.arange(0, stocks, max(1, stocks // 300)),
        ),
    }


def environment(codec):
    cpu = platform.processor()
    if Path("/proc/cpuinfo").exists():
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    return {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "codec": codec.provider,
        "os": platform.system(),
        "cpu": cpu,
        "affinity": sorted(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity")
        else None,
    }


def run(args):
    codec = Codec()
    if args.cpus and hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, set(map(int, args.cpus.split(","))))
    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    required = args.fields * args.days * args.stocks * 8
    if shutil.disk_usage(root).free < max(2 * required, args.reserve_gib * 1024**3):
        raise RuntimeError("insufficient free space for requested reserve")
    report = {
        "environment": environment(codec),
        "parameters": {
            "days": args.days,
            "stocks": args.stocks,
            "fields": args.fields,
            "repeats": args.repeats,
            "pipeline_repeats": args.pipeline_repeats,
            "raw_bytes": required,
            "lag": args.lag,
            "cache_mib": 64,
            "pipeline_page_cache": "cold_advised" if args.cold_pipelines else "warm",
            "batches": args.batches,
            "kernels": args.kernels,
        },
        "layouts": [],
    }
    values = synthetic(args.fields, args.days, args.stocks)
    specs = queries(args.fields, args.days, args.stocks)
    expected = {}
    for name, (fields, start, end, symbols) in specs.items():
        section = values[fields, start:end]
        if symbols is not None:
            section = section[:, :, symbols]
        expected[name] = signature(section)
    reference = {}
    for kind in args.kernels:
        sums = [0, 0.0, 0.0]
        for start in range(args.lag, args.days, 63):
            end = min(start + 63, args.days)
            check = signature(
                kernel(values[:, start - args.lag : end], end - start, args.lag, kind)
            )
            sums = [a + b for a, b in zip(sums, check)]
        reference[kind] = sums
    del section
    layouts = [("zstd", p, w) for p in (1, 4, 8, 21) for w in (512, args.stocks)]
    layouts += [
        ("raw", 1, args.stocks),
        ("sqlite", 21, 128),
        ("sqlite", 21, args.stocks),
    ]
    if args.quick:
        layouts = [("zstd", 1, args.stocks), ("zstd", 8, 512), ("sqlite", 21, 128)]
    random.Random(20261218).shuffle(layouts)
    for backend, period, width in layouts:
        with tempfile.TemporaryDirectory(prefix="layout-", dir=root) as folder:
            folder = Path(folder)
            if values is None:
                values = synthetic(args.fields, args.days, args.stocks)
            layout = {"backend": backend, "period": period, "width": width}
            layout.update(build(folder, values, period, width, backend, codec))
            values = None
            gc.collect()
            layout["queries"] = []
            jobs = [
                (name, cold, repeat)
                for repeat in range(args.repeats)
                for cold in (False, True)
                for name in specs
            ]
            random.Random(71).shuffle(jobs)
            for name, cold, repeat in jobs:
                with opened(folder, codec) as reader:
                    if cold:
                        reader.evict()
                    else:
                        # Populate the page cache, outside the measured interval.
                        warm = reader.read(*specs[name])
                        del warm
                    reader.stats = {key: 0 for key in reader.stats}
                    out, measure = timed(lambda name=name: reader.read(*specs[name]))
                    assert_signature(signature(out), expected[name])
                    del out
                    layout["queries"].append(
                        dict(
                            name=name,
                            cold_advised=cold,
                            repeat=repeat,
                            **measure,
                            **reader.stats,
                        )
                    )
            layout["pipelines"] = []
            selected = backend in ("raw", "sqlite") or (period, width) in (
                (1, args.stocks),
                (8, 512),
                (21, args.stocks),
            )
            if selected:
                jobs = [
                    (batch, kind, prefetch, repeat)
                    for repeat in range(args.pipeline_repeats)
                    for batch in args.batches
                    for kind in args.kernels
                    for prefetch in (False, True)
                ]
                jobs += [
                    (63, kind, None, repeat)
                    for kind in args.kernels
                    for repeat in range(args.pipeline_repeats)
                ]
                random.Random(83).shuffle(jobs)
                for batch, kind, prefetch, repeat in jobs:
                    with opened(folder, codec, 64 * 1024**2) as reader:
                        if args.cold_pipelines:
                            reader.evict()
                        else:
                            # Warm page cache, always a cold application cache.
                            size = os.fstat(reader.file).st_size
                            for offset in range(0, size, 8 * 1024**2):
                                os.pread(
                                    reader.file, min(8 * 1024**2, size - offset), offset
                                )
                        result, measure = timed(
                            lambda batch=batch, kind=kind, prefetch=prefetch: (
                                preloaded_pipeline(reader, batch, args.lag, kind)
                                if prefetch is None
                                else pipeline(reader, batch, args.lag, kind, prefetch)
                            )
                        )
                        assert_signature(result.pop("signature"), reference[kind])
                        layout["pipelines"].append(
                            dict(
                                batch=batch,
                                kind=kind,
                                prefetch=prefetch,
                                mode="preload"
                                if prefetch is None
                                else "prefetch"
                                if prefetch
                                else "sync",
                                repeat=repeat,
                                **result,
                                **measure,
                                **reader.stats,
                            )
                        )
            layout["process_peak_rss_kib"] = resource.getrusage(
                resource.RUSAGE_SELF
            ).ru_maxrss
            if platform.system() == "Darwin":
                layout["process_peak_rss_kib"] /= 1024
            report["layouts"].append(layout)
            Path(args.output).write_text(json.dumps(report, indent=2))
            print(
                json.dumps(
                    {
                        k: v
                        for k, v in layout.items()
                        if k not in ("queries", "pipelines")
                    }
                ),
                flush=True,
            )
    return report


def probe_memory(args):
    """Measure fresh readers so generation and allocator retention are excluded."""
    codec = Codec()
    if args.cpus and hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, set(map(int, args.cpus.split(","))))
    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    largest = args.fields * args.days * 4 * args.stocks * 8
    if shutil.disk_usage(root).free < max(2 * largest, args.reserve_gib * 1024**3):
        raise RuntimeError("insufficient free space for requested reserve")
    report = {"environment": environment(codec), "measurements": []}
    worker = """
import json, os, sys
from pathlib import Path
from storage_layouts import Codec, mapped_pipeline, opened, pipeline, preloaded_pipeline, timed
with opened(Path(sys.argv[1]), Codec(), 64 * 1024**2) as reader:
    reader.evict()
    batch, lag = int(sys.argv[2]), int(sys.argv[3])
    raw = Path(sys.argv[1]) / 'values.bin'
    if sys.argv[4] == 'mmap' and hasattr(os, 'posix_fadvise'):
        with raw.open('rb') as file:
            os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    def execute():
        if sys.argv[4] == 'mmap':
            return mapped_pipeline(raw, (reader.fields, reader.days, reader.stocks), batch, lag, 'light')
        if sys.argv[4] == 'preload':
            return preloaded_pipeline(reader, batch, lag, 'light')
        return pipeline(reader, batch, lag, 'light', True)
    result, measure = timed(execute)
    print(json.dumps(dict(**result, **measure, **reader.stats)))
"""
    for days in (args.days, args.days * 4):
        with tempfile.TemporaryDirectory(prefix="memory-", dir=root) as folder:
            values = synthetic(args.fields, days, args.stocks)
            build(Path(folder), values, 1, args.stocks, "zstd", codec)
            with (Path(folder) / "values.bin").open("wb") as file:
                values.tofile(file)
                file.flush()
                os.fsync(file.fileno())
            del values
            gc.collect()
            checks = []
            for mode in ("prefetch", "preload", "mmap"):
                process = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        worker,
                        str(Path(folder).resolve()),
                        "63",
                        str(args.lag),
                        mode,
                    ],
                    cwd=Path(__file__).resolve().parent,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                measure = json.loads(process.stdout)
                checks.append(measure.pop("signature"))
                report["measurements"].append(
                    dict(
                        days=days,
                        fields=args.fields,
                        stocks=args.stocks,
                        raw_bytes=args.fields * days * args.stocks * 8,
                        batch=63,
                        lag=args.lag,
                        cache_mib=64,
                        mode=mode,
                        **measure,
                    )
                )
            for check in checks[1:]:
                assert_signature(checks[0], check)
            Path(args.output).write_text(json.dumps(report, indent=2))
    return report


def probe_pages(args):
    codec = Codec()
    if args.cpus and hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, set(map(int, args.cpus.split(","))))
    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    raw_bytes = args.fields * args.days * args.stocks * 8
    if shutil.disk_usage(root).free < max(3 * raw_bytes, args.reserve_gib * 1024**3):
        raise RuntimeError("insufficient free space for requested reserve")
    values = synthetic(args.fields, args.days, args.stocks)
    report = {
        "environment": environment(codec),
        "raw_bytes": raw_bytes,
        "measurements": [],
    }
    for page_size in (4096, 32768):
        for without_rowid in (True, False):
            for width in (128, args.stocks):
                with tempfile.TemporaryDirectory(prefix="pages-", dir=root) as folder:
                    stats = build(
                        Path(folder),
                        values,
                        21,
                        width,
                        "sqlite",
                        codec,
                        page_size=page_size,
                        without_rowid=without_rowid,
                    )
                    with sqlite3.connect(Path(folder) / "blocks.db") as db:
                        payload = db.execute(
                            "SELECT SUM(length(data)) FROM blocks"
                        ).fetchone()[0]
                        try:
                            pages = [
                                dict(
                                    zip(
                                        ("type", "count", "bytes", "payload", "unused"),
                                        row,
                                    )
                                )
                                for row in db.execute(
                                    "SELECT pagetype,COUNT(*),SUM(pgsize),SUM(payload),SUM(unused) "
                                    "FROM dbstat GROUP BY pagetype"
                                )
                            ]
                        except sqlite3.OperationalError:
                            pages = None
                    report["measurements"].append(
                        dict(
                            page_size=page_size,
                            without_rowid=without_rowid,
                            width=width,
                            payload_bytes=payload,
                            pages=pages,
                            **stats,
                        )
                    )
                    Path(args.output).write_text(json.dumps(report, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--days", type=int, default=1260)
    parser.add_argument("--stocks", type=int, default=6000)
    parser.add_argument("--fields", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--pipeline-repeats", type=int, default=3)
    parser.add_argument("--lag", type=int, default=60)
    parser.add_argument("--reserve-gib", type=float, default=20)
    parser.add_argument("--cpus", default="")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--cold-pipelines", action="store_true")
    probes = parser.add_mutually_exclusive_group()
    probes.add_argument("--memory-probe", action="store_true")
    probes.add_argument("--mmap-probe", action="store_true")
    probes.add_argument("--pages-probe", action="store_true")
    parser.add_argument("--batches", type=int, nargs="+", default=[1, 8, 21, 63])
    parser.add_argument(
        "--kernels", choices=["light", "rank"], nargs="+", default=["light", "rank"]
    )
    args = parser.parse_args()
    if (
        min(
            args.fields,
            args.stocks,
            args.repeats,
            args.pipeline_repeats,
            args.lag,
            *args.batches,
        )
        < 1
        or args.days <= args.lag
    ):
        parser.error("positive dimensions and days > lag are required")
    if args.pages_probe:
        probe_pages(args)
    elif args.mmap_probe:
        probe_mmap(args)
    elif args.memory_probe:
        probe_memory(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
