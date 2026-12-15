CREATE TABLE security_slots (
    security_id TEXT PRIMARY KEY,
    slot_id INTEGER NOT NULL UNIQUE CHECK(slot_id>=0)
) STRICT;
CREATE TABLE factors (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    auto_update INTEGER NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    default_version_id TEXT
) STRICT;
CREATE TABLE factor_versions (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL REFERENCES factors(key) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    formula TEXT NOT NULL,
    semantics INTEGER NOT NULL DEFAULT 1,
    current_release TEXT,
    UNIQUE(key,revision)
) STRICT;
CREATE TABLE factor_dependencies (
    version_id TEXT NOT NULL REFERENCES factor_versions(id) ON DELETE CASCADE,
    dependency TEXT NOT NULL REFERENCES factor_versions(id),
    PRIMARY KEY(version_id,dependency)
) STRICT;
CREATE INDEX downstream ON factor_dependencies(dependency);
CREATE TABLE factor_jobs (
    id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES factor_versions(id) ON DELETE CASCADE,
    mode TEXT NOT NULL,
    state TEXT NOT NULL,
    run_id TEXT UNIQUE,
    request_key TEXT UNIQUE,
    digest TEXT,
    error TEXT,
    created_at INTEGER NOT NULL,
    target TEXT
) STRICT;
CREATE INDEX factor_queue ON factor_jobs(state,created_at);
CREATE TABLE factor_releases (
    id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES factor_versions(id) ON DELETE CASCADE,
    cursor TEXT NOT NULL,
    upstream TEXT NOT NULL,
    first_date INTEGER NOT NULL,
    last_date INTEGER NOT NULL,
    run_id TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL
) STRICT;
CREATE TABLE coverage_months (
    id TEXT PRIMARY KEY,
    stats TEXT NOT NULL
) STRICT;
CREATE TABLE release_months (
    release_id TEXT NOT NULL REFERENCES factor_releases(id) ON DELETE CASCADE,
    month INTEGER NOT NULL,
    block_id TEXT NOT NULL REFERENCES coverage_months(id),
    PRIMARY KEY(release_id,month)
) STRICT;
CREATE TABLE pending_delete (version_id TEXT PRIMARY KEY) STRICT;
