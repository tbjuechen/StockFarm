"""Resolve confirmed code changes without ever altering market rows or checkpoints."""

from dataclasses import dataclass

# Reviewed changes of code, not a heuristic based on names or prices.
# Evidence and effective dates: docs/factor-implementation.md.
CHANGES = {
    "000022.SZ": ("001872.SZ", 20181226),
    "000043.SZ": ("001914.SZ", 20191216),
    "300114.SZ": ("302132.SZ", 20250217),
}
PREVIOUS = {new: (old, day) for old, (new, day) in CHANGES.items()}


def identity(symbol: str) -> str:
    return CHANGES[symbol][0] if symbol in CHANGES else symbol


def code_at(security: str, day: int) -> str:
    previous = PREVIOUS.get(security)
    return previous[0] if previous and day < previous[1] else security


@dataclass(frozen=True)
class Listing:
    pk: int
    symbol: str
    first: int
    stop: int
    security: str

    def active(self, day: int) -> bool:
        return self.first <= day < self.stop


def listings(db, symbol: str | None = None) -> list[Listing]:
    """One valid source per day. A backfilled successor is not a second security."""
    rows = db.execute("""
        SELECT id,symbol,list_date,delist_date FROM meta.instruments
        WHERE asset_type='STOCK' AND exchange IN ('SH','SZ') AND list_date IS NOT NULL
        ORDER BY symbol
    """).fetchall()
    present = {r[1] for r in rows}
    result = []
    for pk, code, first, stop in rows:
        key = identity(code)
        if symbol and identity(symbol) != key:
            continue
        stop = stop or 99991231
        if code in CHANGES:
            stop = min(stop, CHANGES[code][1])
        if code in PREVIOUS:
            old, day = PREVIOUS[code]
            if old in present:
                first = max(day, first)
        if first < stop:
            result.append(Listing(pk, code, first, stop, key))
    return result
