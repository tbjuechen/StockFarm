from pprint import pformat
from typing import Literal

import numpy as np
from pydantic import Field

from .cross_section import Config, Preprocess, compute_ic_series, preprocess, rolling_ic


class Factor(Config):
    key: str = Field(min_length=1)
    direction: Literal[1, -1, "auto"] = 1
    weight: float = Field(1, ge=0)
    preprocess: Preprocess | None = None


class Selection(Config):
    top_n: int = Field(20, ge=1, le=500)
    buffer_n: int | None = Field(None, ge=1)
    weighting: Literal["equal", "score", "inv_vol"] = "equal"
    max_single_weight: float = Field(0.1, ge=0.01, le=1)
    max_industry_weight: float | None = Field(None, gt=0, le=1)


class FactorFormConfig(Config):
    factors: list[Factor] = Field(min_length=1)
    preprocess: Preprocess = Preprocess()
    combine_method: Literal["equal", "custom", "icir"] = "equal"
    window: int = Field(60, ge=2)
    horizon: int | None = Field(None, ge=1)
    selection: Selection = Selection()


def generate_code(form):
    config = pformat(form.model_dump(exclude_none=True), width=75, sort_dicts=False)
    return f"""# 修改因子方向、预处理或选股参数后重新运行
FORM = {config}

def on_rebalance(ctx):
    # 仅使用截至当日已实现的收益计算滚动权重
    score = ctx.combine(FORM)
    return ctx.select_top(score, **FORM['selection'])
"""


def statistics(ctx, key, options, window, h):
    # Store only realized observations, indexed by signal day.
    history = ctx._ic.setdefault((key, tuple(options.items()), h), [])
    stop = max(0, len(ctx._days) - 1 - h)
    prices = ctx._prices["adj_close"]
    while len(history) < stop:
        i = len(history)
        row = np.where(ctx._mask[i], ctx._factors[key][i], np.nan)
        x = preprocess(
            row,
            ctx._caps["circ_mv"][i],
            ctx._groups[options["industry_scheme"]][i],
            **options,
        )
        with np.errstate(invalid="ignore", divide="ignore"):
            y = prices[i + 1 + h] / prices[i + 1] - 1
        history.append(
            compute_ic_series(x[None], y[None], ctx._mask[i : i + 1]).rank_ic[0]
        )
    return rolling_ic(np.asarray(history), len(ctx._days) - 1, window, h)


def combine(ctx, form):
    if isinstance(form, dict):
        form = FactorFormConfig(**form)
    values = []
    weights = []
    for f in form.factors:
        options = (f.preprocess or form.preprocess).model_dump()
        direction = f.direction
        w = f.weight if form.combine_method == "custom" else 1.0
        if direction == "auto" or form.combine_method == "icir":
            mean, ir = statistics(
                ctx, f.key, options, form.window, form.horizon or ctx._horizon
            )
            if direction == "auto":
                direction = -1 if mean < 0 else 1
            if form.combine_method == "icir":
                w = max(0, direction * ir)
        values.append(ctx.factor(f.key, **options).values * direction)
        weights.append(w)
    if form.combine_method == "icir" and not sum(weights):
        weights = [1] * len(weights)
    x = np.asarray(values)
    w = np.asarray(weights)[:, None]
    valid = np.isfinite(x) & (w > 0)
    total = np.where(valid, w, 0).sum(axis=0)
    weighted = (np.where(valid, x, 0) * w).sum(axis=0)
    score = np.divide(
        weighted, total, out=np.full(total.shape, np.nan), where=total > 0
    )
    result = ctx._section(score)
    counts = valid.sum(axis=0)
    counts.flags.writeable = False
    result.valid_factor_count = counts
    return result


def select(
    ctx,
    score,
    n=None,
    *,
    top_n=None,
    buffer_n=None,
    weighting="equal",
    max_single_weight=0.1,
    max_industry_weight=None,
):
    n = n or top_n
    if not n or not 1 <= n <= 500:
        raise ValueError("选股数量须为 1 到 500")
    scores = score.dropna().to_dict()
    ctx._scores = scores
    ranked = sorted(
        (s for s in ctx.universe if s in scores), key=scores.get, reverse=True
    )
    keep = [s for s in ranked[: buffer_n or 0] if s in ctx.positions][:n]
    candidates = keep + [s for s in ranked if s not in keep]
    groups = ctx.industry() if max_industry_weight else {}
    if max_industry_weight and not groups:
        raise ValueError("行业上限需要先导入行业数据")
    ctx._industry_limit = (groups, max_industry_weight) if max_industry_weight else None
    chosen = {}
    used = {}
    unit = min(1 / n, max_single_weight)
    for s in candidates:
        g = groups.get(s)
        if max_industry_weight and used.get(g, 0) >= max_industry_weight - 1e-12:
            ctx._excluded[s] = "INDUSTRY_CAP"
            continue
        if len(chosen) == n:
            ctx._reserves.append(s)
            continue
        chosen[s] = 1.0
        used[g] = used.get(g, 0) + unit
    if weighting == "score":
        chosen = {s: max(0, scores[s]) for s in chosen}
    if weighting == "inv_vol":
        prices = ctx.price(window=21)
        for s in chosen:
            x = prices[:, ctx._index[s]]
            x = x[np.isfinite(x)]
            if len(x) > 2:
                chosen[s] = 1 / max(1e-8, np.std(x[1:] / x[:-1] - 1))
    total = sum(chosen.values()) or 1
    used.clear()
    ctx._cap = max_single_weight
    for s, v in chosen.items():
        g = groups.get(s)
        chosen[s] = min(
            v / total,
            max_single_weight,
            max(0, (max_industry_weight or 1) - used.get(g, 0)),
        )
        used[g] = used.get(g, 0) + chosen[s]
    return {s: w for s, w in chosen.items() if w > 0}
