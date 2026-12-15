"""Read-only, date-ordered daily market panels for previews and monthly jobs."""

import os
from bisect import bisect_left
from datetime import date, timedelta

import numpy as np

from stockfarm.storage.repositories.changes import cursor

from .calculate import MISSING, OUTSIDE, SUSPENDED, UNVERIFIED, VALID
from .formula import FIELDS, QLIB_FIELDS
from .identity import PREVIOUS, listings

PRICES = ("open", "high", "low", "close")


def column(name):
    if name in ("turnover_rate", "pe_ttm", "ps_ttm", "pb"):
        base = "pb_mrq" if name == "pb" else name
        return f"coalesce(b.{base}, q.{name})"
    if name == "pct_chg":
        return "b.pct_chg / 100.0"
    return ("q." if name in QLIB_FIELDS else "b.") + name


def calendar(db):
    start = int(os.environ.get("STOCKFARM_FACTOR_START") or 0)
    qlib = os.getenv("STOCKFARM_FACTOR_SOURCE") == "qlib"
    if qlib:
        first, latest = db.execute("""SELECT min(first_date),min(max(last_date),
            (SELECT max(trade_date) FROM bars_1d WHERE is_final=1 AND adjust_flag=3))
            FROM qlib_imports HAVING count(DISTINCT baseline)=1""").fetchone() or (
            None,
            None,
        )
        rows = db.execute(
            """SELECT c.trade_date,c.is_open,EXISTS(
            SELECT 1 FROM bars_1d b JOIN qlib_daily q USING(instrument_id,trade_date)
            JOIN qlib_imports i USING(instrument_id)
            WHERE b.trade_date=c.trade_date AND b.is_final=1 AND b.adjust_flag=3 AND q.factor>0
            AND q.factor_base=cast(replace(i.baseline,'-','') AS INTEGER))
            FROM meta.trading_calendar c WHERE c.exchange='SH'
            AND c.trade_date BETWEEN ? AND ? ORDER BY c.trade_date""",
            (max(start, first or 0), latest),
        ).fetchall()
    else:
        latest = db.execute("""SELECT max(d.trade_date) FROM daily_imports d
            JOIN meta.status_imports USING(trade_date,run_id) WHERE d.fields_complete=1""").fetchone()[
            0
        ]
        rows = db.execute(
            """SELECT c.trade_date,c.is_open,s.run_id IS NOT NULL
            FROM meta.trading_calendar c LEFT JOIN daily_imports d USING(trade_date)
            LEFT JOIN meta.status_imports s ON s.trade_date=d.trade_date AND s.run_id=d.run_id AND d.fields_complete=1
            WHERE c.exchange='SH' AND c.trade_date BETWEEN ? AND ? ORDER BY c.trade_date""",
            (start, latest),
        ).fetchall()
    gaps = []
    days = []
    through = None
    prior = None
    for day, opened, ok in rows:
        current = date.fromisoformat(str(day))
        if prior:
            while prior + timedelta(days=1) < current:
                prior += timedelta(days=1)
                gaps.append(int(prior.strftime("%Y%m%d")))
        prior = current
        if opened:
            days.append(day)
            if not ok:
                gaps.append(day)
            if not gaps:
                through = day
    ready = bool(
        days
        and not gaps
        and db.execute(
            "SELECT 1 FROM meta.instruments WHERE asset_type='STOCK' LIMIT 1"
        ).fetchone()
    )
    return days, {
        "source": "qlib" if qlib else "baostock",
        "ready": ready,
        "ready_start": days[0] if days else None,
        "latest_available": latest,
        "complete_through": through,
        "gaps": gaps,
        "input_cursor": cursor(db),
        "message": ""
        if ready
        else (
            "需要同一基线的 Qlib 数据、交易日历和正式日 K"
            if qlib
            else "请先补齐交易日历、证券资料及连续的 BaoStock 日 K"
        ),
    }


def checked_days(db):
    days, status = calendar(db)
    if not status["ready"]:
        raise ValueError(status["message"])
    return days


class Market:
    def __init__(self, db, days, names, symbol=None, slots=None):
        self.db = db
        self.days = days
        if set(names) - set(FIELDS):
            raise ValueError("未知行情字段")
        self.names = names
        self.items = listings(db, symbol)
        if not self.items:
            raise ValueError("未找到沪深 A 股")
        self.slots = (
            slots
            if slots is not None
            else {
                key: i for i, key in enumerate(sorted({s.security for s in self.items}))
            }
        )
        self.width = max(self.slots.values()) + 1
        self.fields = sorted({x.removeprefix("adj_") for x in names})
        self.adj = any(x.startswith("adj_") for x in names)
        self.qlib = os.getenv("STOCKFARM_FACTOR_SOURCE") == "qlib"
        if self.qlib:
            db.execute("PRAGMA main.mmap_size=4294967296")
        if self.qlib and self.adj:
            # Same first positive factor anchor for every window, including previews.
            self.anchors = {
                pk: (int(base.replace("-", "")), anchor)
                for pk, base, anchor in db.execute("""
                SELECT i.instrument_id,i.baseline,(SELECT factor FROM qlib_daily q
                    WHERE q.instrument_id=i.instrument_id AND q.factor>0 AND
                    q.factor_base=cast(replace(i.baseline,'-','') AS INTEGER)
                    ORDER BY q.trade_date LIMIT 1) FROM qlib_imports i""")
                if anchor
            }
        self.single = symbol is not None
        self.bounds = {
            s.pk: (s.first, s.stop, self.slots[s.security]) for s in self.items
        }
        self.multiplier = np.ones(self.width)
        self.invalid = np.zeros(self.width, dtype=bool)
        self.previous = None

    def select(self, table, cols, start, end, extra="", day="trade_date"):
        # Only internal constants and validated base field names are used as identifiers.
        sql = f"SELECT instrument_id,{day},{cols} FROM {table} WHERE {day} BETWEEN ? AND ? {extra}"
        args = [start, end]
        if self.single or (self.qlib and table.startswith("bars_1d")):
            args.extend(self.bounds)
            sql += " AND instrument_id IN (" + ",".join("?" for _ in self.bounds) + ")"
        return self.db.execute(sql, args)

    def multiply(self, days, verified):
        first = days[0]
        if self.previous is None:
            # A configured late start cannot silently reset an older price basis.
            earliest = self.db.execute(
                "SELECT min(trade_date) FROM meta.trading_calendar WHERE exchange='SH' AND is_open=1"
            ).fetchone()[0]
            if self.days[0] > earliest:
                for item in self.items:
                    if item.first < self.days[0]:
                        self.invalid[self.slots[item.security]] = True
            # A status-only suspension has no checked adjustment record. Preserve
            # that gap even when an incremental window starts after the suspension.
            for table, where in (
                ("bars_1d", "AND factors_checked=0"),
                ("daily_suspensions", "AND factors_checked=0"),
                (
                    "meta.instrument_status",
                    """AND is_trading=0 AND NOT EXISTS (
                    SELECT 1 FROM daily_suspensions s
                    WHERE s.instrument_id=instrument_status.instrument_id
                    AND s.trade_date=instrument_status.trade_date)""",
                ),
            ):
                for pk, d, _ in self.select(table, "1", self.days[0], first - 1, where):
                    if pk in self.bounds:
                        a, b, j = self.bounds[pk]
                        if a <= d < b:
                            self.invalid[j] = True
        m = np.full(verified.shape, np.nan)
        m[0] = self.multiplier
        events = self.select(
            "adjustment_factors",
            "back_adjust_factor",
            0 if self.previous is None else self.previous + 1,
            days[-1],
            day="ex_date",
        )
        for pk, d, value in sorted(events, key=lambda r: r[1]):
            if pk in self.bounds:
                a, b, j = self.bounds[pk]
                if a <= d < b:
                    m[bisect_left(days, d), j] = value
        for i in range(1, len(days)):
            np.copyto(m[i], m[i - 1], where=np.isnan(m[i]))
        self.multiplier = m[-1].copy()
        # Conflicting cumulative bases must be explicitly reconciled before stitching.
        codes = {s.symbol for s in self.items}
        for new, (old, change) in PREVIOUS.items():
            if old in codes and new in codes:
                verified[bisect_left(days, change) :, self.slots[new]] = False
        bad = np.logical_or.accumulate(~verified, axis=0) | self.invalid
        self.invalid = bad[-1].copy()
        self.previous = days[-1]
        m[bad] = np.nan
        return m

    def read(self, days):
        shape = len(days), self.width
        mask = np.full(shape, OUTSIDE, dtype=np.uint8)
        verified = np.ones(shape, dtype=bool)
        for a, b, j in self.bounds.values():
            rows = slice(bisect_left(days, a), bisect_left(days, b))
            mask[rows, j] = MISSING
            verified[rows, j] = False
        positions = {day: i for i, day in enumerate(days)}

        def index(pk, d):
            spec = self.bounds.get(pk)
            if spec and spec[0] <= d < spec[1] and d in positions:
                return positions[d], spec[2]
            return None

        first, last = days[0], days[-1]
        raw = np.full((*shape, len(self.fields)), np.nan)
        table = "bars_1d b"
        if self.qlib:
            mult = np.full(shape, np.nan)
        if self.qlib or set(self.fields).intersection(QLIB_FIELDS):
            table += " LEFT JOIN qlib_daily q USING(instrument_id, trade_date)"
        cols = ("q.factor,q.factor_base" if self.qlib else "factors_checked") + "".join(
            "," + column(name) for name in self.fields
        )
        for pk, d, ok, *values in self.select(
            table, cols, first, last, "AND is_final=1 AND adjust_flag=3"
        ):
            pos = index(pk, d)
            if pos:
                mask[pos] = VALID
                if self.qlib:
                    base = values.pop(0)
                    if (
                        self.adj
                        and ok is not None
                        and ok > 0
                        and pk in self.anchors
                        and self.anchors[pk][0] == base
                    ):
                        mult[pos] = ok / self.anchors[pk][1]
                else:
                    verified[pos] = ok
                if values:
                    raw[pos] = values
        for table, col, where in (
            ("meta.instrument_status", "is_trading", "AND is_trading=0"),
            ("daily_suspensions", "factors_checked", ""),
        ):
            for pk, d, ok in self.select(table, col, first, last, where):
                pos = index(pk, d)
                if pos:
                    if mask[pos] == VALID:
                        raise ValueError(f"{d} 停牌与日 K 冲突")
                    mask[pos] = SUSPENDED
                    verified[pos] = ok
        if not self.qlib and (mask == MISSING).any():
            i, j = np.argwhere(mask == MISSING)[0]
            code = next(k for k, v in self.slots.items() if v == j)
            raise ValueError(f"{days[i]} {code} 缺少正式日 K 或停牌记录")
        if self.adj and not self.qlib:
            mult = self.multiply(days, verified)
        elif self.qlib and self.adj:
            codes = {s.symbol for s in self.items}
            for new, (old, change) in PREVIOUS.items():
                if old in codes and new in codes:
                    mult[bisect_left(days, change) :, self.slots[new]] = np.nan
        inputs = {}
        for name in self.names:
            field = name.removeprefix("adj_")
            data = raw[:, :, self.fields.index(field)] / (
                10000
                if field in (*PRICES, "prev_close")
                else 100
                if field == "amount"
                else 1
            )
            why = mask.copy()
            if field in PRICES and name.startswith("adj_"):
                data *= mult
                why[(mask == VALID) & np.isnan(mult)] = UNVERIFIED
            why[(why == VALID) & ~np.isfinite(data)] = MISSING
            data[why != VALID] = np.nan
            inputs[name] = (data, why)
        return inputs, mask
