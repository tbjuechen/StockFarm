from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request

from stockfarm.providers.eastmoney.f10 import TABLES
from stockfarm.services.backfill.options import FinancialBackfill as Backfill
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.financial import browse, reports
from stockfarm.workers.metadata.scheduler import SHANGHAI

router = APIRouter(prefix="/api/financial", tags=["financial"])


@router.post("/backfill", status_code=202)
async def backfill(request: Request, body: Backfill):
    scheduler = request.app.state.metadata
    if not body.start <= body.end <= datetime.now(SHANGHAI).year:
        raise HTTPException(422, "请检查起止年份")
    with connection(scheduler.path) as db:
        if not db.execute(
            "SELECT 1 FROM instruments WHERE asset_type='STOCK' LIMIT 1"
        ).fetchone():
            raise HTTPException(409, "请先同步证券资料")
    run_id = scheduler.request_financial(body)
    if not run_id:
        raise HTTPException(409, "已有互斥任务正在运行")
    return {"id": run_id}


@router.get("/status")
def status(request: Request):
    with connection(request.app.state.metadata.path.parent / "financial.db") as db:
        batches, matched, stamp = db.execute(
            "SELECT count(*),sum(matched_count),max(updated_at) FROM financial_imports"
        ).fetchone()
    return {
        "year": datetime.now(SHANGHAI).year,
        "tables": len(TABLES),
        "batches": batches,
        "matched": matched or 0,
        "updated": stamp,
    }


@router.get("/reports/{symbol}")
def read_reports(
    request: Request,
    symbol: str,
    period: int | None = Query(None, ge=19900101, le=99991231),
):
    return reports(request.app.state.metadata.path.parent, symbol.upper(), period)


@router.get("/market")
def market_reports(
    request: Request,
    period: int | None = Query(None, ge=19900101, le=99991231),
    q: str = Query("", max_length=80),
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=50),
):
    return browse(request.app.state.metadata.path.parent, period, q, offset, limit)
