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


def stock_coverage(db):
    """Describe actual stock checkpoints, independent of the factor research window."""
    checked = [
        d
        for (d,) in db.execute("""SELECT d.trade_date FROM daily_imports d
        JOIN meta.status_imports USING(trade_date,run_id) WHERE d.fields_complete=1
        ORDER BY d.trade_date""")
    ]
    first, last = (checked[0], checked[-1]) if checked else (None, None)
    expected = {
        d
        for (d,) in db.execute(
            """SELECT trade_date FROM meta.trading_calendar
        WHERE exchange='SH' AND is_open=1 AND trade_date BETWEEN ? AND ?""",
            (first, last),
        )
    }
    gaps = sorted(expected.difference(checked))
    # Only count directly observable inputs here. A carried estimate is not a Qlib observation.
    available, implied = db.execute(
        """SELECT COUNT(*), COUNT(*) FILTER(WHERE b.turnover_rate>0 AND b.volume>0)
        FROM bars_1d b JOIN meta.instruments i ON i.id=b.instrument_id
        WHERE b.trade_date=? AND b.is_final=1 AND b.adjust_flag=3 AND i.asset_type='STOCK'""",
        (last,),
    ).fetchone()
    return {
        "first": first,
        "last": last,
        "days": len(checked),
        "missing": len(gaps),
        "first_missing": gaps[0] if gaps else None,
        "stocks": available,
        "turnover_stocks": implied,
    }, expected


def capabilities(root, *, summary=False):
    with store(root) as db:
        _, status = calendar(db)
        coverage, expected = stock_coverage(db)
        qlib_stocks, qlib_last = db.execute(
            "SELECT COUNT(DISTINCT instrument_id), MAX(last_date) FROM qlib_imports"
        ).fetchone()
        # The dashboard only needs the newest stock date. Walk the date
        # index backwards and stop at the first stock instead of counting history.
        if summary:
            daily_bars_count = None
            latest = db.execute(
                """SELECT b.trade_date FROM bars_1d b INDEXED BY bars_1d_by_date
                CROSS JOIN meta.instruments i ON i.id=b.instrument_id
                WHERE i.asset_type='STOCK' AND b.is_final=1 AND b.adjust_flag=3
                ORDER BY b.trade_date DESC LIMIT 1"""
            ).fetchone()
            daily_last = latest[0] if latest else None
        else:
            daily_bars_count, daily_last = db.execute(
                """SELECT COUNT(*), MAX(b.trade_date) FROM meta.instruments i
                JOIN bars_1d b ON b.instrument_id=i.id
                WHERE i.asset_type='STOCK' AND b.is_final=1 AND b.adjust_flag=3"""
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

    benchmarks = list_benchmarks(root, coverage_days=expected)
    available = [b["symbol"] for b in benchmarks if b["bar_count"]]
    aligned = [b["symbol"] for b in benchmarks if b["aligned_through"] is not None]

    pit_schemes = [item["scheme"] for item in industries if item["pit_ready"]]
    snap_schemes = [
        item["scheme"] for item in industries if item["snapshot_stocks"] > 0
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
            "status_date": snapshot["trade_date"] if snapshot else None,
            "synced_at": snapshot["synced_at"] if snapshot else None,
        },
        "daily_ready": status["ready"],
        "stock_coverage": coverage,
        "daily_bars_count": daily_bars_count,
        "daily_latest_bar": daily_last,
        "complete_through": status["complete_through"],
        "ready_start": status["ready_start"],
        "benchmarks": {
            "ready": bool(available),
            "total": len(BENCHMARK_INDICES),
            "available": available,
            "aligned": aligned,
            "details": benchmarks,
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
            "pit_ready": pit_ready,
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
