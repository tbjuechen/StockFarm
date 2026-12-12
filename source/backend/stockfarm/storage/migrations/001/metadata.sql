CREATE TABLE instruments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL UNIQUE,
    code TEXT NOT NULL,
    exchange TEXT NOT NULL,
    name TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    board TEXT,
    industry TEXT,
    list_date INTEGER,
    delist_date INTEGER,
    status TEXT NOT NULL,
    price_scale INTEGER CHECK (price_scale BETWEEN 0 AND 4),
    lot_size INTEGER CHECK (lot_size > 0),
    updated_at INTEGER NOT NULL,
    UNIQUE (exchange, code),
    CHECK (delist_date >= list_date)
) STRICT;

CREATE INDEX instruments_universe ON instruments (asset_type, status, exchange);

CREATE TABLE trading_calendar (
    exchange TEXT NOT NULL,
    trade_date INTEGER NOT NULL,
    is_open INTEGER NOT NULL CHECK (is_open IN (0, 1)),
    prev_trade_date INTEGER CHECK (prev_trade_date < trade_date),
    next_trade_date INTEGER CHECK (next_trade_date > trade_date),
    PRIMARY KEY (exchange, trade_date)
) STRICT, WITHOUT ROWID;

CREATE TABLE instrument_status (
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    trade_date INTEGER NOT NULL,
    is_trading INTEGER NOT NULL CHECK (is_trading IN (0, 1)),
    is_st INTEGER CHECK (is_st IN (0, 1)),
    limit_up INTEGER,
    limit_down INTEGER,
    total_shares INTEGER CHECK (total_shares >= 0),
    float_shares INTEGER CHECK (float_shares >= 0),
    PRIMARY KEY (instrument_id, trade_date),
    CHECK (limit_up >= limit_down),
    CHECK (total_shares >= float_shares)
) STRICT, WITHOUT ROWID;

CREATE INDEX status_by_date ON instrument_status (trade_date, instrument_id);

CREATE TABLE data_sources (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    last_success_at INTEGER,
    last_error_at INTEGER,
    last_error TEXT
) STRICT;

CREATE TABLE instrument_mappings (
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    source TEXT NOT NULL REFERENCES data_sources(code),
    source_symbol TEXT NOT NULL,
    PRIMARY KEY (instrument_id, source),
    UNIQUE (source, source_symbol)
) STRICT, WITHOUT ROWID;

CREATE TABLE metadata_versions (
    dataset TEXT NOT NULL,
    source TEXT NOT NULL REFERENCES data_sources(code),
    version INTEGER NOT NULL CHECK (version > 0),
    record_count INTEGER NOT NULL CHECK (record_count >= 0),
    effective_date INTEGER NOT NULL,
    last_sync_at INTEGER NOT NULL,
    checksum TEXT,
    PRIMARY KEY (dataset, source, version)
) STRICT, WITHOUT ROWID;
