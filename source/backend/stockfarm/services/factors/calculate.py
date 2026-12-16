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


def evaluate(
    tree, inputs, mask, memo=None, progress=None, *, start: int = 0, trim: bool = False
):
    """Inputs map names to (float64, uint8) pairs. Never mutate an upstream result.

    When `start > 0` and `memo is None`, each AST node allocates and computes only the
    trailing rows required by its parent's window. Setting `trim=True` returns only
    rows `[start:]` directly without padding a full-height output buffer.
    """
    total_rows, cols = mask.shape
    effective_start = 0 if memo is not None else min(max(0, start), total_rows)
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
            vals, why_in = inputs[n.value]
            return (
                (vals[req_start:], why_in[req_start:]) if req_start else (vals, why_in)
            )
        out_rows = total_rows - req_start
        out_shape = (out_rows, cols)
        mask_s = mask[req_start:]
        if op == "number":
            result = np.full(out_shape, n.value, dtype=np.float64)
            result[mask_s != 0] = np.nan
            return result, mask_s
        if op in WINDOW:
            t = int(n.value)
            extra = t if op in LAG else t - 1
            child_start = max(0, req_start - extra)
        else:
            child_start = req_start
        x, reason = compute(n.args[0], child_start)
        if op in WINDOW:
            t = int(n.value)
            result = np.full(out_shape, np.nan)
            why = np.full(out_shape, SHORT, dtype=np.uint8)
            kernel = REGISTRY[op]
            if op in LAG:
                begin = max(t, req_start)
                if begin < total_rows:
                    out_off = begin - req_start
                    c_begin = begin - child_start
                    c_len = total_rows - child_start
                    result[out_off:] = kernel.fn(x[c_begin - t :], t)
                    why[out_off:] = (
                        reason[c_begin - t : c_len - t]
                        if kernel.kind == "ref"
                        else np.where(
                            reason[c_begin:],
                            reason[c_begin:],
                            reason[c_begin - t : c_len - t],
                        )
                    )
            else:
                if op in PAIR:
                    y, other = compute(n.args[1], child_start)
                    reason = np.where(reason, reason, other)
                begin = max(t - 1, req_start)
                total_steps = max(1, total_rows - begin)
                for g in range(begin, total_rows):
                    out_i = g - req_start
                    c_i = g - child_start
                    window = slice(c_i - t + 1, c_i + 1)
                    result[out_i] = (
                        kernel.fn(x[window], y[window])
                        if op in PAIR
                        else kernel.fn(x[window])
                    )
                    why[out_i] = reason[window].max(axis=0)
                    if progress is not None:
                        pulse(f"{op.upper()}({t})", g - begin + 1, total_steps)
        else:
            why = reason.copy()
            if op in NUMPY:
                arrays = [x]
                for child in n.args[1:]:
                    values, other = compute(child, req_start)
                    arrays.append(values)
                    why = np.where(why, why, other)
                result = np.array(NUMPY[op][0](*arrays), dtype=np.float64, copy=False)
            elif len(n.args) == 2 and op not in PAIR:
                fn = {
                    "+": np.add,
                    "-": np.subtract,
                    "*": np.multiply,
                    "/": np.divide,
                }[op]
                rhs = n.args[1]
                if rhs.op == "number":
                    why = np.where(why, why, mask_s)
                    result = fn(x, rhs.value)
                else:
                    y, other = compute(rhs, req_start)
                    why = np.where(why, why, other)
                    result = fn(x, y)
            elif op in CROSS:
                result = np.full(out_shape, np.nan)
                total_steps = max(1, out_rows)
                for i in range(out_rows):
                    row = x[i]
                    keep = np.isfinite(row)
                    values = row[keep]
                    if len(values):
                        result[i, keep] = REGISTRY[op].fn(values)
                    if progress is not None:
                        pulse(op.upper(), i + 1, total_steps)
            elif op in REGISTRY:
                result = np.array(REGISTRY[op].fn(x), dtype=np.float64, copy=False)
            else:
                result = (
                    np.negative(x)
                    if op == "negative"
                    else np.array(x, dtype=np.float64, copy=True)
                )
            if (
                result.shape != out_shape
                or result.dtype != np.float64
                or not result.flags.writeable
                or result is x
            ):
                result = np.array(
                    np.broadcast_to(result, out_shape), dtype=np.float64, copy=True
                )
        # An active stock with pre-listing observations is still in the universe.
        why[(mask_s == VALID) & (why == OUTSIDE)] = SHORT
        why[mask_s != 0] = mask_s[mask_s != 0]
        why[(why == 0) & ~np.isfinite(result)] = INVALID
        result[why != 0] = np.nan
        return result, why

    with np.errstate(all="ignore"):
        values, why = compute(tree, effective_start)
    if trim or effective_start == 0:
        return values, why
    full_val = np.full(mask.shape, np.nan)
    full_why = np.empty(mask.shape, dtype=np.uint8)
    full_val[effective_start:] = values
    full_why[effective_start:] = why
    return full_val, full_why
