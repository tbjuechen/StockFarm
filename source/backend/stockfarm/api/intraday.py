from asyncio import to_thread

from fastapi import APIRouter, HTTPException, Request

from stockfarm.storage.backends.sqlite import connection

router = APIRouter(prefix="/api/intraday")


def listed(path, symbol):
    with connection(path) as db:
        return db.execute(
            """SELECT 1 FROM instruments WHERE symbol=?
            AND asset_type IN ('STOCK','INDEX') AND status='LISTED'""",
            (symbol,),
        ).fetchone()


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
