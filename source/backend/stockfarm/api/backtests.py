import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request

from stockfarm.services.backtest.composite import FactorFormConfig, generate_code
from stockfarm.services.backtest.cross_section import Config
from stockfarm.services.backtest.picks import Push, push
from stockfarm.services.backtest.python_runner import compile_strategy, dependencies
from stockfarm.services.backtest.simulation import Strategy, published, snapshot
from stockfarm.services.market.benchmarks import BENCHMARK_INDICES
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.backtests import (
    catalog,
    decode,
    dump,
    now,
    recover,
    series,
)

router = APIRouter(prefix="/api/backtests", tags=["backtests"])


def required(row):
    if row is None:
        raise HTTPException(404, "记录不存在")
    return decode(row)


@router.get("/strategies")
def strategies():
    with catalog(data_directory()) as db:
        return [
            decode(r)
            for r in db.execute("SELECT * FROM strategies ORDER BY updated_at DESC")
        ]


@router.get("/strategies/{sid}")
def strategy(sid: str):
    with catalog(data_directory()) as db:
        return required(
            db.execute("SELECT * FROM strategies WHERE id=?", (sid,)).fetchone()
        )


@router.post("/strategies")
def create(body: Strategy):
    sid = uuid4().hex
    with catalog(data_directory()) as db:
        db.execute(
            "INSERT INTO strategies VALUES(?,?,?,?,?,?,?,?)",
            (
                sid,
                body.name,
                body.mode,
                dump(body.config.model_dump()),
                body.code,
                body.description,
                now(),
                now(),
            ),
        )
    return strategy(sid)


@router.put("/strategies/{sid}")
def update(sid: str, body: Strategy):
    with catalog(data_directory()) as db:
        db.execute(
            "UPDATE strategies SET name=?,mode=?,config_json=?,code=?,description=?,updated_at=? WHERE id=?",
            (
                body.name,
                body.mode,
                dump(body.config.model_dump()),
                body.code,
                body.description,
                now(),
                sid,
            ),
        )
    return strategy(sid)


@router.delete("/strategies/{sid}")
def remove(sid: str):
    with catalog(data_directory()) as db:
        db.execute("DELETE FROM strategies WHERE id=?", (sid,))
    return {"id": sid}


@router.get("/factors")
def factors():
    return published(data_directory())


@router.get("/templates")
def templates():
    keys = list(factors())
    a, b = (keys * 2)[:2] if keys else ["momentum", "value"]
    return [
        {
            "name": "多因子等权",
            "code": f"""def on_rebalance(ctx):
    score = ctx.factor({a!r}).rank() + ctx.factor({b!r}).rank()
    return ctx.select_top(score, 20)
""",
        },
        {
            "name": "沪深 300 均线择时",
            "code": f"""def on_rebalance(ctx):
    if ctx.benchmark() < ctx.benchmark_ma(window=60):
        return {{}}
    return ctx.select_top(ctx.factor({a!r}), 20)
""",
        },
        {
            "name": "止损与换手缓冲",
            "code": f"""def on_bar(ctx):
    keep = {{s: p.weight for s, p in ctx.positions.items() if p.return_pct > -0.08}}
    if len(keep) < len(ctx.positions):
        return keep

def on_rebalance(ctx):
    return ctx.select_top(ctx.factor({a!r}), 20, buffer_n=40)
""",
        },
    ]


@router.get("/sdk")
def sdk():
    return {
        "python": sys.version.split()[0],
        "modules": [
            "math",
            "statistics",
            "numpy",
            "collections",
            "itertools",
            "functools",
        ],
        "limits": "可信本地策略，独立子进程运行并受超时限制。",
        "ctx": {
            "factor(key, *, winsorize=None, neutralize=None, standardize=None, industry_scheme='sw2021')": "返回按证券对齐的因子截面。",
            "factor_history(key, window)": "返回因子矩阵、交易日和证券代码。",
            "price(field='adj_close', window=1)": "返回行情截面或历史矩阵。",
            "market_cap(kind='circ_mv')": "返回流通或总市值截面。",
            "industry(scheme='sw2021')": "返回证券行业名称映射。",
            "benchmark(symbol='000300.SH', field='close', window=1)": "返回基准值或历史序列。",
            "benchmark_ma(symbol='000300.SH', window=60)": "返回基准收盘均值。",
        },
        "requirements": [
            "factors",
            "benchmarks",
            "history_days",
            "price_fields",
            "market_cap",
            "neutralize_size",
            "industries",
        ],
    }


@router.post("/validate")
def validate(body: dict):
    code = body.get("code", "")
    try:
        compile_strategy(code)
        keys, indices, dynamic, requirements = dependencies(code)
        available = published(data_directory())
        missing = sorted(keys - available.keys())
        unsupported = sorted(
            (indices | {body.get("benchmark", "000300.SH")}) - BENCHMARK_INDICES.keys()
        )
        if missing:
            return {"valid": False, "error": f"缺少已发布因子 {missing}"}
        if unsupported:
            return {"valid": False, "error": f"未知基准指数 {unsupported}"}
        if dynamic and requirements is None:
            return {
                "valid": True,
                "dynamic_dependencies": True,
                "requirements": None,
                "warning": "存在动态依赖，兼容模式会加载完整历史与传统面板。",
            }
        return {
            "valid": True,
            "dynamic_dependencies": dynamic,
            "requirements": requirements,
            "factors": sorted(keys),
            "benchmarks": sorted(indices),
        }
    except (SyntaxError, TypeError, ValueError) as exc:
        return {
            "valid": False,
            "error": str(exc),
            "line": getattr(exc, "lineno", None),
            "column": getattr(exc, "offset", None),
        }


@router.post("/generate-code")
def generate(body: dict):
    try:
        return {"code": generate_code(FactorFormConfig(**body.get("form", body)))}
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc


class Submission(Config):
    strategy_id: str


class AsOf(Config):
    as_of: int | None = None


def prepare(sid, selecting=False, day=None):
    row = strategy(sid)
    obj = Strategy(**{k: row[k] for k in Strategy.model_fields})
    try:
        return snapshot(data_directory(), obj, day, selecting)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def register(state, snap):
    return state.processes.register(
        ("今日选股 · " if snap["selecting"] else "策略回测 · ") + snap["name"],
        "策略工作台",
        ["读取面板", "策略撮合", "保存结果"],
        ("backtest",),
    )


def failure_message(run):
    return run.error_message or (run.logs[-1]["message"] if run.logs else "回测中断")


async def execute(state, run, snap, rid):
    root = data_directory()
    try:
        async with state.factors.readers.read():
            if run.stop.is_set():
                run.finish("cancelled", "已取消")
                return
            if rid:
                with catalog(root) as db:
                    db.execute(
                        "UPDATE backtest_runs SET state='running' WHERE id=?", (rid,)
                    )
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / "payload.json"
                path.write_text(dump(snap))
                command = [
                    sys.executable,
                    "-u",
                    "-m",
                    "stockfarm.workers.backtest",
                    str(path),
                    rid,
                ]
                await state.processes.execute(
                    run,
                    command,
                    os.environ.copy(),
                    timeout=snap["config"]["execution"]["timeout"],
                )
                if not rid and run.state == "succeeded":
                    return json.loads(path.read_text())
    except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - persist terminal state
        if run.state not in ("failed", "cancelled", "unknown"):
            run.finish("failed", str(exc) or "服务关闭")
        if isinstance(exc, TimeoutError):
            run.error_message = "策略运行超时"
    finally:
        if rid:
            with catalog(root) as db:
                db.execute(
                    "UPDATE backtest_runs SET state=?,error=?,finished_at=? WHERE id=? AND state IN ('queued','running')",
                    (
                        "cancelled" if run.state == "cancelled" else "failed",
                        failure_message(run),
                        now(),
                        rid,
                    ),
                )


async def shutdown(state):
    for task in list(state.backtests):
        task.cancel()
    await asyncio.gather(*state.backtests, return_exceptions=True)


def initialize(state):
    recover(data_directory())
    state.backtests = set()


@router.post("/runs", status_code=202)
async def submit(request: Request, body: Submission):
    state = request.app.state
    snap = await asyncio.to_thread(prepare, body.strategy_id)
    run = register(state, snap)
    rid = uuid4().hex
    with catalog(data_directory()) as db:
        db.execute(
            "INSERT INTO backtest_runs(id,strategy_id,strategy_name,mode,process_run_id,state,params_snapshot_json,started_at) VALUES(?,?,?,?,?,'queued',?,?)",
            (
                rid,
                body.strategy_id,
                snap["name"],
                snap["mode"],
                run.id,
                dump(snap),
                now(),
            ),
        )
    task = asyncio.create_task(execute(state, run, snap, rid))
    state.backtests.add(task)
    task.add_done_callback(state.backtests.discard)
    return {"run_id": rid, "process_run_id": run.id}


@router.post("/strategies/{sid}/picks")
async def select(request: Request, sid: str, body: AsOf | None = None):
    state = request.app.state
    snap = await asyncio.to_thread(prepare, sid, True, body.as_of if body else None)
    run = register(state, snap)
    result = await execute(state, run, snap, "")
    if result is None:
        raise HTTPException(422, failure_message(run))
    return result


@router.post("/picks/push-watchlist")
def watch(body: Push):
    try:
        return push(data_directory(), body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/runs")
def runs(
    strategy_id: str | None = None,
    page: int = Query(1, ge=1),
    size: int = Query(30, ge=1, le=200),
):
    with catalog(data_directory()) as db:
        args = (strategy_id, strategy_id)
        total = db.execute(
            "SELECT count(*) FROM backtest_runs WHERE ? IS NULL OR strategy_id=?", args
        ).fetchone()[0]
        rows = db.execute(
            "SELECT id,strategy_id,strategy_name,state,started_at,summary_json FROM backtest_runs WHERE ? IS NULL OR strategy_id=? ORDER BY started_at DESC LIMIT ? OFFSET ?",
            (*args, size, (page - 1) * size),
        )
        return {"total": total, "items": [decode(r) for r in rows]}


@router.get("/runs/{rid}")
async def detail(request: Request, rid: str):
    with catalog(data_directory()) as db:
        result = required(
            db.execute("SELECT * FROM backtest_runs WHERE id=?", (rid,)).fetchone()
        )
    run = request.app.state.processes.runs.get(result["process_run_id"])
    if run:
        result.update(step=run.step, events=list(run.logs))
    return result


@router.delete("/runs/{rid}")
def delete(rid: str):
    with catalog(data_directory()) as db:
        if not db.execute(
            "DELETE FROM backtest_runs WHERE id=? AND state NOT IN ('running','queued')",
            (rid,),
        ).rowcount:
            raise HTTPException(409, "记录不存在或仍在运行")
    return {"id": rid}


@router.post("/runs/{rid}/cancel")
async def cancel(request: Request, rid: str):
    result = await detail(request, rid)
    run = request.app.state.processes.runs.get(result["process_run_id"])
    if not run or not run.cancel():
        raise HTTPException(409, "任务已结束或正在提交")
    return {"id": rid}


@router.get("/runs/{rid}/series")
def curves(rid: str):
    with catalog(data_directory()) as db:
        return series(db, rid)


@router.get("/runs/{rid}/trades")
def trades(
    rid: str,
    only_rejected: bool = False,
    symbol: str = "",
    page: int = Query(1, ge=1),
    size: int = Query(100, ge=1, le=500),
):
    with catalog(data_directory()) as db:
        args = (rid, only_rejected, symbol)
        where = " FROM backtest_trades WHERE run_id=? AND (?=0 OR action IN ('BUY_REJECTED','SELL_REJECTED')) AND instr(symbol,?)>0"
        count = db.execute("SELECT count(*)" + where, args).fetchone()[0]
        rows = db.execute(
            "SELECT *" + where + " ORDER BY id LIMIT ? OFFSET ?",
            (*args, size, (page - 1) * size),
        )
        return {"items": [dict(r) for r in rows], "total": count}


@router.get("/runs/{rid}/holdings")
def holdings(rid: str, trade_date: int | None = None):
    with catalog(data_directory()) as db:
        if trade_date is None:
            return [
                r[0]
                for r in db.execute(
                    "SELECT trade_date FROM backtest_holdings WHERE run_id=? ORDER BY trade_date DESC",
                    (rid,),
                )
            ]
        row = db.execute(
            "SELECT holdings_json FROM backtest_holdings WHERE run_id=? AND trade_date=?",
            (rid, trade_date),
        ).fetchone()
        return json.loads(row[0]) if row else []
