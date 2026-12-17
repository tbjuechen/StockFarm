import math
from typing import Literal

from pydantic import Field

from stockfarm.services.processes.manager import now
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories import watchlists

from .cross_section import Config
from .engine import F


class Push(Config):
    group_name: str = ""
    group_id: int | None = None
    symbols: list[str] = Field(min_length=1)
    mode: Literal["replace", "append"] = "append"


def push(root, body):
    with connection(root / "metadata.db") as db:
        stocks = {
            s: (pk, n)
            for s, pk, n in db.execute(
                "SELECT symbol,id,name FROM instruments WHERE asset_type='STOCK'"
            )
        }
    if set(body.symbols) - stocks.keys():
        raise ValueError("存在未知股票")
    with connection(root / "user.db") as db, db:
        db.execute("BEGIN IMMEDIATE")
        name = body.group_name.strip()
        row = db.execute(
            "SELECT id,index_code FROM watchlist_groups WHERE id=?"
            if body.group_id is not None
            else "SELECT id,index_code FROM watchlist_groups WHERE name=?",
            (body.group_id if body.group_id is not None else name,),
        ).fetchone()
        if row:
            gid, code = row
            if code is not None:
                raise ValueError("内置指数组不可修改")
        elif body.group_id is None and name:
            gid = db.execute(
                "INSERT INTO watchlist_groups(name,created_at) VALUES(?,?)",
                (name, now()),
            ).lastrowid
        else:
            raise ValueError("请选择自定义分组或输入名称")
        day = watchlists.today()
        members = {}
        if body.mode == "replace":
            db.execute("DELETE FROM watchlist_items WHERE group_id=?", (gid,))
        else:
            members = watchlists.latest(db, gid, day)[1]
        for s in dict.fromkeys(body.symbols):
            pk, members[s] = stocks[s]
            db.execute(
                "INSERT OR IGNORE INTO watchlist_items(group_id,instrument_id,added_at) VALUES(?,?,?)",
                (gid, pk, now()),
            )
        watchlists.save(db, gid, day, members)
    return {"group_id": gid, "count": len(members)}


def picks(ctx, data, target, warnings):
    def finite(v):
        return float(v) if math.isfinite(v) else None

    rows = []
    industry = ctx.industry()
    for s, w in (target or {}).items():
        j = data.index[s]
        flag = int(data.flags[-1, j])
        hint = (
            "停牌"
            if flag & F.SUSPENDED
            else "收盘涨停"
            if flag & F.LIMIT_UP_CLOSE
            else "行情缺失"
            if flag & F.NO_BAR
            else ""
        )
        rows.append(
            {
                "symbol": s,
                "name": data.names.get(s),
                "target_weight": w,
                "score": ctx._scores.get(s),
                "industry": industry.get(s),
                "circ_mv": finite(data.caps["circ_mv"][-1, j]),
                "close": finite(data.prices["close"][-1, j]),
                "pct_chg": finite(data.prices["pct_chg"][-1, j]),
                "tradeable_hint": hint,
            }
        )
    filtered = ctx._excluded | data.excluded
    return {
        "as_of": ctx.date,
        "picks": rows,
        "filtered_out": [
            {"symbol": s, "reason": reason} for s, reason in list(filtered.items())[:50]
        ],
        "warnings": sorted(warnings),
    }
