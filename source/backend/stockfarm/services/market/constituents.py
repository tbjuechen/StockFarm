"""Historical index constituent import (Qlib) and official CSI snapshot sync."""

import json
import logging
from pathlib import Path

from stockfarm.providers import csindex
from stockfarm.providers.qlib.instruments import (
    extract_intervals,
    fetch_instruments_archive,
)
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.instruments.members import (
    extend_index_snapshot,
    index_coverage,
    replace_index_intervals,
)
from stockfarm.storage.repositories.watchlists import save as save_watchlist
from stockfarm.storage.repositories.watchlists import today

CSI_SYMBOLS = {code: f"{code}.SH" for code in csindex.SIZES}
logger = logging.getLogger(__name__)


def _stock_ids(meta_db) -> dict[str, int]:
    return dict(
        meta_db.execute("SELECT symbol, id FROM instruments WHERE asset_type = 'STOCK'")
    )


def record_csi_snapshot(root: Path, index_code: str, day: int, members: dict[str, str]):
    """Mirror an official CSI snapshot into metadata.db index_member_intervals."""
    index_symbol = CSI_SYMBOLS.get(index_code)
    if not index_symbol:
        return None
    with connection(root / "metadata.db") as meta:
        ids = _stock_ids(meta)
        matched = [ids[sym] for sym in members if sym in ids]
        if not matched:
            return {"extended": 0, "added": 0, "removed": 0, "matched": 0}
        stats = extend_index_snapshot(meta, index_symbol, day, matched, "csindex")
        return {**stats, "matched": len(matched)}


def import_qlib_constituents(
    root: Path, *, archive: Path | None = None, tag: str | None = None
) -> dict:
    """Import historical CSI300/500/800/1000 constituent intervals from Qlib archive."""
    with connection(root / "metadata.db") as meta:
        ids = _stock_ids(meta)
        if not ids:
            raise ValueError("请先同步证券资料，再导入历史指数成分")

    resolved_tag = tag
    if archive is None:
        resolved_tag, archive = fetch_instruments_archive(root, tag=tag)
    extracted = extract_intervals(archive)

    summary = {}
    with connection(root / "metadata.db") as meta, meta:
        meta.execute("ATTACH DATABASE ? AS personal", (str(root / "user.db"),))
        meta.execute("BEGIN IMMEDIATE")
        for index_symbol, raw_rows in sorted(extracted.items()):
            matched = []
            unmatched = 0
            for sym, start, end in raw_rows:
                pk = ids.get(sym)
                if pk is None:
                    unmatched += 1
                else:
                    matched.append((pk, start, end))
            if not matched:
                summary[index_symbol] = {
                    "intervals": 0,
                    "raw_rows": len(raw_rows),
                    "unmatched": unmatched,
                }
                continue
            count = replace_index_intervals(meta, index_symbol, matched, "qlib")
            # Rebuild the tail from official snapshots, including same-day corrections.
            last = max(end for _, _, end in matched)
            for day, members in meta.execute(
                """SELECT s.day,s.members FROM personal.watchlist_snapshots s
                JOIN personal.watchlist_groups g ON g.id=s.group_id WHERE g.index_code=? AND s.day>=? ORDER BY s.day""",
                (index_symbol.split(".")[0], last),
            ):
                extend_index_snapshot(
                    meta,
                    index_symbol,
                    day,
                    (ids[s] for s in json.loads(members) if s in ids),
                    "csindex",
                )
            summary[index_symbol] = {
                "intervals": count,
                "raw_rows": len(raw_rows),
                "unmatched": unmatched,
            }
        coverage = index_coverage(meta)
    return {"tag": resolved_tag, "imported": summary, "coverage": coverage}


def refresh_all_csi(root: Path) -> dict:
    """Refresh all built-in CSI index watchlists and extend historical intervals."""
    with connection(root / "user.db") as db:
        groups = db.execute(
            """SELECT id, name, index_code FROM watchlist_groups
            WHERE index_code IS NOT NULL ORDER BY sort_order, id"""
        ).fetchall()
    results = []
    failed = 0
    for gid, name, code in groups:
        if code not in csindex.SIZES:
            continue
        try:
            day, members = csindex.fetch(code)
            if day > today():
                raise ValueError("日期异常")
            with connection(root / "user.db") as db, db:
                save_watchlist(db, gid, day, members)
            interval_stats = record_csi_snapshot(root, code, day, members)
            results.append(
                {
                    "id": gid,
                    "name": name,
                    "code": code,
                    "symbol": CSI_SYMBOLS[code],
                    "day": day,
                    "count": len(members),
                    "intervals": interval_stats,
                    "ok": True,
                }
            )
        except Exception as exc:
            failed += 1
            logger.warning("CSI refresh failed for %s (%s)", name, code, exc_info=True)
            results.append(
                {
                    "id": gid,
                    "name": name,
                    "code": code,
                    "symbol": CSI_SYMBOLS[code],
                    "ok": False,
                    "error": str(exc),
                }
            )
    return {
        "total": len(results),
        "succeeded": len(results) - failed,
        "failed": failed,
        "items": results,
    }
