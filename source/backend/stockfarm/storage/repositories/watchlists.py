"""End-of-day stock pools, keyed by exchange-qualified symbols."""

import json
from datetime import datetime
from time import time_ns
from zoneinfo import ZoneInfo

from stockfarm.storage.backends.sqlite import connection


def today():
    return int(datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d"))


def save(db, gid, day, members):
    db.execute(
        """INSERT INTO watchlist_snapshots VALUES(?,?,?,?)
    ON CONFLICT(group_id,day) DO UPDATE SET members=excluded.members,captured_at=excluded.captured_at
    WHERE members<>excluded.members""",
        (
            gid,
            day,
            time_ns() // 1000000,
            json.dumps(members, ensure_ascii=False, sort_keys=True),
        ),
    )


def latest(db, gid, day):
    row = db.execute(
        "SELECT day,members FROM watchlist_snapshots WHERE group_id=? AND day<=? ORDER BY day DESC LIMIT 1",
        (gid, day),
    ).fetchone()
    return (row[0], json.loads(row[1])) if row else (None, {})


def read(root, gid=None, day=None):
    with connection(root / "user.db") as db:
        db.execute("BEGIN")
        groups = []
        for key, name, code in db.execute(
            "SELECT id,name,index_code FROM watchlist_groups ORDER BY sort_order,id"
        ):
            stamp, members = latest(db, key, day or today())
            group = {
                "id": key,
                "name": name,
                "code": code,
                "day": stamp,
                "count": len(members),
            }
            if gid == key:
                group["items"] = [{"symbol": s, "name": n} for s, n in members.items()]
            groups.append(group)
    for group in groups:
        if "items" in group:
            group["trade_date"] = quotes(root, group["items"], day or today())
    return groups


def edit(root, gid, symbol, add):
    with connection(root / "metadata.db") as meta:
        stock = meta.execute(
            "SELECT id,name FROM instruments WHERE symbol=? AND asset_type='STOCK'",
            (symbol,),
        ).fetchone()
    if not stock and add:
        raise ValueError("请先同步证券资料或选择股票")
    with connection(root / "user.db") as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            "SELECT 1 FROM watchlist_groups WHERE id=? AND index_code IS NULL", (gid,)
        ).fetchone():
            raise ValueError("请选择自定义分组")
        day = today()
        _, members = latest(db, gid, day)
        if add:
            members[symbol] = stock[1]
            db.execute(
                "INSERT OR IGNORE INTO watchlist_items(group_id,instrument_id,added_at) VALUES(?,?,?)",
                (gid, stock[0], time_ns() // 1000000),
            )
        else:
            members.pop(symbol, None)
            if stock:
                db.execute(
                    "DELETE FROM watchlist_items WHERE group_id=? AND instrument_id=?",
                    (gid, stock[0]),
                )
        save(db, gid, day, members)


def quotes(root, items, cutoff):
    """Read the same local trading session for all members, without lookahead."""
    if not items:
        return None
    with connection(root / "metadata.db") as meta:
        ids = dict(
            meta.execute("SELECT symbol,id FROM instruments WHERE asset_type='STOCK'")
        )
    with connection(root / "daily.db") as db:
        db.execute("BEGIN")
        selected = [ids[item["symbol"]] for item in items if item["symbol"] in ids]
        chunks = [selected[i : i + 400] for i in range(0, len(selected), 400)]
        # A single-stock/index sync must not advance the shared full-market day.
        day = db.execute(
            "SELECT max(trade_date) FROM daily_imports WHERE trade_date<=?", (cutoff,)
        ).fetchone()[0]
        if not day:
            candidates = [
                db.execute(
                    "SELECT max(trade_date) FROM bars_1d WHERE is_final=1 "
                    "AND trade_date<=? AND instrument_id IN ("
                    + ",".join("?" for _ in chunk)
                    + ")",
                    [cutoff, *chunk],
                ).fetchone()[0]
                for chunk in chunks
            ]
            day = max((d for d in candidates if d), default=None)
        if not day:
            return None
        rows = {}
        for chunk in chunks:
            rows.update(
                (row[0], row[1:])
                for row in db.execute(
                    """SELECT b.instrument_id,b.close,b.prev_close,b.high,b.low,b.volume,b.amount,
                    coalesce(b.turnover_rate,q.turnover_rate),coalesce(b.pe_ttm,q.pe_ttm),
                    coalesce(b.pb_mrq,q.pb),b.pct_chg,b.open,
                    (SELECT json_group_array(close) FROM (
                        SELECT close FROM bars_1d h WHERE h.instrument_id=b.instrument_id
                        AND h.trade_date<=b.trade_date AND h.is_final=1
                        AND coalesce(h.trade_status,1)=1 ORDER BY h.trade_date DESC LIMIT 20
                    ))
                    FROM bars_1d b LEFT JOIN qlib_daily q USING(instrument_id,trade_date)
                    WHERE b.trade_date=? AND b.is_final=1 AND coalesce(b.trade_status,1)=1
                    AND b.instrument_id IN ("""
                    + ",".join("?" for _ in chunk)
                    + ")",
                    [day, *chunk],
                )
            )
        for item in items:
            row = rows.get(ids.get(item["symbol"]))
            if not row:
                continue
            close, prev, high, low, volume, amount, rate, pe, pb, pct, opening, line = (
                row
            )
            item["quote"] = {
                "price": close / 10000,
                "change": (close - prev) / 10000 if prev else None,
                "pct": pct
                if pct is not None
                else (close - prev) * 100 / prev
                if prev
                else None,
                "volume": volume,
                "amount": amount / 100 if amount is not None else None,
                "rate": rate * 100 if rate is not None else None,
                "amplitude": (high - low) * 100 / prev if prev else None,
                "high": high / 10000,
                "low": low / 10000,
                "open": opening / 10000,
                "pe": pe,
                "pb": pb,
                "line": [p / 10000 for p in reversed(json.loads(line))],
            }
    return day


def priority_symbols(root):
    """Read current custom groups only, without materializing index constituents."""
    symbols = set()
    indices = {"000001.SH", "399001.SZ", "399006.SZ", "000688.SH"}
    day = today()
    with connection(root / "user.db") as db:
        db.execute("BEGIN")
        for gid, code in db.execute("SELECT id,index_code FROM watchlist_groups"):
            if code:
                indices.add(f"{code}.SH")
            else:
                symbols.update(latest(db, gid, day)[1])
    return symbols, indices
