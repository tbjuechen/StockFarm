import asyncio
import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from stockfarm.services.backfill.schedule import Schedule
from stockfarm.storage.repositories.instruments.metadata import backfill_readiness

router = APIRouter(prefix="/api/processes", tags=["processes"])


@router.get("")
def processes(request: Request):
    return request.app.state.processes.history.page()["items"]


@router.get("/history")
async def history(
    request: Request,
    scope: Literal["all", "active", "finished"] = "all",
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    performance: bool = False,
):
    manager = request.app.state.processes
    page = await asyncio.to_thread(manager.history.page, scope, limit, offset)
    scheduler = request.app.state.metadata
    page["ready"] = (
        await asyncio.to_thread(backfill_readiness, scheduler.path)
        if "offline" not in scheduler.jobs
        else {"daily": False, "financial": False}
    )
    page["pipeline_busy"] = scheduler.blocked("bootstrap")
    page["market_busy"] = scheduler.blocked("metadata")
    page["financial_busy"] = scheduler.blocked("f10")
    page["busy_sources"] = [
        source for source in ("tdx", "qlib", "baostock") if scheduler.blocked(source)
    ]
    if performance:
        page["performance"] = await asyncio.to_thread(manager.performance.snapshot)
        feed = request.app.state.feed
        if "offline" not in scheduler.jobs:
            await feed.update_session()
        page["resident"] = {
            "api_pid": os.getpid(),
            "writer": manager.writes.status(),
            "intraday": feed.summary(),
            "market": request.app.state.market.summary(),
            "priority": request.app.state.priority.summary(),
        }
    return page


@router.get("/schedule")
async def schedule(request: Request):
    scheduler = request.app.state.metadata
    return {"settings": scheduler.settings, "enabled": scheduler.enabled}


@router.put("/schedule")
async def configure(request: Request, settings: Schedule):
    request.app.state.metadata.configure(settings)
    return await schedule(request)


@router.get("/{run_id}")
def detail(request: Request, run_id: str):
    result = request.app.state.processes.history.detail(run_id)
    if result is None:
        raise HTTPException(404, "任务不存在")
    return result


@router.post("/{run_id}/cancel", status_code=202)
async def cancel(request: Request, run_id: str):
    manager = request.app.state.processes
    run = manager.runs.get(run_id)
    if run is None:
        if await asyncio.to_thread(manager.history.detail, run_id):
            raise HTTPException(409, "历史任务已结束")
        raise HTTPException(404, "任务不存在")
    if not run.cancel():
        raise HTTPException(409, "任务已结束或已获准提交，无法取消")
    return run.summary()
