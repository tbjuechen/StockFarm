"""Align float32 features by their own offset into the provider calendar."""

from collections.abc import Iterator
from math import isclose, isfinite
from struct import unpack

from stockfarm.providers.qlib.releases import FIELDS, read_series


def convert(field: str, value: float) -> int | float | None:
    if not isfinite(value):
        return None
    if field == "factor":
        return value if value > 0 else None
    if field in ("turnover_rate", "turnover_rate_f", "dv_ratio", "dv_ttm"):
        return value / 100
    if field.endswith(("_share", "_mv")):
        # The source provides ten thousand shares or ten thousand yuan.
        return round(value * 10000)
    return value


def rows(
    pk: int, days: list[int], start: int, stop: int, series: dict[str, bytes]
) -> Iterator[tuple]:
    columns = []
    for field in FIELDS:
        raw = series.get(field)
        if raw is None:
            columns.append(())
            continue
        offset = read_series(raw, len(days))
        left = max(offset, start)
        right = min(stop, offset + len(raw) // 4 - 1)
        if left >= right:
            columns.append(())
            continue
        data = unpack(
            f"<{right - left}f", raw[(left - offset + 1) * 4 : (right - offset + 1) * 4]
        )
        columns.append(
            (None,) * (left - start) + tuple(convert(field, v) for v in data)
        )
    from itertools import zip_longest

    for index, values in enumerate(zip_longest(*columns), start):
        if any(v is not None for v in values):
            yield pk, days[index], *values


def factor_events(history: list[dict]) -> list[dict] | None:
    """Use one scale for the whole chart. Never splice supplier factor bases."""
    if not history or any(
        not bar["qlib_factor"] or bar["factor_base"] != history[0]["factor_base"]
        for bar in history
    ):
        return None
    first = previous = history[0]["qlib_factor"]
    last = history[-1]["qlib_factor"]
    events = []
    for bar in history:
        value = bar["qlib_factor"]
        if isclose(value, previous, rel_tol=1e-6):
            continue
        events.append(
            {
                "ex_date": bar["trade_date"],
                "back_adjust_factor": value / first,
                "fore_adjust_factor": value / last,
                "adjust_factor": value / previous,
            }
        )
        previous = value
    return events
