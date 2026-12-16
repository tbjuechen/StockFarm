"""Built-in stock diagnosis formulas: key, name, expression, category."""

from stockfarm.storage.repositories import factors as registry

EXAMPLES = [
    ["return_open", "回测用后复权开盘价", "adj_open", "基准"],
    ["high_52w", "52 周高点接近度", "adj_close/MAX(adj_high,252)", "学术因子"],
    ["momentum_12_1", "中期动量", "REF(adj_close,21)/REF(adj_close,252)-1", "学术因子"],
    ["bias_20", "MA20 乖离率", "adj_close/MA(adj_close,20)-1", "经典指标"],
    ["ma_spread", "均线偏离率", "MA(adj_close,5)/MA(adj_close,20)-1", "经典指标"],
    ["relative_volume_5", "相对成交量", "volume/MA(REF(volume,1),5)", "经典指标"],
    ["return_5", "五日收益率", "RET(adj_close,5)", "经典指标"],
    ["volatility_20", "20 日波动率", "STD(RET(adj_close,1),20)", "经典指标"],
    [
        "risk_momentum",
        "波动调整动量",
        "RET(adj_close,20)/(STD(RET(adj_close,1),20)*4.472135955)",
        "自研因子",
    ],
    ["ma_5", "MA5", "MA(adj_close,5)", "经典指标"],
    ["ma_20", "MA20", "MA(adj_close,20)", "经典指标"],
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
                jobs.append(registry.register(db, key, name, formula, {}))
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
