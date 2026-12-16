"""Persist tag-level evaluations independently of stock lookups."""

import json
from hashlib import sha256

from stockfarm.providers.csindex import SIZES, sufficient_members
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories import factors as registry
from stockfarm.storage.repositories import watchlists
from stockfarm.storage.repositories.bars.daily import store

from .backtest import for_bucket, supplement
from .identity import code_at, identity
from .market import calendar
from .portfolio import composite, load_pairs, update_pairs


def recommended_pool(root, market, day, mapping, symbol):
    if symbol not in mapping:
        return "all"
    with connection(root / "user.db") as db:
        indices = [
            (SIZES[code], 0, str(gid))
            for gid, code in db.execute(
                "SELECT id,index_code FROM watchlist_groups WHERE index_code IS NOT NULL"
            )
            if code in SIZES
        ]
    candidates = indices + [(n, 1, f"top{n}") for n in (500, 1000, 2000)]
    for size, _, pool in sorted(candidates):
        _, _, members = universe(root, market, pool, day, mapping)
        if sufficient_members(len(members), size) and symbol in members:
            return pool
    return "all"


def universe(root, market, pool, day, mapping):
    with connection(root / "user.db") as db:
        db.execute("BEGIN")
        choices = [{"id": "all", "name": "沪深全 A"}] + [
            {"id": str(gid), "name": name}
            for gid, name in db.execute(
                "SELECT id,name FROM watchlist_groups ORDER BY sort_order,id"
            )
        ]
        stamp = None
        members = set(mapping)
        if pool in {c["id"] for c in choices[1:]}:
            stamp, snapshot = watchlists.latest(db, int(pool), day)
            if (
                stamp is None
                and db.execute(
                    "SELECT index_code FROM watchlist_groups WHERE id=?", (int(pool),)
                ).fetchone()[0]
            ):
                stamp, snapshot = watchlists.latest(db, int(pool), watchlists.today())
            members &= {identity(s) for s in snapshot}
    choices.extend(
        {"id": f"top{n}", "name": f"总市值 TOP{n}"} for n in (500, 1000, 2000)
    )
    if pool not in {c["id"] for c in choices}:
        raise ValueError("股票池不存在")
    if pool.startswith("top"):
        n = int(pool[3:])
        # Use only same-day capitalization, never carry stale values forward.
        members = set()
        for (symbol,) in market.execute(
            """SELECT i.symbol FROM meta.instruments i CROSS JOIN qlib_daily q ON q.instrument_id=i.id
            AND q.trade_date=? WHERE i.asset_type='STOCK' AND i.exchange IN ('SH','SZ')
            AND i.list_date<=? AND (i.delist_date IS NULL OR i.delist_date>?) AND q.total_mv>0
            ORDER BY q.total_mv DESC,i.symbol""",
            (day, day, day),
        ):
            key = identity(symbol)
            if key in mapping and symbol == code_at(key, day):
                members.add(key)
                if len(members) == n:
                    break
        if len(members) < n:
            members.clear()
        stamp = day
    return choices, stamp, sorted(members)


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
        if pool == "auto":
            pool = (
                recommended_pool(root, market, days[-1], mapping, symbol)
                if days
                else "all"
            )
        choices, stamp, members = universe(
            root, market, pool, days[-1] if days else watchlists.today(), mapping
        )
        price_id = price and price["current_release"]
        response = {
            "pool": pool,
            "pools": choices,
            "snapshot": stamp,
            "source": status["source"],
            "count": len(members),
            "total": len(factors),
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
            "summary": None,
        }
        if not status["ready"] or not factors or not members:
            response["message"] = status["message"] or (
                "暂无有效发布，请在因子研究中注册或更新因子。"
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
        pairs = load_pairs(db, pool, releases)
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
        update_pairs(root, pool, releases, digest, price_id)
        result = diagnosis(root, symbol, pool, horizon, page)
        result["filled"] = len(missing)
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
        notes.append("请在因子研究中注册并发布公式 adj_open，以计算历史超额。")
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
    response["items"] = rows[page * 12 : (page + 1) * 12]
    return response
