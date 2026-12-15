"""Persist tag-level evaluations independently of stock lookups."""

import json
from hashlib import sha256
from itertools import compress

import numpy as np

from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories import factors as registry
from stockfarm.storage.repositories import tiles, watchlists
from stockfarm.storage.repositories.bars.daily import store

from .calculate import rank
from .identity import identity
from .market import calendar


def grouping(x):
    return np.searchsorted(np.quantile(x, [0.2, 0.4, 0.6, 0.8]), x)


def evaluate(x, prices, days, horizon):
    split = len(days) * 3 // 5
    train, test = [], []
    for start, stop, observations in ((0, split, train), (split, len(days), test)):
        for t in range(start, stop - horizon - 1, horizon):
            entry, exit_price = prices[t + 1], prices[t + 1 + horizon]
            eligible = np.isfinite(x[t])
            if eligible.sum() < 25:
                continue
            # Assign portfolios before observing future availability.
            groups = grouping(x[t, eligible])
            valid = (entry[eligible] > 0) & (exit_price[eligible] > 0)
            groups = groups[valid]
            if valid.sum() < 25 or len(np.unique(groups)) < 5:
                continue
            y = exit_price[eligible][valid] / entry[eligible][valid] - 1
            if np.ptp(y) == 0:
                continue
            ic = np.corrcoef(rank(x[t, eligible][valid]), rank(y))[0, 1]
            excess = np.bincount(groups, y) / np.bincount(groups) - y.mean()
            observations.append((t, ic, excess))
    if len(train) < 8 or len(test) < 8:
        return None
    training_ic = float(np.mean([r[1] for r in train]))
    direction = np.sign(training_ic)
    ics = np.array([r[1] for r in test])
    returns = np.vstack([r[2] for r in test])
    means = returns.mean(axis=0)
    segments = []
    for block in np.array_split(np.arange(len(test)), 8):
        segments.append(
            {
                "start": days[test[block[0]][0]],
                "end": days[test[block[-1]][0] + 1 + horizon],
                "ic": float(ics[block].mean()),
                "means": returns[block].mean(axis=0).tolist(),
            }
        )
    same = [bool(s["ic"] * direction > 0) for s in segments]
    score = (
        int(ics.mean() * direction > 0.02)
        + int(sum(same) >= 5)
        + int((means[-1] - means[0]) * direction > 0)
    )
    rated = len(test) >= 40 and direction != 0
    result = {
        "observations": len(test),
        "train_ic": training_ic,
        "ic": float(ics.mean()),
        "direction": int(direction),
        "segments": segments,
        "same": same,
        "score": score if rated else None,
        "groups": means.tolist(),
    }
    result["win_rates"] = (returns > 0).mean(axis=0).tolist()
    return result


def for_bucket(result, bucket):
    if result is None:
        return None
    win_rates = result.pop("win_rates")
    for segment in result["segments"]:
        means = segment.pop("means")
        segment["excess"] = means[bucket - 1] if bucket else None
    if bucket:
        avg = result["groups"][bucket - 1]
        matches = [s["excess"] * avg > 0 for s in result["segments"]]
        signal = "证据不足"
        if result["score"] is not None and sum(matches) >= 5:
            signal = "偏多" if avg > 0 else "偏空"
        result.update(
            excess=avg, win=win_rates[bucket - 1], matches=matches, signal=signal
        )
    return result


def panel(root, version, manifest, days, slots):
    result = np.full((len(days), len(slots)), np.nan)
    positions = {day: i for i, day in enumerate(days)}
    with tiles.blocks(root, version) as reader:
        for month, (block, stats) in manifest.items():
            if month < days[0] // 100:
                continue
            data, why = tiles.read(reader, block, stats)
            cols = slots < data.shape[1]
            for i, day in enumerate(stats["days"]):
                if day in positions:
                    result[positions[day], cols] = np.where(
                        why[i, slots[cols]] == 0, data[i, slots[cols]], np.nan
                    )
    return result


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
            members &= {identity(s) for s in snapshot}
    choices.extend(
        {"id": f"top{n}", "name": f"总市值 TOP{n}"} for n in (500, 1000, 2000)
    )
    if pool not in {c["id"] for c in choices}:
        raise ValueError("股票池不存在")
    if pool.startswith("top"):
        n = int(pool[3:])
        # Use only same-day capitalization, never carry stale values forward.
        members = {
            identity(row[0])
            for row in market.execute(
                """
            SELECT i.symbol FROM meta.instruments i CROSS JOIN qlib_daily q ON q.instrument_id=i.id
            AND q.trade_date=? WHERE i.asset_type='STOCK' AND q.total_mv>0
            ORDER BY q.total_mv DESC,i.symbol LIMIT ?""",
                (day, n),
            )
        }
        members &= set(mapping)
        if len(members) < n:
            members.clear()
        stamp = day
    return choices, stamp, sorted(members)


HORIZONS = (1, 5, 10, 20, 60)


def composite(rows):
    weights = {"偏多": 0, "偏空": 0}
    counts = {"偏多": 0, "偏空": 0}
    total = 0
    for row in rows:
        if row["description_only"]:
            continue
        total += 1
        test = row["test"]
        if not test or test.get("signal") not in weights:
            continue
        side = test["signal"]
        counts[side] += 1
        weights[side] += test["score"] + 1
    denominator = sum(weights.values())
    score = (
        100 * (weights["偏多"] - weights["偏空"]) / denominator if denominator else None
    )
    return {
        "score": score,
        "positive": counts["偏多"],
        "negative": counts["偏空"],
        "total": total,
        "positive_weight": weights["偏多"],
        "negative_weight": weights["偏空"],
    }


def save_result(root, pool, digest, members, v, price_id, x, prices, days):
    valid = np.isfinite(x[-1])
    values = x[-1, valid]
    percentiles = [None] * len(values)
    buckets = [None] * len(values)
    evaluations = {}
    if not v["description_only"]:
        if len(values) >= 5:
            percentiles = (
                (rank(values) * (len(values) - 1) + 0.5) / len(values)
            ).tolist()
            groups = grouping(values)
            if len(np.unique(groups)) == 5:
                buckets = (groups + 1).tolist()
        if prices is not None:
            evaluations = {h: evaluate(x, prices, days, h) for h in HORIZONS}
    # A completed factor and all its exposures become visible together.
    with registry.catalog(root, True) as db:
        db.execute(
            "DELETE FROM diagnosis_results WHERE pool=? AND key=?", (pool, v["key"])
        )
        db.execute(
            "INSERT INTO diagnosis_results VALUES(?,?,?,?,?,?,?)",
            (
                pool,
                v["key"],
                v["current_release"],
                price_id,
                digest,
                len(values),
                json.dumps(evaluations, allow_nan=False),
            ),
        )
        db.executemany(
            "INSERT INTO diagnosis_exposures VALUES(?,?,?,?,?,?)",
            (
                (pool, v["key"], sym, float(value), pct, bucket)
                for sym, value, pct, bucket in zip(
                    compress(members, valid), values, percentiles, buckets, strict=True
                )
            ),
        )


def supplement(root, pool, days, members, mapping, digest, missing, price):
    slots = np.array([mapping[k] for k in members])

    def read(v):
        with registry.catalog(root) as db:
            manifest = tiles.manifest(db, v["current_release"])
        return panel(root, v["id"], manifest, days, slots)

    prices = (
        read(price)
        if price and any(not v["description_only"] for v in missing)
        else None
    )
    for v in missing:
        save_result(
            root,
            pool,
            digest,
            members,
            v,
            price and price["current_release"],
            read(v),
            prices,
            days,
        )


def diagnosis(root, symbol, pool, horizon, page, *, fill=False):
    symbol = identity(symbol.upper())
    with store(root) as market, registry.catalog(root) as db:
        market.execute("BEGIN")
        days, status = calendar(market)
        days = days[-1260:]
        versions = registry.versions(db)
        stale = registry.stale_versions(versions, status)
        active = [
            v
            for v in versions
            if not v["archived"]
            and v["id"] == v["default_version_id"]
            and not v["key"].startswith("field_")
        ]
        published = [v for v in active if v["current_release"] and v["id"] not in stale]

        def formula(v):
            return "".join(v["formula"].lower().split())

        price = next((v for v in published if formula(v) == "adj_open"), None)
        factors = [v for v in published if formula(v) != "adj_open"]
        for v in factors:
            v["description_only"] = formula(v) in (
                "ma(adj_close,5)",
                "ma(adj_close,20)",
                "ma(close,5)",
                "ma(close,20)",
            )
        mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
        choices, stamp, members = universe(
            root, market, pool, days[-1] if days else watchlists.today(), mapping
        )
        price_id = price and price["current_release"]
        response = {
            "pools": choices,
            "snapshot": stamp,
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
    missing = [
        v
        for v in factors
        if v["key"] not in cached
        or cached[v["key"]]["release_id"] != v["current_release"]
    ]
    if fill and missing:
        supplement(root, pool, days, members, mapping, digest, missing, price)
        result = diagnosis(root, symbol, pool, horizon, page)
        result["filled"] = len(missing)
        return result
    response["missing"] = len(missing)
    notes = []
    if missing:
        notes.append(f"{len(missing)} 项待补充，补齐前不展示综合评分。")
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
                "description_only",
            )
        }
        row.update({k: r[k] for k in ("coverage", "value", "percentile", "bucket")})
        row["test"] = for_bucket(
            json.loads(r["evaluation"]) if r["evaluation"] else None, r["bucket"]
        )
        rows.append(row)
    if not missing and not response["skipped"] and price and symbol in members:
        response["summary"] = composite(rows)
    response["items"] = rows[page * 12 : (page + 1) * 12]
    return response
