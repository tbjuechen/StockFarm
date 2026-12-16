"""Persist tag-level evaluations independently of stock lookups."""

import json
from hashlib import sha256

from stockfarm.providers.csindex import SIZES, sufficient_members
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories import factors as registry
from stockfarm.storage.repositories import watchlists
from stockfarm.storage.repositories.bars.daily import store

from . import presets
from .backtest import for_bucket, supplement
from .identity import code_at, identity
from .market import calendar
from .portfolio import composite, load_pairs, update_pairs


def _choices(db):
    groups = list(
        db.execute(
            "SELECT id,name,index_code FROM watchlist_groups ORDER BY sort_order,id"
        )
    )
    choices = (
        [{"id": "all", "name": "沪深全 A"}]
        + [{"id": str(gid), "name": name} for gid, name, _ in groups]
        + [{"id": f"top{n}", "name": f"总市值 TOP{n}"} for n in (500, 1000, 2000)]
    )
    index_codes = {str(gid): code for gid, _, code in groups}
    return choices, index_codes


def _members(db, market, pool, day, mapping, choices, index_codes):
    if pool not in {c["id"] for c in choices}:
        raise ValueError("股票池不存在")
    if pool == "all":
        return None, sorted(mapping)
    if pool.startswith("top"):
        n = int(pool[3:])
        # Use only same-day capitalization for eligible SH/SZ stocks, never carry stale values forward.
        members = set()
        for (raw,) in market.execute(
            """
            SELECT i.symbol FROM meta.instruments i CROSS JOIN qlib_daily q ON q.instrument_id=i.id
            AND q.trade_date=? WHERE i.asset_type='STOCK' AND i.exchange IN ('SH','SZ')
            AND i.list_date<=? AND (i.delist_date IS NULL OR i.delist_date>?) AND q.total_mv>0
            ORDER BY q.total_mv DESC,i.symbol""",
            (day, day, day),
        ):
            sec = identity(raw)
            if sec in mapping and raw == code_at(sec, day):
                members.add(sec)
                if len(members) == n:
                    break
        if len(members) < n:
            members.clear()
        return day, sorted(members)
    stamp, snapshot = watchlists.latest(db, int(pool), day)
    if stamp is None and index_codes.get(pool):
        stamp, snapshot = watchlists.latest(db, int(pool), watchlists.today())
    return stamp, sorted(set(mapping) & {identity(s) for s in snapshot})


def _resolve_pool(db, market, day, mapping, symbol, choices, index_codes):
    if symbol not in mapping:
        return "all", None, sorted(mapping)
    indices = [
        (SIZES[code], 0, gid)
        for gid, code in index_codes.items()
        if code and code in SIZES
    ]
    candidates = indices + [(n, 1, f"top{n}") for n in (500, 1000, 2000)]
    for size, _, pool in sorted(candidates):
        stamp, members = _members(db, market, pool, day, mapping, choices, index_codes)
        if sufficient_members(len(members), size) and symbol in members:
            return pool, stamp, members
    return "all", None, sorted(mapping)


def recommended_pool(root, market, day, mapping, symbol):
    if symbol not in mapping:
        return "all"
    with connection(root / "user.db") as db:
        db.execute("BEGIN")
        choices, index_codes = _choices(db)
        return _resolve_pool(db, market, day, mapping, symbol, choices, index_codes)[0]


def universe(root, market, pool, day, mapping):
    with connection(root / "user.db") as db:
        db.execute("BEGIN")
        choices, index_codes = _choices(db)
        stamp, members = _members(db, market, pool, day, mapping, choices, index_codes)
    return choices, stamp, members


def diagnosis(root, symbol, pool, horizon, page, *, fill=False):
    symbol = identity(symbol.upper())
    with store(root) as market, registry.catalog(root) as db:
        market.execute("BEGIN")
        days, status = calendar(market)
        days = days[-1260:]
        versions = registry.versions(db)
        stale = registry.stale_versions(versions, status)

        def formula(v):
            return "".join(v["formula"].lower().split())

        levels = {"ma(adj_close,5)", "ma(adj_close,20)", "ma(close,5)", "ma(close,20)"}
        active = [
            v
            for v in versions
            if not v["archived"]
            and v["id"] == v["default_version_id"]
            and not v["key"].startswith("field_")
            and formula(v) not in levels
        ]
        published = [v for v in active if v["current_release"] and v["id"] not in stale]
        price = next((v for v in published if formula(v) == "adj_open"), None)
        factors = [v for v in published if formula(v) != "adj_open"]
        mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
        day = days[-1] if days else watchlists.today()
        with connection(root / "user.db") as user_db:
            user_db.execute("BEGIN")
            choices, index_codes = _choices(user_db)
            if pool == "auto":
                if days:
                    pool, stamp, members = _resolve_pool(
                        user_db, market, day, mapping, symbol, choices, index_codes
                    )
                else:
                    pool, stamp, members = "all", None, sorted(mapping)
            else:
                stamp, members = _members(
                    user_db, market, pool, day, mapping, choices, index_codes
                )
        price_id = price and price["current_release"]
        response = {
            "presets": sum(1 for _ in presets.missing(versions))
            if status["ready"]
            else 0,
            "examples": presets.EXAMPLES,
            "pool": pool,
            "pools": choices,
            "snapshot": stamp,
            "source": status["source"],
            "count": len(members),
            "total": len(factors),
            "cached": 0,
            "skipped": len(active) - len(published),
            "pending": [
                {"key": v["key"], "version_id": v["id"]}
                for v in active
                if v["id"] in stale
            ]
            if status["ready"]
            else [],
            "date": days[-1] if days else None,
            "series_start": days[-60] if len(days) >= 60 else days[0] if days else None,
            "items": [],
            "message": "",
            "price_release": price_id,
            "missing": 0,
            "missing_pairs": 0,
            "filled": 0,
            "filled_pairs": 0,
            "summary": None,
            "highlights": [],
        }
        if not status["ready"] or not factors or not members:
            response["message"] = status["message"] or (
                "暂无可用因子，请点击「补充因子数据」完成初始化。"
                if not factors
                else "所选股票池缺少当日市值或可用成分快照。"
            )
            return response
        digest = sha256("\n".join(members).encode()).hexdigest()
        cached = {
            r["key"]: r
            for r in db.execute(
                """
            SELECT d.key,d.release_id,d.coverage,json_extract(d.evaluations,?) AS evaluation,
            e.value,e.percentile,e.bucket FROM diagnosis_results d
            LEFT JOIN diagnosis_exposures e ON e.pool=d.pool AND e.key=d.key AND e.symbol=?
            WHERE d.pool=? AND d.members_hash=? AND d.price_id IS ?""",
                (f'$."{horizon}"', symbol, pool, digest, price_id),
            )
        }
        releases = {v["key"]: v["current_release"] for v in factors}
        pairs = load_pairs(db, pool, releases, digest, price_id)
    missing = [
        v
        for v in factors
        if v["key"] not in cached
        or cached[v["key"]]["release_id"] != v["current_release"]
    ]
    pair_gap = len(factors) * (len(factors) - 1) // 2 - len(pairs)
    response["missing_pairs"] = pair_gap
    if fill and (missing or pair_gap):
        if missing:
            supplement(root, pool, days, members, mapping, digest, missing, price)
        filled_pairs = update_pairs(root, pool, releases, digest, price_id)
        result = diagnosis(root, symbol, pool, horizon, page)
        result["filled"] = len(missing)
        result["filled_pairs"] = filled_pairs
        return result
    response["missing"] = len(missing)
    notes = []
    if stamp and stamp > days[-1]:
        notes.append("成分快照晚于因子日期，仅作当前成分回看，存在前视偏差。")
    if missing:
        notes.append(f"{len(missing)} 项待补充，补齐前不展示综合评价。")
    if pair_gap and not missing:
        notes.append("请补充因子相关性，补齐后显示综合评价。")
    if not price:
        notes.append("点击「补充因子数据」准备回测基准 adj_open 并计算历史超额。")
    if symbol not in members:
        notes.append("本股不在所选股票池内，仅展示全池评价。")
    response["message"] = " ".join(notes)
    rows = []
    for v in factors:
        r = cached.get(v["key"])
        if not r or r["release_id"] != v["current_release"]:
            continue
        row = {
            k: v[k]
            for k in (
                "key",
                "name",
                "formula",
                "revision",
                "current_release",
            )
        }
        row.update({k: r[k] for k in ("coverage", "value", "percentile", "bucket")})
        row["test"] = for_bucket(
            json.loads(r["evaluation"]) if r["evaluation"] else None, r["bucket"]
        )
        rows.append(row)
    if (
        not missing
        and not pair_gap
        and not response["skipped"]
        and price
        and symbol in members
    ):
        response["summary"] = composite(rows, pairs)
        for signal in ("偏多", "偏空"):
            candidates = [
                row
                for row in rows
                if row.get("included") and row["test"]["signal"] == signal
            ]
            if candidates:
                response["highlights"].append(
                    max(candidates, key=lambda row: abs(row["test"]["excess"]))
                )
    response["cached"] = len(rows)
    response["items"] = rows[page * 12 : (page + 1) * 12]
    return response
