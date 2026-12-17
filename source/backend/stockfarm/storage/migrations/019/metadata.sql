CREATE TABLE IF NOT EXISTS index_member_intervals (
    index_symbol TEXT NOT NULL,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
    start_date INTEGER NOT NULL,
    end_date INTEGER NOT NULL,
    source TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (index_symbol, instrument_id, start_date),
    CHECK (start_date <= end_date)
);

CREATE INDEX IF NOT EXISTS idx_index_members_lookup
    ON index_member_intervals (index_symbol, start_date, end_date);

CREATE TABLE IF NOT EXISTS industry_membership (
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
    scheme TEXT NOT NULL,
    level1 TEXT NOT NULL,
    level2 TEXT NOT NULL DEFAULT '',
    level3 TEXT NOT NULL DEFAULT '',
    start_date INTEGER NOT NULL,
    end_date INTEGER,
    is_pit INTEGER NOT NULL CHECK (is_pit IN (0, 1)),
    source TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (instrument_id, scheme, start_date),
    CHECK (end_date IS NULL OR start_date <= end_date)
);

CREATE INDEX IF NOT EXISTS idx_industry_membership_scheme
    ON industry_membership (scheme, is_pit, start_date, end_date);
