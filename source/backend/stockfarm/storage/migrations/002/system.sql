CREATE TABLE process_runs (
    id TEXT PRIMARY KEY,
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    summary TEXT NOT NULL
) STRICT;

CREATE INDEX runs_by_start ON process_runs(started_at DESC);

CREATE TABLE process_logs (
    seq INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES process_runs(id),
    time INTEGER NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL
) STRICT;

CREATE INDEX logs_by_run ON process_logs(run_id,seq);
