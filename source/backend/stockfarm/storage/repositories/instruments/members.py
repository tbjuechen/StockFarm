"""Historical index constituent interval storage and lookup."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from contextlib import nullcontext
from datetime import date, timedelta
from time import time_ns


def _next_calendar_day(day: int) -> int:
    return int((date.fromisoformat(str(day)) + timedelta(days=1)).strftime("%Y%m%d"))


def _open_days(db) -> list[int]:
    return [
        day
        for (day,) in db.execute(
            "SELECT trade_date FROM trading_calendar WHERE exchange='SH' AND is_open=1 ORDER BY trade_date"
        )
    ]


def merge_intervals(
    spans: Iterable[tuple[int, int]], open_days: Sequence[int] = ()
) -> list[tuple[int, int]]:
    ordered = sorted((int(start), int(end)) for start, end in spans)
    if not ordered:
        return []
    merged: list[tuple[int, int]] = []
    for start, end in ordered:
        if start > end:
            raise ValueError(f"无效区间 {start} > {end}")
        if not merged:
            merged.append((start, end))
            continue
        prev_start, prev_end = merged[-1]
        adjacent = start <= _next_calendar_day(prev_end)
        if not adjacent and open_days:
            pos = bisect_right(open_days, prev_end)
            if pos < len(open_days) and start <= open_days[pos]:
                adjacent = True
        if adjacent:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def replace_index_intervals(
    db,
    index_symbol: str,
    rows: Iterable[tuple[int, int, int]],
    source: str,
) -> int:
    """Replace stored intervals for one index after merging contiguous spans."""
    open_days = _open_days(db)
    grouped: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for instrument_id, start_date, end_date in rows:
        grouped[int(instrument_id)].append((int(start_date), int(end_date)))
    stamp = time_ns() // 1_000_000
    payload = [
        (index_symbol, pk, start, end, source, stamp)
        for pk, spans in grouped.items()
        for start, end in merge_intervals(spans, open_days)
    ]
    with nullcontext() if db.in_transaction else db:
        db.execute(
            "DELETE FROM index_member_intervals WHERE index_symbol = ?",
            (index_symbol,),
        )
        db.executemany(
            """INSERT INTO index_member_intervals
            (index_symbol, instrument_id, start_date, end_date, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)""",
            payload,
        )
    return len(payload)


def extend_index_snapshot(
    db,
    index_symbol: str,
    day: int,
    instrument_ids: Iterable[int],
    source: str,
) -> dict[str, int]:
    """Extend active intervals up to `day` or start new intervals for additions."""
    day = int(day)
    members = sorted({int(pk) for pk in instrument_ids})
    if not members:
        return {"extended": 0, "added": 0, "removed": 0}
    stamp = time_ns() // 1_000_000
    latest_end = db.execute(
        "SELECT MAX(end_date) FROM index_member_intervals WHERE index_symbol = ?",
        (index_symbol,),
    ).fetchone()[0]
    if latest_end is not None and day < latest_end:
        return {"extended": 0, "added": 0, "removed": 0}
    active: dict[int, int] = {}
    if latest_end is not None:
        active = {
            pk: start
            for pk, start in db.execute(
                """SELECT instrument_id, start_date FROM index_member_intervals
                WHERE index_symbol = ? AND end_date = ?""",
                (index_symbol, latest_end),
            )
        }
    extended = 0
    added = 0
    member_set = set(members)
    with nullcontext() if db.in_transaction else db:
        if day == latest_end:
            # Same-day corrections must also remove members missing from the new list.
            for pk in active.keys() - member_set:
                if active[pk] == day:
                    db.execute(
                        "DELETE FROM index_member_intervals WHERE index_symbol=? AND instrument_id=? AND start_date=?",
                        (index_symbol, pk, day),
                    )
                else:
                    prior = int(
                        (date.fromisoformat(str(day)) - timedelta(days=1)).strftime(
                            "%Y%m%d"
                        )
                    )
                    db.execute(
                        "UPDATE index_member_intervals SET end_date=?,updated_at=? WHERE index_symbol=? AND instrument_id=? AND start_date=?",
                        (prior, stamp, index_symbol, pk, active[pk]),
                    )
        for pk in members:
            if pk in active:
                if day > latest_end:
                    db.execute(
                        """UPDATE index_member_intervals
                        SET end_date = ?, updated_at = ?
                        WHERE index_symbol = ? AND instrument_id = ? AND start_date = ?""",
                        (day, stamp, index_symbol, pk, active[pk]),
                    )
                extended += 1
            else:
                db.execute(
                    """INSERT OR REPLACE INTO index_member_intervals
                    (index_symbol, instrument_id, start_date, end_date, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                    (index_symbol, pk, day, day, source, stamp),
                )
                added += 1
    removed = len(set(active) - member_set) if latest_end is not None else 0
    return {"extended": extended, "added": added, "removed": removed}


def members_as_of(db, index_symbol: str, day: int) -> list[tuple[int, str]]:
    return db.execute(
        """SELECT m.instrument_id, i.symbol
        FROM index_member_intervals m
        JOIN instruments i ON i.id = m.instrument_id
        WHERE m.index_symbol = ? AND m.start_date <= ? AND m.end_date >= ?
        ORDER BY i.symbol""",
        (index_symbol, int(day), int(day)),
    ).fetchall()


def index_coverage(db) -> dict[str, dict]:
    rows = db.execute(
        """SELECT index_symbol,
                  MIN(start_date),
                  MAX(end_date),
                  COUNT(*),
                  COUNT(DISTINCT instrument_id)
        FROM index_member_intervals
        GROUP BY index_symbol
        ORDER BY index_symbol"""
    ).fetchall()
    result: dict[str, dict] = {}
    for index_symbol, first_date, last_date, interval_count, distinct_stocks in rows:
        active_count = db.execute(
            """SELECT COUNT(*) FROM index_member_intervals
            WHERE index_symbol = ? AND end_date = ?""",
            (index_symbol, last_date),
        ).fetchone()[0]
        sources = [
            s
            for (s,) in db.execute(
                """SELECT DISTINCT source FROM index_member_intervals
                WHERE index_symbol = ? ORDER BY source""",
                (index_symbol,),
            )
        ]
        result[index_symbol] = {
            "first_date": first_date,
            "last_date": last_date,
            "interval_count": interval_count,
            "distinct_stocks": distinct_stocks,
            "active_count": active_count,
            "sources": sources,
        }
    return result
