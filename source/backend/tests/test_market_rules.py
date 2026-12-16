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
