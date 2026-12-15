"""Dense (open day, permanent slot) matrices. NaN always has a reason."""

import numpy as np

from .formula import CROSS, LAG, PAIR, WINDOW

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


def paired(op, a, b):
    # Shift before centering so constant decimal inputs have exactly zero variance.
    a = a - a[0]
    b = b - b[0]
    a -= a.mean(axis=0)
    b -= b.mean(axis=0)
    product = (a * b).sum(axis=0)
    if op == "cov":
        return product / len(a)
    scale = np.linalg.norm(a, axis=0) * np.linalg.norm(b, axis=0)
    return np.clip(product / scale, -1, 1)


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
        if len(n.args) == 2 and op not in PAIR:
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
            if op in LAG:
                result[t:] = x[:-t]
                why[t:] = reason[:-t]
                if op != "ref":
                    result[t:] = x[t:] / x[:-t] - 1 if op == "ret" else x[t:] - x[:-t]
                    why[t:] = np.where(reason[t:], reason[t:], reason[:-t])
            else:
                if op in PAIR:
                    y, other = compute(n.args[1])
                    reason = np.where(reason, reason, other)
                if op == "decay_linear":
                    weights = np.arange(1, t + 1, dtype=float)
                    weights /= weights.sum()
                fn = {
                    "median": np.median,
                    "ma": np.mean,
                    "min": np.min,
                    "max": np.max,
                    "sum": np.sum,
                    "std": np.std,
                }.get(op)
                for i in range(t - 1, len(x)):
                    window = slice(i - t + 1, i + 1)
                    a = x[window]
                    if op in PAIR:
                        result[i] = paired(op, a, y[window])
                    elif op == "ts_rank":
                        less = (a < a[-1]).sum(axis=0)
                        ties = (a == a[-1]).sum(axis=0)
                        result[i] = (less + (ties - 1) / 2) / (t - 1) if t > 1 else 0.5
                    elif op == "decay_linear":
                        result[i] = np.einsum("i,ij->j", weights, a)
                    else:
                        result[i] = fn(a, axis=0)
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
