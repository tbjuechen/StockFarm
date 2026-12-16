"""Dense (open day, permanent slot) matrices. NaN always has a reason."""

from time import monotonic

import numpy as np

from .builtin import NUMPY, REGISTRY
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


def evaluate(tree, inputs, mask, memo=None, progress=None):
    """Inputs map names to (float64, uint8) pairs. Never mutate an upstream result."""
    shape = mask.shape
    tick = monotonic() if progress is not None else 0.0

    def pulse(label, done, total):
        nonlocal tick
        now = monotonic()
        if now - tick >= 0.35:
            tick = now
            progress(label, done, total)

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
        if op in NUMPY:
            arrays = [x]
            for child in n.args[1:]:
                values, other = compute(child)
                arrays.append(values)
                why = np.where(why, why, other)
            result = NUMPY[op][0](*arrays)
        elif len(n.args) == 2 and op not in PAIR:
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
                if len(values):
                    result[i, keep] = REGISTRY[op].fn(values)
                if progress is not None:
                    pulse(op.upper(), i + 1, shape[0])
        elif op in WINDOW:
            t = int(n.value)
            result = np.full(shape, np.nan)
            why = np.full(shape, SHORT, dtype=np.uint8)
            kernel = REGISTRY[op]
            if op in LAG:
                result[t:] = kernel.fn(x, t)
                why[t:] = (
                    reason[:-t]
                    if kernel.kind == "ref"
                    else np.where(reason[t:], reason[t:], reason[:-t])
                )
            else:
                if op in PAIR:
                    y, other = compute(n.args[1])
                    reason = np.where(reason, reason, other)
                total_steps = max(1, len(x) - (t - 1))
                for i in range(t - 1, len(x)):
                    window = slice(i - t + 1, i + 1)
                    result[i] = (
                        kernel.fn(x[window], y[window])
                        if op in PAIR
                        else kernel.fn(x[window])
                    )
                    why[i] = reason[window].max(axis=0)
                    if progress is not None:
                        pulse(f"{op.upper()}({t})", i - t + 2, total_steps)
        elif op in REGISTRY:
            result = REGISTRY[op].fn(x)
        else:
            result = np.negative(x) if op == "negative" else np.positive(x)
        # An active stock with pre-listing observations is still in the universe.
        why[(mask == VALID) & (why == OUTSIDE)] = SHORT
        why[mask != 0] = mask[mask != 0]
        why[(why == 0) & ~np.isfinite(result)] = INVALID
        result[why != 0] = np.nan
        return result, why

    with np.errstate(all="ignore"):
        return compute(tree)
