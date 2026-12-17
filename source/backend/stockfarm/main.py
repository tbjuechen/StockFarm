"""StockFarm API entry point."""

import logging
import os
from asyncio import CancelledError, Event, create_task, to_thread
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from starlette.responses import JSONResponse

from .api import backtests
from .api.daily import router as daily_router
from .api.factors import router as factor_router
from .api.financial import router as financial_router
from .api.intraday import router as intraday_router
from .api.metadata import router
from .api.processes import router as process_router
from .api.watchlists import router as watchlist_router
from .services.processes.manager import ProcessManager
from .services.realtime.intraday import IntradayFeed
from .services.realtime.process import MarketProcess
from .services.realtime.session import MarketHours
from .services.source_health import SourceHealth
from .storage.backends.sqlite import data_directory, initialize_databases
from .storage.repositories.bars.daily import ensure_index
from .storage.repositories.processes import History
from .workers.factors.scheduler import FactorWorker
from .workers.metadata.scheduler import MetadataScheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Wait for every database before accepting requests or starting collectors.
    await to_thread(initialize_databases)
    await to_thread(ensure_index, data_directory())
    history = History(data_directory() / "system.db")
    await to_thread(history.recover)
    backtests.initialize(app.state)
    app.state.source_health = SourceHealth(history)
    app.state.processes = ProcessManager(history)
    app.state.metadata = MetadataScheduler(app.state.processes)
    app.state.market_hours = MarketHours(app.state.metadata.path)
    app.state.feed = IntradayFeed(
        data_directory() / "intraday.db", app.state.market_hours
    )
    app.state.market = MarketProcess(writes=app.state.processes.writes)
    app.state.priority = MarketProcess(
        writes=app.state.processes.writes, feed=app.state.feed
    )
    app.state.market_requests = 0
    app.state.metadata.readers_idle = Event()
    app.state.metadata.readers_idle.set()
    app.state.metadata.collectors = (app.state.market, app.state.priority)

    async def cleanup(close):
        try:
            await close()
        except Exception:
            logging.getLogger(__name__).exception("Application cleanup failed")

    async def stop(task):
        task.cancel()
        with suppress(CancelledError):
            await task

    async with AsyncExitStack() as exits:
        # Register cleanup before startup so partial startup also releases resources.
        exits.push_async_callback(cleanup, app.state.processes.writes.close)
        exits.push_async_callback(cleanup, app.state.market.close)
        exits.push_async_callback(cleanup, app.state.priority.close)
        try:
            await app.state.processes.writes.start()
            if os.getenv("STOCKFARM_MARKET_AUTO", "1") != "0":
                await app.state.market.start()
                await app.state.priority.start()
            app.state.factors = FactorWorker(app.state.metadata)
            app.state.metadata.factors = app.state.factors
            exits.push_async_callback(cleanup, app.state.factors.close_pool)
            factors = create_task(app.state.factors.run())
            worker = create_task(app.state.metadata.run())
            exits.push_async_callback(cleanup, lambda: stop(worker))
            exits.push_async_callback(cleanup, lambda: stop(factors))
            exits.push_async_callback(backtests.shutdown, app.state)
            yield
        finally:
            app.state.metadata.closing = True


app = FastAPI(title="StockFarm", version="0.4.0", lifespan=lifespan)


@app.middleware("http")
async def track_market_requests(request: Request, call_next):
    state = request.app.state
    tracked = request.url.path.startswith("/api/") and not request.url.path.startswith(
        ("/api/processes", "/api/health")
    )
    if not tracked:
        return await call_next(request)
    state.market_requests += 1
    state.metadata.readers_idle.clear()
    try:
        return await call_next(request)
    finally:
        state.market_requests -= 1
        if not state.market_requests:
            state.metadata.readers_idle.set()


@app.middleware("http")
async def check_request_origin(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.method not in {
        "GET",
        "HEAD",
        "OPTIONS",
    }:
        origin = request.headers.get("origin")
        if origin:
            local = {"localhost", "127.0.0.1", "::1"}
            try:
                parsed = urlsplit(origin)
                target = urlsplit(str(request.url))
                same = (
                    parsed.scheme,
                    parsed.hostname,
                    parsed.port or {"http": 80, "https": 443}.get(parsed.scheme),
                ) == (
                    target.scheme,
                    target.hostname,
                    target.port or {"http": 80, "https": 443}.get(target.scheme),
                )
                dev = parsed.hostname in local and target.hostname in local
                allowed = (
                    parsed.scheme in {"http", "https"}
                    and not parsed.username
                    and not parsed.password
                    and (same or dev)
                )
            except ValueError:
                allowed = False
            if not allowed:
                return JSONResponse({"detail": "请求来源不受信任"}, status_code=403)
    return await call_next(request)


async def market_available(request: Request):
    if "offline" in request.app.state.metadata.jobs:
        raise HTTPException(409, "离线初始化正在执行，请在进程管理中查看进度")


for market_router in (
    backtests.router,
    watchlist_router,
    router,
    daily_router,
    intraday_router,
    financial_router,
    factor_router,
):
    app.include_router(market_router, dependencies=[Depends(market_available)])
app.include_router(process_router)


@app.get("/api/health")
async def health():
    """Confirm the API completed startup."""
    return {"status": "ok"}


@app.get("/api/capabilities", dependencies=[Depends(market_available)])
def data_capabilities(request: Request, summary: bool = False):
    from .services.capabilities import capabilities

    return capabilities(request.app.state.metadata.path.parent, summary=summary)
