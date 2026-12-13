CREATE TABLE adjustment_factors (
    instrument_id INTEGER NOT NULL,
    ex_date INTEGER NOT NULL,
    fore_adjust_factor REAL NOT NULL CHECK (fore_adjust_factor > 0),
    back_adjust_factor REAL NOT NULL CHECK (back_adjust_factor > 0),
    adjust_factor REAL NOT NULL CHECK (adjust_factor > 0),
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (instrument_id, ex_date)
) STRICT, WITHOUT ROWID;
CREATE INDEX adjustment_factors_by_date ON adjustment_factors(ex_date);

-- A successful empty response is different from an unchecked day.
ALTER TABLE bars_1d ADD COLUMN factors_checked INTEGER NOT NULL DEFAULT 0;
ALTER TABLE daily_suspensions ADD COLUMN factors_checked INTEGER NOT NULL DEFAULT 0;
UPDATE daily_imports SET fields_complete=0;
