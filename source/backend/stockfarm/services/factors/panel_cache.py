"""Derived monthly columnar market panel cache, synced via market change logs."""

import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

import numpy as np
import zstandard as zstd

from stockfarm.storage.repositories.changes import changes_since

from .calculate import MISSING, OUTSIDE, UNVERIFIED, VALID
from .errors import RetryableFactorError
from .formula import FIELDS, QLIB_FIELDS
from .market import PRICES, Market

SCHEMA = 2
LOCK_TIMEOUT = 15
BASE_FIELDS = frozenset(x.removeprefix("adj_") for x in FIELDS)
COMMON_FIELDS: tuple[str, ...] = (
    "adj_open",
    "adj_high",
    "adj_low",
    "adj_close",
    "volume",
    "amount",
    "turnover_rate",
    "pct_chg",
)
COMMON_BASE_FIELDS: tuple[str, ...] = tuple(
    sorted({x.removeprefix("adj_") for x in COMMON_FIELDS})
)


class CacheFormatError(ValueError):
    """The derived cache has an unsupported format and may be rebuilt."""


class CacheCancelledError(RuntimeError):
    """Raised when an in-progress cache sync is cancelled before commit."""


def path(root: Path) -> Path:
    return root / "factors" / "_market.db"


def remove_files(root: Path) -> int:
    with _access(root, exclusive=True):
        return _remove_files(root)


def _remove_files(root: Path) -> int:
    freed = 0
    base = path(root)
    for suffix in ("", "-wal", "-shm"):
        file = Path(str(base) + suffix)
        if file.exists():
            freed += file.stat().st_size
            file.unlink()
    return freed


def _months(days: list[int]) -> dict[int, list[int]]:
    result: dict[int, list[int]] = defaultdict(list)
    for d in days:
        result[d // 100].append(d)
    return result


@contextmanager
def _access(root: Path, *, exclusive: bool = False):
    """Keep cache files alive across processes using a separate SQLite lock file.

    Shared read transactions allow normal WAL readers and writers to overlap.
    File removal requires an exclusive transaction after all users have left.
    The lock file itself must never be removed while the application is running.
    """
    lock = path(root).with_suffix(".lock")
    lock.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(lock, timeout=LOCK_TIMEOUT)) as db:
        if not db.execute("PRAGMA user_version").fetchone()[0]:
            db.execute("PRAGMA user_version=1")
        db.execute("BEGIN EXCLUSIVE" if exclusive else "BEGIN")
        db.execute("PRAGMA user_version").fetchone()
        try:
            yield
        finally:
            db.rollback()


@contextmanager
def _connect(root: Path, write: bool = False, *, mmap: bool = False):
    with _access(root), _open(root, write, mmap=mmap) as db:
        if not write:
            db.execute("BEGIN")
            # Pin the WAL snapshot before returning the connection to the caller.
            db.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        yield db


@contextmanager
def _open(root: Path, write: bool = False, *, mmap: bool = False):
    p = path(root)
    if write:
        p.parent.mkdir(exist_ok=True)
    uri = p.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=LOCK_TIMEOUT)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not version and write:
            db.executescript(f"""
            PRAGMA page_size=32768;
            PRAGMA auto_vacuum=INCREMENTAL;
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS meta (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                cursor TEXT NOT NULL,
                first_date INTEGER NOT NULL,
                last_date INTEGER NOT NULL,
                width INTEGER NOT NULL
            ) STRICT;
            CREATE TABLE IF NOT EXISTS refreshes (
                job_id TEXT PRIMARY KEY,
                cursor TEXT NOT NULL
            ) STRICT;
            CREATE TABLE IF NOT EXISTS months (
                month INTEGER PRIMARY KEY,
                cols INTEGER NOT NULL,
                days_json TEXT NOT NULL,
                mask_zstd BLOB NOT NULL,
                mult_zstd BLOB,
                mult_ready INTEGER NOT NULL DEFAULT 0
            ) STRICT;
            CREATE TABLE IF NOT EXISTS fields (
                field TEXT NOT NULL,
                month INTEGER NOT NULL,
                cols INTEGER NOT NULL,
                data_zstd BLOB NOT NULL,
                PRIMARY KEY(field, month)
            ) STRICT, WITHOUT ROWID;
            PRAGMA user_version={SCHEMA};
            """)
        elif version != SCHEMA:
            raise CacheFormatError("不支持的行情缓存版本")
        elif write:
            db.execute("PRAGMA synchronous=NORMAL")
        elif mmap:
            db.execute("PRAGMA mmap_size=1073741824")
        yield db


def _compress_array(
    compressor: zstd.ZstdCompressor, arr: np.ndarray, dtype: str
) -> bytes:
    return compressor.compress(arr.astype(dtype, copy=False).tobytes())


def _decompress_array(
    decompressor: zstd.ZstdDecompressor,
    blob: bytes,
    rows: int,
    cols: int,
    width: int,
    dtype: str,
    fill,
) -> np.ndarray:
    buf = decompressor.decompress(blob)
    arr = np.frombuffer(buf, dtype=dtype, count=rows * cols).reshape(rows, cols)
    if cols == width:
        return arr
    out = np.full((rows, width), fill, dtype=dtype)
    out[:, :cols] = arr
    return out


def sync(
    root: Path,
    market,
    days: list[int],
    state,
    mapping: dict[str, int],
    names,
    *,
    force: bool = False,
    refresh_ids=(),
    progress=None,
    cancelled=None,
):
    """Ensure _market.db matches `state` and holds all base fields in `names`."""
    needed_fields = sorted({x.removeprefix("adj_") for x in names})
    need_adj = any(x.startswith("adj_") for x in names)
    width = max(mapping.values()) + 1
    groups = _months(days)
    target_cursor = json.dumps(state)

    def _run():
        with _open(root, write=True) as db:
            # TEMP rows stay private to this connection and may spill to disk.
            # Scanning and compression only hold a WAL read snapshot of the cache.
            db.execute("PRAGMA temp_store=FILE")
            for table in ("months", "fields"):
                db.execute(
                    f"CREATE TEMP TABLE staged_{table} AS SELECT * FROM {table} WHERE 0"
                )
            version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            try:
                meta = db.execute(
                    "SELECT cursor,first_date,last_date,width FROM meta WHERE singleton=1"
                ).fetchone()
                if meta:
                    previous = json.loads(meta[0])
                    if all(
                        a[0] == b[0] for a, b in zip(previous, state, strict=True)
                    ) and any(
                        a[1] > b[1] for a, b in zip(previous, state, strict=True)
                    ):
                        raise RetryableFactorError(
                            "STALE_INPUT", "行情快照落后于共享缓存"
                        )
                prepared = bool(refresh_ids) and all(
                    db.execute(
                        "SELECT 1 FROM refreshes WHERE job_id=? AND cursor=?",
                        (job, target_cursor),
                    ).fetchone()
                    for job in refresh_ids
                )
                changes = None
                if (
                    (not force or prepared)
                    and meta
                    and meta[1] == days[0]
                    and meta[3] <= width
                ):
                    if (
                        meta[0] == target_cursor
                        and meta[2] == days[-1]
                        and meta[3] == width
                    ):
                        changes = []
                    else:
                        changes = changes_since(market, json.loads(meta[0]))

                obsolete = set()
                dirty_qlib = set()
                if changes is None:
                    existing_months: dict[int, tuple[list[int], int, int]] = {}
                    dirty_months = set(groups)
                    mult_dirty = set(groups) if need_adj else set()
                else:
                    existing_months = {
                        m: (json.loads(dj), mr, cols)
                        for m, dj, mr, cols in db.execute(
                            "SELECT month,days_json,mult_ready,cols FROM months"
                        )
                    }
                    obsolete = existing_months.keys() - groups.keys()
                    if obsolete:
                        for m in obsolete:
                            existing_months.pop(m, None)

                    dirty_months = {
                        m
                        for m, dates in groups.items()
                        if m not in existing_months or existing_months[m][0] != dates
                    }
                    mult_dirty: set[int] = set()
                    dirty_qlib: set[int] = set()
                    adj_from: int | None = None
                    for kind, a, b in changes:
                        left = bisect_left(days, a)
                        right = bisect_right(days, b)
                        affected_m = {d // 100 for d in days[left:right]}
                        if kind == "qlib":
                            dirty_qlib.update(affected_m)
                            if state[0][0].startswith("qlib:"):
                                adj_from = a if adj_from is None else min(adj_from, a)
                        else:
                            dirty_months.update(affected_m)
                            if kind in ("daily", "status", "prices", "listing"):
                                adj_from = a if adj_from is None else min(adj_from, a)
                    if adj_from is not None:
                        left = bisect_left(days, adj_from)
                        mult_dirty.update(d // 100 for d in days[left:])
                    if mult_dirty:
                        for m in mult_dirty:
                            if m in existing_months:
                                dates_m, _, cols_m = existing_months[m]
                                existing_months[m] = (dates_m, 0, cols_m)

                missing_field_months: set[int] = set()
                present: dict[str, set[int]] = defaultdict(set)
                if needed_fields:
                    marks = ",".join("?" for _ in needed_fields)
                    for f, m in db.execute(
                        f"SELECT field,month FROM fields WHERE field IN ({marks})",
                        needed_fields,
                    ):
                        if (
                            changes is not None
                            and m not in dirty_months
                            and not (f in QLIB_FIELDS and m in dirty_qlib)
                        ):
                            present[f].add(m)
                    for f in needed_fields:
                        missing_field_months.update(groups.keys() - present[f])

                preserve_fields: list[str] = []
                preserve_mult = False
                if changes is not None and (dirty_months or dirty_qlib or mult_dirty):
                    existing_fields = {
                        row[0]
                        for row in db.execute("SELECT DISTINCT field FROM fields")
                        if row[0] in BASE_FIELDS
                    }
                    for f in sorted(existing_fields - set(needed_fields)):
                        dirty_for_f = dirty_months | (
                            dirty_qlib if f in QLIB_FIELDS else set()
                        )
                        if dirty_for_f & groups.keys():
                            preserve_fields.append(f)
                            present[f] = groups.keys() - dirty_for_f
                    if not need_adj and (dirty_months or mult_dirty):
                        preserve_mult = bool(
                            db.execute(
                                "SELECT 1 FROM months WHERE mult_ready=1 AND mult_zstd IS NOT NULL LIMIT 1"
                            ).fetchone()
                        )

                missing_mult = (
                    {
                        m
                        for m in groups
                        if m in dirty_months
                        or m in mult_dirty
                        or not existing_months.get(m, (None, 0, 0))[1]
                    }
                    if need_adj
                    else (
                        {m for m in (dirty_months | mult_dirty) if m in groups}
                        if preserve_mult
                        else set()
                    )
                )
                work = dirty_months | missing_field_months | missing_mult
                if (
                    not work
                    and meta == (target_cursor, days[0], days[-1], width)
                    and (not refresh_ids or prepared)
                ):
                    db.rollback()
                    return
                if work:
                    total = len(work)
                    done = 0
                    if progress is not None:
                        progress(0, total, None, "cache")
                    compressor = zstd.ZstdCompressor(level=1, threads=0)
                    fetch_fields = sorted(
                        {f for f in needed_fields if len(present[f]) < len(groups)}
                        | set(preserve_fields)
                    )
                    fetch_adj = bool(missing_mult)
                    req_names = [
                        ("adj_" + f if fetch_adj and f in PRICES else f)
                        for f in fetch_fields
                    ]
                    if fetch_adj and not any(x.startswith("adj_") for x in req_names):
                        req_names.append("adj_close")
                    reader = None
                    prev_m = None
                    for m, dates in groups.items():
                        if m not in work:
                            prev_m = None
                            continue
                        if cancelled is not None and cancelled():
                            raise CacheCancelledError("行情缓存同步已取消")
                        if prev_m is None or reader is None:
                            reader = Market(market, days, req_names, slots=mapping)
                        scaled, mask, mult = reader.read_raw(dates)
                        need_month_row = m in dirty_months or m in missing_mult
                        if need_month_row:
                            write_mult = m in missing_mult
                            old_mult_blob = None
                            old_mult_ready = 0
                            if (
                                not write_mult
                                and m not in dirty_months
                                and m not in mult_dirty
                            ):
                                row = db.execute(
                                    "SELECT mult_zstd,mult_ready FROM months WHERE month=?",
                                    (m,),
                                ).fetchone()
                                if row:
                                    old_mult_blob, old_mult_ready = row
                            mult_blob = (
                                _compress_array(compressor, mult, "<f8")
                                if write_mult
                                else old_mult_blob
                            )
                            mult_ready = 1 if write_mult else old_mult_ready
                            db.execute(
                                "INSERT INTO staged_months VALUES(?,?,?,?,?,?)",
                                (
                                    m,
                                    width,
                                    json.dumps(dates),
                                    _compress_array(compressor, mask, "u1"),
                                    mult_blob,
                                    mult_ready,
                                ),
                            )
                        for f in fetch_fields:
                            if m not in present[f]:
                                db.execute(
                                    "INSERT INTO staged_fields VALUES(?,?,?,?)",
                                    (
                                        f,
                                        m,
                                        width,
                                        _compress_array(compressor, scaled[f], "<f8"),
                                    ),
                                )
                        prev_m = m
                        done += 1
                        if progress is not None:
                            progress(done, total, m, "cache")

                if cancelled is not None and cancelled():
                    raise CacheCancelledError("行情缓存同步已取消")

                # End the read snapshot before upgrading to the publishing lock.
                # A concurrent commit invalidates this plan, even at the same cursor.
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA data_version").fetchone()[0] != version:
                    raise RetryableFactorError(
                        "STALE_INPUT", "缓存构建期间已更新，等待重试"
                    )
                if changes is None:
                    db.execute("DELETE FROM fields")
                    db.execute("DELETE FROM months")
                else:
                    for table in ("fields", "months"):
                        db.executemany(
                            f"DELETE FROM {table} WHERE month=?",
                            ((m,) for m in obsolete),
                        )
                    db.executemany(
                        "DELETE FROM fields WHERE month=?", ((m,) for m in dirty_months)
                    )
                    marks = ",".join("?" for _ in QLIB_FIELDS)
                    for m in dirty_qlib:
                        db.execute(
                            f"DELETE FROM fields WHERE month=? AND field IN ({marks})",
                            (m, *QLIB_FIELDS),
                        )
                    db.executemany(
                        "UPDATE months SET mult_zstd=NULL, mult_ready=0 WHERE month=?",
                        ((m,) for m in mult_dirty),
                    )
                db.execute("""INSERT INTO months SELECT * FROM staged_months WHERE 1
                    ON CONFLICT(month) DO UPDATE SET
                    cols=excluded.cols, days_json=excluded.days_json,
                    mask_zstd=excluded.mask_zstd, mult_zstd=excluded.mult_zstd,
                    mult_ready=excluded.mult_ready""")
                db.execute("""INSERT INTO fields SELECT * FROM staged_fields WHERE 1
                    ON CONFLICT(field,month) DO UPDATE SET
                    cols=excluded.cols, data_zstd=excluded.data_zstd""")
                db.execute(
                    """INSERT INTO meta(singleton,cursor,first_date,last_date,width)
                    VALUES(1,?,?,?,?)
                    ON CONFLICT(singleton) DO UPDATE SET
                        cursor=excluded.cursor,
                        first_date=excluded.first_date,
                        last_date=excluded.last_date,
                        width=excluded.width""",
                    (target_cursor, days[0], days[-1], width),
                )
                db.execute("DELETE FROM refreshes WHERE cursor<>?", (target_cursor,))
                db.executemany(
                    "INSERT OR REPLACE INTO refreshes VALUES(?,?)",
                    ((job, target_cursor) for job in refresh_ids),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise

    def rebuildable(exc):
        return isinstance(exc, CacheFormatError) or (
            isinstance(exc, sqlite3.DatabaseError)
            and getattr(exc, "sqlite_errorcode", 0) & 0xFF
            in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
        )

    with _access(root):
        try:
            _run()
            return
        except (ValueError, sqlite3.DatabaseError) as exc:
            if not rebuildable(exc):
                raise
    with _access(root, exclusive=True):
        # Another process may have repaired the cache while we waited.
        try:
            _run()
        except (ValueError, sqlite3.DatabaseError) as exc:
            if not rebuildable(exc):
                raise
            _remove_files(root)
            _run()


@contextmanager
def synced_reader(
    root,
    market,
    days,
    state,
    mapping,
    names,
    *,
    force=False,
    refresh_id=None,
    progress=None,
    cancelled=None,
):
    """Sync and pin a complete snapshot, retrying if a rebuild overtook the sync."""
    width = max(mapping.values()) + 1
    # Only forced rebuilds need a receipt shared with the batch warm-up.
    # Normal readers must leave a prepared cache unchanged.
    options: dict[str, object] = (
        {"refresh_ids": (refresh_id,)} if force and refresh_id else {}
    )
    if progress is not None:
        options["progress"] = progress
    if cancelled is not None:
        options["cancelled"] = cancelled
    for _ in range(3):
        sync(root, market, days, state, mapping, names, force=force, **options)
        force = False
        with CachedMarketReader(root, names, width) as reader:
            if not reader.is_fresh(state, days):
                continue
            yield reader
            return
    raise RetryableFactorError("STALE_INPUT", "共享缓存多次变化，等待重试")


@contextmanager
def preview_reader(root, state, days, width, names):
    """Return a fresh pinned reader or let the preview fall back to market rows."""
    with ExitStack() as connections:
        reader = None
        try:
            candidate = connections.enter_context(
                CachedMarketReader(root, names, width)
            )
            if candidate.is_fresh(state, days):
                reader = candidate
        except (ValueError, sqlite3.DatabaseError, zstd.ZstdError):
            pass
        yield reader


class CachedMarketReader:
    """Read-only columnar market panel reader backed by _market.db."""

    def __init__(self, root: Path, names, width: int):
        self.root = root
        self.names = tuple(names)
        self.fields = sorted({x.removeprefix("adj_") for x in names})
        self.adj = any(x.startswith("adj_") for x in names)
        self.width = width
        self.decompressor = zstd.ZstdDecompressor()
        self._cm = None
        self._db = None

    def __enter__(self):
        self._cm = _connect(self.root, write=False, mmap=True)
        self._db = self._cm.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._cm is not None:
            cm, self._cm, self._db = self._cm, None, None
            return cm.__exit__(exc_type, exc, tb)
        return False

    def is_fresh(self, state, days: list[int]) -> bool:
        """Validate requirements against the same snapshot used by read()."""
        if self._db is None:
            with self:
                return self.is_fresh(state, days)
        db = self._db
        meta = db.execute(
            "SELECT cursor,first_date,last_date,width FROM meta WHERE singleton=1"
        ).fetchone()
        if (
            not meta
            or meta[0] != json.dumps(state)
            or meta[1] != days[0]
            or meta[2] != days[-1]
            or meta[3] > self.width
        ):
            return False
        if (
            self.adj
            and db.execute(
                "SELECT 1 FROM months WHERE mult_ready=0 OR mult_zstd IS NULL LIMIT 1"
            ).fetchone()
        ):
            return False
        count = len(_months(days))
        if db.execute("SELECT count(*) FROM months").fetchone()[0] != count:
            return False
        return all(
            db.execute("SELECT count(*) FROM fields WHERE field=?", (f,)).fetchone()[0]
            == count
            for f in self.fields
        )

    def read(self, days: list[int]):
        if self._db is None:
            with self:
                return self.read(days)
        groups = _months(days)
        n = len(days)
        mask = np.full((n, self.width), OUTSIDE, dtype=np.uint8)
        mult = np.full((n, self.width), np.nan) if self.adj else None
        scaled = {f: np.full((n, self.width), np.nan) for f in self.fields}
        offset = 0
        self._read_into(self._db, groups, mask, mult, scaled, offset)
        inputs = {}
        remaining: dict[str, int] = defaultdict(int)
        for name in self.names:
            remaining[name.removeprefix("adj_")] += 1
        for name in self.names:
            field = name.removeprefix("adj_")
            remaining[field] -= 1
            data = scaled[field].copy() if remaining[field] > 0 else scaled[field]
            why = mask.copy()
            if field in PRICES and name.startswith("adj_"):
                data *= mult
                why[(mask == VALID) & np.isnan(mult)] = UNVERIFIED
            why[(why == VALID) & ~np.isfinite(data)] = MISSING
            data[why != VALID] = np.nan
            inputs[name] = (data, why)
        return inputs, mask

    def _read_into(self, db, groups, mask, mult, scaled, offset):
        for m, subset in groups.items():
            row = db.execute(
                "SELECT cols,days_json,mask_zstd,mult_zstd FROM months WHERE month=?",
                (m,),
            ).fetchone()
            if not row:
                raise ValueError(f"行情缓存缺少月份 {m}")
            cols, days_json, mask_blob, mult_blob = row
            m_days = json.loads(days_json)
            m_rows = len(m_days)
            start = bisect_left(m_days, subset[0])
            if m_days[start : start + len(subset)] != subset:
                raise ValueError("行情缓存日期未对齐")
            src = slice(start, start + len(subset))
            dst = slice(offset, offset + len(subset))
            m_mask = _decompress_array(
                self.decompressor, mask_blob, m_rows, cols, self.width, "u1", OUTSIDE
            )
            mask[dst] = m_mask[src]
            if self.adj:
                if mult_blob is None:
                    raise ValueError(f"行情缓存缺少复权月份 {m}")
                m_mult = _decompress_array(
                    self.decompressor,
                    mult_blob,
                    m_rows,
                    cols,
                    self.width,
                    "<f8",
                    np.nan,
                )
                mult[dst] = m_mult[src]
            for f in self.fields:
                frow = db.execute(
                    "SELECT cols,data_zstd FROM fields WHERE field=? AND month=?",
                    (f, m),
                ).fetchone()
                if not frow:
                    raise ValueError(f"行情缓存缺少字段 {f} {m}")
                f_cols, f_blob = frow
                m_data = _decompress_array(
                    self.decompressor,
                    f_blob,
                    m_rows,
                    f_cols,
                    self.width,
                    "<f8",
                    np.nan,
                )
                scaled[f][dst] = m_data[src]
            offset += len(subset)
