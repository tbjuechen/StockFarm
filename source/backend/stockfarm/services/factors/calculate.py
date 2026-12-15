"""Dense (open day, permanent slot) matrices. NaN always has a reason."""

import numpy as np

from .formula import CROSS, WINDOW

VALID, OUTSIDE, SUSPENDED, MISSING, UNVERIFIED, SHORT, INVALID = range(7)
REASONS = (
    "有效",
    "未上市或已退市",
    "停牌",
    "字段缺失",
    "复权未核对",
    "窗口不足",
    "算术异常",
)


def rank(values):
    if len(values) == 1:
        return 0.5
    _, index, counts = np.unique(values, return_inverse=True, return_counts=True)
    return ((np.cumsum(counts) - (counts + 1) / 2) / (len(values) - 1))[index]


def evaluate(tree, inputs, mask, memo=None):
    """Inputs map names to (float64, uint8) pairs. Never mutate an upstream result."""
    shape = mask.shape

    def compute(n):
        if memo is None or n.op not in WINDOW + CROSS:
            return operation(n)
        if n not in memo:
            pair = operation(n)
            if len(memo) >= 8:
                del memo[next(iter(memo))]
            memo[n] = pair
        return memo[n]

    def operation(n):
        op = n.op
        if op == "name":
            return inputs[n.value]
        if op == "number":
            return np.where(mask, np.nan, n.value), mask
        x, reason = compute(n.args[0])
        why = reason.copy()
        if len(n.args) == 2:
            y, other = compute(n.args[1])
            why = np.where(why, why, other)
            result = {"+": np.add, "-": np.subtract, "*": np.multiply, "/": np.divide}[
                op
            ](x, y)
        elif op in CROSS:
            result = np.full(shape, np.nan)
            for i, row in enumerate(x):
                keep = np.isfinite(row)
                values = row[keep]
                if not len(values):
                    continue
                if op == "rank":
                    result[i, keep] = rank(values)
                elif (
                    len(values) > 1
                    and (scale := values.std()) > 0
                    and values.min() != values.max()
                ):
                    result[i, keep] = (values - values.mean()) / scale
        elif op in WINDOW:
            t = int(n.value)
            result = np.full(shape, np.nan)
            why = np.full(shape, SHORT, dtype=np.uint8)
            if op in ("ref", "ret"):
                result[t:] = x[:-t]
                why[t:] = reason[:-t]
                if op == "ret":
                    result[t:] = x[t:] / x[:-t] - 1
                    why[t:] = np.where(reason[t:], reason[t:], reason[:-t])
            else:
                fn = {
                    "ma": np.mean,
                    "min": np.min,
                    "max": np.max,
                    "sum": np.sum,
                    "std": np.std,
                }[op]
                for i in range(t - 1, len(x)):
                    window = slice(i - t + 1, i + 1)
                    result[i] = fn(x[window], axis=0)
                    why[i] = reason[window].max(axis=0)
        else:
            result = {
                "log": np.log,
                "abs": np.abs,
                "negative": np.negative,
                "positive": np.positive,
            }[op](x)
        # An active stock with pre-listing observations is still in the universe.
        why[(mask == VALID) & (why == OUTSIDE)] = SHORT
        why[mask != 0] = mask[mask != 0]
        why[(why == 0) & ~np.isfinite(result)] = INVALID
        result[why != 0] = np.nan
        return result, why

    with np.errstate(all="ignore"):
        return compute(tree)
