"""A minimal Python backtest strategy with an explicit data contract."""

STRATEGY_REQUIREMENTS = {
    "factors": ["momentum_20"],
    "history_days": 252,
    "market_cap": False,
    "neutralize_size": False,
    "industries": [],
}


def on_rebalance(ctx):
    """Equal-weight the 20 highest momentum names on scheduled rebalance days."""
    score = ctx.factor("momentum_20")
    return ctx.select_top(score, 20)
