"""Report data readiness without substituting current snapshots for history."""

from stockfarm.services.factors.market import calendar
from stockfarm.services.market.benchmarks import BENCHMARK_INDICES, list_benchmarks
from stockfarm.services.market.rules import RULES_VERSION
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.instruments.industries import industry_summary
from stockfarm.storage.repositories.instruments.members import index_coverage
from stockfarm.storage.repositories.instruments.metadata import (
    backfill_readiness,
    current,
)


def capabilities(root):
    with store(root) as db:
        _, status = calendar(db)
        qlib_stocks, qlib_last = db.execute(
            "SELECT COUNT(DISTINCT instrument_id), MAX(last_date) FROM qlib_imports"
        ).fetchone()
        daily_bars_count, daily_last = db.execute(
            "SELECT COUNT(*), MAX(trade_date) FROM bars_1d WHERE is_final=1 AND adjust_flag=3"
        ).fetchone()

    meta_path = root / "metadata.db"
    readiness = backfill_readiness(meta_path)
    snapshot = current(meta_path)
    with connection(meta_path) as meta:
        stock_count = meta.execute(
            "SELECT COUNT(*) FROM instruments WHERE asset_type='STOCK'"
        ).fetchone()[0]
        cal_end = meta.execute(
            "SELECT MAX(trade_date) FROM trading_calendar WHERE exchange='SH' AND is_open=1"
        ).fetchone()[0]
        indices = index_coverage(meta)
        industries = industry_summary(meta)

    with connection(root / "user.db") as user_db:
        csi_total = user_db.execute(
            "SELECT COUNT(*) FROM watchlist_groups WHERE index_code IS NOT NULL"
        ).fetchone()[0]
        csi_synced, csi_last = user_db.execute(
            """SELECT COUNT(DISTINCT g.id), MAX(s.day)
            FROM watchlist_groups g
            JOIN watchlist_snapshots s ON s.group_id = g.id
            WHERE g.index_code IS NOT NULL"""
        ).fetchone()

    report_count = 0
    latest_report_date = None
    fin_path = root / "financial.db"
    if fin_path.exists():
        with connection(fin_path) as fin_db:
            report_count, latest_report_date = fin_db.execute(
                "SELECT COUNT(*), MAX(report_date) FROM financial_reports"
            ).fetchone()

    benchmarks = list_benchmarks(root)
    available = [b["symbol"] for b in benchmarks if b["bar_count"]]
    aligned = [b["symbol"] for b in benchmarks if b["aligned_through"] is not None]

    pit_schemes = [item["scheme"] for item in industries if item["pit_ready"]]
    snap_schemes = [
        item["scheme"]
        for item in industries
        if item["snapshot_stocks"] > 0 or item["pit_ready"]
    ]
    pit_ready = bool(pit_schemes)
    snap_ready = bool(snap_schemes)
    if pit_ready:
        industry_reason = None
    elif snap_ready:
        industry_reason = (
            "已有最新行业快照（可用于显式开启近似模式），尚未导入历史 PIT 行业区间"
        )
    else:
        industry_reason = (
            "未导入历史时点行业数据，已禁用行业中性化、分行业分析与行业约束"
        )

    index_ready = bool(indices)
    index_reason = None if index_ready else "尚未导入历史指数成分区间"

    return {
        "metadata": {
            "ready": readiness["daily"],
            "financial_ready": readiness["financial"],
            "stocks": stock_count,
            "calendar_end": cal_end,
            "synced_at": snapshot["synced_at"] if snapshot else None,
        },
        "daily_ready": status["ready"],
        "daily_bars_count": daily_bars_count,
        "daily_latest_bar": daily_last,
        "complete_through": status["complete_through"],
        "ready_start": status["ready_start"],
        "benchmarks": {
            "ready": bool(available),
            "total": len(BENCHMARK_INDICES),
            "available": available,
            "aligned": aligned,
        },
        "tradeability": {"ready": status["ready"], "rules_version": RULES_VERSION},
        "qlib": {
            "ready": bool(qlib_stocks),
            "stocks": qlib_stocks or 0,
            "last_date": qlib_last,
        },
        "csi_watchlists": {
            "ready": csi_total > 0 and csi_synced == csi_total,
            "synced": csi_synced or 0,
            "total": csi_total or 0,
            "last_day": csi_last,
        },
        "historical_industries": {
            "ready": pit_ready,
            "schemes": pit_schemes,
            "snapshot_available": snap_ready,
            "snapshot_schemes": snap_schemes,
            "details": industries,
            "disabled_reason": industry_reason,
        },
        "historical_index_members": {
            "ready": index_ready,
            "indices": indices,
            "disabled_reason": index_reason,
        },
        "financial_pit": {
            "ready": False,
            "report_count": report_count or 0,
            "latest_report_date": latest_report_date,
            "disabled_reason": "财务数据尚未接入因子/回测 PIT 面板",
        },
    }
