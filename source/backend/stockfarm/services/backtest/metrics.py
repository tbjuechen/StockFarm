from collections import Counter

import numpy as np


def performance(broker, benchmark):
    s = broker.series
    days = np.array(s["days"])
    nav = np.array(s["nav"])
    b = np.asarray(benchmark) / benchmark[0]
    e = nav / b
    turnover = np.array(s["daily_turnover"])

    def draw(x):
        return x / np.maximum.accumulate(x) - 1

    dd = draw(nav)
    s.update(benchmark_nav=b.tolist(), excess_nav=e.tolist(), drawdown=dd.tolist())

    def returns(x):
        return x[1:] / x[:-1] - 1

    def ratio(a, d):
        return float(a / d) if d else None

    def stats(start, stop):
        x = nav[start:stop]
        r = returns(x)
        gain = x[-1] / x[0]
        bg = b[stop - 1] / b[start]
        return {
            "total_return": gain - 1,
            "benchmark_return": bg - 1,
            "excess_return": gain / bg - 1,
            "max_drawdown": draw(x).min(),
            "sharpe": ratio(r.mean() * 252 - 0.02, r.std() * np.sqrt(252))
            if r.size
            else None,
            "turnover": turnover[start + 1 : stop].sum(),
        }

    yearly = []
    for year in np.unique(days // 10000):
        ix = np.flatnonzero(days // 10000 == year)
        yearly.append(dict(year=int(year), **stats(max(0, ix[0] - 1), ix[-1] + 1)))
    summary = stats(0, len(days))
    end = int(dd.argmin())
    start = int(nav[: end + 1].argmax())
    recovery = np.flatnonzero(nav[end:] >= nav[start])
    r = returns(nav)
    annual = 252 / max(1, len(r))

    def ann(x):
        return float(np.exp(min(700, np.log(x[-1]) * annual)) - 1)

    months = np.r_[np.flatnonzero(np.diff(days // 100)), len(days) - 1]
    trades = broker.trades
    fees = sum(t["commission"] for t in trades)
    tax = sum(t["stamp_duty"] for t in trades)
    rejected = Counter(t["reason"] for t in trades if t["action"].endswith("REJECTED"))
    summary.update(
        annual_return=ann(nav),
        benchmark_annual_return=ann(b),
        excess_annual_return=ann(e),
        annual_volatility=r.std() * np.sqrt(252) if r.size else 0,
        sortino=ratio(
            r.mean() * 252 - 0.02,
            np.sqrt(np.mean(np.minimum(r - 0.02 / 252, 0) ** 2) * 252),
        )
        if r.size
        else None,
        calmar=ratio(ann(nav), -dd[end]),
        max_drawdown_start=int(days[start]),
        max_drawdown_end=int(days[end]),
        max_drawdown_recovery_days=int(recovery[0]) if recovery.size else None,
        excess_max_drawdown=draw(e).min(),
        daily_win_rate=(r > 0).mean() if r.size else 0,
        monthly_win_rate=(np.diff(np.r_[1, nav[months]]) > 0).mean(),
        excess_win_rate=(np.diff(e) > 0).mean() if r.size else 0,
        annual_turnover=turnover.sum() * annual,
        total_commission=fees,
        total_stamp_duty=tax,
        total_slippage_cost=broker.slippage,
        cost_drag_return=(fees + tax + broker.slippage) / broker.cfg.initial_capital,
        trade_count=len(trades) - sum(rejected.values()),
        rejected_counts=dict(rejected),
    )
    return summary, yearly, s
