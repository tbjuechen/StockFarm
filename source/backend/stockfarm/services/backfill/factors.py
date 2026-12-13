"""Validate sparse corporate-action events before publishing their paired bars."""

from math import isfinite

from stockfarm.services.metadata.snapshot import A_SHARE, day_number

FACTOR_FIELDS = "code dividOperateDate foreAdjustFactor backAdjustFactor adjustFactor"


def normalize_factors(rows, ids, first, last, symbol=None):
    seen = set()
    factors = []
    for code, date, fore, back, adjust in rows:
        if symbol is None and not A_SHARE.fullmatch(code):
            continue
        day = day_number(date)
        if (
            (symbol and symbol != code)
            or code not in ids
            or not day
            or not first <= day <= last
        ):
            raise ValueError(f"复权因子代码或日期异常 {code} {date}")
        values = tuple(float(v) for v in (fore, back, adjust))
        if (code, day) in seen or not all(isfinite(v) and v > 0 for v in values):
            raise ValueError(f"复权因子重复或无效 {code} {date}")
        seen.add((code, day))
        factors.append((ids[code], day, *values))
    return factors
