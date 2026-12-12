from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix="/api/processes", tags=["processes"])


def find(request, run_id):
    run = request.app.state.processes.runs.get(run_id)
    if run is None:
        raise HTTPException(404, "任务不存在或历史记录已过期")
    return run


@router.get("")
async def processes(request: Request):
    return [
        run.summary() for run in reversed(request.app.state.processes.runs.values())
    ]


@router.get("/{run_id}")
async def detail(request: Request, run_id: str):
    run = find(request, run_id)
    return {**run.summary(), "logs": list(run.logs)}


@router.post("/{run_id}/cancel", status_code=202)
async def cancel(request: Request, run_id: str):
    run = find(request, run_id)
    if not run.cancel():
        raise HTTPException(409, "任务已结束或已获准提交，无法取消")
    return run.summary()
