"""Trusted local scripts only. Guardrails against mistakes, not an OS sandbox."""

import ast
import builtins
import operator
from types import MappingProxyType
from typing import NamedTuple

import numpy as np

from .composite import combine, select
from .cross_section import preprocess


def check_window(window):
    if (
        isinstance(window, bool)
        or not isinstance(window, (int, np.integer))
        or window < 1
    ):
        raise ValueError("window 必须是正整数")


def readonly(a):
    a = np.array(a, copy=True)
    a.flags.writeable = False
    return a


class CrossSection:
    __array_priority__ = 100

    def __init__(self, values, symbols, ctx=None):
        self.values = readonly(values)
        self.valid_factor_count = None
        self.symbols = tuple(symbols)
        self._ctx = ctx

    def _new(self, x):
        return CrossSection(x, self.symbols, self._ctx)

    def __getitem__(self, s):
        return self.values[self.symbols.index(s)]

    def __contains__(self, s):
        return s in self.symbols

    def __len__(self):
        return len(self.symbols)

    def to_dict(self):
        return dict(zip(self.symbols, self.values.tolist()))

    def _align(self, x):
        if not isinstance(x, CrossSection):
            return x
        if x.symbols == self.symbols:
            return x.values
        d = x.to_dict()
        return np.array(
            [
                d.get(s, False if x.values.dtype == bool else np.nan)
                for s in self.symbols
            ]
        )

    def _take(self, idx):
        return CrossSection(self.values[idx], [self.symbols[i] for i in idx], self._ctx)

    def filter(self, mask):
        return self._take(np.flatnonzero(self._align(mask)))

    def dropna(self):
        return self.filter(np.isfinite(self.values))

    def fillna(self, val):
        return self._new(np.where(np.isfinite(self.values), self.values, val))

    def winsorize(self, method="mad", n=3.0):
        return self._new(preprocess(self.values, winsorize=method, n=n))

    def zscore(self):
        return self._new(preprocess(self.values, standardize="zscore"))

    def rank(self, pct=True):
        x = preprocess(self.values, standardize="rank")
        return self._new(x if pct else x * max(0, np.isfinite(x).sum() - 1) + 1)

    def neutralize(self, size=False, industry=False, scheme="sw2021"):
        kind = (
            "industry_size"
            if size and industry
            else "size"
            if size
            else "industry"
            if industry
            else "none"
        )
        ctx = self._ctx
        if scheme not in ("sw2021", "em2016"):
            raise ValueError("行业体系须为 sw2021 或 em2016")
        ix = [ctx._index[s] for s in self.symbols]
        groups = None
        if industry:
            if (
                scheme not in ctx._groups
                or not (ctx._groups[scheme][-1, ix] >= 0).any()
            ):
                raise ValueError("缺少行业数据，请先导入行业分组")
            groups = ctx._groups[scheme][-1, ix]
        return self._new(
            preprocess(
                self.values,
                ctx._caps["circ_mv"][-1, ix],
                groups,
                neutralize=kind,
            )
        )

    def nlargest(self, n):
        x = self.dropna()
        return x._take(np.argsort(-x.values, kind="stable")[:n])

    def nsmallest(self, n):
        x = self.dropna()
        return x._take(np.argsort(x.values, kind="stable")[:n])

    def __neg__(self):
        return self._new(-self.values)

    def __invert__(self):
        return self._new(~self.values)


def binary(op, reverse):
    def apply(self, x):
        a, b = self.values, self._align(x)
        return self._new(op(b, a) if reverse else op(a, b))

    return apply


for name in (
    "add",
    "sub",
    "mul",
    "truediv",
    "and",
    "or",
    "lt",
    "le",
    "gt",
    "ge",
    "eq",
    "ne",
):
    op = getattr(operator, "__" + name + "__")
    setattr(CrossSection, "__" + name + "__", binary(op, False))
    setattr(CrossSection, "__r" + name + "__", binary(op, True))


class PositionInfo(NamedTuple):
    weight: float
    shares: float
    entry_date: int
    entry_price: float
    current_price: float
    return_pct: float
    holding_days: int
    suspended: bool


class StrategyContext:
    combine = combine
    select_top = select

    def __init__(self, data, t, scheduled, positions, cash, equity, logs, ic):
        # Every panel ends at the decision day. Returned arrays own their memory.
        def past(mapping):
            return {k: v[: t + 1] for k, v in mapping.items()}

        self._days = tuple(data.days[: t + 1])
        self.date = self._days[-1]
        self.is_rebalance_day = scheduled
        self._symbols = data.symbols
        self._index = data.index
        self._mask = data.mask[: t + 1]
        self.universe = tuple(data.symbols[i] for i in np.flatnonzero(self._mask[-1]))
        self._prices = past(data.prices)
        self._caps = past(data.caps)
        self._factors = past(data.factors)
        self._bench = past(data.bench)
        self._groups = past(data.groups)
        self._names = data.group_names
        self._horizon = data.horizon
        self._ic = ic
        self.positions = MappingProxyType(positions)
        self.cash_weight = cash / equity
        self.equity = equity
        self._logs = logs
        self._scores = {}
        self._excluded = {}
        self._reserves = []
        self._cap = 1.0
        self._industry_limit = None

    def _section(self, x):
        return CrossSection(x, self._symbols, self)

    def factor(
        self,
        key,
        *,
        winsorize=None,
        neutralize=None,
        standardize=None,
        industry_scheme="sw2021",
        **options,
    ):
        x = np.where(self._mask[-1], self._factors[key][-1], np.nan)
        groups = self._groups[industry_scheme][-1]
        if "industry" in (neutralize or "") and not (groups >= 0).any():
            raise ValueError("缺少行业数据，请先导入行业分组")
        return self._section(
            preprocess(
                x,
                self._caps["circ_mv"][-1],
                groups,
                winsorize=winsorize or "none",
                neutralize=neutralize or "none",
                standardize=standardize or "none",
                **options,
            )
        )

    def factor_history(self, key, window):
        check_window(window)
        return (
            readonly(self._factors[key][-window:]),
            self._days[-window:],
            self._symbols,
        )

    def price(self, field="adj_close", window=1):
        check_window(window)
        x = self._prices[field]
        return self._section(x[-1]) if window == 1 else readonly(x[-window:])

    def market_cap(self, kind="circ_mv"):
        return self._section(self._caps[kind][-1])

    def industry(self, scheme="sw2021"):
        return {
            s: self._names[scheme][i]
            for s, i in zip(self._symbols, self._groups[scheme][-1])
            if i >= 0
        }

    def benchmark(self, symbol="000300.SH", field="close", window=1):
        check_window(window)
        x = self._bench[symbol, field]
        return float(x[-1]) if window == 1 else readonly(x[-window:])

    def benchmark_ma(self, symbol="000300.SH", window=60):
        return float(np.mean(self.benchmark(symbol, window=window)))

    def log(self, msg):
        if len(self._logs) < 2000:
            self._logs.append(f"{self.date} {str(msg)[:2000]}")


MODULES = {"math", "statistics", "numpy", "collections", "itertools", "functools"}


def limited_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name not in MODULES or level:
        raise ImportError(f"策略禁止导入 {name}")
    return __import__(name, globals, locals, fromlist, level)


def dependencies(code):
    keys = set()
    indices = set()
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return keys, indices
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func.attr
            benchmark = name in ("benchmark", "benchmark_ma")
            if benchmark or name in ("factor", "factor_history"):
                arg = (
                    node.args[0]
                    if node.args
                    else next(
                        (
                            k.value
                            for k in node.keywords
                            if k.arg == ("symbol" if benchmark else "key")
                        ),
                        ast.Constant("000300.SH" if benchmark else None),
                    )
                )
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    (indices if benchmark else keys).add(arg.value)
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if (
                    isinstance(k, ast.Constant)
                    and k.value == "key"
                    and isinstance(v, ast.Constant)
                    and isinstance(v.value, str)
                ):
                    keys.add(v.value)
    return keys, indices


def compile_strategy(code):
    tree = ast.parse(code, filename="strategy.py")
    forbidden = {
        "load",
        "loads",
        "save",
        "savez",
        "savez_compressed",
        "loadtxt",
        "savetxt",
        "fromfile",
        "tofile",
        "memmap",
        "genfromtxt",
        "dump",
        "dumps",
        "open",
        "ctypes",
        "ctypeslib",
        "format",
        "format_map",
        "f_globals",
        "f_locals",
        "gi_frame",
        "cr_frame",
        "tb_frame",
        "modules",
        "sys",
        "os",
        "builtins",
        "lib",
        "compat",
        "testing",
        "distutils",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            names = [node.attr]
        elif isinstance(node, (ast.ImportFrom, ast.Import)):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.Name):
            names = [node.id]
        else:
            continue
        if (
            any(n.startswith("_") or n in forbidden or n == "*" for n in names)
            or isinstance(node, ast.Attribute)
            and not isinstance(node.ctx, ast.Load)
        ):
            raise ValueError(f"strategy.py 第 {node.lineno} 行禁止访问或修改 {names}")
    allowed = [
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "enumerate",
        "filter",
        "float",
        "int",
        "isinstance",
        "len",
        "list",
        "map",
        "max",
        "min",
        "next",
        "range",
        "reversed",
        "round",
        "set",
        "sorted",
        "str",
        "sum",
        "tuple",
        "zip",
        "Exception",
        "ValueError",
        "RuntimeError",
    ]
    env = {
        "np": np,
        "__builtins__": {k: getattr(builtins, k) for k in allowed}
        | {"__import__": limited_import},
    }
    exec(compile(tree, "strategy.py", "exec"), env)  # noqa: S102 - trusted local strategy worker
    bar, rebalance = env.get("on_bar"), env.get("on_rebalance")
    if not (callable(bar) or callable(rebalance)):
        raise TypeError("请定义 on_bar 或 on_rebalance")

    def decide(ctx):
        result = bar(ctx) if bar else None
        if result is None and rebalance and ctx.is_rebalance_day:
            return rebalance(ctx)
        return result

    return decide
