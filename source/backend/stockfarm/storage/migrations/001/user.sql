CREATE TABLE watchlist_groups (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    sort_order INTEGER NOT NULL DEFAULT 0,
    realtime_enabled INTEGER NOT NULL DEFAULT 1 CHECK (realtime_enabled IN (0, 1)),
    created_at INTEGER NOT NULL
) STRICT;

CREATE TABLE watchlist_items (
    group_id INTEGER NOT NULL REFERENCES watchlist_groups(id) ON DELETE CASCADE,
    instrument_id INTEGER NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    added_price INTEGER CHECK (added_price > 0),
    added_at INTEGER NOT NULL,
    remark TEXT,
    PRIMARY KEY (group_id, instrument_id)
) STRICT, WITHOUT ROWID;
