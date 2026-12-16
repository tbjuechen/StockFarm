ALTER TABLE factors ADD COLUMN source_type TEXT NOT NULL DEFAULT 'custom';
CREATE TABLE factor_library_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
