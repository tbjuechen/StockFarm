"""Immutable, independently checksummed monthly factor blocks."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path

import numpy as np
import zstandard as zstd

from stockfarm.services.factors.calculate import OUTSIDE, REASONS, SUSPENDED

WIDTH = 128


def path(root: Path, version: str):
    if not re.fullmatch("[0-9a-f]{32}", version):
        raise ValueError("无效的版本标识")
    return root / "factors" / (version + ".db")


@contextmanager
def blocks_at(p: Path, write=False, *, ephemeral: bool = False):
    if write:
        p.parent.mkdir(parents=True, exist_ok=True)
    elif not p.exists():
        raise ValueError("结果库不存在，请全量重建")
    uri = p.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True)) as db:
        schema = db.execute("PRAGMA user_version").fetchone()[0]
        if not schema and write:
            if ephemeral:
                db.executescript("""
                PRAGMA page_size=32768;
                PRAGMA journal_mode=OFF;
                PRAGMA synchronous=OFF;
                PRAGMA locking_mode=EXCLUSIVE;
                PRAGMA temp_store=MEMORY;
                PRAGMA cache_size=-32768;
                CREATE TABLE IF NOT EXISTS tiles(
                    block TEXT, bucket INTEGER, cols INTEGER, digest BLOB, data BLOB,
                    PRIMARY KEY(block,bucket)
                ) WITHOUT ROWID;
                PRAGMA user_version=1;
                """)
            else:
                db.executescript("""
                PRAGMA page_size=32768;
                PRAGMA auto_vacuum=INCREMENTAL;
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;
                CREATE TABLE IF NOT EXISTS tiles(
                    block TEXT, bucket INTEGER, cols INTEGER, digest BLOB, data BLOB,
                    PRIMARY KEY(block,bucket)
                ) WITHOUT ROWID;
                PRAGMA user_version=1;
                """)
        elif schema != 1:
            raise ValueError("不支持的结果库版本")
        elif write:
            if ephemeral:
                db.execute("PRAGMA journal_mode=OFF")
                db.execute("PRAGMA synchronous=OFF")
                db.execute("PRAGMA locking_mode=EXCLUSIVE")
                db.execute("PRAGMA cache_size=-32768")
            else:
                db.execute("PRAGMA synchronous=NORMAL")
        yield db


@contextmanager
def blocks(root, version, write=False):
    with blocks_at(path(root, version), write) as db:
        yield db


def merge_shards(root: Path, version: str, shard_paths: list[Path]) -> None:
    """Copy pre-compressed tile rows from temporary shard DBs in bounded batches."""
    existing = [p for p in shard_paths if p.is_file() and p.stat().st_size > 0]
    if not existing:
        return
    with blocks(root, version, True) as out:
        for batch_start in range(0, len(existing), 8):
            chunk = existing[batch_start : batch_start + 8]
            attached: list[str] = []
            try:
                for idx, shard in enumerate(chunk):
                    alias = f"shard_{idx}"
                    out.execute(
                        f"ATTACH DATABASE ? AS {alias}", (str(shard.resolve()),)
                    )
                    attached.append(alias)
                with out:
                    for alias in attached:
                        out.execute(
                            f"INSERT INTO main.tiles SELECT * FROM {alias}.tiles"
                        )
            finally:
                for alias in attached:
                    out.execute(f"DETACH DATABASE {alias}")


def summary(days, values, why, mask):
    stats = []
    for day, x, w, m in zip(days, values, why, mask, strict=True):
        listed = int(np.sum(m != OUTSIDE))
        paused = int(np.sum(m == SUSPENDED))
        stats.append(
            {
                "day": day,
                "listed": listed,
                "suspended": paused,
                "expected": listed - paused,
                "bars": int(np.sum(m == 0)),
                "valid": int(np.isfinite(x).sum()),
                "reasons": np.bincount(w, minlength=len(REASONS)).tolist(),
            }
        )
    return {"days": days, "width": WIDTH, "columns": values.shape[1], "coverage": stats}


def checksum(block, bucket, cols, stats, blob):
    layout = [block, bucket, cols, stats["days"], stats["width"], stats["columns"]]
    return sha256(json.dumps(layout).encode() + blob).digest()


def save(db, block, stats, values, why, *, compressor=None, commit: bool = True):
    compressor = compressor or zstd.ZstdCompressor(level=1, threads=0)
    rows = []
    for i in range(0, values.shape[1], WIDTH):
        a = values[:, i : i + WIDTH]
        b = why[:, i : i + WIDTH]
        blob = compressor.compress(a.astype("<f8", copy=False).tobytes() + b.tobytes())
        bucket = i // WIDTH
        cols = a.shape[1]
        rows.append(
            (block, bucket, cols, checksum(block, bucket, cols, stats, blob), blob)
        )
    if commit:
        with db:
            db.executemany("INSERT INTO tiles VALUES(?,?,?,?,?)", rows)
    else:
        db.executemany("INSERT INTO tiles VALUES(?,?,?,?,?)", rows)


def verify(db, block, stats):
    """Verify persisted bucket layout and digests without decompressing payloads."""
    width = stats["width"]
    size = stats["columns"]
    expected = (size + width - 1) // width
    count = 0
    for bucket, cols, digest, data in db.execute(
        "SELECT bucket,cols,digest,data FROM tiles WHERE block=? ORDER BY bucket",
        (block,),
    ):
        if (
            bucket != count
            or cols != min(width, size - bucket * width)
            or digest != checksum(block, bucket, cols, stats, data)
        ):
            raise ValueError("结果分块缺失或校验失败，请全量重建")
        count += 1
    if count != expected:
        raise ValueError("结果分块缺失或校验失败，请全量重建")


def read(db, block, stats, slot=None):
    width = stats["width"]
    n = len(stats["days"])
    size = stats["columns"]
    result = np.full((n, 1 if slot is not None else size), np.nan)
    why = np.full(result.shape, OUTSIDE, dtype=np.uint8)
    decompressor = zstd.ZstdDecompressor()
    if slot is not None:
        if slot >= size:
            return result, why
        bucket = slot // width
        row = db.execute(
            "SELECT cols,digest,data FROM tiles WHERE block=? AND bucket=?",
            (block, bucket),
        ).fetchone()
        if (
            not row
            or row[0] != min(width, size - bucket * width)
            or row[1] != checksum(block, bucket, row[0], stats, row[2])
        ):
            raise ValueError("结果分块缺失或校验失败，请全量重建")
        cols = row[0]
        buf = decompressor.decompress(row[2])
        x = np.frombuffer(buf, dtype="<f8", count=n * cols).reshape(n, cols)
        w = np.frombuffer(buf, dtype=np.uint8, offset=n * cols * 8).reshape(n, cols)
        result[:, 0] = x[:, slot % width]
        why[:, 0] = w[:, slot % width]
        return result, why
    expected = (size + width - 1) // width
    count = 0
    for bucket, cols, digest, data in db.execute(
        "SELECT bucket,cols,digest,data FROM tiles WHERE block=? ORDER BY bucket",
        (block,),
    ):
        if (
            bucket != count
            or cols != min(width, size - bucket * width)
            or digest != checksum(block, bucket, cols, stats, data)
        ):
            raise ValueError("结果分块缺失或校验失败，请全量重建")
        buf = decompressor.decompress(data)
        x = np.frombuffer(buf, dtype="<f8", count=n * cols).reshape(n, cols)
        w = np.frombuffer(buf, dtype=np.uint8, offset=n * cols * 8).reshape(n, cols)
        pos = slice(bucket * width, bucket * width + cols)
        result[:, pos] = x
        why[:, pos] = w
        count += 1
    if count != expected:
        raise ValueError("结果分块缺失或校验失败，请全量重建")
    return result, why


def manifest(db, release):
    return {
        month: (block, json.loads(stats))
        for month, block, stats in db.execute(
            """
        SELECT m.month,m.block_id,c.stats FROM release_months m JOIN coverage_months c ON m.block_id=c.id
        WHERE release_id=? ORDER BY m.month""",
            (release,),
        )
    }
