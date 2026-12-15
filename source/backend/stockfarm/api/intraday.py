from asyncio import to_thread

from fastapi import APIRouter, HTTPException, Request

from stockfarm.storage.repositories.instruments.catalog import listed

router = APIRouter(prefix="/api/intraday")


@router.post("/{symbol}/heartbeat")
async def heartbeat(request: Request, symbol: str, version: str = ""):
    state = request.app.state
    symbol = symbol.upper()
    state.feed.expire()
    if symbol not in state.feed.active and not await to_thread(
        listed, state.metadata.path, symbol
    ):
        raise HTTPException(404, "未找到在市标的")
    return await state.feed.heartbeat(symbol, version)


@router.post("/override")
async def override(request: Request, enabled: bool, priority: bool = False):
    state = request.app.state
    await state.feed.update_session()
    if enabled and not state.feed.closed:
        raise HTTPException(409, "交易时段已自动开启采集")
    process = state.priority if priority else state.market
    process.set_manual(enabled)
    return process.summary()


@router.get("/{symbol}/history")
def history(request: Request, symbol: str, day: int | None = None):
    from stockfarm.storage.repositories import minutes

    return minutes.history(
        request.app.state.metadata.path.parent / "intraday.db", symbol.upper(), day
    )
