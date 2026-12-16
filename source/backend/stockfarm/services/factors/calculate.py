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


def evaluate(tree, inputs, mask, memo=None, progress=None, *, start: int = 0):
    """Inputs map names to (float64, uint8) pairs. Never mutate an upstream result.

    When `start > 0` and `memo is None`, only rows `[start:]` are guaranteed valid in
    the returned arrays; each AST node computes only the trailing rows required by
    its parent's window.
    """
    shape = mask.shape
    effective_start = 0 if memo is not None else min(max(0, start), shape[0])
    tick = monotonic() if progress is not None else 0.0

    def pulse(label, done, total):
        nonlocal tick
        now = monotonic()
        if now - tick >= 0.35:
            tick = now
            progress(label, done, total)

    def compute(n, req_start: int):
        if memo is None or n.op not in WINDOW + CROSS:
            return operation(n, req_start)
        if n not in memo:
            pair = operation(n, 0)
            if len(memo) >= 8:
                del memo[next(iter(memo))]
            memo[n] = pair
        return memo[n]

    def operation(n, req_start: int):
        op = n.op
        if op == "name":
            return inputs[n.value]
        s = slice(req_start, None)
        if op == "number":
            if req_start == 0:
                return np.where(mask, np.nan, n.value), mask
            result = np.full(shape, np.nan)
            result[s] = np.where(mask[s], np.nan, n.value)
            return result, mask
        if op in WINDOW:
            t = int(n.value)
            extra = t if op in LAG else t - 1
            child_start = max(0, req_start - extra)
        else:
            child_start = req_start
        x, reason = compute(n.args[0], child_start)
        if op in WINDOW:
            t = int(n.value)
            result = np.full(shape, np.nan)
            why = np.empty(shape, dtype=np.uint8)
            why[s] = SHORT
            kernel = REGISTRY[op]
            if op in LAG:
                begin = max(t, req_start)
                if begin < shape[0]:
                    result[begin:] = kernel.fn(x[begin - t :], t)
                    why[begin:] = (
                        reason[begin - t : shape[0] - t]
                        if kernel.kind == "ref"
                        else np.where(
                            reason[begin:],
                            reason[begin:],
                            reason[begin - t : shape[0] - t],
                        )
                    )
            else:
                if op in PAIR:
                    y, other = compute(n.args[1], child_start)
                    merged = np.empty(shape, dtype=np.uint8)
                    merged[child_start:] = np.where(
                        reason[child_start:],
                        reason[child_start:],
                        other[child_start:],
                    )
                    reason = merged
                begin = max(t - 1, req_start)
                total_steps = max(1, shape[0] - begin)
                for i in range(begin, shape[0]):
                    window = slice(i - t + 1, i + 1)
                    result[i] = (
                        kernel.fn(x[window], y[window])
                        if op in PAIR
                        else kernel.fn(x[window])
                    )
                    why[i] = reason[window].max(axis=0)
                    if progress is not None:
                        pulse(f"{op.upper()}({t})", i - begin + 1, total_steps)
        else:
            why = np.empty(shape, dtype=np.uint8)
            why[s] = reason[s]
            if op in NUMPY:
                arrays = [x[s]]
                why_s = why[s]
                for child in n.args[1:]:
                    values, other = compute(child, req_start)
                    arrays.append(values[s])
                    why_s = np.where(why_s, why_s, other[s])
                why[s] = why_s
                result = np.full(shape, np.nan)
                result[s] = NUMPY[op][0](*arrays)
            elif len(n.args) == 2 and op not in PAIR:
                y, other = compute(n.args[1], req_start)
                why[s] = np.where(why[s], why[s], other[s])
                result = np.full(shape, np.nan)
                result[s] = {
                    "+": np.add,
                    "-": np.subtract,
                    "*": np.multiply,
                    "/": np.divide,
                }[op](x[s], y[s])
            elif op in CROSS:
                result = np.full(shape, np.nan)
                total_steps = max(1, shape[0] - req_start)
                for i in range(req_start, shape[0]):
                    row = x[i]
                    keep = np.isfinite(row)
                    values = row[keep]
                    if len(values):
                        result[i, keep] = REGISTRY[op].fn(values)
                    if progress is not None:
                        pulse(op.upper(), i - req_start + 1, total_steps)
            elif op in REGISTRY:
                result = np.full(shape, np.nan)
                result[s] = REGISTRY[op].fn(x[s])
            else:
                result = np.full(shape, np.nan)
                result[s] = np.negative(x[s]) if op == "negative" else np.positive(x[s])
        # An active stock with pre-listing observations is still in the universe.
        why_s = why[s]
        mask_s = mask[s]
        res_s = result[s]
        why_s[(mask_s == VALID) & (why_s == OUTSIDE)] = SHORT
        why_s[mask_s != 0] = mask_s[mask_s != 0]
        why_s[(why_s == 0) & ~np.isfinite(res_s)] = INVALID
        res_s[why_s != 0] = np.nan
        return result, why

    with np.errstate(all="ignore"):
        return compute(tree, effective_start)
