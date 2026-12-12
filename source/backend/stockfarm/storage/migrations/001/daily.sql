CREATE TABLE bars_1d (
    instrument_id INTEGER NOT NULL,
    trade_date INTEGER NOT NULL,
    open INTEGER NOT NULL CHECK (open > 0),
    high INTEGER NOT NULL,
    low INTEGER NOT NULL CHECK (low > 0),
    close INTEGER NOT NULL,
    prev_close INTEGER CHECK (prev_close > 0),
    volume INTEGER NOT NULL CHECK (volume >= 0),
    amount INTEGER CHECK (amount >= 0),
    turnover_rate REAL CHECK (turnover_rate >= 0),
    is_final INTEGER NOT NULL CHECK (is_final IN (0, 1)),
    source TEXT NOT NULL,
    available_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (instrument_id, trade_date),
    CHECK (open BETWEEN low AND high AND close BETWEEN low AND high)
) STRICT, WITHOUT ROWID;

CREATE INDEX bars_1d_by_date ON bars_1d (trade_date, instrument_id);
