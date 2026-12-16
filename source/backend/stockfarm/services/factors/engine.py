"""Plan date intervals, compute on aligned matrices and publish a complete manifest."""

import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter

import numpy as np
import zstandard as zstd

from stockfarm.storage.repositories import factors as registry
from stockfarm.storage.repositories import tiles
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import changes_since, cursor

from . import panel_cache
from .calculate import INVALID, OUTSIDE, REASONS, evaluate
from .errors import RetryableFactorError
from .formula import FIELDS, parse
from .identity import code_at, identity, listings
from .market import Market, checked_days

SHARD_MAX_MONTHS = 6


def split_month_shards(
    dirty_months: list[int], max_months: int = SHARD_MAX_MONTHS
) -> list[list[int]]:
    """Split sorted dirty months into contiguous chunks of at most `max_months`."""
    ordered = sorted(dirty_months)
    if not ordered:
        return []
    step = max(1, max_months)
    return [ordered[i : i + step] for i in range(0, len(ordered), step)]


def cursor_matches(root, state) -> bool:
    with store(root) as market:
        market.execute("BEGIN")
        return state == cursor(market)


def preview(root, formula, symbol=None, start=None, end=None, day=None, key=None):
    with store(root) as market, registry.catalog(root) as db:
        market.execute("PRAGMA cache_size=-131072")
        market.execute("PRAGMA mmap_size=268435456")
        market.execute("BEGIN")
        days = checked_days(market)
        info = registry.describe(db, formula, key)
        if info["history"] > 500:
            raise ValueError("试算最多回看 500 个交易日")
        hi = bisect_right(days, day or end or days[-1])
        lo = (
            bisect_left(days, day or start)
            if day or start
            else max(0, hi - (60 if symbol else 1))
        )
        if not 0 < hi - lo <= (60 if symbol else 1):
            raise ValueError("请选择有效交易日，单股最多试算 60 日，截面仅限一天")
        sample = days[max(0, lo - info["history"]) : hi]
        plans = {}
        fields = set()

        def visit(v, expr, bindings):
            tree = parse(expr, bindings)
            fields.update(tree.names.intersection(FIELDS))
            for dep in bindings.values():
                if dep not in plans:
                    item = registry.one(
                        db, "SELECT formula FROM factor_versions WHERE id=?", (dep,)
                    )
                    visit(dep, item["formula"], registry.dependencies(db, dep))
            plans[v] = (tree, bindings)

        visit(None, formula, info["bindings"])
        state = cursor(market)
        use_cache = False
        slots_map = None
        if info["cross"] or not symbol:
            slots_map = dict(
                db.execute("SELECT security_id,slot_id FROM security_slots")
            )
            active_sec = {s.security for s in listings(market)}
            if slots_map and active_sec.issubset(slots_map):
                with panel_cache.preview_reader(
                    root, state, days, max(slots_map.values()) + 1, fields
                ) as cached:
                    if cached is not None:
                        inputs, mask = cached.read(sample)
                        selected = slots_map
                        use_cache = True
        if not use_cache:
            source = Market(market, days, fields, None if info["cross"] else symbol)
            inputs, mask = source.read(sample)
            selected = source.slots
        results = {}
        keep_start = len(sample) - (hi - lo)
        for v, (tree, bindings) in plans.items():
            results[v] = evaluate(
                tree,
                inputs | {k: results[d] for k, d in bindings.items()},
                mask,
                start=keep_start if v is None else 0,
            )
        values, why = results[None]
        if symbol:
            if identity(symbol) not in selected:
                raise ValueError("证券不存在")
            selected = {identity(symbol): selected[identity(symbol)]}
        items = []
        stats = []
        all_stats = tiles.summary(
            sample[keep_start:],
            values[keep_start:],
            why[keep_start:],
            mask[keep_start:],
        )["coverage"]
        for offset, i in enumerate(range(keep_start, len(sample))):
            matched = False
            for security, j in selected.items():
                if why[i, j] == OUTSIDE:
                    continue
                items.append(point(security, sample[i], values[i, j], why[i, j]))
                matched = True
            if not symbol or matched:
                stats.append(all_stats[offset])
        return dict(
            items=items,
            coverage=stats,
            read_start=sample[0],
            input_cursor=state,
            **info,
        )


def point(security, day, value, why):
    return {
        "day": day,
        "symbol": code_at(security, day),
        "security_id": security,
        "value": None if why else float(value),
        "reason": REASONS[why] if why else None,
    }


def debug_operator(
    root: Path,
    symbol: str,
    *,
    operator: str | None = None,
    source: str | None = None,
    fields: list[str] | None = None,
    window: int = 20,
    limit_days: int = 0,
) -> dict[str, object]:
    """Compile and benchmark a system or unsaved custom operator on one stock's history."""
    from . import operators
    from .formula import FormulaError

    if not 1 <= window <= 1250:
        raise FormulaError("窗口必须为 1 到 1250 的整数")
    t_compile = perf_counter()
    if operator:
        op_key = operator.strip().lower()
        if op_key not in operators.SYSTEM:
            raise FormulaError("未知系统算子")
        params = operators.signature(op_key)
        series_params = [p for p in params if p != "n"]
        chosen = _resolve_debug_fields(fields, len(series_params))
        args = [*chosen, *([str(window)] if "n" in params else [])]
        call_expr = f"{op_key.upper()}({', '.join(args)})"
        expanded = call_expr
        name = op_key.upper()
    elif source:
        op_key, rule = operators.define(source)
        params = rule["params"]
        series_params = [p for p in params if p != "n"]
        chosen = _resolve_debug_fields(fields, len(series_params))
        args = [*chosen, *([str(window)] if "n" in params else [])]
        call_expr = f"{op_key}({', '.join(args)})"
        expanded = operators.expand(call_expr, {op_key: rule})
        name = op_key.upper()
    else:
        raise FormulaError("请提供系统算子名称或自定义算子源码")

    tree = parse(expanded)
    compile_ms = round((perf_counter() - t_compile) * 1000.0, 2)
    needed_fields = tree.names.intersection(FIELDS)
    sec_id = identity(symbol)

    t_read = perf_counter()
    cache_hit = False
    capped = False
    with store(root) as market, registry.catalog(root) as db:
        market.execute("PRAGMA cache_size=-131072")
        market.execute("BEGIN")
        days = checked_days(market)
        stock_items = listings(market, symbol)
        if not stock_items:
            raise ValueError("证券不存在")
        first_listed = min(item.first for item in stock_items)
        stop_listed = max(item.stop for item in stock_items)
        stock_days = [d for d in days if first_listed <= d < stop_listed]
        if not stock_days:
            raise ValueError("该证券在已就绪交易日内无上市记录")

        if tree.cross:
            eff_limit = min(limit_days, 250) if limit_days > 0 else 250
            if len(stock_days) > eff_limit:
                target_days = stock_days[-eff_limit:]
                capped = limit_days == 0 or limit_days > 250
            else:
                target_days = stock_days
        elif limit_days > 0 and len(stock_days) > limit_days:
            target_days = stock_days[-limit_days:]
        else:
            target_days = stock_days

        start_pos = bisect_left(days, target_days[0])
        end_pos = bisect_right(days, target_days[-1])
        prefix_start = max(0, start_pos - tree.history)
        sample = days[prefix_start:end_pos]
        keep_start = start_pos - prefix_start
        output_days = sample[keep_start:]

        state = cursor(market)
        if tree.cross:
            slots_map = dict(
                db.execute("SELECT security_id,slot_id FROM security_slots")
            )
            active_sec = {s.security for s in listings(market)}
            if slots_map and active_sec.issubset(slots_map):
                with panel_cache.preview_reader(
                    root, state, days, max(slots_map.values()) + 1, needed_fields
                ) as cached:
                    if cached is not None:
                        inputs, mask = cached.read(sample)
                        selected = slots_map
                        cache_hit = True
            if not cache_hit:
                reader = Market(market, days, needed_fields, None)
                inputs, mask = reader.read(sample)
                selected = reader.slots
        else:
            reader = Market(market, days, needed_fields, symbol)
            inputs, mask = reader.read(sample)
            selected = reader.slots
    read_ms = round((perf_counter() - t_read) * 1000.0, 2)

    if sec_id not in selected:
        raise ValueError("证券不存在")
    col_idx = selected[sec_id]

    t_eval0 = perf_counter()
    values, why = evaluate(tree, inputs, mask, start=keep_start, trim=True)
    first_eval_s = perf_counter() - t_eval0
    total_eval_s = first_eval_s
    iterations = 1
    if first_eval_s < 0.08:
        deadline = perf_counter() + 0.16
        while iterations < 40 and perf_counter() < deadline:
            t_loop = perf_counter()
            evaluate(tree, inputs, mask, start=keep_start, trim=True)
            total_eval_s += perf_counter() - t_loop
            iterations += 1
    avg_eval_s = total_eval_s / iterations
    safe_eval_s = max(avg_eval_s, 1e-6)
    eval_rows = len(output_days)
    eval_cols = int(mask.shape[1])
    eval_cells = eval_rows * eval_cols

    stock_val = values[:, col_idx]
    stock_why = why[:, col_idx]
    stock_mask = mask[keep_start:, col_idx]
    listed_idx = np.flatnonzero(stock_mask != OUTSIDE)
    listed_count = len(listed_idx)
    valid_mask = (stock_mask != OUTSIDE) & (stock_why == 0)
    valid_vals = stock_val[valid_mask]
    valid_count = len(valid_vals)
    reason_counts: dict[str, int] = {}
    if listed_count:
        counts = np.bincount(stock_why[listed_idx], minlength=len(REASONS))
        for code in range(1, len(REASONS)):
            if counts[code]:
                reason_counts[REASONS[code]] = int(counts[code])

    summary_stats = (
        {
            "min": float(np.min(valid_vals)),
            "median": float(np.median(valid_vals)),
            "mean": float(np.mean(valid_vals)),
            "std": float(np.std(valid_vals)),
            "max": float(np.max(valid_vals)),
        }
        if valid_count
        else None
    )

    recent_items = []
    for i in reversed(listed_idx[-20:]):
        w = int(stock_why[i])
        recent_items.append(
            {
                "day": output_days[int(i)],
                "value": None if w else float(stock_val[i]),
                "reason": REASONS[w] if w else None,
            }
        )

    return {
        "operator": name,
        "params": params,
        "call": call_expr,
        "expanded": expanded,
        "symbol": code_at(sec_id, output_days[-1]),
        "security_id": sec_id,
        "cross": tree.cross,
        "capped": capped,
        "cache_hit": cache_hit,
        "history": tree.history,
        "first_date": output_days[int(listed_idx[0])] if listed_count else None,
        "last_date": output_days[int(listed_idx[-1])] if listed_count else None,
        "total_days": listed_count,
        "valid_days": valid_count,
        "eval_stocks": eval_cols,
        "eval_cells": eval_cells,
        "compile_ms": compile_ms,
        "read_ms": read_ms,
        "eval_ms": round(avg_eval_s * 1000.0, 3),
        "iterations": iterations,
        "days_per_sec": round(eval_rows / safe_eval_s, 1),
        "kcells_per_sec": round(eval_cells / safe_eval_s / 1000.0, 2),
        "stats": summary_stats,
        "reasons": reason_counts,
        "items": recent_items,
    }


def _resolve_debug_fields(fields: list[str] | None, count: int) -> list[str]:
    from .formula import FormulaError

    defaults = ["adj_close", "volume"]
    chosen = list(fields[:count]) if fields else []
    while len(chosen) < count:
        chosen.append(defaults[len(chosen)])
    for field in chosen:
        if field not in FIELDS:
            raise FormulaError(f"未知行情字段 {field}")
    return chosen


def months(days):
    result = defaultdict(list)
    for d in days:
        result[d // 100].append(d)
    return result


def affected(days, prior, changes, history, adjusted, uses_qlib=True):
    groups = months(days)
    if changes is None:
        return set(groups)
    dirty = {
        m
        for m, dates in groups.items()
        if m not in prior or prior[m][1]["days"] != dates
    }
    for kind, a, b in changes:
        if kind == "qlib" and not uses_qlib:
            continue
        left = bisect_left(days, a)
        right = bisect_right(days, b) + history
        if adjusted and kind in ("daily", "status", "prices"):
            right = len(days)
        dirty.update(d // 100 for d in days[left:right])
    return dirty


def extend(tail, inputs, mask, history):
    if not tail or not history:
        return inputs, mask
    previous, prior = tail

    def join(x, y):
        return np.concatenate([x[-history:], y], axis=0)

    return {
        k: (join(previous[k][0], v), join(previous[k][1], w))
        for k, (v, w) in inputs.items()
    }, join(prior, mask)


def load_upstream(db, manifest, dates, columns):
    x = np.full((len(dates), columns), np.nan)
    w = np.full(x.shape, OUTSIDE, dtype=np.uint8)
    i = 0
    for month, subset in months(dates).items():
        block, stats = manifest[month]
        data, why = tiles.read(db, block, stats)
        offset = bisect_left(stats["days"], subset[0])
        if stats["days"][offset : offset + len(subset)] != subset:
            raise ValueError("上游日期未对齐")
        width = data.shape[1]
        x[i : i + len(subset), :width] = data[offset : offset + len(subset)]
        w[i : i + len(subset), :width] = why[offset : offset + len(subset)]
        i += len(subset)
    return x, w


class BatchPanel:
    """Bounded to one date range and one market snapshot in a serial worker."""

    def __init__(self):
        self.key = None
        self.inputs = {}
        self.mask = None
        self.memo = {}

    def read(self, root, market, days, chunk, state, mapping, fields):
        key = (state, days[0], chunk, mapping)
        if key != self.key:
            self.inputs = {}
            self.mask = None
            self.key = key
            self.memo.clear()
        missing = set(fields) - self.inputs.keys()
        if missing or self.mask is None:
            width = max(mapping.values()) + 1
            loaded = None
            with panel_cache.preview_reader(
                root, state, days, width, missing
            ) as cached:
                if cached is not None:
                    loaded = cached.read(chunk)
            if loaded is None:
                reader = Market(market, days, missing, slots=mapping)
                loaded = reader.read(chunk)
            new_inputs, mask = loaded
            self.inputs.update(new_inputs)
            if self.mask is None:
                self.mask = mask
        # Each job adds its own version-pinned upstream fields.
        return self.inputs.copy(), self.mask


def warm_cache(root, names, full_jobs=(), *, progress=None, cancelled=None):
    """Synchronize _market.db once before fanning out multiple read-only workers."""
    with store(root) as market:
        market.execute("PRAGMA cache_size=-131072")
        market.execute("PRAGMA mmap_size=268435456")
        market.execute("BEGIN")
        days = checked_days(market)
        state = cursor(market)
        with registry.catalog(root, True) as db:
            mapping = registry.slots(db, {s.security for s in listings(market)})
        panel_cache.sync(
            root,
            market,
            days,
            state,
            mapping,
            names,
            force=bool(full_jobs),
            refresh_ids=full_jobs,
            progress=progress,
            cancelled=cancelled,
        )
        return state


def compute(root, job_id, progress=lambda *_: None, batch=None, *, on_event=None):
    def emit(step, message, *, transfer=None, complete=False, force=False):
        if on_event is not None:
            on_event(
                step,
                message,
                transfer=transfer,
                complete=complete,
                force=force,
            )

    emit(0, "校验行情快照与依赖", force=True)
    with store(root) as market, ExitStack() as connections:
        market.execute("PRAGMA cache_size=-131072")
        market.execute("PRAGMA mmap_size=268435456")
        market.execute("BEGIN")
        days = checked_days(market)
        state = cursor(market)
        sources = {}
        upstream = {}
        with registry.catalog(root, True) as db:
            job = registry.job_info(db, job_id)
            version = job["version_id"]
            info = registry.one(
                db, "SELECT * FROM factor_versions WHERE id=?", (version,)
            )
            mapping = registry.slots(db, {s.security for s in listings(market)})
            bindings = registry.dependencies(db, version)
            tree = parse(info["formula"], bindings)
            full = registry.describe(db, info["formula"], info["key"], bindings)
            for key, dep in bindings.items():
                release = registry.one(
                    db,
                    """SELECT r.* FROM factor_versions v JOIN factor_releases r
                    ON v.current_release=r.id WHERE v.id=?""",
                    (dep,),
                )
                if json.loads(release["cursor"]) != state:
                    raise RetryableFactorError("UPSTREAM_PENDING", "等待上游更新")
                upstream[dep] = release["id"]
                sources[key] = (
                    connections.enter_context(tiles.blocks(root, dep)),
                    tiles.manifest(db, release["id"]),
                )
            old = info["current_release"]
            prior = tiles.manifest(db, old)
            changes = None
            if old and job["mode"] != "full":
                prev = registry.one(
                    db, "SELECT * FROM factor_releases WHERE id=?", (old,)
                )
                changes = changes_since(market, json.loads(prev["cursor"]))
                if (
                    prev["first_date"] != days[0]
                    or not tiles.path(root, version).exists()
                ):
                    changes = None
                prev_upstream = json.loads(prev["upstream"])
                if changes is not None and prev_upstream != upstream:
                    if set(prev_upstream) != set(upstream):
                        changes = None
                    else:
                        new_manifests = {
                            dep: sources[key][1] for key, dep in bindings.items()
                        }
                        for dep, new_rel in upstream.items():
                            old_rel = prev_upstream[dep]
                            if old_rel == new_rel:
                                continue
                            old_manifest = tiles.manifest(db, old_rel)
                            if not old_manifest:
                                changes = None
                                break
                            new_manifest = new_manifests[dep]
                            for m in old_manifest.keys() | new_manifest.keys():
                                if (
                                    old_manifest.get(m, (None,))[0]
                                    != new_manifest.get(m, (None,))[0]
                                ):
                                    span = (new_manifest.get(m) or old_manifest[m])[1][
                                        "days"
                                    ]
                                    changes.append(("upstream", span[0], span[-1]))
        fields = tree.names.intersection(FIELDS)
        if (
            changes
            and state[0][0].startswith("qlib:")
            and any(c[0] == "qlib" and c[1] <= days[0] for c in changes)
        ):
            changes = None
        dirty = affected(
            days,
            prior,
            changes,
            full["history"],
            bool(bindings) or any(f.startswith("adj_") for f in fields),
            full["qlib"],
        )
        share = (
            batch is not None
            and len(dirty) == 1
            and changes is not None
            and tree.history <= 125
        )
        groups = months(days)
        manifest = {k: v for k, v in prior.items() if k in groups and k not in dirty}
        count = 0
        tail = None
        previous = None
        cached_reader = None
        if dirty and not share:
            cache_cb = None
            if on_event is not None:

                def cache_cb(done, cache_total, month, phase):
                    message = (
                        f"同步行情缓存 · 共 {cache_total} 个月"
                        if month is None
                        else f"同步行情缓存 {month} · {done}/{cache_total} 个月"
                    )
                    transfer = {
                        "rows": done,
                        "total": cache_total,
                        "unit": "month",
                        "phase": phase,
                    }
                    if month is not None:
                        transfer["cursor"] = str(month)
                    emit(
                        0,
                        message,
                        transfer=transfer,
                        complete=done >= cache_total > 0,
                        force=done in (0, 1, cache_total),
                    )

            cached_reader = connections.enter_context(
                panel_cache.synced_reader(
                    root,
                    market,
                    days,
                    state,
                    mapping,
                    fields,
                    force=bool(old and job["mode"] == "full"),
                    refresh_id=job_id,
                    progress=cache_cb,
                )
            )
        total = len(dirty)
        if total:
            emit(
                1,
                f"开始计算 · 共 {total} 个月",
                transfer={
                    "rows": 0,
                    "total": total,
                    "unit": "month",
                    "phase": "compute",
                },
                force=True,
            )
        else:
            emit(
                1,
                "复用历史结果，准备发布",
                transfer={
                    "rows": 0,
                    "total": 0,
                    "unit": "month",
                    "phase": "compute",
                },
                force=True,
            )
        with tiles.blocks(root, version, True) as out, out:
            compressor = zstd.ZstdCompressor(level=1, threads=0)
            for month, dates in groups.items():
                if month not in dirty:
                    previous = None
                    continue
                emit(
                    1,
                    f"{month} · 读取行情与上游 ({count}/{total} 个月)",
                    transfer={
                        "rows": count,
                        "total": total,
                        "unit": "month",
                        "cursor": str(month),
                        "phase": "read",
                    },
                )
                chunk = dates
                if previous is None:
                    first = bisect_left(days, dates[0])
                    history = tree.history
                    if share:
                        history = next(t for t in (20, 60, 125) if t >= history)
                    chunk = days[max(0, first - history) : first] + dates
                    tail = None
                if share:
                    inputs, mask = batch.read(
                        root, market, days, chunk, state, mapping, fields
                    )
                else:
                    inputs, mask = cached_reader.read(chunk)
                for key, (conn, parts) in sources.items():
                    inputs[key] = load_upstream(conn, parts, chunk, mask.shape[1])
                tail = extend(tail, inputs, mask, tree.history)
                memo = batch.memo if share and not bindings else None
                eval_cb = None
                if on_event is not None:

                    def eval_cb(label, step_done, step_total, *, _m=month, _c=count):
                        emit(
                            1,
                            f"{_m} · 计算 {label} ({step_done}/{step_total} 日) · {_c}/{total} 个月",
                            transfer={
                                "rows": _c,
                                "total": total,
                                "unit": "month",
                                "cursor": str(_m),
                                "phase": "compute",
                            },
                        )

                eval_start = len(tail[1]) - len(dates)
                values, why = evaluate(
                    tree, *tail, memo=memo, progress=eval_cb, start=eval_start
                )
                values, why = values[-len(dates) :], why[-len(dates) :]
                emit(
                    1,
                    f"{month} · 写入并校验分块 ({count}/{total} 个月)",
                    transfer={
                        "rows": count,
                        "total": total,
                        "unit": "month",
                        "cursor": str(month),
                        "phase": "write",
                    },
                )
                stats = tiles.summary(dates, values, why, mask[-len(dates) :])
                block = registry.uid()
                tiles.save(
                    out, block, stats, values, why, compressor=compressor, commit=False
                )
                tiles.verify(out, block, stats)
                manifest[month] = (block, stats)
                previous = month
                count += 1
                progress(count, total, month)
                emit(
                    1,
                    f"{month} · 已完成 {count}/{total} 个月",
                    transfer={
                        "rows": count,
                        "total": total,
                        "unit": "month",
                        "cursor": str(month),
                        "phase": "done",
                    },
                    complete=count == total,
                    force=count in (1, total),
                )
        coverage = [s for _, stats in manifest.values() for s in stats["coverage"]]
        if not any(s["valid"] for s in coverage) and any(
            s["reasons"][INVALID] for s in coverage
        ):
            raise ValueError("结果全部为空，存在算术异常")
        return job, state, upstream, manifest, days[0], days[-1]


def plan_job(root, job_id):
    """Plan dirty months and reusable blocks for sharded multi-worker execution."""
    with store(root) as market:
        market.execute("PRAGMA cache_size=-131072")
        market.execute("PRAGMA mmap_size=268435456")
        market.execute("BEGIN")
        days = checked_days(market)
        state = cursor(market)
        upstream = {}
        new_manifests = {}
        with registry.catalog(root, True) as db:
            job = registry.job_info(db, job_id)
            version = job["version_id"]
            info = registry.one(
                db, "SELECT * FROM factor_versions WHERE id=?", (version,)
            )
            registry.slots(db, {s.security for s in listings(market)})
            bindings = registry.dependencies(db, version)
            tree = parse(info["formula"], bindings)
            full = registry.describe(db, info["formula"], info["key"], bindings)
            for dep in bindings.values():
                release = registry.one(
                    db,
                    """SELECT r.* FROM factor_versions v JOIN factor_releases r
                    ON v.current_release=r.id WHERE v.id=?""",
                    (dep,),
                )
                if json.loads(release["cursor"]) != state:
                    raise RetryableFactorError("UPSTREAM_PENDING", "等待上游更新")
                upstream[dep] = release["id"]
                new_manifests[dep] = tiles.manifest(db, release["id"])
            old = info["current_release"]
            prior = tiles.manifest(db, old)
            changes = None
            if old and job["mode"] != "full":
                prev = registry.one(
                    db, "SELECT * FROM factor_releases WHERE id=?", (old,)
                )
                changes = changes_since(market, json.loads(prev["cursor"]))
                if (
                    prev["first_date"] != days[0]
                    or not tiles.path(root, version).exists()
                ):
                    changes = None
                prev_upstream = json.loads(prev["upstream"])
                if changes is not None and prev_upstream != upstream:
                    if set(prev_upstream) != set(upstream):
                        changes = None
                    else:
                        for dep, new_rel in upstream.items():
                            old_rel = prev_upstream[dep]
                            if old_rel == new_rel:
                                continue
                            old_manifest = tiles.manifest(db, old_rel)
                            if not old_manifest:
                                changes = None
                                break
                            new_manifest = new_manifests[dep]
                            for m in old_manifest.keys() | new_manifest.keys():
                                if (
                                    old_manifest.get(m, (None,))[0]
                                    != new_manifest.get(m, (None,))[0]
                                ):
                                    span = (new_manifest.get(m) or old_manifest[m])[1][
                                        "days"
                                    ]
                                    changes.append(("upstream", span[0], span[-1]))
        fields = tree.names.intersection(FIELDS)
        if (
            changes
            and state[0][0].startswith("qlib:")
            and any(c[0] == "qlib" and c[1] <= days[0] for c in changes)
        ):
            changes = None
        dirty = affected(
            days,
            prior,
            changes,
            full["history"],
            bool(bindings) or any(f.startswith("adj_") for f in fields),
            full["qlib"],
        )
        groups = months(days)
        kept = {k: v for k, v in prior.items() if k in groups and k not in dirty}
        return {
            "job": job,
            "version_id": version,
            "formula": info["formula"],
            "bindings": bindings,
            "state": state,
            "upstream": upstream,
            "dirty_months": sorted(dirty),
            "fields": sorted(fields),
            "force_cache": bool(old and job["mode"] == "full"),
            "start": days[0],
            "end": days[-1],
            "kept_manifest": kept,
        }


class SlidingPanel:
    """Reusable sliding-window matrix buffer avoiding per-month np.concatenate."""

    def __init__(self, history: int):
        self.history = history
        self._cap = 0
        self._width = 0
        self._len = 0
        self._mask: np.ndarray | None = None
        self._inputs: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    def reset(self) -> None:
        self._len = 0

    def _ensure(self, rows: int, width: int, keys) -> None:
        if (
            self._mask is not None
            and rows <= self._cap
            and width == self._width
            and set(keys).issubset(self._inputs)
        ):
            return
        prev_width = self._width
        keep = min(self._len, self.history) if width == prev_width else 0
        new_cap = max(rows, self.history + 32, self._cap if width == prev_width else 0)
        new_mask = np.empty((new_cap, width), dtype=np.uint8)
        new_inputs: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        if self._mask is not None and keep:
            new_mask[:keep] = self._mask[self._len - keep : self._len]
        for k in keys:
            v = np.empty((new_cap, width), dtype=np.float64)
            w = np.empty((new_cap, width), dtype=np.uint8)
            if k in self._inputs and keep:
                pv, pw = self._inputs[k]
                v[:keep] = pv[self._len - keep : self._len]
                w[:keep] = pw[self._len - keep : self._len]
            new_inputs[k] = (v, w)
        self._cap = new_cap
        self._width = width
        self._mask = new_mask
        self._inputs = new_inputs
        self._len = keep

    def push(
        self,
        inputs: dict[str, tuple[np.ndarray, np.ndarray]],
        mask: np.ndarray,
        *,
        continuous: bool,
    ) -> tuple[dict[str, tuple[np.ndarray, np.ndarray]], np.ndarray]:
        n, width = mask.shape
        if self.history <= 0:
            return inputs, mask
        if not continuous or self._len == 0 or width != self._width:
            self._len = 0
            self._ensure(n, width, inputs.keys())
            assert self._mask is not None
            self._mask[:n] = mask
            views = {}
            for k, (v, w) in inputs.items():
                bv, bw = self._inputs[k]
                bv[:n] = v
                bw[:n] = w
                views[k] = (bv[:n], bw[:n])
            self._len = n
            return views, self._mask[:n]

        keep = min(self._len, self.history)
        total = keep + n
        self._ensure(total, width, inputs.keys())
        assert self._mask is not None
        src_start = self._len - keep
        if src_start > 0 and keep > 0:
            self._mask[:keep] = self._mask[src_start : self._len]
        self._mask[keep:total] = mask
        views = {}
        for k, (v, w) in inputs.items():
            bv, bw = self._inputs[k]
            if src_start > 0 and keep > 0:
                bv[:keep] = bv[src_start : self._len]
                bw[:keep] = bw[src_start : self._len]
            bv[keep:total] = v
            bw[keep:total] = w
            views[k] = (bv[:total], bw[:total])
        self._len = total
        return views, self._mask[:total]


class ShardSession:
    """Reusable read-only market/cache/upstream handles for one sharded job in a worker."""

    def __init__(self, root: Path, spec: dict[str, object], shard_path: Path):
        self.root = root
        self.formula = str(spec["formula"])
        self.bindings = dict(spec["bindings"])
        self.state = spec["state"]
        self.upstream = dict(spec["upstream"])
        self.tree = parse(self.formula, self.bindings)
        self.fields = self.tree.names.intersection(FIELDS)
        self._stack = ExitStack()
        self.cached_reader = None
        self.direct_reader = None
        self.sources = {}
        self.out = None
        self.compressor = zstd.ZstdCompressor(level=1, threads=0)
        self._panel = SlidingPanel(self.tree.history)
        try:
            with store(root) as market:
                market.execute("BEGIN")
                if self.state != cursor(market):
                    raise RetryableFactorError("STALE_INPUT", "行情已变化，等待重算")
                self.days = checked_days(market)
            self.groups = months(self.days)
            all_months = list(self.groups.keys())
            self.month_pos = {m: idx for idx, m in enumerate(all_months)}

            with registry.catalog(root) as db:
                mapping = dict(
                    db.execute("SELECT security_id,slot_id FROM security_slots")
                )
                for key, dep in self.bindings.items():
                    rel_id = self.upstream[dep]
                    self.sources[key] = (
                        self._stack.enter_context(tiles.blocks(root, dep)),
                        tiles.manifest(db, rel_id),
                    )
            if mapping:
                candidate = self._stack.enter_context(
                    panel_cache.preview_reader(
                        root,
                        self.state,
                        self.days,
                        max(mapping.values()) + 1,
                        self.fields,
                    )
                )
                if candidate is not None:
                    self.cached_reader = candidate
            if self.cached_reader is None:
                market = self._stack.enter_context(store(root))
                market.execute("PRAGMA cache_size=-131072")
                market.execute("BEGIN")
                if self.state != cursor(market):
                    raise RetryableFactorError("STALE_INPUT", "行情已变化，等待重算")
                self.direct_reader = Market(
                    market, self.days, self.fields, slots=mapping or None
                )
            self.out = self._stack.enter_context(
                tiles.blocks_at(shard_path, True, ephemeral=True)
            )
            self._stack.enter_context(self.out)
        except BaseException:
            self._stack.close()
            raise

    def run_shard(
        self,
        target_months: list[int],
        *,
        on_month=None,
        on_eval=None,
    ) -> dict[int, tuple[str, dict]]:
        shard_manifest: dict[int, tuple[str, dict]] = {}
        if not target_months:
            return shard_manifest
        batch_direct = (
            self.cached_reader is None
            and len(target_months) > 1
            and all(
                self.month_pos[target_months[i]]
                == self.month_pos[target_months[i - 1]] + 1
                for i in range(1, len(target_months))
            )
        )
        shard_inputs = None
        shard_mask = None
        offset = 0
        if batch_direct:
            first_dates = self.groups[target_months[0]]
            first = bisect_left(self.days, first_dates[0])
            prefix = self.days[max(0, first - self.tree.history) : first]
            shard_days = list(prefix)
            for m in target_months:
                shard_days.extend(self.groups[m])
            shard_inputs, shard_mask = self.direct_reader.read(shard_days)
            for key, (conn, parts) in self.sources.items():
                shard_inputs[key] = load_upstream(
                    conn, parts, shard_days, shard_mask.shape[1]
                )
            offset = len(prefix)
        else:
            self._panel.reset()
        previous_idx: int | None = None
        for month in target_months:
            dates = self.groups[month]
            pos = self.month_pos[month]
            if batch_direct:
                assert shard_inputs is not None and shard_mask is not None
                hi = offset + len(dates)
                lo = max(0, offset - self.tree.history)
                tail_inputs = {
                    k: (v[lo:hi], w[lo:hi]) for k, (v, w) in shard_inputs.items()
                }
                tail_mask = shard_mask[lo:hi]
                offset = hi
            else:
                continuous = previous_idx is not None and pos == previous_idx + 1
                chunk = dates
                if not continuous:
                    first = bisect_left(self.days, dates[0])
                    chunk = self.days[max(0, first - self.tree.history) : first] + dates
                if self.cached_reader is not None:
                    inputs, mask = self.cached_reader.read(chunk)
                else:
                    inputs, mask = self.direct_reader.read(chunk)
                for key, (conn, parts) in self.sources.items():
                    inputs[key] = load_upstream(conn, parts, chunk, mask.shape[1])
                tail_inputs, tail_mask = self._panel.push(
                    inputs, mask, continuous=continuous
                )
            eval_start = len(tail_mask) - len(dates)
            eval_cb = (
                (lambda label, sd, st, _m=month: on_eval(_m, label, sd, st))
                if on_eval is not None
                else None
            )
            values, why = evaluate(
                self.tree,
                tail_inputs,
                tail_mask,
                start=eval_start,
                trim=True,
                progress=eval_cb,
            )
            stats = tiles.summary(dates, values, why, tail_mask[-len(dates) :])
            block = registry.uid()
            tiles.save(
                self.out,
                block,
                stats,
                values,
                why,
                compressor=self.compressor,
                commit=False,
            )
            tiles.verify(self.out, block, stats)
            shard_manifest[month] = (block, stats)
            previous_idx = pos
            if on_month is not None:
                on_month(month)
        return shard_manifest

    def close(self) -> None:
        self._stack.close()


def compute_shard(
    root: Path,
    spec: dict[str, object],
    shard_path: Path,
    *,
    on_month=None,
    on_eval=None,
) -> dict[int, tuple[str, dict]]:
    """Compute one month-range shard inside a resident worker into `shard_path`."""
    session = ShardSession(root, spec, shard_path)
    try:
        return session.run_shard(
            [int(m) for m in spec["months"]], on_month=on_month, on_eval=on_eval
        )
    finally:
        session.close()


def finalize_sharded_job(
    root: Path,
    plan: dict[str, object],
    shard_paths: list[Path],
    shard_manifest: dict[int, tuple[str, dict]],
):
    """Merge temporary shard tile DBs into the version DB and return a publish plan."""
    manifest = dict(plan["kept_manifest"])
    manifest.update(shard_manifest)
    coverage = [s for _, stats in manifest.values() for s in stats["coverage"]]
    if not any(s["valid"] for s in coverage) and any(
        s["reasons"][INVALID] for s in coverage
    ):
        raise ValueError("结果全部为空，存在算术异常")
    tiles.merge_shards(root, str(plan["version_id"]), shard_paths)
    return (
        plan["job"],
        plan["state"],
        plan["upstream"],
        manifest,
        plan["start"],
        plan["end"],
    )


def publish(root, plan):
    job, state, upstream, manifest, start, end = plan
    version = job["version_id"]
    release = registry.uid()
    # Hold both input write reservations only during the final check and pointer swap.
    with store(root) as market, market:
        market.execute("BEGIN IMMEDIATE")
        if state != cursor(market):
            raise RetryableFactorError("STALE_INPUT", "行情已变化，等待重算")
        with registry.catalog(root, True) as db:
            active = registry.job_info(db, job["job_id"])
            if active["run_id"] != job["run_id"] or active["state"] not in (
                "running",
                "committing",
            ):
                raise ValueError("任务已失效")
            for dep, previous in upstream.items():
                if (
                    registry.one(
                        db,
                        "SELECT current_release FROM factor_versions WHERE id=?",
                        (dep,),
                    )["current_release"]
                    != previous
                ):
                    raise RetryableFactorError("UPSTREAM_PENDING", "上游已变化")
            db.execute(
                "INSERT INTO factor_releases VALUES(?,?,?,?,?,?,?,?)",
                (
                    release,
                    version,
                    json.dumps(state),
                    json.dumps(upstream),
                    start,
                    end,
                    job["run_id"],
                    registry.now(),
                ),
            )
            db.executemany(
                "INSERT OR IGNORE INTO coverage_months VALUES(?,?)",
                ((block, json.dumps(stats)) for block, stats in manifest.values()),
            )
            db.executemany(
                "INSERT INTO release_months VALUES(?,?,?)",
                ((release, m, b) for m, (b, _) in manifest.items()),
            )
            db.execute(
                "UPDATE factor_versions SET current_release=? WHERE id=?",
                (release, version),
            )
            db.execute(
                """UPDATE factors SET default_version_id=? WHERE key=? AND (default_version_id IS NULL OR
                (SELECT revision FROM factor_versions WHERE id=default_version_id) <= (SELECT revision FROM factor_versions WHERE id=?))""",
                (version, job["key"], version),
            )
            db.execute(
                "UPDATE factor_jobs SET state='succeeded',error=NULL WHERE id=?",
                (job["job_id"],),
            )
    return release
