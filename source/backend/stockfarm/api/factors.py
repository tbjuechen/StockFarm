"""Local factor research endpoints. Only the service can select worker commands."""

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from stockfarm.services.factors import builtin, library, operators, panel_cache, presets
from stockfarm.services.factors.backtest import HORIZONS
from stockfarm.services.factors.diagnosis import diagnosis
from stockfarm.services.factors.engine import debug_operator
from stockfarm.services.factors.formula import (
    CROSS,
    FIELDS,
    POINT,
    WINDOW,
    FormulaError,
    parse,
)
from stockfarm.services.factors.market import calendar
from stockfarm.services.factors.results import collect, values
from stockfarm.storage.repositories import factors as reg
from stockfarm.storage.repositories.bars.daily import store


async def errors():
    try:
        yield
    except FormulaError as exc:
        raise HTTPException(422, exc.detail) from exc
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(408, "试算超过 15 秒") from exc


router = APIRouter(
    prefix="/api/factors", tags=["factors"], dependencies=[Depends(errors)]
)


class Formula(BaseModel):
    formula: str = Field(min_length=1, max_length=4096)
    key: str | None = None


class Preview(Formula):
    symbol: str | None = None
    day: int | None = None
    start: int | None = None
    end: int | None = None


class Definition(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    formula: str = Field(min_length=1, max_length=4096)
    bindings: dict[str, str] = Field(default_factory=dict)
    auto_update: bool = True
    source_type: Literal["academic", "classic", "custom"] | None = None
    base: str | None = None


class Patch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    auto_update: bool | None = None
    archived: bool | None = None


class Job(BaseModel):
    version_id: str | None = None
    mode: Literal["incremental", "full", "resume"] = "incremental"


class BenchmarkRequest(BaseModel):
    template_id: Literal["light", "medium", "heavy"] = "medium"
    months: Literal[0, 12, 36, 60] = 12
    factor_count: int = Field(default=1, ge=1, le=100)
    include_write: bool = True
    use_cache: bool = True


class PoolConfig(BaseModel):
    pool_size: int = Field(ge=1, le=16)


@router.get("/readiness")
def readiness(request: Request):
    worker = request.app.state.factors
    with store(worker.root) as db:
        return calendar(db)[1] | {
            "auto": worker.auto,
            "busy": worker.busy(),
            "cache_warming": worker.cache_warming,
        }


def check_ready(worker):
    with store(worker.root) as db:
        db.execute("BEGIN")
        status = calendar(db)[1]
        if not status["ready"]:
            raise ValueError(status["message"])


class Operator(BaseModel):
    source: str = Field(min_length=1, max_length=2048)
    label: str = Field(min_length=1, max_length=80)
    base: str | None = None


class OperatorDebug(BaseModel):
    symbol: str = Field(default="600000.SH", min_length=1, max_length=32)
    operator: str | None = Field(default=None, min_length=1, max_length=64)
    source: str | None = Field(default=None, min_length=1, max_length=2048)
    fields: list[str] = Field(default_factory=list, max_length=2)
    window: int = Field(default=20, ge=1, le=1250)
    limit_days: Literal[0, 250, 750] = 0


@router.post("/catalog/operators")
def save_operator(request: Request, body: Operator):
    return operators.save(request.app.state.factors.root, **body.model_dump())


@router.post("/catalog/operators/debug")
async def debug_operator_endpoint(request: Request, body: OperatorDebug):
    worker = request.app.state.factors
    return await worker.readers.run_read(
        debug_operator,
        worker.root,
        body.symbol,
        operator=body.operator,
        source=body.source,
        fields=body.fields,
        window=body.window,
        limit_days=body.limit_days,
    )


@router.delete("/catalog/operators/{key}")
def remove_operator(request: Request, key: str):
    rules = operators.read(request.app.state.factors.root)
    if key not in rules:
        raise KeyError(key)
    # Published versions persist expanded formulas and remain independent of the catalog.
    operators.remove(request.app.state.factors.root, key)
    return {"key": key}


@router.get("/catalog")
def catalog(request: Request):
    with reg.catalog(request.app.state.factors.root) as db:
        references = {}
        operator_references = {}
        for row in db.execute("SELECT v.key,v.id,v.formula FROM factor_versions v"):
            try:
                tree = parse(row["formula"], reg.dependencies(db, row["id"]))
            except FormulaError:
                continue
            for operator in {n.op for n in tree.walk()} - {"name", "number"}:
                operator_references.setdefault(operator, set()).add(row["key"])
            for identifier in tree.names:
                references.setdefault(identifier, set()).add(row["key"])
        return {
            "examples": presets.EXAMPLES,
            "derived_fields": [
                item.model_dump() for item in library.defaults().derived_fields
            ],
            **library.sources(db),
            "fields": FIELDS,
            "system": builtin.catalog(),
            "numpy": {k: arity for k, (_, arity) in builtin.NUMPY.items()},
            "custom": operators.read(request.app.state.factors.root, db),
            "signatures": {k: operators.signature(k) for k in operators.SYSTEM},
            "operators": POINT + CROSS + WINDOW,
            "factors": reg.defaults(db),
            "references": {key: sorted(value) for key, value in references.items()},
            "operator_references": {
                key: sorted(value) for key, value in operator_references.items()
            },
        }


@router.get("/library")
def export_library(request: Request):
    return library.export(request.app.state.factors.root)


@router.get("/library/defaults")
def default_library():
    return library.defaults().model_dump()


@router.post("/library/import")
async def import_library(request: Request):
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > library.MAX_BYTES:
            raise HTTPException(413, "因子库 JSON 不能超过 2 MiB")
    try:
        document = library.Library.model_validate_json(bytes(chunks))
    except ValidationError as exc:
        first = exc.errors(include_context=False, include_input=False)[0]
        raise HTTPException(422, "因子库 JSON 无效 " + first["msg"]) from exc
    result = await asyncio.to_thread(
        library.load, request.app.state.factors.root, document
    )
    request.app.state.factors.wake.set()
    return result


@router.post("/library/initialize")
async def initialize_library(request: Request):
    result = await asyncio.to_thread(
        library.load, request.app.state.factors.root, library.defaults()
    )
    request.app.state.factors.wake.set()
    return result


@router.post("/validate")
def validate(request: Request, body: Formula):
    with reg.catalog(request.app.state.factors.root) as db:
        return reg.describe(
            db,
            operators.expand(
                body.formula, operators.read(request.app.state.factors.root)
            ),
            body.key,
        )


@router.post("/preview")
async def preview(request: Request, body: Preview):
    worker = request.app.state.factors
    if worker.previewing:
        raise HTTPException(429, "试算繁忙")
    body.formula = operators.expand(body.formula, operators.read(worker.root))
    validate(request, body)
    async with worker.readers.read():
        return await worker.preview(body.model_dump())


@router.get("")
def index(request: Request):
    worker = request.app.state.factors
    with store(worker.root) as market, reg.catalog(worker.root) as db:
        items = reg.versions(db)
        stale = reg.stale_versions(items, calendar(market)[1])
        for v in items:
            v["bindings"] = reg.dependencies(db, v["id"])
            v["stale"] = v["id"] in stale
            if v["current_release"]:
                v["coverage"] = reg.one(
                    db,
                    """SELECT json_extract(stats,'$.coverage[#-1].valid') valid,
                    json_extract(stats,'$.coverage[#-1].expected') expected FROM coverage_months c JOIN release_months m
                    ON c.id=m.block_id WHERE release_id=? ORDER BY m.month DESC LIMIT 1""",
                    (v["current_release"],),
                )
        return {"items": items}


async def create(request, body, token):
    worker = request.app.state.factors
    await asyncio.to_thread(check_ready, worker)
    body.formula = operators.expand(body.formula, operators.read(worker.root))
    with reg.catalog(worker.root, True) as db:
        info = reg.register(db, **body.model_dump(), request_key=token)
    worker.wake.set()
    return info


@router.post("", status_code=202)
async def register(
    request: Request,
    body: Definition,
    idempotency_key: str = Header(min_length=1, max_length=128),
):
    if body.base:
        raise ValueError("新版请使用版本接口")
    return await create(request, body, idempotency_key)


@router.post("/{key}/versions", status_code=202)
async def version(
    request: Request,
    key: str,
    body: Definition,
    idempotency_key: str = Header(min_length=1, max_length=128),
):
    if body.key != key or not body.base:
        raise ValueError("请指定原版本")
    return await create(request, body, idempotency_key)


@router.get("/{key}/topology")
def topology(request: Request, key: str, version_id: str | None = None):
    """Return the direct formula topology for one factor version.

    Factor references remain leaf nodes. Clients can navigate to their own
    topology endpoint instead of receiving a recursively expanded graph.
    """
    with reg.catalog(request.app.state.factors.root) as db:
        row = db.execute(
            "SELECT v.*, f.name FROM factor_versions v JOIN factors f USING(key) "
            "WHERE v.key=? AND (? IS NULL OR v.id=?) ORDER BY v.revision DESC LIMIT 1",
            (key, version_id, version_id),
        ).fetchone()
        if row is None:
            raise KeyError("因子或版本不存在")
        version = dict(row)
        bindings = reg.dependencies(db, version["id"])
        tree = parse(version["formula"], bindings)
        versions = {v["id"]: v for v in reg.versions(db)}
        with store(request.app.state.factors.root) as market:
            stale_ids = reg.stale_versions(list(versions.values()), calendar(market)[1])

        def health(ident):
            v = versions.get(ident)
            if (
                not v
                or not v.get("current_release")
                or v.get("state") == "failed"
                or v.get("archived")
            ):
                return "unavailable"
            return "stale" if ident in stale_ids else "normal"

        status = health(version["id"])
        nodes = [
            {
                "id": "factor:" + key,
                "type": "factor",
                "label": version["name"],
                "key": key,
                "version_id": version["id"],
                "revision": version["revision"],
                "status": status,
            }
        ]
        edges = []
        seen = {nodes[0]["id"]}
        seq = 0

        def add(node, parent):
            nonlocal seq
            if node.op == "name":
                if node.value in FIELDS:
                    ident = "field:" + node.value
                    item = {
                        "id": ident,
                        "type": "field",
                        "label": node.value,
                        "key": node.value,
                    }
                elif node.value in bindings:
                    dep = db.execute(
                        "SELECT v.key,f.name,v.revision FROM factor_versions v JOIN factors f USING(key) WHERE v.id=?",
                        (bindings[node.value],),
                    ).fetchone()
                    ident = "factor:" + node.value + ":" + bindings[node.value]
                    item = {
                        "id": ident,
                        "type": "factor",
                        "label": dep["name"] if dep else node.value,
                        "key": node.value,
                        "version_id": bindings[node.value],
                        "revision": dep["revision"] if dep else None,
                        "status": health(bindings[node.value]),
                    }
                else:
                    return
            elif node.op == "number":
                seq += 1
                ident = f"constant:{seq}"
                item = {"id": ident, "type": "constant", "label": str(node.value)}
            else:
                seq += 1
                ident = f"operator:{seq}"
                item = {
                    "id": ident,
                    "type": "operator",
                    "label": node.op.upper()
                    + (f"({node.value})" if node.value else ""),
                    "operator": node.op,
                }
            if ident not in seen:
                seen.add(ident)
                nodes.append(item)
            edges.append({"source": ident, "target": parent})
            if item["type"] == "operator":
                for child in node.args:
                    add(child, ident)

        add(tree, "factor:" + key)
        return {"root": nodes[0], "nodes": nodes, "edges": edges}


@router.get("/benchmark/status")
async def benchmark_status(request: Request):
    worker = request.app.state.factors
    return await asyncio.to_thread(worker.benchmark.snapshot)


@router.post("/benchmark/run", status_code=202)
async def benchmark_run(request: Request, body: BenchmarkRequest):
    worker = request.app.state.factors
    return await worker.benchmark.start(
        body.template_id,
        months=body.months,
        factor_count=body.factor_count,
        include_write=body.include_write,
        use_cache=body.use_cache,
    )


@router.post("/benchmark/cancel", status_code=202)
async def benchmark_cancel(request: Request):
    worker = request.app.state.factors
    return await worker.benchmark.cancel()


@router.put("/benchmark/pool")
async def benchmark_pool(request: Request, body: PoolConfig):
    worker = request.app.state.factors
    await worker.resize_pool(body.pool_size)
    return await asyncio.to_thread(worker.benchmark.snapshot)


@router.get("/jobs/{job}")
def job_info(request: Request, job: str):
    worker = request.app.state.factors
    with reg.catalog(worker.root) as db:
        info = reg.job_info(db, job)
    run = worker.manager.runs.get(info.get("run_id"))
    if run is not None:
        transfer = run.transfers.get(run.step)
        percent = None
        if run.state in ("succeeded", "committing"):
            percent = 100
        elif transfer and transfer.get("total"):
            percent = min(
                100,
                int(transfer["rows"] * 1000 // transfer["total"]) / 10,
            )
        stage = (
            run.stages[run.step]
            if run.step < len(run.stages)
            else run.stages[-1]
            if run.stages
            else ""
        )
        info["progress"] = {
            "stage": stage,
            "percent": percent,
            "message": run.logs[-1]["message"] if run.logs else "",
        }
    return info


@router.post("/jobs/{job}/cancel", status_code=202)
async def cancel(request: Request, job: str):
    worker = request.app.state.factors
    with reg.catalog(worker.root, True) as db:
        item = reg.job_info(db, job)
        if item["state"] in ("queued", "blocked"):
            db.execute("UPDATE factor_jobs SET state='cancelled' WHERE id=?", (job,))
        else:
            run = worker.manager.runs.get(item["run_id"])
            if not run or not run.cancel():
                raise ValueError("任务已结束或已获准提交")
        return reg.job_info(db, job)


@router.post("/{key}/jobs", status_code=202)
async def enqueue(request: Request, key: str, body: Job):
    worker = request.app.state.factors
    await asyncio.to_thread(check_ready, worker)
    with reg.catalog(worker.root, True) as db:
        v = reg.one(
            db,
            "SELECT id FROM factor_versions WHERE key=? AND (? IS NULL OR id=?) ORDER BY revision DESC LIMIT 1",
            (key, body.version_id, body.version_id),
        )
        existing = db.execute(
            """SELECT id,mode,state FROM factor_jobs
            WHERE version_id=? AND state IN ('queued','blocked','running','committing')
            ORDER BY rowid DESC LIMIT 1""",
            (v["id"],),
        ).fetchone()
        if existing:
            if (
                body.mode == "full"
                and existing["mode"] != "full"
                and existing["state"] in ("queued", "blocked")
            ):
                db.execute(
                    "UPDATE factor_jobs SET mode='full' WHERE id=?", (existing["id"],)
                )
            info = reg.job_info(db, existing["id"])
        else:
            info = reg.job_info(db, reg.enqueue(db, v["id"], body.mode))
    worker.wake.set()
    return info


@router.post("/maintenance/gc")
async def gc(request: Request, execute: bool = False):
    worker = request.app.state.factors
    if worker.has_active():
        raise ValueError("计算中，暂不能回收")
    async with worker.lock, worker.readers.exclusive():
        return await asyncio.to_thread(collect, worker.root, execute)


@router.post("/maintenance/reconcile", status_code=202)
async def reconcile(request: Request):
    worker = request.app.state.factors
    await asyncio.to_thread(check_ready, worker)
    async with worker.lock, worker.readers.exclusive():
        await asyncio.to_thread(panel_cache.remove_files, worker.root)
        with reg.catalog(worker.root, True) as db:
            jobs = []
            for (version,) in db.execute(
                "SELECT id FROM factor_versions ORDER BY rowid"
            ):
                existing = db.execute(
                    "SELECT id FROM factor_jobs WHERE version_id=? AND state IN ('queued','blocked') ORDER BY rowid DESC LIMIT 1",
                    (version,),
                ).fetchone()
                if existing:
                    job = existing[0]
                    db.execute("UPDATE factor_jobs SET mode='full' WHERE id=?", (job,))
                else:
                    job = reg.enqueue(db, version, "full")
                jobs.append(job)
    worker.wake.set()
    return {"jobs": jobs}


@router.post("/diagnosis/prepare", status_code=202)
async def prepare_diagnosis(request: Request):
    worker = request.app.state.factors
    await asyncio.to_thread(check_ready, worker)
    jobs = await asyncio.to_thread(presets.prepare, worker.root)
    if jobs:
        worker.wake.set()
    return jobs


@router.get("/diagnosis/stock/{symbol}")
@router.post("/diagnosis/stock/{symbol}")
async def stock_diagnosis(
    request: Request,
    symbol: str,
    pool: str = "all",
    horizon: int = 5,
    page: int = Query(0, ge=0),
):
    if horizon not in HORIZONS:
        raise ValueError("持有期无效")
    worker = request.app.state.factors
    if request.method == "POST":
        return await worker.readers.run_read(
            diagnosis,
            worker.root,
            symbol,
            pool,
            horizon,
            page,
            fill=True,
            serial_lock=worker.diagnosis_lock,
        )
    return await asyncio.to_thread(diagnosis, worker.root, symbol, pool, horizon, page)


@router.get("/{key}/values")
async def query(
    request: Request,
    key: str,
    symbol: str | None = None,
    day: int | None = None,
    start: int | None = None,
    end: int | None = None,
    release_id: str | None = None,
    version_id: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=500),
):
    worker = request.app.state.factors
    return await worker.readers.run_read(
        values,
        worker.root,
        key,
        symbol.upper() if symbol else None,
        start,
        end,
        day,
        release_id,
        version_id,
        offset,
        limit,
    )


@router.get("/{key}")
def detail(request: Request, key: str):
    items = index(request)["items"]
    versions = [v for v in items if v["key"] == key]
    if not versions:
        raise KeyError(key)
    return {
        "versions": versions,
        "dependents": [v for v in items if key in v["bindings"]],
        "references": [v for v in items if key in v["bindings"]],
    }


@router.patch("/{key}")
async def patch(request: Request, key: str, body: Patch):
    worker = request.app.state.factors
    with reg.catalog(worker.root, True) as db:
        reg.one(db, "SELECT key FROM factors WHERE key=?", (key,))
        db.execute(
            """UPDATE factors SET name=coalesce(?,name),auto_update=coalesce(?,auto_update),
            archived=coalesce(?,archived) WHERE key=?""",
            (body.name, body.auto_update, body.archived, key),
        )
    worker.wake.set()
    return {"key": key}


@router.post("/{key}/upgrade-dependents", status_code=202)
async def upgrade(request: Request, key: str, selected: list[str]):
    worker = request.app.state.factors
    await asyncio.to_thread(check_ready, worker)
    with reg.catalog(worker.root, True) as db:
        defaults = reg.defaults(db)
        if key not in defaults:
            raise ValueError("该因子暂无可升级的默认版本")
        jobs = []
        for name in dict.fromkeys(selected):
            if name not in defaults:
                raise ValueError(f"{name} 已归档或尚无默认版本")
            v = reg.one(
                db,
                """SELECT v.*,f.name factor_name FROM factor_versions v
                JOIN factors f USING(key) WHERE v.id=?""",
                (defaults[name],),
            )
            bindings = reg.dependencies(db, v["id"])
            if key not in bindings or bindings[key] == defaults[key]:
                raise ValueError(f"{name} 未引用该因子的旧版本")
            bindings[key] = defaults[key]
            jobs.append(
                reg.register(
                    db,
                    name,
                    v["factor_name"],
                    v["formula"],
                    bindings,
                    base=v["id"],
                    preserve={k: b for k, b in bindings.items() if k != key},
                )
            )
    worker.wake.set()
    return {"jobs": jobs}


@router.delete("/{key}/versions/{version_id}")
@router.delete("/{key}")
async def remove(request: Request, key: str, version_id: str | None = None):
    worker = request.app.state.factors
    if worker.has_active():
        raise ValueError("计算中，暂不能删除")
    async with worker.lock, worker.readers.exclusive():
        with reg.catalog(worker.root, True) as db:
            reg.remove(db, key, version_id)
        return await asyncio.to_thread(collect, worker.root, True)
