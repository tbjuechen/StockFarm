from decimal import ROUND_HALF_UP, Decimal

import numpy as np
import pytest

from stockfarm.services.market.rules import (
    infer_board,
    price_limit_percent,
    price_limits,
)
from stockfarm.services.market.tradeability import TradeFlag as F
from stockfarm.services.market.tradeability import can_buy, can_sell


@pytest.mark.parametrize(
    "exchange,code,board",
    [
        ("SH", "600000", "MAIN"),
        ("SZ", "000001", "MAIN"),
        ("SZ", "300001", "CHINEXT"),
        ("SH", "689009", "STAR"),
    ],
)
def test_board(exchange, code, board):
    assert infer_board(exchange, code) == board


def test_historical_rules():
    up, down = price_limit_percent(
        ["MAIN", "MAIN", "MAIN", "STAR", "CHINEXT", "MAIN"],
        [19961215, 19980422, 20140102, 20190722, 20200824, 20230410],
        np.array([False, True, False, True, True, False]),
        [100, 100, 1, 1, 100, 1],
    )
    assert up.tolist() == [0, 5, 44, 0, 20, 0]
    assert down.tolist() == [0, 5, 36, 0, 20, 0]


def test_integer_rounding():
    prices = np.arange(1, 10000) / 100
    up, down = price_limits(prices, 10, 10)
    for p, a, b in zip(prices, up, down, strict=True):
        for rate, actual in [("1.1", a), ("0.9", b)]:
            expected = (Decimal(str(p)) * Decimal(rate)).quantize(
                Decimal(".01"), rounding=ROUND_HALF_UP
            )
            assert actual == float(expected)


def test_execution_filters():
    flags = np.array(
        [0, F.NO_BAR, F.SUSPENDED, F.LIMIT_UP_OPEN, F.ONE_WORD_UP | F.LIMIT_UP_OPEN],
        dtype=np.uint16,
    )
    assert can_buy(flags).tolist() == [True, False, False, False, False]
    assert can_buy(flags, strict_one_word=True).tolist() == [
        True,
        False,
        False,
        True,
        False,
    ]
    assert can_sell(flags).tolist() == [True, False, False, True, True]


@pytest.mark.parametrize(
    "board,day,st,age,expected",
    [
        ("MAIN", 19961216, False, 100, (10, 10)),
        ("MAIN", 19980421, True, 100, (10, 10)),
        ("MAIN", 19980422, True, 100, (5, 5)),
        ("MAIN", 20131231, False, 1, (0, 0)),
        ("MAIN", 20140101, False, 1, (44, 36)),
        ("MAIN", 20230407, False, 1, (44, 36)),
        ("MAIN", 20230410, False, 5, (0, 0)),
        ("MAIN", 20230410, False, 6, (10, 10)),
        ("STAR", 20190722, True, 5, (0, 0)),
        ("STAR", 20190729, True, 6, (20, 20)),
        ("CHINEXT", 20200821, True, 100, (5, 5)),
        ("CHINEXT", 20200824, True, 100, (20, 20)),
        ("CHINEXT", 20200824, False, 5, (0, 0)),
        ("CHINEXT", 20200831, True, 6, (20, 20)),
    ],
)
def test_rule_boundaries(board, day, st, age, expected):
    up, down = price_limit_percent(board, day, st, age)
    assert (int(up), int(down)) == expected


@pytest.mark.parametrize("up_pct,down_pct", [(5, 5), (20, 20), (44, 36)])
def test_rounding_all_rates(up_pct, down_pct):
    prices = np.array([0.01, 0.05, 1.005, 1.2345, 10.10, 99.99])
    up, down = price_limits(prices, up_pct, down_pct)
    for previous, upper, lower in zip(prices, up, down, strict=True):
        for actual, pct in ((upper, up_pct), (lower, -down_pct)):
            expected = (Decimal(str(previous)) * Decimal(100 + pct) / 100).quantize(
                Decimal(".01"), rounding=ROUND_HALF_UP
            )
            assert actual == float(expected)
    upper, lower = price_limits([0, np.nan, 10], [10, 10, 0], [10, 10, 0])
    assert np.isnan(upper).all() and np.isnan(lower).all()
