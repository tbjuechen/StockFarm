"""Persist tag-level evaluations independently of stock lookups."""

import json
from itertools import compress

import numpy as np

from stockfarm.storage.repositories import factors as registry
from stockfarm.storage.repositories import tiles

from .builtin import RANK as rank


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


HORIZONS = (1, 5, 10, 20, 60)


def save_result(root, pool, digest, members, v, price_id, x, prices, days):
    valid = np.isfinite(x[-1])
    values = x[-1, valid]
    percentiles = [None] * len(values)
    buckets = [None] * len(values)
    evaluations = {}
    if len(values) >= 5:
        percentiles = ((rank(values) * (len(values) - 1) + 0.5) / len(values)).tolist()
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

    prices = read(price) if price else None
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
