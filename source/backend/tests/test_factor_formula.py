import numpy as np
import pytest

from stockfarm.services.factors.calculate import INVALID, SHORT, SUSPENDED, evaluate
from stockfarm.services.factors.formula import FormulaError, parse


def calc(expr, values):
    x = np.array(values, dtype=float)
    mask = np.where(np.isnan(x), SUSPENDED, 0).astype("uint8")
    return evaluate(parse(expr), {"close": (x, mask)}, mask)


def test_rank_and_masks():
    x = [[10, 20, 10, 10], [10, 20, 10, None], [11, 22, 9, 12]]
    r, w = calc("RANK(RET(close,1))", x)
    np.testing.assert_equal(r[-1], [0.75, 0.75, 0, np.nan])
    assert w[0, 0] == SHORT and w[2, -1] == SUSPENDED
    assert calc("REF(close,2)", x)[0][-1, -1] == 10
    assert np.isnan(calc("REF(REF(close,1),1)", x)[0][-1, -1])
    x[1][-1] = 10
    np.testing.assert_equal(calc("RANK(RET(close,1))", x)[0][-1], [0.5, 0.5, 0, 1])


@pytest.mark.parametrize(
    "expr",
    [
        "close.__class__",
        "eval(close)",
        "x[0]",
        "1+1",
        "REF(close,0)",
        "REF(close,-1)",
        "ref(close,1.5)",
        "log()",
        "close;",
        "close**2",
        "close+",
        "-",
        "(close",
        "close+" * 35 + "close",
        "MA(REF(REF(close,1250),1250),2)",
    ],
)
def test_grammar(expr):
    with pytest.raises(FormulaError):
        parse(expr)


def test_windows_and_arithmetic():
    x = [[1, 0], [3, None], [5, 0]]
    for op, expect in [("MA", 4), ("std", 1), ("min", 3), ("max", 5), ("sum", 8)]:
        result, why = calc(f"{op}(close,2)", x)
        assert result[-1, 0] == expect and why[-1, 1] == SUSPENDED
    assert calc("ABS(-close)+2*close/2-1", x)[0][-1, 0] == 9
    assert calc("RANK(1/close)", x)[0][0, 0] == 0.5
    assert calc("LOG(close)", x)[1][0, 1] == INVALID
    assert calc("ZSCORE(close)", [[1, 1]])[1][0, 1] == INVALID
    assert parse("MA(RET(close,5),20)").history == 24
    assert parse("  rank(foo) ", ["foo"]).cross


def test_extended_windows():
    x = [[1], [3], [3]]
    for expr, expected in [
        ("delta(close,2)", 2),
        ("ts_rank(close,3)", 0.75),
        ("median(close,3)", 3),
        ("decay_linear(close,3)", 16 / 6),
        ("corr(close,-close,3)", -1),
        ("cov(close,close,3)", 8 / 9),
    ]:
        values, why = calc(expr, x)
        np.testing.assert_equal(why[:, 0], [SHORT, SHORT, 0])
        assert values[-1, 0] == pytest.approx(expected)
    assert calc("ts_rank(close,1)", x)[0][0, 0] == 0.5
    assert calc("corr(close,0.1,3)", x)[1][-1, 0] == INVALID
    assert calc("cov(close,ref(close,1),2)", [[None], [2], [3]])[1][-1, 0] == SUSPENDED
    assert parse("corr(ma(close,3),delta(volume,5),10)").history == 14
    with pytest.raises(FormulaError):
        parse("corr(close,3)")


def test_scientific_notation_and_reserved_np():
    from stockfarm.services.factors.formula import RESERVED

    assert "np" in RESERVED
    assert calc("close / (close + 1e-6)", [[1.0]])[0][0, 0] == pytest.approx(
        1.0 / (1.0 + 1e-6)
    )
    assert calc("close + 1.5E+2", [[1.0]])[0][0, 0] == 151.0
    for bad in ("close + 1e999", "close + 1e", "close + 1e-"):
        with pytest.raises(FormulaError):
            parse(bad)


@pytest.mark.parametrize("value", [12.34, 0.0, 1e-300, 1e308])
def test_constant_std_is_exact_zero(value):
    result, mask = calc("STD(close,3)", [[value]] * 3)
    assert result[-1, 0] == 0
    assert mask[-1, 0] == 0
    assert np.isnan(calc("1/STD(close,3)", [[value]] * 3)[0][-1, 0])


def test_standardization_extreme_and_missing_values():
    from stockfarm.services.factors.builtin import STD, ZSCORE

    np.testing.assert_allclose(
        ZSCORE(np.array([-1e308, 0.0, 1e308])), [-np.sqrt(1.5), 0, np.sqrt(1.5)]
    )
    for magnitude in (1e-300, 1e300):
        data = np.array([[magnitude], [magnitude * 1.001], [magnitude * 1.002]])
        np.testing.assert_allclose(
            STD(data) / magnitude, [np.std([1, 1.001, 1.002])], rtol=1e-10
        )
    assert np.isnan(STD(np.array([[1.0], [np.nan]]))[0])
    assert np.isnan(ZSCORE(np.array([1.0, np.nan])))
