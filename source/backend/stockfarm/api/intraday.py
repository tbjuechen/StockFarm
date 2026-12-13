from asyncio import to_thread

from fastapi import APIRouter, HTTPException, Request

from stockfarm.storage.repositories.instruments.catalog import listed

router = APIRouter(prefix="/api/intraday")


@router.post("/{symbol}/heartbeat")
async def heartbeat(request: Request, symbol: str, version: str = ""):
    state = request.app.state
    symbol = symbol.upper()
    if symbol not in state.feed.active and not await to_thread(
        listed, state.metadata.path, symbol
    ):
        raise HTTPException(404, "未找到在市标的")
    opened = await state.market_hours.is_open()
    return state.feed.heartbeat(symbol, version, closed=not opened)


@router.post("/override")
async def override(request: Request, enabled: bool):
    feed = request.app.state.feed
    await feed.update_session()
    if enabled and not feed.closed:
        raise HTTPException(409, "交易时段已自动开启分时同步")
    feed.set_manual(enabled)
    return feed.summary()
