-- Qlib values never certify BaoStock's cross-database checkpoints.
CREATE TABLE qlib_daily (
    instrument_id INTEGER NOT NULL,
    trade_date INTEGER NOT NULL,
    factor REAL CHECK (factor > 0),
    turnover_rate REAL,
    turnover_rate_f REAL,
    volume_ratio REAL,
    pe REAL,
    pe_ttm REAL,
    pb REAL,
    ps REAL,
    ps_ttm REAL,
    dv_ratio REAL,
    dv_ttm REAL,
    total_share INTEGER,
    float_share INTEGER,
    free_share INTEGER,
    total_mv INTEGER,
    circ_mv INTEGER,
    factor_base INTEGER NOT NULL,
    PRIMARY KEY (instrument_id, trade_date)
) STRICT, WITHOUT ROWID;

CREATE TABLE qlib_imports (
    instrument_id INTEGER PRIMARY KEY,
    baseline TEXT NOT NULL,
    release_tag TEXT NOT NULL,
    first_date INTEGER NOT NULL,
    last_date INTEGER NOT NULL CHECK (last_date >= first_date),
    updated_at INTEGER NOT NULL
) STRICT;
