import asyncio
import logging
import sqlite3
from datetime import date
from time import time_ns
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, Field

from stockfarm.providers import csindex
from stockfarm.services.market.constituents import (
    record_csi_snapshot,
    refresh_all_csi,
)
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.watchlists import edit, read, save, today

router = APIRouter(prefix="/api/watchlists", tags=["watchlists"])


def root(request):
    return request.app.state.metadata.path.parent


@router.get("")
def groups(request: Request, group: int | None = None, as_of: date | None = None):
    return read(root(request), group, int(as_of.strftime("%Y%m%d")) if as_of else None)


class Group(BaseModel):
    name: str = Field(max_length=32)


@router.post("")
def create(request: Request, body: Group):
    try:
        with connection(root(request) / "user.db") as db, db:
            key = db.execute(
                "INSERT INTO watchlist_groups(name,created_at) VALUES(?,?)",
                (body.name.strip(), time_ns() // 1000000),
            ).lastrowid
            save(db, key, today(), {})
            return {"id": key}
    except sqlite3.IntegrityError:
        raise HTTPException(409, "名称为空或已有同名分组") from None


@router.post("/refresh-indices")
async def refresh_indices(request: Request):
    result = await asyncio.to_thread(refresh_all_csi, root(request))
    if result["total"] and not result["succeeded"]:
        raise HTTPException(502, "指数成分批量更新失败，已有快照保留")
    return result


@router.post("/{gid}/refresh")
def refresh(request: Request, gid: int):
    with connection(root(request) / "user.db") as db:
        row = db.execute(
            "SELECT index_code FROM watchlist_groups WHERE id=?", (gid,)
        ).fetchone()
        if not row or row[0] not in csindex.SIZES:
            raise HTTPException(400, "请选择指数分组")
    try:
        day, members = csindex.fetch(row[0])
        if day > today():
            raise ValueError("日期异常")
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Index constituent refresh failed", exc_info=True
        )
        raise HTTPException(502, "指数成分读取失败，已有快照保留") from exc
    with connection(root(request) / "user.db") as db, db:
        save(db, gid, day, members)
    record_csi_snapshot(root(request), row[0], day, members)
    return {"day": day, "count": len(members)}


@router.put("/{gid}/items/{symbol}")
@router.delete("/{gid}/items/{symbol}")
def change(request: Request, gid: int, symbol: str):
    try:
        edit(root(request), gid, symbol.upper(), request.method == "PUT")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@router.post("/quotes")
def cached_quotes(
    request: Request, symbols: Annotated[list[str], Body(max_length=2000)]
):
    from stockfarm.storage.repositories import minutes

    return minutes.latest(
        root(request) / "intraday.db", list(dict.fromkeys(s.upper() for s in symbols))
    )
