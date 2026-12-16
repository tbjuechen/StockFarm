"""Dense (open day, permanent slot) matrices. NaN always has a reason."""

from time import monotonic

import numpy as np

from .builtin import CORR, COV, MA, NUMPY, RANK, REGISTRY, STD, SUM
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

_BUILTIN_FAST = {
    "corr": CORR,
    "cov": COV,
    "std": STD,
    "ma": MA,
    "sum": SUM,
    "rank": RANK,
}


def _sliding_sum(x, reason, c_begin: int, t: int, out_val, out_why, pulse, label: str):
    """O(N) sliding-row sum for large windows and output lengths."""
    n = len(x)
    out_rows = n - c_begin
    start = c_begin - t + 1
    sub = x[start:]
    bad_m = ~np.isfinite(sub)
    safe = np.where(bad_m, 0.0, sub)
    cur = safe[:t].sum(axis=0)
    bc = bad_m[:t].sum(axis=0, dtype=np.int32)
    for k in range(out_rows):
        if k > 0:
            out_x = safe[k - 1]
            cur += safe[t - 1 + k]
            cur -= out_x
            bc += bad_m[t - 1 + k]
            bc -= bad_m[k - 1]
            # Re-accumulate any column where an outgoing spike could leave rounding drift.
            spiked = np.flatnonzero(
                (bc == 0) & (np.abs(out_x) > 1e3 * np.maximum(np.abs(cur), 1.0))
            )
            if len(spiked):
                cur[spiked] = safe[k : k + t, spiked].sum(axis=0)
        out_val[k] = np.where(bc == 0, cur, np.nan)
        out_why[k] = reason[start + k : start + k + t].max(axis=0)
        if pulse is not None:
            pulse(label, k + 1, out_rows)


def _sliding_std(x, reason, c_begin: int, t: int, out_val, out_why, pulse, label: str):
    """O(N) scaled sliding-row population std with cancellation fallback."""
    n = len(x)
    out_rows = n - c_begin
    start = c_begin - t + 1
    sx = x[start:]
    bad_m = ~np.isfinite(sx)
    dx = np.where(bad_m, 0.0, sx)
    mx = np.max(np.abs(dx), axis=0)
    scale = np.where(mx > 0, mx, 1.0)
    dx /= scale
    # Shift by first finite value per column to minimize cancellation.
    first_idx = np.argmax(~bad_m, axis=0)
    anchor = dx[first_idx, np.arange(dx.shape[1])]
    dx -= anchor
    dx[bad_m] = 0.0

    chg = np.empty(dx.shape, dtype=np.uint8)
    chg[0] = 0
    np.not_equal(sx[1:], sx[:-1], out=chg[1:])

    sum_x = dx[:t].sum(axis=0)
    sum_xx = np.einsum("ij,ij->j", dx[:t], dx[:t])
    bc = bad_m[:t].sum(axis=0, dtype=np.int32)
    cx = chg[1:t].sum(axis=0, dtype=np.int32)
    inv_t = 1.0 / t

    for k in range(out_rows):
        if k > 0:
            in_i = t - 1 + k
            out_i = k - 1
            in_x = dx[in_i]
            out_x = dx[out_i]
            sum_x += in_x
            sum_x -= out_x
            sum_xx += in_x * in_x
            sum_xx -= out_x * out_x
            bc += bad_m[in_i]
            bc -= bad_m[out_i]
            cx += chg[in_i]
            cx -= chg[k]
            spiked = np.flatnonzero(
                (bc == 0) & (out_x * out_x > 1e4 * np.maximum(sum_xx, 1e-30))
            )
            if len(spiked):
                w = dx[k : k + t, spiked]
                sum_x[spiked] = w.sum(axis=0)
                sum_xx[spiked] = np.einsum("ij,ij->j", w, w)
        vx = sum_xx - sum_x * sum_x * inv_t
        res = np.sqrt(np.maximum(vx * inv_t, 0.0)) * scale
        res[cx == 0] = 0.0
        res[bc > 0] = np.nan
        # Guard against catastrophic cancellation when a column has a large prior spike.
        retry = np.flatnonzero((bc == 0) & (cx > 0) & (vx < 1e-8 * sum_xx))
        if len(retry):
            res[retry] = STD(sx[k : k + t, retry])
        out_val[k] = res
        out_why[k] = reason[start + k : start + k + t].max(axis=0)
        if pulse is not None:
            pulse(label, k + 1, out_rows)


def _sliding_pair(
    op: str, x, y, reason, c_begin: int, t: int, out_val, out_why, pulse, label: str
):
    """O(N) scaled sliding-row CORR / COV with cancellation fallback."""
    n = len(x)
    out_rows = n - c_begin
    start = c_begin - t + 1
    sx = x[start:]
    sy = y[start:]
    bad_m = ~(np.isfinite(sx) & np.isfinite(sy))
    dx = np.where(bad_m, 0.0, sx)
    dy = np.where(bad_m, 0.0, sy)
    mx = np.max(np.abs(dx), axis=0)
    my = np.max(np.abs(dy), axis=0)
    scale_x = np.where(mx > 0, mx, 1.0)
    scale_y = np.where(my > 0, my, 1.0)
    dx /= scale_x
    dy /= scale_y
    cols_idx = np.arange(dx.shape[1])
    first_idx = np.argmax(~bad_m, axis=0)
    dx -= dx[first_idx, cols_idx]
    dy -= dy[first_idx, cols_idx]
    dx[bad_m] = 0.0
    dy[bad_m] = 0.0

    chg_x = np.empty(dx.shape, dtype=np.uint8)
    chg_x[0] = 0
    np.not_equal(sx[1:], sx[:-1], out=chg_x[1:])
    chg_y = np.empty(dy.shape, dtype=np.uint8)
    chg_y[0] = 0
    np.not_equal(sy[1:], sy[:-1], out=chg_y[1:])

    sum_x = dx[:t].sum(axis=0)
    sum_y = dy[:t].sum(axis=0)
    sum_xx = np.einsum("ij,ij->j", dx[:t], dx[:t])
    sum_yy = np.einsum("ij,ij->j", dy[:t], dy[:t])
    sum_xy = np.einsum("ij,ij->j", dx[:t], dy[:t])
    bc = bad_m[:t].sum(axis=0, dtype=np.int32)
    cx = chg_x[1:t].sum(axis=0, dtype=np.int32)
    cy = chg_y[1:t].sum(axis=0, dtype=np.int32)
    inv_t = 1.0 / t
    is_corr = op == "corr"
    ref_fn = CORR if is_corr else COV

    for k in range(out_rows):
        if k > 0:
            in_i = t - 1 + k
            out_i = k - 1
            in_x = dx[in_i]
            out_x = dx[out_i]
            in_y = dy[in_i]
            out_y = dy[out_i]
            sum_x += in_x
            sum_x -= out_x
            sum_y += in_y
            sum_y -= out_y
            sum_xx += in_x * in_x
            sum_xx -= out_x * out_x
            sum_yy += in_y * in_y
            sum_yy -= out_y * out_y
            sum_xy += in_x * in_y
            sum_xy -= out_x * out_y
            bc += bad_m[in_i]
            bc -= bad_m[out_i]
            cx += chg_x[in_i]
            cx -= chg_x[k]
            cy += chg_y[in_i]
            cy -= chg_y[k]
            spiked = np.flatnonzero(
                (bc == 0)
                & (
                    (out_x * out_x > 1e4 * np.maximum(sum_xx, 1e-30))
                    | (out_y * out_y > 1e4 * np.maximum(sum_yy, 1e-30))
                )
            )
            if len(spiked):
                wx = dx[k : k + t, spiked]
                wy = dy[k : k + t, spiked]
                sum_x[spiked] = wx.sum(axis=0)
                sum_y[spiked] = wy.sum(axis=0)
                sum_xx[spiked] = np.einsum("ij,ij->j", wx, wx)
                sum_yy[spiked] = np.einsum("ij,ij->j", wy, wy)
                sum_xy[spiked] = np.einsum("ij,ij->j", wx, wy)
        cv = sum_xy - sum_x * sum_y * inv_t
        if is_corr:
            vx = sum_xx - sum_x * sum_x * inv_t
            vy = sum_yy - sum_y * sum_y * inv_t
            denom = np.sqrt(np.maximum(vx, 0.0) * np.maximum(vy, 0.0))
            res = np.clip(cv / denom, -1.0, 1.0)
            res[(denom <= 0) | (bc > 0) | (cx == 0) | (cy == 0)] = np.nan
            retry = np.flatnonzero(
                (bc == 0)
                & (cx > 0)
                & (cy > 0)
                & ((vx < 1e-8 * sum_xx) | (vy < 1e-8 * sum_yy))
            )
        else:
            res = (cv * inv_t) * scale_x * scale_y
            res[(cx == 0) | (cy == 0)] = 0.0
            res[bc > 0] = np.nan
            retry = np.flatnonzero(
                (bc == 0)
                & (cx > 0)
                & (cy > 0)
                & (np.abs(cv) < 1e-8 * np.sqrt(sum_xx * sum_yy))
            )
        if len(retry):
            res[retry] = ref_fn(sx[k : k + t, retry], sy[k : k + t, retry])
        out_val[k] = res
        out_why[k] = reason[start + k : start + k + t].max(axis=0)
        if pulse is not None:
            pulse(label, k + 1, out_rows)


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
                out_off = begin - req_start
                c_begin = begin - child_start
                fast_ok = (
                    op in _BUILTIN_FAST
                    and kernel.fn is _BUILTIN_FAST[op]
                    and begin < total_rows
                    and (total_rows - begin) >= 2
                )
                label = f"{op.upper()}({t})"
                p_cb = pulse if progress is not None else None
                if fast_ok and op in ("corr", "cov") and t >= 3:
                    _sliding_pair(
                        op,
                        x,
                        y,
                        reason,
                        c_begin,
                        t,
                        result[out_off:],
                        why[out_off:],
                        p_cb,
                        label,
                    )
                elif fast_ok and op == "std" and t >= 3:
                    _sliding_std(
                        x,
                        reason,
                        c_begin,
                        t,
                        result[out_off:],
                        why[out_off:],
                        p_cb,
                        label,
                    )
                elif fast_ok and op in ("ma", "sum"):
                    if t >= 32 and (total_rows - begin) >= 32:
                        _sliding_sum(
                            x,
                            reason,
                            c_begin,
                            t,
                            result[out_off:],
                            why[out_off:],
                            p_cb,
                            label,
                        )
                        if op == "ma":
                            result[out_off:] /= t
                    else:
                        is_ma = op == "ma"
                        for g in range(begin, total_rows):
                            out_i = g - req_start
                            c_i = g - child_start
                            window = slice(c_i - t + 1, c_i + 1)
                            s_val = np.add.reduce(x[window], axis=0)
                            result[out_i] = s_val / t if is_ma else s_val
                            why[out_i] = np.maximum.reduce(reason[window], axis=0)
                            if progress is not None:
                                pulse(label, g - begin + 1, total_steps)
                else:
                    for g in range(begin, total_rows):
                        out_i = g - req_start
                        c_i = g - child_start
                        window = slice(c_i - t + 1, c_i + 1)
                        result[out_i] = (
                            kernel.fn(x[window], y[window])
                            if op in PAIR
                            else kernel.fn(x[window])
                        )
                        why[out_i] = np.maximum.reduce(reason[window], axis=0)
                        if progress is not None:
                            pulse(label, g - begin + 1, total_steps)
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
                if op == "rank" and REGISTRY["rank"].fn is RANK:
                    for i in range(out_rows):
                        row = x[i]
                        idx = np.flatnonzero(np.isfinite(row))
                        count = len(idx)
                        if count == 1:
                            result[i, idx[0]] = 0.5
                        elif count > 1:
                            vals = row[idx]
                            order = np.argsort(vals)
                            sv = vals[order]
                            if np.all(sv[1:] != sv[:-1]):
                                result[i, idx[order]] = np.arange(
                                    count, dtype=np.float64
                                ) / (count - 1)
                            else:
                                diff = np.empty(count + 1, dtype=bool)
                                diff[0] = True
                                diff[-1] = True
                                np.not_equal(sv[1:], sv[:-1], out=diff[1:-1])
                                groups = np.flatnonzero(diff)
                                mids = (groups[:-1] + groups[1:] - 1) / (
                                    2.0 * (count - 1)
                                )
                                result[i, idx[order]] = np.repeat(mids, np.diff(groups))
                        if progress is not None:
                            pulse("RANK", i + 1, total_steps)
                else:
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
        np.putmask(why, why == OUTSIDE, SHORT)
        np.copyto(why, mask_s, where=mask_s != 0)
        bad = why != 0
        inv = (~bad) & ~np.isfinite(result)
        if inv.any():
            why[inv] = INVALID
            bad |= inv
        np.copyto(result, np.nan, where=bad)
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
