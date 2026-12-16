"""Release-pinned reads. Collection runs only when the worker is idle."""

import json
from pathlib import Path

from stockfarm.storage.repositories import factors as registry
from stockfarm.storage.repositories import tiles

from . import panel_cache
from .calculate import OUTSIDE
from .engine import point
from .identity import identity


def values(
    root,
    key,
    symbol=None,
    start=None,
    end=None,
    day=None,
    release_id=None,
    version_id=None,
    offset=0,
    limit=500,
):
    with registry.catalog(root) as db:
        if not release_id:
            release_id = registry.one(
                db,
                """SELECT current_release FROM factor_versions WHERE key=?
                    AND id=coalesce(?,(SELECT default_version_id FROM factors WHERE key=?))""",
                (key, version_id, key),
            )["current_release"]
        if not release_id:
            raise ValueError("尚未发布")
        release = registry.one(
            db,
            """SELECT r.* FROM factor_releases r JOIN factor_versions v ON v.id=r.version_id
            WHERE r.id=? AND v.key=?""",
            (release_id, key),
        )
        parts = tiles.manifest(db, release_id)
        mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
    if not symbol:
        day = day or release["last_date"]
    lower, upper = day or start or 0, day or end or 99991231
    slot = None
    if symbol:
        symbol = identity(symbol)
        if symbol not in mapping:
            raise KeyError("证券不存在")
        slot = mapping[symbol]
    rows = []
    coverage = []
    with tiles.blocks(root, release["version_id"]) as reader:
        for month, (block, stats) in parts.items():
            if not lower // 100 <= month <= upper // 100:
                continue
            data, why = tiles.read(reader, block, stats, slot)
            for i, d in enumerate(stats["days"]):
                if not lower <= d <= upper:
                    continue
                if symbol:
                    if why[i, 0] == OUTSIDE:
                        continue
                    coverage.append(stats["coverage"][i])
                    rows.append(point(symbol, d, data[i, 0], why[i, 0]))
                else:
                    coverage.append(stats["coverage"][i])
                    rows.extend(
                        point(k, d, data[i, j], why[i, j])
                        for k, j in mapping.items()
                        if j < data.shape[1] and why[i, j] != OUTSIDE
                    )
    if not symbol:
        rows.sort(key=lambda r: (r["value"] is None, -(r["value"] or 0), r["symbol"]))
    return {
        "release_id": release_id,
        "total": len(rows),
        "items": rows[offset : offset + limit],
        "coverage": coverage[offset : offset + limit] if symbol else coverage,
    }


def collect(root, execute=False):
    """Caller excludes running jobs and queries. Keep previous, recent and referenced releases."""
    with registry.catalog(root, execute) as db:
        rows = db.execute(
            "SELECT id,version_id,upstream,created_at FROM factor_releases ORDER BY rowid DESC"
        ).fetchall()
        protected = set()
        counts = {}
        for release, version, upstream, stamp in rows:
            counts[version] = counts.get(version, 0) + 1
            if counts[version] <= 2 or stamp >= registry.now() - 3600000:
                protected.add(release)
            if release in protected:
                protected.update(json.loads(upstream).values())
        expired = [(r[0],) for r in rows if r[0] not in protected]
        if execute:
            db.executemany("DELETE FROM factor_releases WHERE id=?", expired)
            db.execute(
                "DELETE FROM coverage_months WHERE id NOT IN (SELECT block_id FROM release_months)"
            )
        pending = list(db.execute("SELECT version_id FROM pending_delete"))
        versions = list(db.execute("SELECT id FROM factor_versions"))
        keep = {}
        for v, block, release in db.execute(
            "SELECT r.version_id,m.block_id,r.id FROM factor_releases r JOIN release_months m ON m.release_id=r.id"
        ):
            if release in protected:
                keep.setdefault(v, set()).add(block)
    freed = 0
    for (version,) in pending:
        p = tiles.path(root, version)
        for suffix in ("", "-wal", "-shm"):
            file = Path(str(p) + suffix)
            if file.exists():
                freed += file.stat().st_size
                if execute:
                    file.unlink()
        if execute:
            with registry.catalog(root, True) as db:
                db.execute("DELETE FROM pending_delete WHERE version_id=?", (version,))
    for (version,) in versions:
        path = tiles.path(root, version)
        if not path.is_file() or path.stat().st_size == 0:
            continue
        with tiles.blocks(root, version, execute) as result:
            unused = []
            reclaimable = 0
            for block, size in result.execute(
                "SELECT block,sum(length(data)) FROM tiles GROUP BY block"
            ):
                if block not in keep.get(version, ()):
                    unused.append((block,))
                    reclaimable += size
            if execute and unused:
                with result:
                    result.executemany("DELETE FROM tiles WHERE block=?", unused)
                result.execute("PRAGMA incremental_vacuum")
            freed += reclaimable
    if not versions:
        cache_path = panel_cache.path(root)
        if cache_path.exists():
            if execute:
                freed += panel_cache.remove_files(root)
            else:
                for suffix in ("", "-wal", "-shm"):
                    f = Path(str(cache_path) + suffix)
                    if f.exists():
                        freed += f.stat().st_size
    return {
        "bytes": freed,
        "releases": len(expired),
        "files": len(pending),
        "executed": execute,
    }
