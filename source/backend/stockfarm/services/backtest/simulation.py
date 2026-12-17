from types import SimpleNamespace
from typing import Literal

import numpy as np
from pydantic import Field

from stockfarm.services.factors.backtest import panel
from stockfarm.services.factors.identity import identity
from stockfarm.services.factors.market import Market, calendar
from stockfarm.services.market.benchmarks import BENCHMARK_INDICES, load_benchmark
from stockfarm.services.market.tradeability import build_tradeability
from stockfarm.services.market.valuation import build_market_cap_panel
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories import factors, tiles
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.instruments.members import (
    index_coverage,
    members_as_of,
)

from .composite import FactorFormConfig
from .cross_section import Config, UniverseSpec, domain
from .engine import Broker, ExecutionConfig, F, Quote, normalize
from .grouping import load_group_panel
from .metrics import performance
from .picks import picks
from .python_runner import PositionInfo, StrategyContext, compile_strategy, dependencies


class Params(Config):
    execution: ExecutionConfig
    universe: UniverseSpec = UniverseSpec()
    form: FactorFormConfig | None = None


class Strategy(Config):
    name: str = Field(min_length=1, max_length=100)
    mode: Literal["form", "python"] = "form"
    config: Params
    code: str = ""
    description: str = ""


def published(root):
    with factors.catalog(root) as db:
        return {
            k: {"version": v, "release_id": r, "name": n}
            for k, v, r, n in db.execute(
                """SELECT f.key,v.id,v.current_release,f.name FROM factors f JOIN factor_versions v ON v.id=f.default_version_id WHERE f.archived=0 AND v.current_release IS NOT NULL"""
            )
        }


def snapshot(root, strategy, as_of=None, selecting=False):
    p = strategy.config
    c = p.execution
    with store(root) as db:
        days, status = calendar(db)
    if not status["ready"]:
        raise ValueError("请先补齐日 K")
    if selecting:
        c.end_date = as_of or days[-1]
        c.start_date = min(c.start_date, c.end_date)
    if (
        not days[0] <= c.start_date <= c.end_date <= days[-1]
        or not any(c.start_date <= d <= c.end_date for d in days)
        or selecting
        and c.end_date not in days
    ):
        raise ValueError("请选择完整日 K 区间内的交易日")
    if p.universe.kind == "index":
        with connection(root / "metadata.db") as db:
            if p.universe.index_symbol not in index_coverage(db):
                raise ValueError("请前往可选扩展数据导入历史指数成分")
    if strategy.mode == "form":
        if not p.form:
            raise ValueError("请先选择已发布因子")
        keys = {f.key for f in p.form.factors}
        indices = set()
    else:
        keys, indices, _dynamic, _requirements = dependencies(strategy.code)
    indices.add(c.benchmark)
    if indices - BENCHMARK_INDICES.keys():
        raise ValueError("未知基准指数")
    available = published(root)
    if keys - available.keys():
        raise ValueError(f"缺少已发布因子 {sorted(keys - available.keys())}")
    requirements = None
    if strategy.mode == "python":
        _, _, _, requirements = dependencies(strategy.code)
    return strategy.model_dump() | {
        "releases": {k: available[k] for k in sorted(keys)},
        "indices": sorted(indices),
        "selecting": selecting,
        "requirements": requirements,
    }


def warmup(form, horizon):
    lookback = 20 if form.selection.weighting == "inv_vol" else 0
    if form.combine_method == "icir" or any(
        f.direction == "auto" for f in form.factors
    ):
        # The last admissible signal is t - H - 1, so W signals need W + H prior days.
        lookback = max(lookback, form.window + (form.horizon or horizon))
    return lookback


def load(root, snap, p, warnings):
    c, u = p.execution, p.universe
    data = SimpleNamespace(bench={}, groups={}, group_names={}, factors={})
    data.horizon = {"daily": 1, "weekly": 5, "monthly": 20, "every_n": c.rebalance_n}[
        c.rebalance
    ]
    with store(root) as db:
        full, _ = calendar(db)
        days = [d for d in full if d <= c.end_date]
        start = next(i for i, d in enumerate(days) if d >= c.start_date)
        # Arbitrary Python windows can be dynamic. Form dependencies are bounded.
        share_start = None
        python_req = snap.get("requirements") or {}
        if snap["mode"] == "form":
            lookback = warmup(p.form, data.horizon)
            if snap["selecting"] and p.form.selection.buffer_n is None:
                # Share smoothing is stateful even when portfolio selection isn't.
                if u.kind == "market_cap" or any(
                    "size" in (f.preprocess or p.form.preprocess).neutralize
                    for f in p.form.factors
                ):
                    share_start = days[max(0, start - lookback)]
                start = len(days) - 1
            skip = max(0, start - lookback)
            days = days[skip:]
            start -= skip
        else:
            req = snap.get("requirements") or {}
            # Unbounded or dynamic legacy scripts retain the full available history.
            history_days = req.get("history_days")
            if history_days is not None:
                if not isinstance(history_days, int) or history_days < 1:
                    raise ValueError("history_days 必须是正整数")
                skip = max(0, start - history_days)
                days = days[skip:]
                start -= skip
        data.days = days
        data.start = start
        data.history_floor = days[0]
        data.history_limit = python_req.get("history_days")
        fields = {
            "open",
            "close",
            "high",
            "low",
            "adj_open",
            "adj_close",
            "amount",
            "volume",
            "turnover_rate",
            "pct_chg",
        }
        if snap["mode"] == "form":
            fields = {
                c.price_mode,
                "adj_" + c.price_mode,
                "close",
                "adj_close",
                "pct_chg",
            }
        else:
            fields = set(python_req.get("price_fields", [])) | {
                c.price_mode,
                "adj_" + c.price_mode,
                "adj_close",
                "close",
                "pct_chg",
            }
            if u.min_amount > 0:
                fields.add("amount")
        market = Market(db, full, fields)
        data.index = market.slots
        data.symbols = tuple(sorted(data.index, key=data.index.get))
        data.names = dict(db.execute("select symbol,name from meta.instruments"))
        for symbol in snap["indices"]:
            b = load_benchmark(db, symbol, days, strict=False)
            if any(d >= c.start_date for d in b.missing_days):
                raise ValueError(
                    f"{symbol} 基准缺少交易日，请先同步指数 {b.missing_days[-5:]}"
                )
            for field in ("open", "close", "ret_open", "ret_close"):
                data.bench[symbol, field] = getattr(b, field)
        data.prices = {k: v[0] for k, v in market.read(days)[0].items()}
    data.flags = build_tradeability(
        root,
        days,
        slots=data.index,
        new_listing_days=u.exclude_new_days,
        min_amount=u.min_amount,
    ).flags
    python_caps = False
    python_groups = set()
    if snap["mode"] == "python":
        req = snap.get("requirements") or {}
        python_caps = bool(req.get("market_cap") or req.get("neutralize_size"))
        python_groups = set(req.get("industries", []))
        # Historical scripts without a declaration may use every ctx data method.
        if not req:
            python_caps = True
            python_groups.update({"sw2021", "em2016"})
    if (
        snap["selecting"]
        or python_caps
        or u.kind == "market_cap"
        or snap["mode"] == "form"
        and any(
            "size" in (f.preprocess or p.form.preprocess).neutralize
            for f in p.form.factors
        )
    ):
        cap = build_market_cap_panel(
            root, days, slots=data.index, history_start=share_start
        )
        data.caps = {"circ_mv": cap.circ_mv, "total_mv": cap.total_mv}
    else:
        missing = np.broadcast_to(np.nan, data.flags.shape)
        data.caps = {"circ_mv": missing, "total_mv": missing}
    data.mask = np.zeros(data.flags.shape, bool)
    data.exclusions = {}
    data.filter_counts = {}
    with connection(root / "metadata.db") as db:
        for i, d in enumerate(days):
            members = None
            if u.kind == "index":
                pool = {identity(s) for _, s in members_as_of(db, u.index_symbol, d)}
                members = np.array([s in pool for s in data.symbols])
                if not pool and i >= start:
                    warnings.add("部分交易日缺少指数成分")
            data.mask[i], reasons = domain(
                data.flags[i], u, data.caps[u.field][i], members
            )
            if i >= start:
                if snap["mode"] == "python":
                    # Compact codes avoid keeping a string matrix for the full history.
                    labels, codes = np.unique(reasons, return_inverse=True)
                    data.exclusions[d] = (labels, codes.astype(np.uint8))
                elif c.scheduled(i - start, d, days[i - 1]):
                    labels, counts = np.unique(reasons, return_counts=True)
                    data.filter_counts[d] = {
                        r: int(n) for r, n in zip(labels, counts) if r
                    }
        data.excluded = {s: r for s, r in zip(data.symbols, reasons) if r}
    schemes = (
        {"sw2021"} if snap["mode"] == "form" or snap["selecting"] else python_groups
    )
    if snap["mode"] == "python" and not snap.get("requirements"):
        schemes = {"sw2021", "em2016"}
    if snap["mode"] == "form" and "em2016" in str(snap["config"]):
        schemes.add("em2016")
    for scheme in schemes:
        g = load_group_panel(root, days, slots=data.index, scheme=scheme)
        data.groups[scheme] = g.labels
        data.group_names[scheme] = g.group_names
        if g.approximate and (
            scheme == "sw2021"
            or scheme in str(snap["config"])
            or scheme in snap["code"]
        ):
            warnings.add(g.note)
    with factors.catalog(root) as db:
        slots = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
        columns = np.array([slots.get(s, 2**31) for s in data.symbols])
        for key, release in snap["releases"].items():
            manifest = tiles.manifest(db, release["release_id"])
            if not manifest:
                raise ValueError(f"{key} 的已发布月块不可用，请重新计算")
            manifest = {
                m: block for m, block in manifest.items() if m <= days[-1] // 100
            }
            data.factors[key] = panel(root, release["version"], manifest, days, columns)
            if (~np.isfinite(data.factors[key][start:])).all(axis=1).any():
                warnings.add(f"{key} 部分交易日没有有效因子值")
    return data


def simulate(root, snap, progress):
    p = Params(**snap["config"])
    c = p.execution
    decide = compile_strategy(snap["code"]) if snap["mode"] == "python" else None
    warnings = set()
    progress(1, "加载行情、行业和因子")
    data = load(root, snap, p, warnings)
    broker = Broker(c, p.universe)
    no_add = set()
    filter_logs = []
    target = None
    cap = 1.0
    reserves = []
    industry_limit = None
    holdings = {}
    logs = []
    ic = {}
    for t in range(data.start, len(data.days)):
        day = data.days[t]
        last = t == len(data.days) - 1
        i = t - data.start
        if i % max(1, (len(data.days) - data.start) // 20) == 0:
            progress(2, f"撮合 {day} · {i + 1}/{len(data.days) - data.start}")

        def quote(s, t=t):
            j = data.index[s]
            return Quote(
                *(
                    float(data.prices[k][t, j])
                    for k in (c.price_mode, "adj_" + c.price_mode, "adj_close")
                ),
                int(data.flags[t, j]),
            )

        broker.step(
            day,
            quote,
            target,
            cap=cap,
            reserves=reserves,
            industry_limit=industry_limit,
            no_add=no_add,
        )
        equity = broker.equity
        positions = {}
        for s, h in broker.positions.items():
            positions[s] = PositionInfo(
                h.value / equity,
                h.units * h.multiplier,
                h.entry,
                h.cost,
                h.price,
                h.price / h.cost - 1,
                h.age,
                bool(quote(s).flag & F.SUSPENDED),
            )
        scheduled = c.scheduled(i, day, data.days[t - 1]) or (
            last and snap["selecting"]
        )
        ctx = StrategyContext(
            data, t, scheduled, positions, broker.cash, equity, logs, ic
        )
        if target is not None or last:
            # Industry is optional for strategies that declare no group dependency.
            # Keep holdings available without forcing an otherwise unused panel.
            industry = ctx.industry() if "sw2021" in data.groups else {}
            holdings[day] = [
                {
                    "symbol": s,
                    "name": data.names.get(s),
                    "weight": v.weight,
                    "value": v.weight * equity,
                    "return_pct": v.return_pct,
                    "industry": industry.get(s),
                    "suspended": v.suspended,
                }
                for s, v in positions.items()
            ]
        try:
            if decide:
                target = decide(ctx)
            elif scheduled:
                target = ctx.select_top(
                    ctx.combine(p.form), **p.form.selection.model_dump()
                )
            else:
                target = None
            target = normalize(target, warnings)
            if target is not None:
                unknown = target.keys() - data.index.keys()
                if unknown:
                    raise ValueError(f"未知股票 {sorted(unknown)[:5]}")
                no_add = set()
                if decide:
                    labels, codes = data.exclusions[day]
                    for s in list(target):
                        reason = labels[codes[data.index[s]]]
                        if not reason:
                            continue
                        ctx._excluded[s] = reason
                        # An excluded holding may still be reduced or sold.
                        if s in positions:
                            no_add.add(s)
                            target[s] = min(target[s], positions[s].weight)
                        else:
                            del target[s]
                elif data.filter_counts.get(day):
                    counts = " ".join(
                        f"{r}={n}" for r, n in data.filter_counts[day].items()
                    )
                    filter_logs.append(f"{day} 选股过滤 {counts}")
                for symbol, reason in ctx._excluded.items():
                    filter_logs.append(f"{day} 选股过滤 {symbol} {reason}")
            cap, reserves = ctx._cap, ctx._reserves
            industry_limit = ctx._industry_limit
        except Exception as exc:
            raise ValueError(f"策略执行失败 · {day} · {exc}") from exc
    if snap["selecting"]:
        return picks(ctx, data, target, warnings)
    summary, yearly, series = performance(
        broker, data.bench[c.benchmark, "close"][data.start :]
    )
    return {
        "summary": summary,
        "yearly": yearly,
        "series": series,
        "holdings": holdings,
        "trades": broker.trades,
        "warnings": sorted(warnings),
        "logs": logs + filter_logs,
    }
