CREATE TABLE minute_quotes(
 symbol TEXT NOT NULL,
 trade_date INTEGER NOT NULL,
 minute INTEGER NOT NULL,
 quote_time INTEGER NOT NULL,
 received_at INTEGER NOT NULL,
 price INTEGER NOT NULL,
 volume INTEGER NOT NULL,
 amount INTEGER NOT NULL,
 PRIMARY KEY(symbol,trade_date,minute)
) STRICT, WITHOUT ROWID;

CREATE TABLE latest_quotes(
 symbol TEXT PRIMARY KEY,
 trade_date INTEGER NOT NULL,
 quote_time INTEGER NOT NULL,
 received_at INTEGER NOT NULL,
 payload TEXT NOT NULL
) STRICT, WITHOUT ROWID;
