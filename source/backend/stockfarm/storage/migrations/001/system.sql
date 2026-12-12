CREATE TABLE sync_tasks (
    id INTEGER PRIMARY KEY,
    task_type TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('FULL', 'INCREMENTAL')),
    dataset TEXT NOT NULL,
    source TEXT NOT NULL,
    scope TEXT NOT NULL,
    parameters TEXT NOT NULL DEFAULT '{}',
    start_date INTEGER,
    end_date INTEGER,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN ('PENDING', 'RUNNING', 'PAUSED', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'PARTIAL')
    ),
    total_count INTEGER NOT NULL DEFAULT 0 CHECK (total_count >= 0),
    success_count INTEGER NOT NULL DEFAULT 0 CHECK (success_count >= 0),
    failed_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_count >= 0),
    created_at INTEGER NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    CHECK (start_date <= end_date),
    CHECK (success_count + failed_count <= total_count)
) STRICT;

CREATE INDEX tasks_by_status ON sync_tasks (status, created_at);

CREATE TABLE sync_checkpoints (
    instrument_id INTEGER NOT NULL,
    dataset TEXT NOT NULL,
    interval TEXT NOT NULL,
    source TEXT NOT NULL,
    first_time INTEGER,
    last_time INTEGER,
    complete_until INTEGER,
    last_sync_at INTEGER NOT NULL,
    last_task_id INTEGER REFERENCES sync_tasks(id),
    status TEXT NOT NULL,
    PRIMARY KEY (instrument_id, dataset, interval, source),
    CHECK (first_time <= last_time),
    CHECK (complete_until IS NULL OR (last_time IS NOT NULL AND complete_until <= last_time))
) STRICT, WITHOUT ROWID;

CREATE TABLE data_gaps (
    id INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL,
    dataset TEXT NOT NULL,
    interval TEXT NOT NULL,
    source TEXT NOT NULL,
    start_time INTEGER NOT NULL,
    end_time INTEGER NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'FILLED', 'UNAVAILABLE')),
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    detected_at INTEGER NOT NULL,
    resolved_at INTEGER,
    CHECK (start_time <= end_time),
    UNIQUE (instrument_id, dataset, interval, source, start_time, end_time)
) STRICT;

CREATE INDEX gaps_by_status ON data_gaps (status, source, dataset, interval, start_time);

CREATE TABLE sync_errors (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES sync_tasks(id),
    instrument_id INTEGER,
    error_code TEXT,
    message TEXT NOT NULL,
    occurred_at INTEGER NOT NULL
) STRICT;

CREATE INDEX errors_by_task ON sync_errors (task_id, occurred_at);
