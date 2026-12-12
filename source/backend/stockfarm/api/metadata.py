from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from stockfarm.storage.repositories.calendars.month import read_month
from stockfarm.storage.repositories.instruments import catalog
from stockfarm.storage.repositories.instruments.metadata import list_instruments

router = APIRouter(prefix="/api/metadata", tags=["metadata"])


@router.get("/status")
async def status(request: Request):
    return await request.app.state.metadata.status()


@router.post("/refresh", status_code=202)
async def refresh(request: Request):
    if not request.app.state.metadata.request():
        raise HTTPException(409, "Metadata refresh already scheduled or running")
    return {"status": "queued"}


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


@router.get("/sources")
def sources(
    request: Request, limit: int = Query(40, ge=1, le=500), offset: int = Query(0, ge=0)
):
    return catalog.sources(request.app.state.metadata.path, limit, offset)
