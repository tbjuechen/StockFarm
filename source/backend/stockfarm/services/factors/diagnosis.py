"""Read-only stock diagnostics over pinned factor releases."""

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


def evaluate(x, prices, days, horizon, bucket):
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
                "excess": float(returns[block, bucket].mean())
                if bucket is not None
                else None,
            }
        )
    same = [bool(s["ic"] * direction > 0) for s in segments]
    score = (
        int(ics.mean() * direction > 0.02)
        + int(sum(same) >= 6)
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
    if bucket is not None:
        avg = float(means[bucket])
        matches = [bool(s["excess"] * avg > 0) for s in segments]
        signal = "证据不足"
        if rated and score >= 2 and sum(matches) >= 6:
            signal = "偏多" if avg > 0 else "偏空"
        result.update(
            excess=avg,
            win=float((returns[:, bucket] > 0).mean()),
            matches=matches,
            signal=signal,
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
    groups = watchlists.read(root, day=day)
    choices = [{"id": "all", "name": "沪深全 A"}] + [
        {"id": str(g["id"]), "name": g["name"]} for g in groups
    ]
    choices.extend(
        {"id": f"top{n}", "name": f"总市值 TOP{n}"} for n in (500, 1000, 2000)
    )
    if pool not in {c["id"] for c in choices}:
        raise ValueError("股票池不存在")
    stamp = None
    members = set(mapping)
    if pool.startswith("top"):
        n = int(pool[3:])
        # Use only same-day capitalization, never carry stale values forward.
        members = {
            identity(row[0])
            for row in market.execute(
                """
            SELECT i.symbol FROM meta.instruments i JOIN qlib_daily q ON q.instrument_id=i.id
            AND q.trade_date=? WHERE i.asset_type='STOCK' AND q.total_mv>0
            ORDER BY q.total_mv DESC,i.symbol LIMIT ?""",
                (day, n),
            )
        }
        members &= set(mapping)
        if len(members) < n:
            members.clear()
        stamp = day
    elif pool != "all":
        with connection(root / "user.db") as db:
            stamp, snapshot = watchlists.latest(db, int(pool), day)
        members &= {identity(s) for s in snapshot}
    return choices, stamp, sorted(members)


def diagnosis(root, symbol, pool, horizon, page):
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
            if not v["archived"] and v["id"] == v["default_version_id"]
        ]
        published = [v for v in active if v["current_release"] and v["id"] not in stale]

        def formula(v):
            return "".join(v["formula"].lower().split())

        price = next((v for v in published if formula(v) == "adj_open"), None)
        factors = [v for v in published if formula(v) != "adj_open"]
        mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
        choices, stamp, members = universe(
            root, market, pool, days[-1] if days else watchlists.today(), mapping
        )
        response = {
            "pools": choices,
            "snapshot": stamp,
            "count": len(members),
            "total": len(factors),
            "skipped": len(active) - len(published),
            "date": days[-1] if days else None,
            "items": [],
            "message": "",
            "price_release": price and price["current_release"],
        }
        if not status["ready"] or not factors or not members:
            response["message"] = status["message"] or (
                "暂无有效发布，请在因子研究中注册或更新因子。"
                if not factors
                else "所选股票池缺少当日市值或可用成分快照。"
            )
            return response
        batch = factors[page * 12 : (page + 1) * 12]
        manifests = {
            v["id"]: tiles.manifest(db, v["current_release"])
            for v in batch + ([price] if price else [])
        }
    slots = np.array([mapping[k] for k in members])
    index = members.index(symbol) if symbol in members else None
    prices = (
        panel(root, price["id"], manifests[price["id"]], days, slots) if price else None
    )
    if not price:
        response["message"] = "请在因子研究中注册并发布公式 adj_open，以计算历史超额。"
    elif index is None:
        response["message"] = "本股不在所选股票池内，仅展示全池评价。"
    for v in batch:
        x = panel(root, v["id"], manifests[v["id"]], days, slots)
        simple = formula(v) in (
            "ma(adj_close,5)",
            "ma(adj_close,20)",
            "ma(close,5)",
            "ma(close,20)",
        )
        valid = np.isfinite(x[-1])
        bucket = None
        row = {
            k: v[k] for k in ("key", "name", "formula", "revision", "current_release")
        }
        row.update(
            coverage=int(valid.sum()),
            history=[],
            value=None,
            percentile=None,
            bucket=None,
            test=None,
        )
        if index is not None:
            row["history"] = [
                float(z) if np.isfinite(z) else None for z in x[-60:, index]
            ]
            if valid[index]:
                current = x[-1, index]
                row["value"] = float(current)
                if not simple and valid.sum() >= 5:
                    values = x[-1, valid]
                    row["percentile"] = float(
                        ((values < current).sum() + 0.5 * (values == current).sum())
                        / len(values)
                    )
                    groups = grouping(values)
                    if len(np.unique(groups)) == 5:
                        bucket = int(groups[np.count_nonzero(valid[:index])])
                        row["bucket"] = bucket + 1
        row["description_only"] = simple
        if prices is not None and not simple:
            row["test"] = evaluate(x, prices, days, horizon, bucket)
        response["items"].append(row)
    return response
