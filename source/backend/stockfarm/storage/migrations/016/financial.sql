CREATE INDEX IF NOT EXISTS financial_by_period ON financial_reports(report_date,symbol,dataset) WHERE is_current=1;
