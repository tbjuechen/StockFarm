import pytest

from stockfarm.services.backtest.engine import Broker, ExecutionConfig, F, Quote
from stockfarm.services.backtest.metrics import performance


@pytest.mark.parametrize(
    "policy,expected", [("cash", 0.5), ("redistribute", 1), ("backfill_next", 1)]
)
def test_buy(policy, expected):
    b = Broker(
        ExecutionConfig(
            start_date=1,
            end_date=3,
            unfilled_cash_policy=policy,
            min_commission=0,
            commission_rate=0,
            slippage_bps=0,
        )
    )
    b.step(1, None)
    b.step(
        2,
        lambda s: Quote(10, 100, 100, F.LIMIT_UP_OPEN if s == "a" else 0),
        {"a": 0.5, "b": 0.5},
        reserves=["c"],
    )
    assert b.trades[0]["reason"] == "LIMIT_UP"
    assert b.series["position_ratio"][-1] == expected
    assert ("c" in b.positions) == (policy == "backfill_next")


@pytest.mark.parametrize("flag", [F.LIMIT_DOWN_OPEN, F.SUSPENDED, F.OUTSIDE])
def test_sell(flag):
    b = Broker(ExecutionConfig(start_date=1, end_date=4, initial_capital=2000))

    def quote(s):
        return Quote(10, 100, 100, 0)

    b.step(1, quote)
    b.step(2, quote, {"a": 1})
    assert b.cash == pytest.approx(994.5)
    b.step(3, lambda s: Quote(10, 100, 100, flag), {})
    if flag == F.OUTSIDE:
        assert b.trades[-1]["action"] == "FORCED_DELIST"
    else:
        assert b.trades[-1]["action"] == "SELL_REJECTED"
        b.step(4, quote)
        assert b.cash == pytest.approx(994.5 + 999.5 - 5 - 999.5 * 0.0005)
    assert not b.positions
    assert performance(b, [1] * len(b.series["days"]))[0]["total_commission"] >= 5


def test_free():
    b = Broker(ExecutionConfig(start_date=1, end_date=2, frictionless=True))
    b.step(1, None)
    b.step(2, lambda s: Quote(11, 22, 33, F.LIMIT_UP_OPEN), {"a": 1})
    assert b.equity == pytest.approx(1.5e6)
    assert not b.trades[0]["commission"]


def test_locked_industry_budget_and_delist_share_units():
    b = Broker(
        ExecutionConfig(
            start_date=1,
            end_date=4,
            initial_capital=10000,
            frictionless=True,
            unfilled_cash_policy="redistribute",
        )
    )
    b.step(1, None)
    b.step(
        2,
        lambda s: Quote(10, 100, 100, 0),
        {"a": 0.5, "b": 0.5},
        industry_limit=({"a": "bank", "b": "bank"}, 0.6),
    )
    assert b.cash == pytest.approx(4000)
    b.step(3, lambda s: Quote(0, 0, 0, F.OUTSIDE))
    assert b.trades[-1]["price"] == 10
    assert b.trades[-1]["shares"] == pytest.approx(100)
    assert b.cash == pytest.approx(10000)


@pytest.mark.parametrize(
    "flag,reason",
    [
        (F.IS_ST, "IS_ST"),
        (F.NEW_LISTING, "NEW_LISTING"),
        (F.SUSPENDED, "SUSPENDED"),
        (F.LOW_LIQUIDITY, ""),
    ],
)
def test_execution_uses_open_information(flag, reason):
    from stockfarm.services.backtest.cross_section import UniverseSpec

    for exclude in (True, False):
        u = UniverseSpec(
            exclude_st=exclude, exclude_new_days=60 if exclude else 0, min_amount=100
        )
        b = Broker(ExecutionConfig(start_date=1, end_date=2), u)
        b.step(1, lambda s: Quote(10, 10, 10, 0))
        b.step(2, lambda s: Quote(10, 10, 10, flag), {"a": 1})
        order = b.trades[-1]
        expected = reason if exclude or flag == F.SUSPENDED else ""
        assert order["action"] == ("BUY_REJECTED" if expected else "BUY")
        assert order["reason"] == expected
        assert (order["signal_date"], order["trade_date"]) == (1, 2)


def test_reserve_skips_unsold_position():
    b = Broker(
        ExecutionConfig(start_date=1, end_date=3, unfilled_cash_policy="backfill_next")
    )
    b.step(1, None)
    b.step(2, lambda s: Quote(10, 10, 10, 0), {"held": 0.1})
    flags = {"held": F.LIMIT_DOWN_OPEN, "target": F.LIMIT_UP_OPEN}
    b.step(
        3,
        lambda s: Quote(10, 10, 10, flags.get(s, 0)),
        {"target": 0.5},
        reserves=["held", "next"],
    )
    assert [(t["symbol"], t["action"]) for t in b.trades[1:]] == [
        ("held", "SELL_REJECTED"),
        ("target", "BUY_REJECTED"),
        ("next", "BUY"),
    ]
