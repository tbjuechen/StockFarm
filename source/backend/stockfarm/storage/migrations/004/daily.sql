-- A NULL adjust_flag identifies a legacy row, even when all new ratios are NULL.
ALTER TABLE bars_1d ADD COLUMN adjust_flag INTEGER;
ALTER TABLE bars_1d ADD COLUMN trade_status INTEGER;
ALTER TABLE bars_1d ADD COLUMN is_st INTEGER;
ALTER TABLE bars_1d ADD COLUMN pct_chg REAL;
ALTER TABLE bars_1d ADD COLUMN pe_ttm REAL;
ALTER TABLE bars_1d ADD COLUMN pb_mrq REAL;
ALTER TABLE bars_1d ADD COLUMN ps_ttm REAL;
ALTER TABLE bars_1d ADD COLUMN pcf_ncf_ttm REAL;
ALTER TABLE daily_imports ADD COLUMN fields_complete INTEGER NOT NULL DEFAULT 0;

-- Keep the source fields for no-trade days without creating synthetic candles.
CREATE TABLE daily_suspensions (
    instrument_id INTEGER NOT NULL,
    trade_date INTEGER NOT NULL,
    source_row TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (instrument_id, trade_date)
) STRICT, WITHOUT ROWID;
CREATE INDEX daily_suspensions_by_date ON daily_suspensions(trade_date);
