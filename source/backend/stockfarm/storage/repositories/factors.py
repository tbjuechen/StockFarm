"""Factor registry. Mutations take a short catalog write lock."""

import json
import sqlite3
from contextlib import contextmanager
from hashlib import sha256
from time import time_ns
from uuid import uuid4

from stockfarm.services.factors.formula import (
    FIELDS,
    KEY,
    QLIB_FIELDS,
    RESERVED,
    FormulaError,
    parse,
)
from stockfarm.storage.backends.sqlite import connection


def now():
    return time_ns() // 1_000_000


def uid():
    return uuid4().hex


@contextmanager
def catalog(root, write=False):
    with connection(root / "factors.db") as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def one(db, sql, args=()):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise KeyError("因子或版本不存在")
    return dict(row)


def defaults(db):
    return dict(
        db.execute(
            "SELECT key,default_version_id FROM factors WHERE default_version_id IS NOT NULL AND archived=0"
        )
    )


def dependencies(db, version):
    return dict(
        db.execute(
            """SELECT v.key,v.id FROM factor_dependencies d JOIN factor_versions v ON v.id=d.dependency WHERE d.version_id=?""",
            (version,),
        )
    )


def describe(db, formula, key=None, bindings=None):
    known = defaults(db) if bindings is None else bindings
    if key and (not KEY.fullmatch(key) or key in RESERVED):
        raise FormulaError("标识无效或与字段、算子重名")
    tree = parse(formula, set(known) | ({key} if key else set()))
    refs = tree.names - set(FIELDS)
    if key in refs:
        raise FormulaError(f"循环引用 {key} → {key}")
    bound = {k: known[k] for k in sorted(refs)}
    nodes = 0
    cross = False
    qlib = False

    def visit(expr, links, path):
        nonlocal nodes, cross, qlib
        nodes += sum(1 for _ in expr.walk())
        if nodes > 4096 or len(path) > 64:
            raise FormulaError("依赖过多")
        cross |= expr.cross
        qlib |= bool(expr.names.intersection(QLIB_FIELDS))

        def lookback(n):
            if n.op == "name" and n.value in links:
                name = n.value
                if name in path:
                    raise FormulaError("循环引用 " + " → ".join([*path, name]))
                v = links[name]
                child = one(
                    db,
                    "SELECT formula FROM factor_versions WHERE id=? AND key=?",
                    (v, name),
                )
                edges = dependencies(db, v)
                return visit(parse(child["formula"], edges), edges, [*path, name])
            extra = n.history - max((a.history for a in n.args), default=0)
            return extra + max((lookback(a) for a in n.args), default=0)

        return lookback(expr)

    history = visit(tree, bound, [key] if key else [])
    if history > 2500:
        raise FormulaError("展开依赖后回看超过 2500 天")
    return {
        "bindings": bound,
        "history": history,
        "cross": cross,
        "qlib": qlib,
        "nodes": nodes,
    }


def enqueue(
    db, version, mode="incremental", request_key=None, digest=None, target=None
):
    job = uid()
    db.execute(
        """INSERT INTO factor_jobs(id,version_id,mode,state,request_key,digest,created_at,target)
        VALUES(?,?,?,'queued',?,?,?,?)""",
        (job, version, mode, request_key, digest, now(), target),
    )
    return job


def job_info(db, job):
    return one(
        db,
        """SELECT j.id job_id, v.key, j.version_id,j.state,j.run_id,j.error,j.mode,j.created_at
        FROM factor_jobs j JOIN factor_versions v ON v.id=j.version_id WHERE j.id=?""",
        (job,),
    )


def register(
    db,
    key,
    name,
    formula,
    bindings,
    auto_update=True,
    base=None,
    request_key=None,
    *,
    preserve=None,
    source_type=None,
):
    if source_type is not None and source_type not in {"academic", "classic", "custom"}:
        raise ValueError("未知因子来源")
    identity = [key, name, formula, bindings, auto_update, base]
    if source_type is not None:
        identity.append(source_type)
    digest = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    prior = db.execute(
        "SELECT id,digest FROM factor_jobs WHERE request_key=?", (request_key,)
    ).fetchone()
    if prior:
        if prior["digest"] != digest:
            raise ValueError("幂等键已用于其他请求")
        return job_info(db, prior["id"])
    if not name.strip() or not key:
        raise FormulaError("请输入名称和标识")
    known = defaults(db) | (preserve or {})
    if any(known.get(k) != v for k, v in bindings.items()):
        raise ValueError("引用版本已变化，请重新校验")
    if describe(db, formula, key, known)["bindings"] != bindings:
        raise ValueError("上游绑定不匹配，请重新校验")
    latest = db.execute(
        "SELECT id,revision FROM factor_versions WHERE key=? ORDER BY revision DESC LIMIT 1",
        (key,),
    ).fetchone()
    if (latest["id"] if latest else None) != base:
        raise ValueError("标识已存在或版本已变化")
    if not latest:
        db.execute(
            "INSERT INTO factors(key,name,auto_update,source_type) VALUES(?,?,?,?)",
            (key, name, auto_update, source_type or "custom"),
        )
    elif source_type is not None:
        db.execute("UPDATE factors SET source_type=? WHERE key=?", (source_type, key))
    version = uid()
    db.execute(
        "INSERT INTO factor_versions(id,key,revision,formula) VALUES(?,?,?,?)",
        (version, key, latest["revision"] + 1 if latest else 1, formula),
    )
    db.executemany(
        "INSERT INTO factor_dependencies VALUES(?,?)",
        ((version, v) for v in bindings.values()),
    )
    return job_info(db, enqueue(db, version, "full", request_key, digest))


def slots(db, securities):
    mapping = dict(db.execute("SELECT security_id,slot_id FROM security_slots"))
    start = max(mapping.values(), default=-1) + 1
    added = {
        k: i for i, k in enumerate(sorted(set(securities) - mapping.keys()), start)
    }
    db.executemany("INSERT INTO security_slots VALUES(?,?)", added.items())
    return mapping | added


def versions(db):
    return [
        dict(row)
        for row in db.execute("""
        SELECT v.*,f.source_type,f.name,f.auto_update,f.archived,f.default_version_id,r.first_date,r.last_date,r.cursor,r.upstream,
            j.id job_id,j.run_id,j.state,j.error
        FROM factor_versions v JOIN factors f USING(key)
        LEFT JOIN factor_releases r ON r.id=v.current_release
        LEFT JOIN factor_jobs j ON j.rowid=(SELECT rowid FROM factor_jobs WHERE version_id=v.id ORDER BY rowid DESC LIMIT 1)
        ORDER BY v.rowid DESC""")
    ]


def stale_versions(items, status):
    """Propagate changed inputs and republished upstreams through pinned versions."""
    versions = {v["id"]: v for v in items}
    target = json.dumps(status["input_cursor"])
    stale = set()
    # Registration only allows binding to already published (older) versions.
    for item in reversed(items):
        if (
            item["cursor"] != target
            or item["first_date"] != status["ready_start"]
            or item["last_date"] != status["latest_available"]
            or any(
                dep in stale or versions[dep]["current_release"] != release
                for dep, release in json.loads(item["upstream"] or "{}").items()
            )
        ):
            stale.add(item["id"])
    return stale


def remove(db, key, version=None):
    ids = [
        r[0]
        for r in db.execute(
            "SELECT id FROM factor_versions WHERE key=? AND (? IS NULL OR id=?)",
            (key, version, version),
        )
    ]
    if not ids:
        raise KeyError(key)
    if (
        version
        and db.execute(
            "SELECT 1 FROM factors WHERE default_version_id=?", (version,)
        ).fetchone()
    ):
        raise ValueError("默认版本不能单独删除")
    for v in ids:
        refs = [
            r[0]
            for r in db.execute(
                "SELECT key FROM factor_dependencies d JOIN factor_versions v ON v.id=d.version_id WHERE dependency=?",
                (v,),
            )
        ]
        if refs:
            raise ValueError("存在下游引用 " + ", ".join(refs))
        if db.execute(
            "SELECT 1 FROM factor_jobs WHERE version_id=? AND state IN ('queued','blocked','running','committing')",
            (v,),
        ).fetchone():
            raise ValueError("仍有活动任务")
    db.executemany("INSERT INTO pending_delete VALUES(?)", ((v,) for v in ids))
    db.executemany("DELETE FROM factor_versions WHERE id=?", ((v,) for v in ids))
    db.execute(
        "DELETE FROM factors WHERE key=? AND NOT EXISTS(SELECT 1 FROM factor_versions WHERE key=?)",
        (key, key),
    )
