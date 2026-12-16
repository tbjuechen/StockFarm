"""Record market changes inside the transaction that owns each data batch."""

import os


def changed(db, dataset, first, last, *, meta=False):
    if not db.in_transaction:
        raise RuntimeError("变更记录必须与数据一同提交")
    table = "meta.change_log" if meta else "change_log"
    db.execute(
        f"INSERT INTO {table}(dataset,first_date,last_date) VALUES (?,?,?)",
        (dataset, first, last),
    )


def cursor(db):
    state = [
        list(
            db.execute(
                f"SELECT instance,coalesce((SELECT seq FROM {schema}.sqlite_sequence WHERE name='change_log'),0) FROM {schema}.input_state"
            ).fetchone()
        )
        for schema in ("main", "meta")
    ]
    if os.getenv("STOCKFARM_FACTOR_SOURCE") == "qlib":
        state[0][0] = "qlib:" + state[0][0]
    return state


def changes_since(db, previous):
    """Return inclusive intervals. None means a rebuild is mandatory."""
    current = cursor(db)
    if not previous:
        return None
    changes = []
    for schema, (old, seq), (new, end) in zip(
        ("main", "meta"), previous, current, strict=True
    ):
        if old != new or seq > end:
            return None
        if seq == end:
            continue
        batches = db.execute(
            f"SELECT seq,dataset,first_date,last_date FROM {schema}.change_log WHERE seq>? ORDER BY seq",
            (seq,),
        ).fetchall()
        if len(batches) != end - seq:
            return None
        changes.extend((dataset, start, stop) for _, dataset, start, stop in batches)
    return changes
