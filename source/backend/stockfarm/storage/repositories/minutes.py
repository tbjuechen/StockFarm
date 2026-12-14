"""Sampled minute history and latest quotes from the existing market poll."""

import json

from stockfarm.storage.backends.sqlite import connection


def save(path, batch, received, *, authorize=None):
    samples = []
    quotes = []
    for symbol, item in batch.items():
        b = item["bar"]
        day = b["trade_date"]
        stamp = int(item["time"].replace(":", ""))
        quotes.append(
            (symbol, day, stamp, received, json.dumps(item, separators=(",", ":")))
        )
        minute = stamp // 100
        if 930 <= minute <= 1130 or 1300 <= minute <= 1500:
            samples.append(
                (
                    symbol,
                    day,
                    minute,
                    stamp,
                    received,
                    round(b["close"] * 10000),
                    b["volume"],
                    round(b["turnover"] * 100),
                )
            )
    with connection(path) as db, db:
        db.executemany(
            """INSERT INTO minute_quotes VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(symbol,trade_date,minute) DO UPDATE SET
        quote_time=excluded.quote_time,received_at=excluded.received_at,
        price=excluded.price,volume=excluded.volume,amount=excluded.amount
        WHERE (excluded.quote_time,excluded.received_at)>(quote_time,received_at)""",
            samples,
        )
        db.executemany(
            """INSERT INTO latest_quotes VALUES(?,?,?,?,?)
        ON CONFLICT(symbol) DO UPDATE SET trade_date=excluded.trade_date,
        quote_time=excluded.quote_time,received_at=excluded.received_at,payload=excluded.payload
        WHERE (excluded.trade_date,excluded.quote_time,excluded.received_at)>(trade_date,quote_time,received_at)""",
            quotes,
        )
        if authorize:
            authorize()


def history(path, symbol, day):
    with connection(path) as db:
        days = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT trade_date FROM minute_quotes WHERE symbol=? ORDER BY trade_date DESC",
                (symbol,),
            )
        ]
        day = day or (days[0] if days else None)
        points = [
            {
                "time": f"{minute:04d}",
                "price": price / 10000,
                "cumulative_volume": volume,
                "cumulative_turnover": amount / 100,
                "received_at": received,
                "quote_time": f"{stamp:06d}",
            }
            for minute, price, volume, amount, received, stamp in db.execute(
                "SELECT minute,price,volume,amount,received_at,quote_time FROM minute_quotes WHERE symbol=? AND trade_date=? ORDER BY minute",
                (symbol, day),
            )
        ]
    return {"days": days, "trade_date": day, "points": points}


def latest(path, symbols):
    with connection(path) as db:
        db.execute("BEGIN")
        return {
            symbol: json.loads(row[0])
            for symbol in set(symbols)
            if (
                row := db.execute(
                    "SELECT payload FROM latest_quotes WHERE symbol=?", (symbol,)
                ).fetchone()
            )
        }
