"""Offline single-thread kernel and storage benchmark. Never opens StockFarm data."""

import os


def limit_threads():
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "MKL_NUM_THREADS",
        "POLARS_MAX_THREADS",
    ):
        os.environ[var] = "1"


limit_threads()

import argparse
import json
import sqlite3
import tempfile
from pathlib import Path
from time import perf_counter as now
from time import process_time

import numpy as np
import psutil
import zstandard as zstd

compress = zstd.ZstdCompressor(level=1, threads=0).compress
decompress = zstd.ZstdDecompressor().decompress


def calculate(prices, lag, rank):
    out = np.full_like(prices, np.nan)
    out[lag:] = prices[lag:] / prices[:-lag] - 1
    if rank:
        # Synthetic continuous random values have no ties or missing quotes.
        out[lag:] = np.argsort(np.argsort(out[lag:], axis=1), axis=1) / (
            prices.shape[1] - 1
        )
    return out


def tiles(block, width):
    for i in range(0, block.shape[1], width):
        part = block[:, i : i + width]
        yield i // width, compress(part.tobytes() + np.isnan(part).tobytes())


def unpack(blob, days):
    buf = decompress(blob)
    return np.frombuffer(buf, count=len(buf) // 9, dtype=np.float64).reshape(days, -1)


def bench(prices, root, period, width, count):
    t0 = now()
    cpu = process_time()
    calc = write = update = decode = 0
    size = wal = 0
    queries = []
    for index in range(count):
        path = root / "result.db"
        db = sqlite3.connect(path)
        db.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; CREATE TABLE tiles(period,bucket,blob,PRIMARY KEY(period,bucket)) WITHOUT ROWID;"
        )
        lag = 20 + index // 2
        rank = index % 2
        start = now()
        out = calculate(prices[:-1], lag, rank)
        calc += now() - start
        start = now()
        last = (len(out) - 1) // period
        for month in range(last + 1):
            block = out[month * period : (month + 1) * period]
            with db:
                db.executemany(
                    "INSERT INTO tiles VALUES (?,?,?)",
                    ((month, b, binary) for b, binary in tiles(block, width)),
                )
        write += now() - start
        if index == 0:
            for _ in range(21):
                start = now()
                section = np.concatenate(
                    [
                        unpack(x, len(block))[-1]
                        for (x,) in db.execute(
                            "SELECT blob FROM tiles WHERE period=? ORDER BY bucket",
                            (last,),
                        )
                    ]
                )
                order = np.argsort(-section)[:500]
                middle = now()
                series = np.concatenate(
                    [
                        unpack(x, period if m < last else len(block))[:, 0]
                        for m, x in db.execute(
                            "SELECT period,blob FROM tiles WHERE bucket=0 ORDER BY period"
                        )
                    ]
                )
                end = now()
                assert len(order) > 0
                np.testing.assert_equal(section, out[-1])
                np.testing.assert_equal(series, out[:, 0])
                queries.append([(middle - start) * 1000, (end - middle) * 1000])
        start = now()
        latest = calculate(prices[-lag - 1 :], lag, rank)[-1]
        start_read = now()
        old = np.concatenate(
            [
                unpack(x, len(block))
                for (x,) in db.execute(
                    "SELECT blob FROM tiles WHERE period=? ORDER BY bucket", (last,)
                )
            ],
            axis=1,
        )
        decode += now() - start_read
        new = np.vstack([old, latest]) if len(block) < period else latest[None, :]
        with db:
            db.executemany(
                "INSERT INTO tiles VALUES (?,?,?)",
                ((last + 1, b, x) for b, x in tiles(new, width)),
            )
        update += now() - start
        stored = np.concatenate(
            [
                unpack(x, len(new))
                for (x,) in db.execute(
                    "SELECT blob FROM tiles WHERE period=? ORDER BY bucket", (last + 1,)
                )
            ],
            axis=1,
        )
        if len(block) < period:
            np.testing.assert_equal(stored[:-1], block)
        np.testing.assert_equal(stored[-1], latest)
        wal = max(wal, (root / "result.db-wal").stat().st_size)
        db.close()
        size += path.stat().st_size
        path.unlink()
    print(
        json.dumps(
            {
                "period": period,
                "tail": len(block),
                "width": width,
                "count": count,
                "calc_s": calc,
                "write_s": write,
                "append_s": update,
                "decode_s": decode,
                "mb": size / 1e6,
                "wal_mb_sample": wal / 1e6,
                "first_ms": queries[0],
                "warm_p95_ms": np.percentile(queries[1:], 95, axis=0).tolist(),
                "cpu_s": process_time() - cpu,
                "wall_s": now() - t0,
                "threads": psutil.Process().num_threads(),
            },
            default=float,
        ),
        flush=True,
    )


def columnar(prices, root):
    import pyarrow as pa
    import pyarrow.parquet as pq

    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)

    def write(path, block):
        flat = block.T.ravel()
        pq.write_table(
            pa.table({"value": flat, "reason": np.isnan(flat).astype("uint8")}),
            path,
            compression="zstd",
            compression_level=1,
            use_dictionary=False,
        )

    def read(path):
        data = pq.read_table(path, use_threads=False)
        return data["value"].to_numpy().reshape(prices.shape[1], -1).T

    out = calculate(prices, 20, False)
    start = now()
    paths = []
    for i in range(0, len(out) - 1, 21):
        paths.append(root / f"{i}.parquet")
        write(paths[-1], out[i : min(i + 21, len(out) - 1)])
    full = now() - start
    start = now()
    last = read(paths[-1])
    new = np.vstack([last, out[-1]]) if len(last) < 21 else out[-1:]
    write(root / "next.parquet", new)
    append = now() - start
    np.testing.assert_equal(read(root / "next.parquet"), new)
    timings = []
    for _ in range(6):
        start = now()
        np.argsort(-read(paths[-1])[-1])[:500]
        mid = now()
        seq = np.concatenate([read(p)[:, 0] for p in paths])
        timings.append([(mid - start) * 1e3, (now() - mid) * 1e3])
        np.testing.assert_equal(seq, out[:-1, 0])
    print(
        {
            "parquet_mb": sum(p.stat().st_size for p in root.glob("*.parquet")) / 1e6,
            "write_s": full,
            "append_s": append,
            "query_ms": np.median(timings, axis=0).tolist(),
        }
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stocks", type=int, default=5500)
    parser.add_argument("--days", type=int, default=5000)
    parser.add_argument("--layouts-only", action="store_true")
    parser.add_argument("--parquet", action="store_true")
    args = parser.parse_args()
    if args.days < 72 or args.stocks < 2:
        parser.error("need at least 72 days and two stocks")
    prices = np.random.default_rng(48).uniform(1, 150, (args.days + 1, args.stocks))
    with tempfile.TemporaryDirectory() as tmp:
        for period in (245, 21):
            for width in (32, 64, 128):
                bench(prices, Path(tmp), period, width, 1)
        if args.parquet:
            columnar(prices, Path(tmp))
        if args.layouts_only:
            return
        for n in (10, 100):
            bench(prices, Path(tmp), 21, 128, n)


if __name__ == "__main__":
    main()
