CREATE TABLE daily_imports (
    trade_date INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL,
    bar_count INTEGER NOT NULL,
    suspended INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
) STRICT;
