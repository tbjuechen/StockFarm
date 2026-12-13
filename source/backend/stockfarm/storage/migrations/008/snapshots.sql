CREATE TABLE intraday_days (
    symbol TEXT NOT NULL,
    trade_date INTEGER NOT NULL,
    quote_time TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    PRIMARY KEY (symbol, trade_date)
) WITHOUT ROWID;

INSERT INTO intraday_days (symbol, trade_date, quote_time, updated_at, payload)
SELECT symbol, trade_date, quote_time, updated_at, payload FROM intraday_latest;

DROP TABLE intraday_latest;
