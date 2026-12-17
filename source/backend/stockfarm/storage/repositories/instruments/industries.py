"""Industry membership intervals supporting both snapshot tracking and PIT imports."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from contextlib import nullcontext
from datetime import date, timedelta
from time import time_ns


def _previous_calendar_day(day: int) -> int:
    return int((date.fromisoformat(str(day)) - timedelta(days=1)).strftime("%Y%m%d"))


def upsert_snapshot(
    db,
    scheme: str,
    day: int,
    mapping: Mapping[int, tuple[str, str, str]],
    source: str,
) -> dict[str, int]:
    """Record a latest industry snapshot and track observed changes as PIT transitions."""
    day = int(day)
    stamp = time_ns() // 1_000_000
    prev_day = _previous_calendar_day(day)
    current = {
        pk: (start, l1, l2, l3, is_pit)
        for pk, start, l1, l2, l3, is_pit in db.execute(
            """SELECT instrument_id, start_date, level1, level2, level3, is_pit
            FROM industry_membership
            WHERE scheme = ? AND end_date IS NULL""",
            (scheme,),
        )
    }
    inserted = changed = unchanged = 0
    with nullcontext() if db.in_transaction else db:
        for pk, (l1, l2, l3) in mapping.items():
            l1, l2, l3 = l1.strip(), l2.strip(), l3.strip()
            if not l1:
                continue
            existing = current.get(pk)
            if existing is None:
                db.execute(
                    """INSERT OR REPLACE INTO industry_membership
                    (instrument_id, scheme, level1, level2, level3, start_date, end_date, is_pit, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, NULL, 0, ?, ?)""",
                    (pk, scheme, l1, l2, l3, day, source, stamp),
                )
                inserted += 1
                continue
            start, old_l1, old_l2, old_l3, _ = existing
            if day < start:
                raise ValueError("行业快照早于当前区间，已取消写入")
            if (old_l1, old_l2, old_l3) == (l1, l2, l3):
                db.execute(
                    """UPDATE industry_membership SET updated_at = ?
                    WHERE instrument_id = ? AND scheme = ? AND start_date = ?""",
                    (stamp, pk, scheme, start),
                )
                unchanged += 1
            elif day > start:
                db.execute(
                    """UPDATE industry_membership SET end_date = ?, updated_at = ?
                    WHERE instrument_id = ? AND scheme = ? AND start_date = ?""",
                    (prev_day, stamp, pk, scheme, start),
                )
                db.execute(
                    """INSERT OR REPLACE INTO industry_membership
                    (instrument_id, scheme, level1, level2, level3, start_date, end_date, is_pit, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, NULL, 1, ?, ?)""",
                    (pk, scheme, l1, l2, l3, day, source, stamp),
                )
                changed += 1
            else:
                db.execute(
                    """UPDATE industry_membership
                    SET level1 = ?, level2 = ?, level3 = ?, source = ?, updated_at = ?
                    WHERE instrument_id = ? AND scheme = ? AND start_date = ?""",
                    (l1, l2, l3, source, stamp, pk, scheme, start),
                )
                changed += 1
    return {"inserted": inserted, "changed": changed, "unchanged": unchanged}


def import_pit_intervals(
    db,
    scheme: str,
    rows: Iterable[tuple[int, str, str, str, int, int | None]],
    source: str,
    *,
    replace: bool = True,
) -> int:
    """Validate and persist point-in-time industry intervals for `scheme`."""
    grouped: dict[int, list[tuple[int, int | None, str, str, str]]] = defaultdict(list)
    for pk, l1, l2, l3, start, end in rows:
        l1, l2, l3 = l1.strip(), l2.strip(), l3.strip()
        if not l1:
            raise ValueError("一级行业名称不能为空")
        start = int(start)
        end = int(end) if end is not None else None
        if end is not None and start > end:
            raise ValueError(f"行业区间起止日期无效: {start} > {end}")
        grouped[int(pk)].append((start, end, l1, l2, l3))

    stamp = time_ns() // 1_000_000
    payload = []
    for pk, spans in grouped.items():
        spans.sort(key=lambda item: item[0])
        for idx, (start, end, l1, l2, l3) in enumerate(spans):
            if idx > 0:
                prev_start, prev_end, *_ = spans[idx - 1]
                if prev_end is None or start <= prev_end:
                    raise ValueError(
                        f"证券 {pk} 存在重叠行业区间 ({prev_start}..{prev_end} 与 {start}..{end})"
                    )
            payload.append((pk, scheme, l1, l2, l3, start, end, 1, source, stamp))

    with nullcontext() if db.in_transaction else db:
        if replace:
            db.execute(
                "DELETE FROM industry_membership WHERE scheme = ? AND is_pit=1",
                (scheme,),
            )
        else:
            for pk, _, _, _, _, start, end, *_ in payload:
                if db.execute(
                    """SELECT 1 FROM industry_membership
                    WHERE scheme=? AND instrument_id=? AND is_pit=1
                    AND start_date<>? AND start_date<=? AND coalesce(end_date,99991231)>=?""",
                    (scheme, pk, start, end or 99991231, start),
                ).fetchone():
                    raise ValueError(f"证券 {pk} 与已有行业区间重叠")
        # Keep unrelated latest snapshots. An open PIT interval supersedes the
        # snapshot for that stock when syncing subsequent observations.
        db.executemany(
            """DELETE FROM industry_membership WHERE scheme=? AND instrument_id=?
            AND is_pit=0 AND end_date IS NULL""",
            ((scheme, row[0]) for row in payload if row[6] is None),
        )
        db.executemany(
            """INSERT OR REPLACE INTO industry_membership
            (instrument_id, scheme, level1, level2, level3, start_date, end_date, is_pit, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            payload,
        )
    return len(payload)


def industry_as_of(
    db,
    scheme: str,
    day: int,
    *,
    allow_snapshot: bool = False,
) -> dict[int, tuple[str, str, str, bool]]:
    """Return {instrument_id: (level1, level2, level3, is_pit)} as of `day`."""
    day = int(day)
    result: dict[int, tuple[str, str, str, bool]] = {}
    for pk, l1, l2, l3 in db.execute(
        """SELECT instrument_id, level1, level2, level3
        FROM industry_membership
        WHERE scheme = ? AND is_pit = 1 AND start_date <= ?
          AND (end_date IS NULL OR end_date >= ?)""",
        (scheme, day, day),
    ):
        result[pk] = (l1, l2, l3, True)
    if allow_snapshot:
        for pk, l1, l2, l3 in db.execute(
            """SELECT instrument_id, level1, level2, level3
            FROM industry_membership
            WHERE scheme = ? AND is_pit = 0
            ORDER BY start_date DESC""",
            (scheme,),
        ):
            result.setdefault(pk, (l1, l2, l3, False))
    return result


def industry_summary(db) -> list[dict]:
    schemes = [
        scheme
        for (scheme,) in db.execute(
            "SELECT DISTINCT scheme FROM industry_membership ORDER BY scheme"
        )
    ]
    items = []
    for scheme in schemes:
        pit_count, pit_first, pit_last = db.execute(
            """SELECT COUNT(DISTINCT instrument_id), MIN(start_date), MAX(COALESCE(end_date, start_date))
            FROM industry_membership WHERE scheme = ? AND is_pit = 1""",
            (scheme,),
        ).fetchone()
        snap_count, snap_last = db.execute(
            """SELECT COUNT(DISTINCT instrument_id), MAX(start_date)
            FROM industry_membership WHERE scheme = ? AND is_pit = 0""",
            (scheme,),
        ).fetchone()
        level1_count = db.execute(
            "SELECT COUNT(DISTINCT level1) FROM industry_membership WHERE scheme = ?",
            (scheme,),
        ).fetchone()[0]
        sources = [
            s
            for (s,) in db.execute(
                "SELECT DISTINCT source FROM industry_membership WHERE scheme = ? ORDER BY source",
                (scheme,),
            )
        ]
        items.append(
            {
                "scheme": scheme,
                "pit_ready": pit_count > 0,
                "pit_stocks": pit_count,
                "pit_first_date": pit_first,
                "pit_last_date": pit_last,
                "snapshot_stocks": snap_count,
                "snapshot_date": snap_last,
                "level1_count": level1_count,
                "sources": sources,
            }
        )
    return items
