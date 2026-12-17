import numpy as np
from test_intervals import _seed_stocks, connection, upsert_snapshot

from stockfarm.services.backtest.cross_section import preprocess, rolling_ic
from stockfarm.services.backtest.grouping import load_group_panel


def test_quarter(tmp_path):
    path, ids = _seed_stocks(tmp_path)
    with connection(path) as db, db:
        upsert_snapshot(
            db, "sw2021", 20250102, {ids["600000.SH"]: ("银行", "A", "B")}, "test"
        )
    p = load_group_panel(tmp_path, [20240101, 20240401])
    assert p.approximate and "非 PIT" in p.note
    assert list(p.labels[:, p.slots["600000.SH"]]) == [0, 0]
    with connection(path) as db:
        assert db.execute("select count(*) from industry_membership").fetchone() == (1,)


def test_cutoff():
    assert rolling_ic(np.array([1.0, 2.0, -10.0, -20.0]), 3, 2, 1) == (1.5, 3.0)
    np.testing.assert_allclose(
        preprocess(
            [1, 2, 3, 4, 6], groups=np.array([0, 0, 0, 1, 2]), neutralize="industry"
        ),
        [-1, 0, 1, -1, 1],
    )


def test_script():
    import pytest

    from stockfarm.services.backtest.python_runner import CrossSection, compile_strategy

    x = CrossSection([1.0, 3.0, 2.0], "abc")
    assert (2 * x + x).filter(x > 1).nlargest(1).to_dict() == {"b": 9}
    assert not x.values.flags.writeable
    with pytest.raises(ImportError):
        compile_strategy("import sqlite3")
    with pytest.raises(ValueError):
        compile_strategy("np.save('file',[])")


def test_pit(tmp_path):
    from stockfarm.storage.repositories.instruments.industries import (
        import_pit_intervals,
    )

    path, ids = _seed_stocks(tmp_path)
    with connection(path) as db, db:
        import_pit_intervals(
            db, "sw2021", [(ids["600000.SH"], "银行", "", "", 20100101, None)], "csv"
        )
    p = load_group_panel(tmp_path, [20250102])
    assert not p.approximate and p.group_names == ["银行"]


def test_future_is_invisible():
    from types import SimpleNamespace

    from stockfarm.services.backtest.composite import FactorFormConfig, generate_code
    from stockfarm.services.backtest.python_runner import (
        StrategyContext,
        compile_strategy,
    )

    rng = np.random.default_rng(5)
    data = SimpleNamespace(
        days=list(range(10)),
        symbols=tuple("abcde"),
        index={s: i for i, s in enumerate("abcde")},
        prices={"adj_close": rng.random((10, 5))},
        factors={"a": rng.random((10, 5)), "b": rng.random((10, 5))},
        mask=np.ones((10, 5), bool),
        caps={"circ_mv": np.ones((10, 5))},
        bench={},
        groups={"sw2021": np.zeros((10, 5), int)},
        group_names={},
        horizon=1,
    )

    def decisions():
        ctx = StrategyContext(data, 6, True, {}, 100, 100, [], {})
        result = []
        for method in ["equal", "icir"]:
            form = FactorFormConfig(
                factors=[{"key": "a", "direction": "auto"}, {"key": "b"}],
                window=4,
                combine_method=method,
                selection={"top_n": 2, "max_single_weight": 1},
            )
            result.append(ctx.combine(form).to_dict())
            result.append(compile_strategy(generate_code(form))(ctx))
        result.append(
            compile_strategy(
                "def on_bar(ctx): return ctx.select_top(ctx.price()+ctx.factor('a'), 2)"
            )(ctx)
        )
        assert ctx.price(window=99).base is None
        return result

    before = decisions()
    for x in [*data.prices.values(), *data.factors.values()]:
        x[7:] = rng.random((3, 5)) * 100
    assert decisions() == before


def test_form_warmup():
    from stockfarm.services.backtest.simulation import FactorFormConfig, warmup

    f = FactorFormConfig(factors=[{"key": "a"}])
    assert warmup(f, 20) == 0
    f.selection.weighting = "inv_vol"
    assert warmup(f, 5) == 20
    f.factors[0].direction = "auto"
    assert warmup(f, 5) == 65


def test_partial_factor_coverage_and_context_validation():
    import pytest

    from stockfarm.services.backtest.python_runner import StrategyContext

    ctx = StrategyContext.__new__(StrategyContext)
    ctx._symbols = tuple("abcd")
    ctx._index = {s: i for i, s in enumerate(ctx._symbols)}
    ctx._mask = np.ones((1, 4), bool)
    ctx._caps = {"circ_mv": np.ones((1, 4))}
    ctx._groups = {"sw2021": np.full((1, 4), -1), "em2016": np.zeros((1, 4), int)}
    ctx._factors = {
        "a": np.array([[1.0, 2.0, np.nan, np.nan]]),
        "b": np.array([[3.0, np.nan, 4.0, np.nan]]),
        "c": np.ones((1, 4)),
    }
    score = ctx.combine(
        {
            "combine_method": "custom",
            "factors": [
                {"key": "a"},
                {"key": "b", "weight": 3},
                {"key": "c", "weight": 0},
            ],
            "preprocess": {"winsorize": "none", "standardize": "none"},
        }
    )
    np.testing.assert_allclose(score.values, [2.5, 2, 4, np.nan])
    np.testing.assert_array_equal(score.valid_factor_count, [2, 1, 1, 0])
    assert not score.valid_factor_count.flags.writeable
    with pytest.raises(ValueError, match="缺少行业"):
        score.neutralize(industry=True)
    assert np.isfinite(
        score.neutralize(industry=True, scheme="em2016").values[:3]
    ).all()
    for window in (0, -1, 1.5, True):
        for fn in (
            ctx.price,
            ctx.benchmark,
            ctx.benchmark_ma,
            lambda window: ctx.factor_history("a", window),
        ):
            with pytest.raises(ValueError, match="正整数"):
                fn(window=window)


def test_icir_minimum_realized_observations():
    x = np.array([1.0, np.nan, 2.0, np.nan, 3.0, np.nan, 99.0, 99.0])
    assert rolling_ic(x, 7, 6, 1) == (2.0, 2 / np.std([1.0, 2.0, 3.0]))
    assert rolling_ic(x, 5, 6, 1) == (1.5, 0.0)


def test_windowed_picks_match_full_history_with_icir_and_volatility():
    from types import SimpleNamespace

    from stockfarm.services.backtest.python_runner import StrategyContext
    from stockfarm.services.backtest.simulation import FactorFormConfig, warmup

    rng = np.random.default_rng(40)
    symbols = tuple("abcdefgh")
    prices = np.exp(np.cumsum(rng.normal(0, 0.02, (90, 8)), axis=0))
    factors = {"a": rng.random((90, 8)), "b": rng.random((90, 8))}
    factors["b"][78] = np.nan
    form = FactorFormConfig(
        factors=[{"key": "a", "direction": "auto"}, {"key": "b", "direction": "auto"}],
        combine_method="icir",
        window=30,
        selection={"top_n": 4, "weighting": "inv_vol", "max_single_weight": 1},
    )

    def decide(first):
        data = SimpleNamespace(
            days=list(range(first, 90)),
            symbols=symbols,
            index={s: i for i, s in enumerate(symbols)},
            prices={"adj_close": prices[first:]},
            factors={k: x[first:] for k, x in factors.items()},
            mask=np.ones_like(prices[first:], bool),
            caps={"circ_mv": np.ones_like(prices[first:])},
            bench={},
            groups={"sw2021": np.zeros_like(prices[first:], int)},
            group_names={},
            horizon=5,
        )
        ctx = StrategyContext(data, len(data.days) - 1, True, {}, 100, 100, [], {})
        return ctx.select_top(ctx.combine(form), **form.selection.model_dump())

    full = decide(0)
    assert len(full) == 4
    assert decide(89 - warmup(form, 5)) == full
