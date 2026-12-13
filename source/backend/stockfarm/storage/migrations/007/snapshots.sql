CREATE TABLE intraday_latest (
    symbol TEXT PRIMARY KEY,
    trade_date INTEGER NOT NULL,
    quote_time TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload))
) WITHOUT ROWID;
