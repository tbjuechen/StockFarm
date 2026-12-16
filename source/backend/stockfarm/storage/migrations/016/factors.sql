CREATE TABLE IF NOT EXISTS diagnosis_results (
    pool TEXT NOT NULL,
    key TEXT NOT NULL,
    release_id TEXT NOT NULL REFERENCES factor_releases(id) ON DELETE CASCADE,
    price_id TEXT REFERENCES factor_releases(id) ON DELETE CASCADE,
    members_hash TEXT NOT NULL,
    coverage INTEGER NOT NULL,
    evaluations TEXT NOT NULL CHECK(json_valid(evaluations)),
    PRIMARY KEY(pool,key)
) STRICT, WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS diagnosis_exposures (
    pool TEXT NOT NULL,
    key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    value REAL NOT NULL,
    percentile REAL,
    bucket INTEGER,
    PRIMARY KEY(pool,key,symbol),
    FOREIGN KEY(pool,key) REFERENCES diagnosis_results(pool,key) ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
