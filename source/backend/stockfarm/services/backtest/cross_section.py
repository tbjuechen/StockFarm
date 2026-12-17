from typing import Literal, NamedTuple

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from stockfarm.services.factors.builtin import RANK
from stockfarm.services.market.tradeability import TradeFlag as Flag


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class UniverseSpec(Config):
    kind: Literal["all", "index", "market_cap"] = "all"
    index_symbol: Literal["000300.SH", "000905.SH", "000906.SH", "000852.SH"] = (
        "000300.SH"
    )
    field: Literal["circ_mv", "total_mv"] = "circ_mv"
    top_n: int | None = Field(None, ge=1)
    rank_start: int = Field(1, ge=1)
    rank_end: int = Field(500, ge=1)
    exclude_st: bool = True
    exclude_new_days: int = Field(60, ge=0)
    min_amount: float = Field(0, ge=0)


def domain(flags, spec, cap, members=None):
    mask = (flags & int(Flag.OUTSIDE)) == 0
    if spec.kind == "index":
        mask &= members
    if spec.kind == "market_cap":
        valid = np.flatnonzero(mask & np.isfinite(cap) & (cap > 0))
        order = valid[np.argsort(-cap[valid], kind="stable")]
        mask[:] = False
        mask[order[spec.rank_start - 1 : spec.top_n or spec.rank_end]] = True
    reasons = np.full(len(mask), "", dtype="U16")
    reasons[~mask] = "NOT_IN_INDEX" if spec.kind == "index" else "MARKET_CAP"
    reasons[(flags & int(Flag.OUTSIDE)) != 0] = "OUTSIDE"
    for flag, enabled in [
        (Flag.IS_ST, spec.exclude_st),
        (Flag.NEW_LISTING, spec.exclude_new_days),
        (Flag.LOW_LIQUIDITY, spec.min_amount),
        (Flag.SUSPENDED, True),
        (Flag.NO_BAR, True),
    ]:
        if enabled:
            blocked = mask & ((flags & int(flag)) != 0)
            reasons[blocked] = flag.name
            mask[blocked] = False
    return mask, reasons


class Preprocess(Config):
    winsorize: Literal["none", "mad", "quantile"] = "mad"
    neutralize: Literal["none", "size", "industry", "industry_size"] = "none"
    standardize: Literal["none", "rank", "zscore"] = "zscore"
    industry_scheme: Literal["sw2021", "em2016"] = "sw2021"
    n: float = Field(3, gt=0)
    lower: float = Field(0.01, ge=0, le=0.5)
    upper: float = Field(0.99, ge=0.5, le=1)


def preprocess(
    values,
    size=None,
    groups=None,
    *,
    winsorize="none",
    neutralize="none",
    standardize="none",
    n=3,
    lower=0.01,
    upper=0.99,
    industry_scheme=None,
):
    out = np.full(len(values), np.nan)
    valid = np.isfinite(values)
    x = np.asarray(values, float)[valid]
    if not x.size:
        return out
    if winsorize == "mad":
        med = np.median(x)
        radius = n * 1.4826 * np.median(abs(x - med))
        if radius:
            x = x.clip(med - radius, med + radius)
    elif winsorize == "quantile":
        x = x.clip(*np.quantile(x, [lower, upper]))
    out[valid] = x
    if "size" in neutralize:
        valid &= np.isfinite(size) & (size > 0)
    if "industry" in neutralize:
        g = np.asarray(groups).copy()
        valid &= g >= 0
        labels, counts = np.unique(g[valid], return_counts=True)
        g[np.isin(g, labels[counts < 3])] = -2
        if (valid & (g == -2)).sum() < 2:
            valid &= g != -2
        _, ids = np.unique(g[valid], return_inverse=True)
        design = np.eye(len(np.unique(ids)))[ids]
    else:
        design = np.ones((valid.sum(), 1))
    x = out[valid]
    out[:] = np.nan
    if not x.size:
        return out
    if "size" in neutralize:
        design = np.column_stack((design, np.log(size[valid])))
    if neutralize == "industry":
        x = x - (np.bincount(ids, x) / np.bincount(ids))[ids]
    elif neutralize != "none":
        x = x - design @ np.linalg.lstsq(design, x, rcond=None)[0]
    if standardize == "rank":
        x = RANK(x)
    elif standardize == "zscore":
        x = (x - x.mean()) / (x.std() or 1)
    out[valid] = x
    return out


class ICSeries(NamedTuple):
    ic: np.ndarray
    rank_ic: np.ndarray
    n_valid: np.ndarray


def compute_ic_series(factor_panel, forward_returns, mask):
    valid = mask & np.isfinite(factor_panel) & np.isfinite(forward_returns)
    ic = np.full(len(valid), np.nan)
    rank_ic = ic.copy()
    for i, m in enumerate(valid):
        x, y = factor_panel[i, m], forward_returns[i, m]
        if len(x) > 1 and np.ptp(x) and np.ptp(y):
            ic[i] = np.corrcoef(x, y)[0, 1]
            rank_ic[i] = np.corrcoef(RANK(x), RANK(y))[0, 1]
    return ICSeries(ic, rank_ic, valid.sum(axis=1))


def rolling_ic(rank_ic, t, window, horizon):
    stop = max(0, t - horizon)
    history = rank_ic[max(0, stop - window) : stop]
    history = history[np.isfinite(history)]
    mean = float(history.mean()) if history.size else 0.0
    return (
        mean,
        mean / history.std()
        if history.size >= max(2, window // 2) and history.std() > 0
        else 0.0,
    )
