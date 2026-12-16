"""F10 versions are keyed by exchange-qualified symbol, independent of local IDs."""

import hashlib
import json
import zlib
from decimal import ROUND_HALF_UP, Decimal
from time import time_ns

from stockfarm.storage.backends.sqlite import connection

AMOUNTS = (
    "OPERATE_INCOME",
    "NETPROFIT",
    "PARENT_NETPROFIT",
    "DEDUCT_PARENT_NETPROFIT",
    "TOTAL_ASSETS",
    "TOTAL_LIABILITIES",
    "TOTAL_EQUITY",
    "NETCASH_OPERATE",
    "NETCASH_INVEST",
    "NETCASH_FINANCE",
)
RATIOS = ("ROEJQ", "XSMLL", "XSJLL", "ROIC")


def universe(root):
    with connection(root / "metadata.db") as db:
        symbols = {
            row[0]
            for row in db.execute(
                "SELECT symbol FROM instruments WHERE asset_type='STOCK'"
            )
        }
    if not symbols:
        raise ValueError("请先同步证券资料")
    return symbols, hashlib.sha256(",".join(sorted(symbols)).encode()).hexdigest()


def fen(value):
    if value is None:
        return None
    return int((Decimal(str(value)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def publish(db, year, table, fingerprint, count, rows, run_id, authorize):
    stamp = time_ns() // 1_000_000
    changed = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        for symbol, period, notice, updated, row in rows:
            raw = json.dumps(
                row,
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
            digest = hashlib.sha256(raw).digest()
            previous = db.execute(
                """SELECT id,digest FROM financial_reports
                WHERE symbol=? AND report_date=? AND dataset=? AND is_current=1""",
                (symbol, period, table),
            ).fetchone()
            if previous:
                if previous[1] == digest:
                    continue
                db.execute(
                    "UPDATE financial_reports SET is_current=0 WHERE id=?",
                    (previous[0],),
                )
            amounts = [fen(row.get(key)) for key in AMOUNTS]
            ratios = [
                row[key] / 100 if row.get(key) is not None else None for key in RATIOS
            ]
            db.execute(
                """INSERT INTO financial_reports
                (symbol,report_date,dataset,notice_date,update_date,collected_at,digest,payload,
                revenue,net_profit,parent_profit,adjusted_profit,assets,liabilities,equity,
                operating_cash,investing_cash,financing_cash,roe,gross_margin,net_margin,roic,is_current)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
                (
                    symbol,
                    period,
                    table,
                    notice,
                    updated,
                    stamp,
                    digest,
                    zlib.compress(raw, 1),
                    *amounts,
                    *ratios,
                ),
            )
            changed += 1
        db.execute(
            """INSERT OR REPLACE INTO financial_imports
           (year,dataset,universe_hash,source_count,matched_count,updated_at,run_id)
           VALUES (?,?,?,?,?,?,?)""",
            (year, table, fingerprint, count, len(rows), stamp, run_id),
        )
        authorize()
    return changed


def reports(root, symbol, period=None):
    with connection(root / "financial.db") as db:
        db.execute("BEGIN")
        periods = [
            r[0]
            for r in db.execute(
                """SELECT DISTINCT report_date FROM financial_reports
             WHERE symbol=? AND is_current=1 ORDER BY report_date DESC""",
                (symbol,),
            )
        ]
        records = period_records(db, symbol, period or periods[0]) if periods else {}
        return {"periods": periods, "records": records}


def browse(root, period, query, offset, limit):
    """Read only current keys before decompressing a page of reports."""
    with connection(root / "metadata.db") as meta:
        names = dict(
            meta.execute("SELECT symbol,name FROM instruments WHERE asset_type='STOCK'")
        )
    with connection(root / "financial.db") as db:
        db.execute("BEGIN")
        periods = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT report_date FROM financial_reports INDEXED BY financial_by_period WHERE is_current=1 ORDER BY report_date DESC"
            )
        ]
        period = period or (periods[0] if periods else None)
        term = query.strip().casefold()
        symbols = [
            s
            for (s,) in db.execute(
                "SELECT DISTINCT symbol FROM financial_reports INDEXED BY financial_by_period WHERE is_current=1 AND report_date=? ORDER BY symbol",
                (period,),
            )
            if term in s.casefold() or term in (names.get(s) or "").casefold()
        ]
        items = [
            {
                "symbol": s,
                "name": names.get(s),
                "records": period_records(db, s, period),
            }
            for s in symbols[offset : offset + limit]
        ]
    return {"periods": periods, "period": period, "total": len(symbols), "items": items}


def period_records(db, symbol, period):
    records = {}
    for name, notice, updated, raw in db.execute(
        """SELECT dataset,notice_date,update_date,payload
        FROM financial_reports WHERE symbol=? AND report_date=? AND is_current=1
        ORDER BY dataset LIKE 'G%'""",
        (symbol, period),
    ):
        kind = "indicators" if name == "MAINFINADATA" else name[1:].lower()
        if kind not in records:
            records[kind] = {
                "dataset": name,
                "notice": notice,
                "updated": updated,
                "fields": json.loads(zlib.decompress(raw)),
            }
    return records
