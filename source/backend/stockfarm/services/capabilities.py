"""Report data readiness without substituting current snapshots for history."""

from stockfarm.services.factors.market import calendar
from stockfarm.services.market.benchmarks import list_benchmarks
from stockfarm.services.market.rules import RULES_VERSION
from stockfarm.storage.repositories.bars.daily import store


def capabilities(root):
    with store(root) as db:
        _, status = calendar(db)
    benchmarks = list_benchmarks(root)
    available = [b["symbol"] for b in benchmarks if b["bar_count"]]
    aligned = [b["symbol"] for b in benchmarks if b["aligned_through"] is not None]
    return {
        "daily_ready": status["ready"],
        "complete_through": status["complete_through"],
        "ready_start": status["ready_start"],
        "benchmarks": {
            "ready": bool(available),
            "available": available,
            "aligned": aligned,
        },
        "tradeability": {"ready": status["ready"], "rules_version": RULES_VERSION},
        "historical_industries": {
            "ready": False,
            "schemes": [],
            "disabled_reason": "未导入历史时点行业数据，已禁用行业中性化、分行业分析与行业约束",
        },
        "historical_index_members": {
            "ready": False,
            "indices": {},
            "disabled_reason": "指数成分仅包含首次采集后的快照，缺少历史调仓记录",
        },
        "financial_pit": {
            "ready": False,
            "report_count": 0,
            "disabled_reason": "财务数据尚未接入因子/回测 PIT 面板",
        },
    }
