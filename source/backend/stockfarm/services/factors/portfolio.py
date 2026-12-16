"""Screen current cross-sectional exposures before combining stock signals."""

from itertools import combinations

import numpy as np

from stockfarm.storage.repositories import factors as registry

from .builtin import RANK

LIMIT = 0.5


def correlation(a, b):
    valid = np.isfinite(a) & np.isfinite(b)
    n = int(valid.sum())
    if n < 25:
        return None, n
    x, y = a[valid], b[valid]
    if np.ptp(x) == 0 or np.ptp(y) == 0:
        return None, n
    return float(np.corrcoef(RANK(x), RANK(y))[0, 1]), n


def load_pairs(db, pool, releases, digest=None, price_id=None):
    if digest is not None:
        rows = db.execute(
            """
            SELECT c.lhs,c.rhs,c.rho,c.samples,l.release_id,r.release_id
            FROM factor_correlations c
            JOIN diagnosis_results l ON l.pool=c.pool AND l.key=c.lhs
            JOIN diagnosis_results r ON r.pool=c.pool AND r.key=c.rhs
            WHERE c.pool=? AND l.members_hash=? AND r.members_hash=?
              AND l.price_id IS ? AND r.price_id IS ?""",
            (pool, digest, digest, price_id, price_id),
        )
        return {
            (a, b): (rho, n)
            for a, b, rho, n, lr, rr in rows
            if releases.get(a) == lr and releases.get(b) == rr
        }
    return {
        (a, b): (rho, n)
        for a, b, rho, n in db.execute(
            "SELECT lhs,rhs,rho,samples FROM factor_correlations WHERE pool=?", (pool,)
        )
        if a in releases and b in releases
    }


def update_pairs(root, pool, releases, digest, price_id):
    def check(db):
        current = {
            k: r
            for k, r in db.execute(
                "SELECT key,release_id FROM diagnosis_results WHERE pool=? AND members_hash=? AND price_id IS ?",
                (pool, digest, price_id),
            )
        }
        if not releases.items() <= current.items():
            raise ValueError("因子结果已变更，请刷新后重试")

    with registry.catalog(root) as db:
        check(db)
        existing = load_pairs(db, pool, releases, digest, price_id)
        pending = [p for p in combinations(sorted(releases), 2) if p not in existing]
        if not pending:
            return 0
        needed = {k for pair in pending for k in pair}
        slots = {}
        values = {k: [] for k in needed}
        for k in needed:
            for symbol, x in db.execute(
                "SELECT symbol,value FROM diagnosis_exposures WHERE pool=? AND key=?",
                (pool, k),
            ):
                values[k].append((slots.setdefault(symbol, len(slots)), x))
    matrix = {}
    for k, items in values.items():
        column = np.full(len(slots), np.nan)
        for i, x in items:
            column[i] = x
        matrix[k] = column
    rows = [(pool, a, b, *correlation(matrix[a], matrix[b])) for a, b in pending]
    with registry.catalog(root, True) as db:
        check(db)
        db.executemany(
            "INSERT OR IGNORE INTO factor_correlations VALUES(?,?,?,?,?)", rows
        )
    return len(rows)


def composite(rows, pairs):
    candidates = []
    for row in rows:
        test = row["test"]
        if not test or test.get("signal") not in ("偏多", "偏空"):
            continue
        weight = (test["score"] + 1) * sum(test["matches"]) / len(test["matches"])
        strength = weight * abs(test["excess"])
        candidates.append((strength, row["key"], weight, row))

    kept = []
    numerator = denominator = 0.0
    positive = 0
    for _, key, weight, row in sorted(candidates, key=lambda c: (-c[0], c[1])):
        for other in kept:
            rho, n = pairs[tuple(sorted((key, other["key"])))]
            if rho is None or abs(rho) >= LIMIT:
                row["excluded"] = {"by": other["name"], "rho": rho, "samples": n}
                break
        else:
            kept.append(row)
            row["included"] = True
            excess = row["test"]["excess"]
            positive += int(excess > 0)
            numerator += weight * excess
            denominator += weight
    return {
        "positive": positive,
        "negative": len(kept) - positive,
        "weighted_excess": numerator / denominator if denominator else None,
        "threshold": LIMIT,
        "excluded": len(candidates) - len(kept),
    }
