ALTER TABLE metadata_versions ADD COLUMN run_id TEXT;
CREATE INDEX metadata_by_run ON metadata_versions(run_id);
