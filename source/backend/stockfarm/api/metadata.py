import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from stockfarm.services.market.constituents import import_qlib_constituents
from stockfarm.services.metadata.industries.sync import (
    import_industry_csv,
    sync_eastmoney_industries,
)
from stockfarm.services.metadata.selection import ALL, Dataset
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.calendars.month import read_month
from stockfarm.storage.repositories.instruments import catalog
from stockfarm.storage.repositories.instruments.industries import industry_summary
from stockfarm.storage.repositories.instruments.members import index_coverage
from stockfarm.storage.repositories.instruments.metadata import (
    list_instruments,
    missing_dependencies,
)

router = APIRouter(prefix="/api/metadata", tags=["metadata"])


@router.get("/status")
async def status(request: Request):
    return await request.app.state.metadata.status()


class Refresh(BaseModel, extra="forbid"):
    datasets: list[Dataset] = Field(min_length=1, max_length=4)


@router.post("/refresh", status_code=202)
async def refresh(request: Request, body: Refresh | None = None):
    selected = tuple(key for key in ALL if not body or key in body.datasets)
    scheduler = request.app.state.metadata
    missing = missing_dependencies(scheduler.path, selected)
    if missing:
        raise HTTPException(422, "请同时选择" + "、".join(missing))
    run_id = scheduler.request(selected)
    if not run_id:
        raise HTTPException(409, "请等待当前数据任务结束后再同步元数据")
    return {"status": "queued", "id": run_id, "datasets": selected}


@router.get("/instruments")
def instruments(
    request: Request,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    include_delisted: bool = False,
):
    return list_instruments(
        request.app.state.metadata.path, limit, offset, include_delisted
    )


@router.get("/calendar")
def calendar_month(
    request: Request,
    year: int = Query(ge=1990, le=9999),
    month: int = Query(ge=1, le=12),
    exchange: Literal["SH", "SZ"] = "SH",
):
    return read_month(request.app.state.metadata.path, year, month, exchange)


@router.get("/trading-status")
def trading_status(
    request: Request,
    trade_date: int | None = Query(None, ge=19900101, le=99991231),
    trading: bool | None = None,
    search: str = Query("", max_length=80),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    return catalog.trading_status(
        request.app.state.metadata.path, trade_date, trading, search, limit, offset
    )


@router.get("/industries")
def industries(request: Request):
    return catalog.industries(request.app.state.metadata.path)


@router.get("/industries/summary")
def industries_summary(request: Request):
    with connection(request.app.state.metadata.path) as db:
        return industry_summary(db)


@router.post("/industries/sync-eastmoney")
async def sync_industries_eastmoney(request: Request):
    root = request.app.state.metadata.path.parent
    try:
        return await asyncio.to_thread(sync_eastmoney_industries, root)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"东方财富行业同步失败: {exc}") from exc


class IndustryCsvImport(BaseModel, extra="forbid"):
    csv: str = Field(min_length=1, max_length=16 * 1024 * 1024)
    scheme: str = Field(default="sw2021", min_length=1, max_length=32)
    replace: bool = True


@router.post("/industries/import")
async def import_industries_pit(request: Request, body: IndustryCsvImport):
    root = request.app.state.metadata.path.parent
    try:
        return await asyncio.to_thread(
            import_industry_csv,
            root,
            body.csv,
            default_scheme=body.scheme,
            replace=body.replace,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/sources")
def sources(
    request: Request, limit: int = Query(40, ge=1, le=500), offset: int = Query(0, ge=0)
):
    return catalog.sources(request.app.state.metadata.path, limit, offset)


@router.get("/sources/health")
async def source_health(request: Request, refresh: bool = False):
    return await request.app.state.source_health.snapshot(refresh)


@router.get("/index-members")
def index_members(request: Request):
    with connection(request.app.state.metadata.path) as db:
        return index_coverage(db)


@router.post("/index-members/import-qlib")
async def import_index_members_qlib(request: Request):
    root = request.app.state.metadata.path.parent
    try:
        return await asyncio.to_thread(import_qlib_constituents, root)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"历史指数成分导入失败: {exc}") from exc
