CREATE TABLE financial_reports (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    report_date INTEGER NOT NULL,
    dataset TEXT NOT NULL,
    notice_date INTEGER,
    update_date INTEGER,
    collected_at INTEGER NOT NULL,
    digest BLOB NOT NULL,
    payload BLOB NOT NULL,
    revenue INTEGER,
    net_profit INTEGER,
    parent_profit INTEGER,
    adjusted_profit INTEGER,
    assets INTEGER,
    liabilities INTEGER,
    equity INTEGER,
    operating_cash INTEGER,
    investing_cash INTEGER,
    financing_cash INTEGER,
    roe REAL,
    gross_margin REAL,
    net_margin REAL,
    roic REAL,
    is_current INTEGER NOT NULL CHECK (is_current IN (0, 1))
) STRICT;

CREATE UNIQUE INDEX financial_current ON financial_reports(symbol, report_date, dataset)
    WHERE is_current = 1;
CREATE INDEX financial_announcements ON financial_reports(symbol, notice_date, report_date);

CREATE TABLE financial_imports (
    year INTEGER NOT NULL,
    dataset TEXT NOT NULL,
    universe_hash TEXT NOT NULL,
    source_count INTEGER NOT NULL,
    matched_count INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    run_id TEXT NOT NULL,
    PRIMARY KEY(year, dataset)
) STRICT, WITHOUT ROWID;
