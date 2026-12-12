from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from stockfarm.storage.repositories.calendars.month import read_month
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
