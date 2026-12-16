import sqlite3

import pytest
from test_factor_market import populate

from stockfarm.services.factors.engine import compute, preview, publish
from stockfarm.services.factors.results import collect, values
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store
from stockfarm.storage.repositories.changes import changed


def start(root, job):
    with reg.catalog(root, True) as db:
        db.execute(
            "UPDATE factor_jobs SET state='running',run_id=? WHERE id=?",
            (reg.uid(), job),
        )
    return compute(root, job)


def test_results_and_publication(tmp_path):
    populate(tmp_path)
    formula = "MA(close,2)"
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "avg", "均线", formula, {})
    plan = start(tmp_path, job["job_id"])
    version = job["version_id"]
    with pytest.raises(ValueError):
        values(tmp_path, "avg", version_id=version)
    first = publish(tmp_path, plan)
    symbol = "600000.SH"
    assert (
        values(tmp_path, "avg", symbol)["items"]
        == preview(tmp_path, formula, symbol)["items"]
    )
    with reg.catalog(tmp_path, True) as db:
        dep = reg.register(db, "score", "排名", "rank(avg)", {"avg": version})
    publish(tmp_path, start(tmp_path, dep["job_id"]))
    assert values(tmp_path, "score")["items"][0]["value"] == 0.5
    assert preview(tmp_path, "rank(avg)", symbol)["items"][-1]["value"] == 0.5
    with reg.catalog(tmp_path, True) as db:
        other = reg.enqueue(db, version, "full")
    stale = start(tmp_path, other)
    with store(tmp_path) as db, db:
        db.execute("UPDATE bars_1d SET close=110000 WHERE trade_date=20261211")
        changed(db, "prices", 20261211, 20261211)
    with pytest.raises(ValueError, match="行情已变化"):
        publish(tmp_path, stale)
    assert values(tmp_path, "avg")["release_id"] == first
    publish(tmp_path, start(tmp_path, other))
    assert values(tmp_path, "avg")["items"][0]["value"] == 10.5
    assert collect(tmp_path, True)["bytes"] > 0
    assert values(tmp_path, "avg", release_id=first)["items"][0]["value"] == 10


def test_code_change_and_new_listing(tmp_path):
    from benchmarks.pipeline import sample

    days = sample(tmp_path, 3, 570)
    switch = 20250217
    previous = days[days.index(switch) - 1]
    with store(tmp_path) as db, db:
        for i, code in enumerate(("300114", "302132"), 1):
            db.execute(
                "UPDATE meta.instruments SET exchange='SZ',symbol=?,code=? WHERE id=?",
                (code + ".SZ", code, i),
            )
        db.execute("UPDATE meta.instruments SET list_date=? WHERE id=3", (switch,))
        db.execute("UPDATE bars_1d SET high=300000, close=100000*instrument_id")
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "change", "收益", "RET(close,1)", {})
    publish(tmp_path, start(tmp_path, job["job_id"]))
    result = values(tmp_path, "change", day=switch)
    assert result["total"] == 2
    assert result["coverage"][0]["listed"] == 2
    assert result["items"][1]["reason"] == "窗口不足"
    assert result["items"][0]["value"] == 1.0
    for code in ("300114.SZ", "302132.SZ"):
        pair = values(tmp_path, "change", code, previous, switch)["items"]
        assert [item["symbol"] for item in pair] == ["300114.SZ", "302132.SZ"]
        assert pair[-1] == result["items"][0]
    assert (
        preview(tmp_path, "adj_close", "302132.SZ", day=switch)["items"][0]["reason"]
        == "复权未核对"
    )


def test_correction_and_append_match_full_and_scalar(tmp_path):
    from benchmarks.pipeline import add, sample

    days = sample(tmp_path, 6, 310)
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "score", "排名", "rank(ret(close,5))", {})
    initial = start(tmp_path, job["job_id"])
    publish(tmp_path, initial)
    correction = days[30]
    with store(tmp_path) as db, db:
        db.execute(
            "UPDATE bars_1d SET low=50000, close=50000 WHERE trade_date=? AND instrument_id=2",
            (correction,),
        )
        changed(db, "prices", correction, correction)
    add(tmp_path, days[-1:], 6)
    with reg.catalog(tmp_path, True) as db:
        inc, full = (
            reg.enqueue(db, job["version_id"], m) for m in ("incremental", "full")
        )
    plan = start(tmp_path, inc)
    inc_id = publish(tmp_path, plan)
    assert plan[3][days[100] // 100] == initial[3][days[100] // 100]
    assert plan[3][correction // 100][0] != initial[3][correction // 100][0]
    publish(tmp_path, start(tmp_path, full))

    def price(d, pk):
        if pk == 2 and d == correction:
            return 5.0
        return (100000 + pk * d % 90000) / 10000

    for pk in range(1, 7):
        code = f"{599999 + pk}.SH"
        actual = values(tmp_path, "score", code)
        prior = values(tmp_path, "score", code, release_id=inc_id)
        assert actual["items"] == prior["items"]
        assert actual["coverage"] == prior["coverage"]
        for i, row in enumerate(actual["items"]):
            assert row["day"] == days[i]
            if i < 5:
                assert row["value"] is None and row["reason"] == "窗口不足"
            else:
                returns = [
                    price(days[i], j) / price(days[i - 5], j) - 1 for j in range(1, 7)
                ]
                value = returns[pk - 1]
                lower = sum(r < value for r in returns)
                ties = sum(r == value for r in returns)
                assert row["value"] == (lower + (ties - 1) / 2) / 5


def test_batch_reuses_only_matching_snapshot(tmp_path, monkeypatch):
    from benchmarks.pipeline import add, sample
    from stockfarm.services.factors.engine import BatchPanel
    from stockfarm.services.factors.market import Market

    days = sample(tmp_path, 8, 90)
    jobs = []
    for key, expr in (("first", "RET(close,5)"), ("second", "RANK(RET(close,5))")):
        with reg.catalog(tmp_path, True) as db:
            j = reg.register(db, key, key, expr, {})
        publish(tmp_path, start(tmp_path, j["job_id"]))
        jobs.append(j["version_id"])
    add(tmp_path, days[-1:], 8)
    batch = BatchPanel()
    original = Market.read
    reads = []

    def read(reader, chunk):
        reads.append(chunk)
        return original(reader, chunk)

    monkeypatch.setattr(Market, "read", read)

    def run(version):
        with reg.catalog(tmp_path, True) as db:
            j = reg.enqueue(db, version)
            db.execute(
                "UPDATE factor_jobs SET state='running',run_id=? WHERE id=?",
                (reg.uid(), j),
            )
        publish(tmp_path, compute(tmp_path, j, batch=batch))

    for v in jobs:
        run(v)
    assert len(reads) == 1 and len(batch.memo) == 2
    before = values(tmp_path, "second")["items"]
    with store(tmp_path) as db, db:
        db.execute(
            "UPDATE bars_1d SET close=200000 WHERE trade_date=? AND instrument_id=1",
            (days[-1],),
        )
        changed(db, "prices", days[-1], days[-1])
    run(jobs[1])
    assert len(reads) == 2
    assert before != values(tmp_path, "second")["items"]


def test_upstream_historical_rebuild_with_daily_append_propagates(tmp_path):
    from benchmarks.pipeline import add, sample

    days = sample(tmp_path, 4, 80)
    with reg.catalog(tmp_path, True) as db:
        base = reg.register(db, "base", "基础", "close", {})
    publish(tmp_path, start(tmp_path, base["job_id"]))
    with reg.catalog(tmp_path, True) as db:
        derived = reg.register(
            db, "derived", "派生", "base * 2", {"base": base["version_id"]}
        )
    publish(tmp_path, start(tmp_path, derived["job_id"]))
    early = days[5]
    with store(tmp_path) as db, db:
        # Out-of-band historical edit repaired via full rebuild of upstream,
        # combined with a regular daily append so downstream sees non-empty changes.
        db.execute(
            "UPDATE bars_1d SET high=300000, close=250000 WHERE trade_date=? AND instrument_id=1",
            (early,),
        )
    add(tmp_path, days[-1:], 4)
    with reg.catalog(tmp_path, True) as db:
        up_full = reg.enqueue(db, base["version_id"], "full")
        down_inc = reg.enqueue(db, derived["version_id"], "incremental")
        down_full = reg.enqueue(db, derived["version_id"], "full")
    publish(tmp_path, start(tmp_path, up_full))
    inc_release = publish(tmp_path, start(tmp_path, down_inc))
    full_release = publish(tmp_path, start(tmp_path, down_full))
    code = "600000.SH"
    assert (
        values(tmp_path, "derived", code, release_id=inc_release)["items"]
        == values(tmp_path, "derived", code, release_id=full_release)["items"]
    )
    hit = next(
        row
        for row in values(tmp_path, "derived", code, release_id=inc_release)["items"]
        if row["day"] == early
    )
    assert hit["value"] == 50.0


def test_prices_change_propagates_unverified_adjustment_to_end(tmp_path):
    from benchmarks.pipeline import sample

    days = sample(tmp_path, 3, 80)
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "adj", "后复权", "adj_close", {})
    publish(tmp_path, start(tmp_path, job["job_id"]))
    early = days[5]
    with store(tmp_path) as db, db:
        db.execute(
            "UPDATE bars_1d SET factors_checked=0 WHERE trade_date=? AND instrument_id=1",
            (early,),
        )
        changed(db, "prices", early, early)
    with reg.catalog(tmp_path, True) as db:
        inc = reg.enqueue(db, job["version_id"], "incremental")
    publish(tmp_path, start(tmp_path, inc))
    latest = values(tmp_path, "adj", "600000.SH")["items"][-1]
    assert latest["day"] == days[-2]
    assert latest["value"] is None and latest["reason"] == "复权未核对"


def test_series_skips_pre_listing_days_and_gc_tolerates_uninitialized_db(tmp_path):
    from benchmarks.pipeline import sample
    from stockfarm.storage.repositories import tiles

    days = sample(tmp_path, 3, 60)
    listed = days[30]
    with store(tmp_path) as db, db:
        db.execute("UPDATE meta.instruments SET list_date=? WHERE id=3", (listed,))
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "price", "收盘", "close", {})
    publish(tmp_path, start(tmp_path, job["job_id"]))
    series = values(tmp_path, "price", "600002.SH")
    assert series["items"][0]["day"] == listed
    assert len(series["items"]) == len(series["coverage"])
    assert (
        preview(tmp_path, "close", "600002.SH", start=days[0], end=days[40])["items"]
        == values(tmp_path, "price", "600002.SH", start=days[0], end=days[40])["items"]
    )
    with reg.catalog(tmp_path, True) as db:
        broken = reg.register(db, "broken", "损坏", "close", {})
    p = tiles.path(tmp_path, broken["version_id"])
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"")
    assert collect(tmp_path, False)["executed"] is False


def test_gc_does_not_hide_corrupt_result_db(tmp_path):
    from benchmarks.pipeline import sample
    from stockfarm.storage.repositories import tiles

    sample(tmp_path, 2, 20)
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "broken", "损坏", "close", {})
    p = tiles.path(tmp_path, job["version_id"])
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"not a sqlite database")
    with pytest.raises(sqlite3.DatabaseError):
        collect(tmp_path, False)


def test_qlib_change_skips_price_only_factors_and_updates_qlib_factors(tmp_path):
    from benchmarks.pipeline import sample

    days = sample(tmp_path, 3, 60)
    with reg.catalog(tmp_path, True) as db:
        price_job = reg.register(db, "price_only", "纯量价", "close", {})
        qlib_job = reg.register(db, "mv", "总市值", "total_mv", {})
    price_plan = start(tmp_path, price_job["job_id"])
    qlib_plan = start(tmp_path, qlib_job["job_id"])
    publish(tmp_path, price_plan)
    publish(tmp_path, qlib_plan)
    early = days[5]
    with store(tmp_path) as db, db:
        db.execute(
            "INSERT INTO qlib_daily(instrument_id,trade_date,total_mv,factor_base) VALUES(1,?,5000000,20261201)",
            (early,),
        )
        changed(db, "qlib", early, days[-2])
    with reg.catalog(tmp_path, True) as db:
        p_inc = reg.enqueue(db, price_job["version_id"], "incremental")
        q_inc = reg.enqueue(db, qlib_job["version_id"], "incremental")
    p_next = start(tmp_path, p_inc)
    q_next = start(tmp_path, q_inc)
    # Price-only factor reuses every existing month block unchanged.
    assert p_next[3] == price_plan[3]
    # Qlib factor recomputes affected months and reflects updated total_mv.
    assert q_next[3][early // 100][0] != qlib_plan[3][early // 100][0]
    publish(tmp_path, q_next)
    assert (
        values(tmp_path, "mv", "600000.SH", day=early)["items"][0]["value"] == 5000000
    )


def test_compute_emits_structured_phase_events_and_evaluate_progress(
    tmp_path, monkeypatch
):
    from benchmarks.pipeline import sample
    from stockfarm.services.factors import calculate
    from stockfarm.services.factors.formula import parse

    sample(tmp_path, 4, 70)
    with reg.catalog(tmp_path, True) as db:
        job = reg.register(db, "mom", "动量", "RANK(MA(close, 5))", {})
        db.execute(
            "UPDATE factor_jobs SET state='running',run_id=? WHERE id=?",
            (reg.uid(), job["job_id"]),
        )
    events = []
    publish(
        tmp_path,
        compute(
            tmp_path,
            job["job_id"],
            on_event=lambda step, message, **kw: events.append((step, message, kw)),
        ),
    )
    steps = [step for step, _, _ in events]
    assert 0 in steps and 1 in steps
    cache_events = [
        kw["transfer"] for step, _, kw in events if step == 0 and kw.get("transfer")
    ]
    assert (
        cache_events[0]["rows"] == 0
        and cache_events[-1]["rows"] == cache_events[-1]["total"]
    )
    done_events = [
        kw["transfer"]
        for step, _, kw in events
        if step == 1 and kw.get("transfer", {}).get("phase") == "done"
    ]
    assert done_events and done_events[-1]["rows"] == done_events[-1]["total"]
    assert done_events[-1]["unit"] == "month"

    # Verify evaluate() triggers its progress callback on slow rolling/cross loops.
    ticks = iter([0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0])
    monkeypatch.setattr(calculate, "monotonic", lambda: next(ticks, 10.0))
    import numpy as np

    x = np.arange(12, dtype=np.float64).reshape(6, 2) + 1.0
    mask = np.zeros((6, 2), dtype=np.uint8)
    eval_calls = []
    calculate.evaluate(
        parse("RANK(MA(close, 2))"),
        {"close": (x, mask)},
        mask,
        progress=lambda label, done, total: eval_calls.append((label, done, total)),
    )
    assert any(label.startswith("MA(2)") for label, _, _ in eval_calls)
    assert any(label == "RANK" for label, _, _ in eval_calls)


def test_evaluate_start_pruning_matches_full_and_skips_history_rows(monkeypatch):
    import numpy as np

    from stockfarm.services.factors import builtin, calculate
    from stockfarm.services.factors.formula import parse

    rng = np.random.default_rng(7)
    rows, cols = 60, 8
    close = rng.uniform(5.0, 50.0, size=(rows, cols))
    volume = rng.uniform(100.0, 10000.0, size=(rows, cols))
    mask = np.zeros((rows, cols), dtype=np.uint8)
    mask[:8, 0] = calculate.OUTSIDE
    mask[15:18, 1] = calculate.SUSPENDED
    mask[35, 2] = calculate.MISSING
    close[mask != 0] = np.nan
    volume[mask != 0] = np.nan
    inputs = {"close": (close, mask.copy()), "volume": (volume, mask.copy())}

    formulas = [
        "RANK(MA(close, 20))",
        "RANK(MA(close, 5)) + ZSCORE(MA(volume, 20))",
        "MA(RANK(close), 10)",
        "CORR(RET(close, 3), DELTA(volume, 2), 12)",
        "np.clip(LOG(REF(close, 5)) - 1.5, -2, 2)",
        "TS_RANK(STD(close, 10), 15)",
    ]
    start_row = 40
    for expr in formulas:
        tree = parse(expr)
        full_val, full_why = calculate.evaluate(tree, inputs, mask)
        pruned_val, pruned_why = calculate.evaluate(tree, inputs, mask, start=start_row)
        np.testing.assert_array_equal(pruned_why[start_row:], full_why[start_row:])
        np.testing.assert_allclose(
            pruned_val[start_row:], full_val[start_row:], equal_nan=True
        )

    rank_calls = 0
    orig_rank = builtin.REGISTRY["rank"]

    def counted_rank(values):
        nonlocal rank_calls
        rank_calls += 1
        return orig_rank.fn(values)

    monkeypatch.setitem(
        builtin.REGISTRY,
        "rank",
        builtin.Operator(orig_rank.label, orig_rank.kind, counted_rank),
    )
    calculate.evaluate(parse("RANK(MA(close, 20))"), inputs, mask, start=start_row)
    assert rank_calls == rows - start_row


def test_batch_panel_reuses_warm_cache_and_merges_new_fields(tmp_path, monkeypatch):
    from benchmarks.pipeline import add, sample
    from stockfarm.services.factors.engine import BatchPanel, warm_cache
    from stockfarm.services.factors.market import Market

    days = sample(tmp_path, 6, 90)
    with reg.catalog(tmp_path, True) as db:
        f1 = reg.register(db, "ret5", "收益", "RET(close,5)", {})
        f2 = reg.register(db, "rv5", "量价", "RET(close,5) * volume", {})
    for item in (f1, f2):
        publish(tmp_path, start(tmp_path, item["job_id"]))

    add(tmp_path, days[-1:], 6)
    warm_cache(tmp_path, {"close", "volume"})

    market_reads = []
    monkeypatch.setattr(
        Market,
        "read",
        lambda self, chunk: (market_reads.append(chunk), None)[1],
    )
    batch = BatchPanel()

    def run(version):
        with reg.catalog(tmp_path, True) as db:
            j = reg.enqueue(db, version)
            db.execute(
                "UPDATE factor_jobs SET state='running',run_id=? WHERE id=?",
                (reg.uid(), j),
            )
        publish(tmp_path, compute(tmp_path, j, batch=batch))

    run(f1["version_id"])
    assert not market_reads
    assert set(batch.inputs) == {"close"}
    memo_before = dict(batch.memo)
    assert memo_before

    run(f2["version_id"])
    # Warm panel cache served `volume` without touching Market.read() or clearing memo.
    assert not market_reads
    assert set(batch.inputs) == {"close", "volume"}
    assert all(k in batch.memo for k in memo_before)


def test_sliding_rolling_fast_paths_match_reference_and_edge_cases(monkeypatch):
    import numpy as np

    from stockfarm.services.factors import builtin, calculate
    from stockfarm.services.factors.formula import parse

    rng = np.random.default_rng(123)
    rows, cols = 100, 12
    close = rng.uniform(5.0, 80.0, size=(rows, cols))
    volume = rng.uniform(1e3, 1e7, size=(rows, cols))
    mask = np.zeros((rows, cols), dtype=np.uint8)

    # Column 0: random NaN/suspended entries
    mask[[12, 47, 83], 0] = 2
    # Column 1: constant sub-window after a spike (must yield exact 0 STD / NaN CORR)
    close[0, 1] = 999.0
    close[1:, 1] = 12.34
    # Column 2: huge early spike followed by tiny local variation (cancellation guard)
    close[0, 2] = 1e12
    close[1:, 2] = 10.0 + np.linspace(0.0, 0.05, rows - 1)
    volume[0, 2] = 1e12
    volume[1:, 2] = 20.0 + np.sin(np.arange(rows - 1)) * 0.01
    # Column 3 & 4: extreme magnitudes (1e-100 and 1e100)
    close[:, 3] = 1e-100 * (1.0 + np.linspace(0.0, 0.1, rows))
    volume[:, 3] = 1e-100 * (2.0 + np.cos(np.arange(rows)) * 0.1)
    close[:, 4] = 1e100 * (1.0 + np.linspace(0.0, 0.1, rows))
    volume[:, 4] = 1e100 * (2.0 + np.cos(np.arange(rows)) * 0.1)
    # Column 5: all suspended
    mask[:, 5] = 2

    close[mask != 0] = np.nan
    volume[mask != 0] = np.nan
    inputs = {"close": (close, mask.copy()), "volume": (volume, mask.copy())}

    formulas = [
        "CORR(RET(close, 1), volume, 20)",
        "COV(close, volume, 15)",
        "STD(close, 20)",
        "MA(close, 35)",
        "SUM(volume, 35)",
        "RANK(TS_RANK(CORR(RET(close, 1), volume, 20), 20))",
    ]

    for expr in formulas:
        tree = parse(expr)
        fast_val, fast_why = calculate.evaluate(tree, inputs, mask, start=20, trim=True)
        # Force fallback to reference builtin loop via passthrough wrappers.
        with monkeypatch.context() as m:
            for name in ("corr", "cov", "std", "ma", "sum", "rank"):
                orig = builtin.REGISTRY[name]
                m.setitem(
                    builtin.REGISTRY,
                    name,
                    builtin.Operator(
                        orig.label, orig.kind, lambda *a, _f=orig.fn: _f(*a)
                    ),
                )
            ref_val, ref_why = calculate.evaluate(
                tree, inputs, mask, start=20, trim=True
            )
        np.testing.assert_array_equal(fast_why, ref_why)
        np.testing.assert_allclose(
            fast_val, ref_val, rtol=1e-10, atol=1e-12, equal_nan=True
        )

    # Constant sub-window after spike must produce exact 0.0 STD.
    std_val, _ = calculate.evaluate(parse("STD(close, 10)"), inputs, mask)
    assert np.all(std_val[15:, 1] == 0.0)


def test_market_clustered_read_handles_out_of_order_and_backward_jumps(tmp_path):
    import numpy as np

    from benchmarks.pipeline import sample
    from stockfarm.services.factors.market import Market, checked_days

    sample(tmp_path, 4, 80)
    with store(tmp_path) as db:
        db.execute("BEGIN")
        days = checked_days(db)
        # Insert an adjustment factor mid-history to verify multiplier transitions.
        inst_id = db.execute(
            "SELECT id FROM meta.instruments WHERE asset_type='STOCK' ORDER BY id LIMIT 1"
        ).fetchone()[0]
        ex_day = days[40]
        db.execute(
            """INSERT OR REPLACE INTO adjustment_factors
            (instrument_id,ex_date,fore_adjust_factor,back_adjust_factor,adjust_factor,updated_at)
            VALUES (?,?,1.0,2.5,2.5,0)""",
            (inst_id, ex_day),
        )
        m_full = Market(db, days, {"adj_close"})
        full_inputs, full_mask = m_full.read(days)

        # Read late window first, then jump backward to early window, then overlapping middle.
        m_jump = Market(db, days, {"adj_close"})
        for lo, hi in ((50, 80), (0, 30), (25, 60)):
            sub_days = days[lo:hi]
            sub_in, sub_mask = m_jump.read(sub_days)
            np.testing.assert_array_equal(sub_mask, full_mask[lo:hi])
            np.testing.assert_array_equal(
                sub_in["adj_close"][1], full_inputs["adj_close"][1][lo:hi]
            )
            np.testing.assert_allclose(
                sub_in["adj_close"][0],
                full_inputs["adj_close"][0][lo:hi],
                equal_nan=True,
            )
