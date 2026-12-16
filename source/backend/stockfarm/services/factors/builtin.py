"""Registered NumPy kernels. The evaluator supplies aligned windows and masks."""

from dataclasses import dataclass
from inspect import getsource

import numpy as np


@dataclass(frozen=True)
class Operator:
    label: str
    kind: str
    fn: object

    @property
    def params(self):
        return [
            "x",
            *(["y"] if self.kind == "pair" else []),
            *(["n"] if self.kind in ("lag", "ref", "rolling", "pair") else []),
        ]


REGISTRY: dict[str, Operator] = {}


def operator(label, kind):
    def register(fn):
        key = fn.__name__.lower()
        if key in REGISTRY:
            raise ValueError(key)
        REGISTRY[key] = Operator(label, kind, fn)
        return fn

    return register


def names(*kinds):
    return tuple(k for k, v in REGISTRY.items() if v.kind in kinds)


def catalog():
    return {
        k: {
            "label": v.label,
            "params": v.params,
            "source": getsource(v.fn),
            "kind": v.kind,
        }
        for k, v in REGISTRY.items()
    }


@operator("绝对值", "point")
def ABS(x):
    return np.abs(x)


@operator("自然对数", "point")
def LOG(x):
    return np.log(x)


@operator("截面百分位", "cross")
def RANK(x):
    if len(x) == 1:
        return 0.5
    _, index, counts = np.unique(x, return_inverse=True, return_counts=True)
    return ((np.cumsum(counts) - (counts + 1) / 2) / (len(x) - 1))[index]


@operator("截面标准化", "cross")
def ZSCORE(x):
    if len(x) < 2 or not np.isfinite(x).all() or x.min() == x.max():
        return np.nan
    scaled = x / np.max(np.abs(x))
    centered = scaled - scaled.mean()
    scale = np.sqrt(np.mean(centered * centered))
    if not np.isfinite(scale) or scale <= 0:
        return np.nan
    return centered / scale


@operator("前 N 日的值", "ref")
def REF(x, n):
    return x[:-n]


@operator("N 日收益率", "lag")
def RET(x, n):
    return x[n:] / x[:-n] - 1


@operator("与 N 日前的差值", "lag")
def DELTA(x, n):
    return x[n:] - x[:-n]


@operator("滚动相关系数", "pair")
def CORR(x, y):
    a, b = x - x[0], y - y[0]
    a -= a.mean(axis=0)
    b -= b.mean(axis=0)
    scale = np.linalg.norm(a, axis=0) * np.linalg.norm(b, axis=0)
    return np.clip((a * b).sum(axis=0) / scale, -1, 1)


@operator("滚动总体协方差", "pair")
def COV(x, y):
    a, b = x - x[0], y - y[0]
    return ((a - a.mean(axis=0)) * (b - b.mean(axis=0))).mean(axis=0)


@operator("窗口内百分位排名", "rolling")
def TS_RANK(x):
    less = (x < x[-1]).sum(axis=0)
    ties = (x == x[-1]).sum(axis=0)
    return (less + (ties - 1) / 2) / (len(x) - 1) if len(x) > 1 else 0.5


@operator("线性加权均值", "rolling")
def DECAY_LINEAR(x):
    weights = np.arange(1, len(x) + 1, dtype=float)
    return np.einsum("i,ij->j", weights / weights.sum(), x)


@operator("滚动中位数", "rolling")
def MEDIAN(x):
    return np.median(x, axis=0)


@operator("移动均值", "rolling")
def MA(x):
    return np.mean(x, axis=0)


@operator("区间合计", "rolling")
def SUM(x):
    return np.sum(x, axis=0)


@operator("区间最小", "rolling")
def MIN(x):
    return np.min(x, axis=0)


@operator("区间最大", "rolling")
def MAX(x):
    return np.max(x, axis=0)


@operator("总体标准差", "rolling")
def STD(x):
    magnitude = np.max(np.abs(x), axis=0)
    safe = np.where(magnitude > 0, magnitude, 1.0)
    scaled = x / safe
    centered = scaled - scaled[0]
    value = np.std(centered, axis=0) * safe
    return np.where(np.min(x, axis=0) == np.max(x, axis=0), 0.0, value)


# Exact arity prevents optional positional output buffers from mutating inputs.
NUMPY = {
    f"np.{fn.__name__}": (fn, fn.nin)
    for fn in (
        np.sign,
        np.log1p,
        np.log,
        np.log2,
        np.log10,
        np.exp,
        np.expm1,
        np.sqrt,
        np.cbrt,
        np.square,
        np.floor,
        np.ceil,
        np.trunc,
        np.rint,
        np.sin,
        np.cos,
        np.tan,
        np.tanh,
        np.arctan,
        np.arctan2,
        np.hypot,
        np.maximum,
        np.minimum,
        np.power,
        np.add,
        np.subtract,
        np.multiply,
        np.divide,
        np.logaddexp,
        np.negative,
        np.reciprocal,
    )
}
NUMPY["np.abs"] = (np.abs, 1)
NUMPY["np.clip"] = (np.clip, 3)
