"""Built-in stock diagnosis formulas: key, name, expression, category."""

from stockfarm.storage.repositories import factors as registry

from .library import defaults

_default = defaults()
EXAMPLES = [
    ["return_open", "回测用后复权开盘价", "adj_open", "基准"],
    *[
        [item.key, item.name, item.formula, _default.factor_sources[item.source_type]]
        for item in _default.factors
    ],
]


def missing(versions):
    active = {
        "".join(v["formula"].lower().split())
        for v in versions
        if not v["archived"]
        and not v["key"].startswith("field_")
        and v["id"] == v["default_version_id"]
    }
    by_key = {v["key"]: v for v in reversed(versions)}
    for key, name, formula, _ in EXAMPLES:
        if key in {"ma_5", "ma_20"} or formula.lower() in active:
            continue
        current = by_key.get(key)
        if current and (
            current["archived"]
            or current["formula"] != formula
            or current["default_version_id"]
        ):
            if formula != "adj_open":
                continue
            key = "diagnosis_open"
            current = by_key.get(key)
        yield key, name, formula, current


def prepare(root):
    jobs = []
    with registry.catalog(root, True) as db:
        for key, name, formula, v in missing(registry.versions(db)):
            if v is None:
                jobs.append(
                    registry.register(
                        db,
                        key,
                        name,
                        formula,
                        {},
                        source_type=next(
                            (
                                item.source_type
                                for item in _default.factors
                                if item.key == key
                            ),
                            None,
                        ),
                    )
                )
            elif v["archived"] or v["formula"] != formula:
                raise ValueError(
                    "回测基准标识已被占用，请在因子研究检查 diagnosis_open"
                )
            elif v["state"] in ("failed", "cancelled"):
                jobs.append(
                    registry.job_info(db, registry.enqueue(db, v["id"], "full"))
                )
            else:
                jobs.append(registry.job_info(db, v["job_id"]))
    return jobs
