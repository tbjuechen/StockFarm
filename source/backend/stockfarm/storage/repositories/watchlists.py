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
