import asyncio
import shutil
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from stockfarm.services.backfill.options import DailyBackfill as Backfill
from stockfarm.services.market.benchmarks import BENCHMARK_INDICES, list_benchmarks
from stockfarm.storage.repositories.bars.daily import (
    chart_data,
    plan,
    search_stocks,
    store,
    target_stock,
    trading_bounds,
)
from stockfarm.storage.repositories.instruments.metadata import backfill_readiness
from stockfarm.workers.metadata.scheduler import SHANGHAI

router = APIRouter(prefix="/api/daily", tags=["daily"])


def cutoff():
    now = datetime.now(SHANGHAI)
    return now.date() - timedelta(days=int(now.hour < 18))


class BenchmarkSync(BaseModel, extra="forbid"):
    symbols: list[str] | None = None
    mode: Literal["incremental", "full"] = "incremental"


@router.get("/benchmarks")
def benchmarks(request: Request):
    return list_benchmarks(request.app.state.metadata.path.parent)


@router.post("/sync-benchmarks", status_code=202)
async def sync_benchmarks(request: Request, body: BenchmarkSync | None = None):
    body = body or BenchmarkSync()
    symbols = list(
        dict.fromkeys(body.symbols if body.symbols is not None else BENCHMARK_INDICES)
    )
    if not symbols or set(symbols) - BENCHMARK_INDICES.keys():
        raise HTTPException(422, "请选择有效的宽基指数")
    scheduler = request.app.state.metadata
    with store(scheduler.path.parent) as db:
        if not db.execute(
            "SELECT 1 FROM meta.trading_calendar WHERE exchange='SH' AND is_open=1 LIMIT 1"
        ).fetchone():
            raise HTTPException(409, "请先同步交易日历")
    run_id = scheduler.request_benchmarks(symbols, cutoff().isoformat(), body.mode)
    if not run_id:
        raise HTTPException(409, "同一数据源或互斥任务正在执行")
    return {"id": run_id, "symbols": symbols}


@router.get("/bounds")
def bounds(request: Request):
    with store(request.app.state.metadata.path.parent) as db:
        first, last = trading_bounds(db, int(cutoff().strftime("%Y%m%d")))
        return {"first": first, "last": last}


@router.post("/plan")
def preview(request: Request, body: Backfill):
    if body.start > body.end or body.end > cutoff():
        raise HTTPException(422, "请检查日期顺序，当日日 K 于上海时间 18 点后开放回补")
    with store(request.app.state.metadata.path.parent) as db:
        try:
            return plan(
                db,
                int(body.start.strftime("%Y%m%d")),
                int(body.end.strftime("%Y%m%d")),
                body.source == "qlib" or (body.mode == "full" and body.source != "tdx"),
            ).summary
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


@router.post("/backfill", status_code=202)
async def backfill(request: Request, body: Backfill):
    if not backfill_readiness(request.app.state.metadata.path)["daily"]:
        raise HTTPException(409, "请先同步证券资料和交易日历")
    info = preview(request, body)
    if not info["pending"]:
        raise HTTPException(409, "所选区间没有需要回补的交易日")
    run_id = request.app.state.metadata.request_daily(body)
    if not run_id:
        raise HTTPException(409, "同一数据源或互斥任务正在执行")
    return {"id": run_id, **info}


@router.post("/pipeline/{action}", status_code=202)
async def pipeline(request: Request, action: Literal["bootstrap", "update"]):
    if (
        action == "update"
        and not backfill_readiness(request.app.state.metadata.path)["daily"]
    ):
        raise HTTPException(409, "请先同步证券资料和交易日历")
    run_id = request.app.state.metadata.request_pipeline(action, cutoff().isoformat())
    if not run_id:
        raise HTTPException(409, "同一数据源或互斥任务正在执行")
    return {"id": run_id}


@router.get("/search")
def search(request: Request, q: str = Query(min_length=1, max_length=40)):
    return search_stocks(request.app.state.metadata.path.parent, q)


@router.get("/bars/{symbol}")
def bars(request: Request, symbol: str):
    result = chart_data(request.app.state.metadata.path.parent, symbol.upper())
    if result is None:
        raise HTTPException(404, "未找到该股票，请检查代码或同步证券资料")
    return result


@router.post("/sync/{symbol}", status_code=202)
async def sync_stock(request: Request, symbol: str):
    scheduler = request.app.state.metadata
    symbol = symbol.upper()
    with store(scheduler.path.parent) as db:
        stock = target_stock(db, symbol)
        if not stock:
            raise HTTPException(404, "未找到股票，请先同步证券资料")
        first, last = trading_bounds(db, int(cutoff().strftime("%Y%m%d")), stock)
    if not first:
        raise HTTPException(422, "上市区间内暂无可用交易日，请检查交易日历")
    options = Backfill(
        start=date.fromisoformat(str(first)),
        end=date.fromisoformat(str(last)),
        mode="full",
        strategy="stock",
    )
    run_id = scheduler.request_daily(options, symbol=symbol)
    if not run_id:
        raise HTTPException(409, "同一数据源或互斥任务正在执行，请稍后再试")
    return {"id": run_id, "symbol": symbol}


@router.post(
    "/import",
    status_code=202,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
)
async def import_daily(request: Request, replace: bool = False):
    """Upload one raw SFK file. Set replace=true only for full replacement."""
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/octet-stream"
    ):
        raise HTTPException(415, "请使用 application/octet-stream 上传 SFK 二进制文件")
    scheduler = request.app.state.metadata
    if scheduler.blocked("offline"):
        raise HTTPException(409, "已有互斥任务正在执行")
    scheduler.uploading = True
    try:
        return await receive_import(request, scheduler, replace)
    finally:
        scheduler.uploading = False


async def receive_import(request, scheduler, replace):
    from stockfarm.offline import DISK_RESERVE, MAX_ARCHIVE_BYTES

    folder = Path(tempfile.mkdtemp(prefix="sfk-", dir=scheduler.path.parent))
    upload = folder / "upload.sfk"
    submitted = False
    try:
        free = shutil.disk_usage(folder).free - DISK_RESERVE
        size = 0
        with upload.open("xb") as stream:
            async for chunk in request.stream():
                if chunk:
                    size += len(chunk)
                    if size > MAX_ARCHIVE_BYTES:
                        raise HTTPException(413, "离线包超过大小上限")
                    free = min(free, shutil.disk_usage(folder).free - DISK_RESERVE)
                    free -= len(chunk)
                    if free <= 0:
                        raise HTTPException(507, "离线包超过可用磁盘空间")
                    await asyncio.to_thread(stream.write, chunk)
        with upload.open("rb") as source:
            if source.read(4) != b"PK\x03\x04":
                raise HTTPException(422, "无效的 SFK 文件")
        scheduler.uploading = False
        run_id = scheduler.request_import(upload, replace)
        if not run_id:
            raise HTTPException(409, "已有互斥任务正在执行")
        submitted = True
        return {"id": run_id}
    finally:
        if not submitted:
            shutil.rmtree(folder, ignore_errors=True)
