"""Daily OHLCV and matching status checkpoints across the two WAL databases."""

from contextlib import contextmanager
from time import time_ns

from stockfarm.services.backfill.daily import INDEX_CODE, INDEX_SYMBOL
from stockfarm.storage.backends.sqlite import connection


@contextmanager
def store(root):
    with connection(root / "daily.db") as db:
        db.execute("ATTACH DATABASE ? AS meta", (str(root / "metadata.db"),))
        yield db


def ensure_index(root):
    """Keep a stable instrument ID outside the stock-only metadata snapshot."""
    with connection(root / "metadata.db") as db, db:
        db.execute(
            """INSERT INTO instruments
            (symbol,code,exchange,name,asset_type,list_date,status,updated_at)
            VALUES (?, '000001','SH','上证指数','INDEX',19901219,'LISTED',?)
            ON CONFLICT(symbol) DO NOTHING""",
            (INDEX_SYMBOL, time_ns() // 1_000_000),
        )


def plan(db, start, end, full=False):
    if not db.execute(
        "SELECT 1 FROM instrument_mappings WHERE source='baostock' LIMIT 1"
    ).fetchone():
        raise ValueError("请先同步证券资料")
    rows = db.execute(
        """SELECT c.trade_date, c.is_open, d.bar_count, d.suspended, s.run_id
        FROM meta.trading_calendar c
        LEFT JOIN daily_imports d USING(trade_date)
        LEFT JOIN meta.status_imports s ON s.trade_date=c.trade_date AND s.run_id=d.run_id
        WHERE c.exchange='SH' AND c.trade_date BETWEEN ? AND ?
        ORDER BY c.trade_date DESC""",
        (start, end),
    ).fetchall()
    if not rows or rows[0][0] != end or rows[-1][0] != start:
        raise ValueError("日期超出本地交易日历，请先同步元数据")
    days = [day for day, opened, _, _, done in rows if opened and (full or not done)]
    return days, {
        "trading_days": sum(r[1] for r in rows),
        "pending": len(days),
        "completed": sum(bool(r[4]) for r in rows),
        "bars": sum(r[2] for r in rows if r[4]),
        "suspended": sum(r[3] for r in rows if r[4]),
    }


def universe(db):
    return db.execute("""SELECT source_symbol,id,list_date,delist_date
        FROM meta.instrument_mappings m JOIN meta.instruments i ON i.id=m.instrument_id
        WHERE m.source='baostock' AND asset_type='STOCK'""").fetchall()


def save_day(db, day, run_id, bars, statuses, authorize):
    stamp = time_ns() // 1_000_000
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "DELETE FROM bars_1d WHERE trade_date=? AND source='baostock' AND instrument_id NOT IN (SELECT id FROM meta.instruments WHERE asset_type='INDEX')",
            (day,),
        )
        write_quotes(db, bars, statuses, stamp)
        db.execute(
            "INSERT OR REPLACE INTO daily_imports (trade_date,run_id,bar_count,suspended,updated_at) VALUES(?,?,?,?,?)",
            (day, run_id, len(bars), len(statuses) - len(bars), stamp),
        )
        db.execute(
            "INSERT OR REPLACE INTO meta.status_imports VALUES(?,?)", (day, run_id)
        )
        authorize()


def write_quotes(db, bars, statuses, stamp):
    db.executemany(
        """INSERT INTO bars_1d
      (instrument_id,trade_date,open,high,low,close,prev_close,volume,amount,turnover_rate,is_final,source,available_at,updated_at)
      VALUES (?,?,?,?,?,?,?,?,?,?,1,'baostock',?,?)
      ON CONFLICT(instrument_id,trade_date) DO UPDATE SET
      open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close,
      prev_close=excluded.prev_close,volume=excluded.volume,amount=excluded.amount,
      turnover_rate=excluded.turnover_rate,is_final=1,source=excluded.source,
      available_at=excluded.available_at,updated_at=excluded.updated_at""",
        ((*bar, stamp, stamp) for bar in bars),
    )
    db.executemany(
        """INSERT INTO meta.instrument_status(instrument_id,trade_date,is_trading,is_st)
      VALUES(?,?,?,?) ON CONFLICT(instrument_id,trade_date) DO UPDATE SET
      is_trading=excluded.is_trading,is_st=excluded.is_st""",
        statuses,
    )


def save_batch(db, batch, authorize, invalidate=()):
    """Publish a bounded group of validated stocks, including suspension corrections."""
    from itertools import chain

    stamp = time_ns() // 1_000_000
    with db:
        db.execute("BEGIN IMMEDIATE")
        if invalidate:
            db.executemany(
                "DELETE FROM daily_imports WHERE trade_date=?",
                ((d,) for d in invalidate),
            )
            db.executemany(
                "DELETE FROM meta.status_imports WHERE trade_date=?",
                ((d,) for d in invalidate),
            )
        db.executemany(
            "DELETE FROM bars_1d WHERE instrument_id=? AND trade_date=? AND source='baostock'",
            (
                (pk, day)
                for _, statuses in batch
                for pk, day, trading, _ in statuses
                if not trading
            ),
        )
        write_quotes(
            db,
            chain.from_iterable(bars for bars, _ in batch),
            chain.from_iterable(statuses for _, statuses in batch),
            stamp,
        )
        authorize()


def chart_data(root, symbol):
    """Return final unadjusted prices in yuan, volume in shares, turnover in yuan."""
    import sqlite3

    with store(root) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        stock = db.execute(
            """SELECT id,symbol,name,exchange,status,asset_type FROM meta.instruments
            WHERE asset_type IN ('STOCK','INDEX') AND symbol=?""",
            (symbol,),
        ).fetchone()
        if not stock:
            return None
        bars = db.execute(
            """SELECT trade_date,open/10000.0 AS open,high/10000.0 AS high,
            low/10000.0 AS low,close/10000.0 AS close,prev_close/10000.0 AS prev_close,
            volume,amount/100.0 AS turnover,turnover_rate
            FROM bars_1d WHERE instrument_id=? AND is_final=1 ORDER BY trade_date""",
            (stock["id"],),
        )
        return {**dict(stock), "bars": [dict(row) for row in bars]}


def search_stocks(root, query):
    with connection(root / "metadata.db") as db:
        return [
            {"symbol": symbol, "name": name}
            for symbol, name in db.execute(
                """
            SELECT symbol,name FROM instruments WHERE asset_type IN ('STOCK','INDEX')
            AND (instr(symbol,:q)>0 OR instr(name,:q)>0 OR instr(exchange||code,:q)>0)
            ORDER BY (code=:q OR name=:q OR symbol=:q) DESC, (status='LISTED') DESC,
                     (instr(code,:q)=1) DESC, symbol LIMIT 12
        """,
                {"q": query.strip().upper()},
            )
        ]


def target_stock(db, symbol):
    if symbol == INDEX_SYMBOL:
        return db.execute(
            """SELECT ?,id,list_date,delist_date FROM meta.instruments
            WHERE asset_type='INDEX' AND symbol=?""",
            (INDEX_CODE, symbol),
        ).fetchone()
    return db.execute(
        """SELECT m.source_symbol,i.id,i.list_date,i.delist_date
        FROM meta.instruments i JOIN meta.instrument_mappings m ON m.instrument_id=i.id
        WHERE i.symbol=? AND i.asset_type='STOCK' AND m.source='baostock'""",
        (symbol,),
    ).fetchone()
