import json
import sqlite3
from contextlib import contextmanager
from time import time_ns

import zstandard as zstd

from stockfarm.storage.backends.sqlite import connection


def now():
    return time_ns() // 1000000


@contextmanager
def catalog(root):
    with connection(root / "backtests.db") as db, db:
        db.row_factory = sqlite3.Row
        yield db


def decode(row):
    return {
        k.removesuffix("_json"): json.loads(v) if k.endswith("_json") and v else v
        for k, v in dict(row).items()
    }


def dump(x):
    return json.dumps(
        x, allow_nan=False, ensure_ascii=False, default=lambda v: v.item()
    )


def recover(root):
    with catalog(root) as db:
        db.execute(
            "UPDATE backtest_runs SET state='failed', error='服务重启，回测中断',finished_at=? WHERE state IN ('queued','running')",
            (now(),),
        )


def save(root, rid, result):
    packed = zstd.ZstdCompressor().compress(dump(result["series"]).encode())
    with catalog(root) as db:
        db.execute("INSERT INTO backtest_series VALUES(?,?)", (rid, packed))
        db.executemany(
            "INSERT INTO backtest_holdings VALUES(?,?,?)",
            ((rid, d, dump(rows)) for d, rows in result["holdings"].items()),
        )
        db.executemany(
            """INSERT INTO backtest_trades(run_id,trade_date,signal_date,symbol,action,reason,price,shares,amount,commission,stamp_duty,target_weight)
    VALUES(:rid,:trade_date,:signal_date,:symbol,:action,:reason,:price,:shares,:amount,:commission,:stamp_duty,:target_weight)""",
            (t | {"rid": rid} for t in result["trades"]),
        )
        db.execute(
            "UPDATE backtest_runs SET state='succeeded',summary_json=?,yearly_json=?,warnings_json=?,logs_json=?,finished_at=? WHERE id=?",
            (
                *(dump(result[k]) for k in ("summary", "yearly", "warnings", "logs")),
                now(),
                rid,
            ),
        )


def series(db, rid):
    row = db.execute(
        "SELECT series_zstd FROM backtest_series WHERE run_id=?", (rid,)
    ).fetchone()
    if row:
        return json.loads(zstd.ZstdDecompressor().decompress(row[0]))
