"""Daily broker. Holdings use adjusted units, lots and fills use raw shares."""

from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import Literal, NamedTuple

from pydantic import Field

from stockfarm.services.market.tradeability import TradeFlag as F
from stockfarm.services.market.tradeability import can_buy, can_sell

from .cross_section import Config, UniverseSpec


class RebalanceConfig(Config):
    rebalance: Literal["daily", "weekly", "monthly", "every_n"] = "monthly"
    rebalance_n: int = Field(5, ge=1)

    def scheduled(self, i, day, prev):
        if not i or self.rebalance == "daily":
            return True
        if self.rebalance == "every_n":
            return i % self.rebalance_n == 0
        if self.rebalance == "monthly":
            return day // 100 != prev // 100
        return (
            date.fromisoformat(str(day)).isocalendar()[:2]
            != date.fromisoformat(str(prev)).isocalendar()[:2]
        )


class ExecutionConfig(RebalanceConfig):
    start_date: int
    end_date: int
    benchmark: str = "000300.SH"
    price_mode: Literal["open", "close"] = "open"
    initial_capital: float = Field(1e6, gt=0)
    commission_rate: float = Field(0.00025, ge=0, lt=1)
    min_commission: float = Field(5, ge=0)
    stamp_duty_rate: float = Field(0.0005, ge=0, lt=1)
    slippage_bps: float = Field(5, ge=0, lt=10000)
    lot_size: int = Field(100, ge=1)
    unfilled_cash_policy: Literal["cash", "redistribute", "backfill_next"] = "cash"
    strict_one_word: bool = False
    frictionless: bool = False
    timeout: float = Field(120, gt=0, le=3600)


class Quote(NamedTuple):
    raw: float
    adjusted: float
    close: float
    flag: int


@dataclass
class Holding:
    units: float
    price: float
    cost: float
    entry: int
    age: int = 0
    multiplier: float = 1.0

    @property
    def value(self):
        return self.units * self.price


def normalize(weights, warnings):
    if weights is None:
        return
    if not isinstance(weights, dict) or any(
        not isinstance(k, str) or not isfinite(v) for k, v in weights.items()
    ):
        raise ValueError("策略需返回股票代码与有限权重的字典或 None")
    result = {k: float(v) for k, v in weights.items() if v > 0}
    total = sum(result.values())
    if total > 1 + 1e-12:
        warnings.add("目标权重超过 100%，已等比例缩放")
    return {k: v / max(1, total) for k, v in result.items()}


class Broker:
    def __init__(self, cfg, universe=None):
        self.universe = universe or UniverseSpec()
        self.cfg = cfg
        self.cash = cfg.initial_capital
        self.positions = {}
        self.pending = {}
        self.trades = []
        self.slippage = 0.0
        self.series = {
            k: []
            for k in (
                "days",
                "nav",
                "position_ratio",
                "daily_turnover",
                "holding_count",
            )
        }

    @property
    def equity(self):
        return self.cash + sum(p.value for p in self.positions.values())

    def step(
        self,
        day,
        quote,
        target=None,
        *,
        cap=1.0,
        reserves=(),
        industry_limit=None,
        no_add=(),
    ):
        c = self.cfg
        prev = self.equity
        signal = self.series["days"][-1] if self.series["days"] else day
        traded = 0.0
        slip = 0 if c.frictionless else c.slippage_bps / 10000

        def fee(amount):
            return (
                0.0
                if c.frictionless
                else max(c.min_commission, amount * c.commission_rate)
            )

        def record(
            s,
            action,
            w,
            reason="",
            price=0.0,
            shares=0.0,
            commission=0.0,
            tax=0.0,
            origin=signal,
        ):
            nonlocal traded
            amount = price * shares
            traded += amount
            self.trades.append(
                {
                    "trade_date": day,
                    "signal_date": origin,
                    "symbol": s,
                    "action": action,
                    "reason": reason,
                    "price": price,
                    "shares": shares,
                    "amount": amount,
                    "commission": commission,
                    "stamp_duty": tax,
                    "target_weight": w,
                }
            )

        def blocked(s, buy):
            q = quote(s)
            f = int(q.flag)
            if f & F.OUTSIDE:
                return "OUTSIDE"
            if f & F.SUSPENDED and not c.frictionless:
                return "SUSPENDED"
            if f & F.NO_BAR or not (q.raw > 0 and q.adjusted > 0):
                return "NO_BAR"
            # ST and listing age are known at the open. Full-day turnover is not.
            if buy and self.universe.exclude_st and f & F.IS_ST:
                return "IS_ST"
            if buy and self.universe.exclude_new_days and f & F.NEW_LISTING:
                return "NEW_LISTING"
            if c.frictionless:
                return ""
            opts = {"price_mode": c.price_mode, "strict_one_word": c.strict_one_word}
            allowed = (
                can_buy(
                    f,
                    exclude_st=self.universe.exclude_st,
                    exclude_new=bool(self.universe.exclude_new_days),
                    exclude_low_liq=False,
                    **opts,
                )
                if buy
                else can_sell(f, **opts)
            )
            return "" if allowed else ("LIMIT_UP" if buy else "LIMIT_DOWN")

        for s, p in list(self.positions.items()):
            q = quote(s)
            p.age += 1
            if int(q.flag) & F.OUTSIDE:
                record(
                    s,
                    "FORCED_DELIST",
                    0,
                    price=p.price / p.multiplier,
                    shares=p.units * p.multiplier,
                )
                self.cash += p.value
                del self.positions[s]
                self.pending.pop(s, None)
            elif q.adjusted > 0 and (c.frictionless or not int(q.flag) & F.SUSPENDED):
                p.price = q.adjusted
        if target is not None:
            self.pending = {s: (target.get(s, 0), signal) for s in self.positions}
        base = self.equity
        for s, (w, origin) in list(self.pending.items()):
            p = self.positions[s]
            diff = p.value - w * base
            if diff > 1e-8:
                reason = blocked(s, False) if p.age or c.frictionless else "T_PLUS_1"
                if reason:
                    record(s, "SELL_REJECTED", w, reason, origin=origin)
                    continue
                q = quote(s)
                amount = diff * (1 - slip)
                tax = 0 if c.frictionless else amount * c.stamp_duty_rate
                commission = fee(amount)
                if self.cash + amount < commission + tax:
                    record(s, "SELL_REJECTED", w, "CASH", origin=origin)
                    continue
                record(
                    s,
                    "SELL",
                    w,
                    "",
                    q.raw * (1 - slip),
                    diff / q.raw,
                    commission,
                    tax,
                    origin,
                )
                self.slippage += diff * slip
                self.cash += amount - tax - commission
                p.units -= diff / p.price
                if not w:
                    del self.positions[s]
            del self.pending[s]

        buys = {}
        base = self.equity
        spare = 0.0
        reserve = iter(reserves)

        def value(s):
            return self.positions[s].value if s in self.positions else 0.0

        for s, w in (target or {}).items():
            if s in no_add or w * base <= value(s) + 1e-8:
                continue
            reason = blocked(s, True)
            if reason:
                record(s, "BUY_REJECTED", w, reason)
                if c.unfilled_cash_policy == "backfill_next":
                    replacement = next(
                        (
                            k
                            for k in reserve
                            if k not in target
                            and k not in self.positions
                            and not blocked(k, True)
                        ),
                        None,
                    )
                    if replacement:
                        buys[replacement] = w
                elif c.unfilled_cash_policy == "redistribute":
                    spare += w - value(s) / base
            else:
                buys[s] = w
        total = sum(buys.values())
        budgets = {
            s: max(
                0, base * (min(cap, w * (1 + spare / total)) if spare else w) - value(s)
            )
            for s, w in buys.items()
        }
        # Substitutions and redistribution must respect the signal-day grouping.
        # Locked holdings still occupy their industry budget.
        if industry_limit:
            groups, maximum = industry_limit
            room = {}
            for s, holding in self.positions.items():
                group = groups.get(s)
                room[group] = room.get(group, maximum * base) - holding.value
            for s, budget in budgets.items():
                group = groups.get(s)
                left = max(0, room.get(group, maximum * base))
                budgets[s] = min(budget, left)
                room[group] = left - budgets[s]
        need = sum(
            v * (1 + slip) + fee(v * (1 + slip)) for v in budgets.values() if v > 0
        )
        ratio = min(1, self.cash / need) if need else 0
        for s, budget in budgets.items():
            if budget <= 0:
                continue
            q = quote(s)
            limit = (
                self.cash
                if c.frictionless
                else min(
                    self.cash - c.min_commission, self.cash / (1 + c.commission_rate)
                )
            )
            shares = min(budget * ratio, limit / (1 + slip)) / q.raw
            if not c.frictionless:
                shares = int(shares / c.lot_size) * c.lot_size
            if shares <= 0:
                record(s, "BUY_REJECTED", buys[s], "CASH")
                continue
            price = q.raw * (1 + slip)
            amount = shares * price
            self.cash = max(0.0, self.cash - amount - fee(amount))
            self.slippage += shares * q.raw * slip
            record(s, "BUY", buys[s], "", price, shares, fee(amount))
            p = self.positions.setdefault(s, Holding(0, q.adjusted, 0, day))
            cost = p.units * p.cost + amount
            p.units += shares * q.raw / q.adjusted
            p.cost = cost / p.units
        for s, p in self.positions.items():
            q = quote(s)
            if q.close > 0 and (c.frictionless or not int(q.flag) & F.SUSPENDED):
                p.price = q.close
                if q.raw > 0 and q.adjusted > 0:
                    p.multiplier = q.adjusted / q.raw
        equity = self.equity
        for k, v in zip(
            self.series,
            (
                day,
                equity / c.initial_capital,
                1 - self.cash / equity,
                traded / (2 * prev),
                len(self.positions),
            ),
        ):
            self.series[k].append(v)
