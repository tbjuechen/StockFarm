CREATE TABLE strategies (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('form','python')),
 config_json TEXT NOT NULL, code TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
 created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE TABLE backtest_runs (
 id TEXT PRIMARY KEY, strategy_id TEXT REFERENCES strategies(id) ON DELETE SET NULL,
 strategy_name TEXT NOT NULL, mode TEXT NOT NULL, process_run_id TEXT,
 state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed','cancelled')),
 params_snapshot_json TEXT NOT NULL, summary_json TEXT, yearly_json TEXT, warnings_json TEXT,
 error TEXT, started_at INTEGER NOT NULL, finished_at INTEGER, logs_json TEXT
);
CREATE TABLE backtest_series (
 run_id TEXT PRIMARY KEY REFERENCES backtest_runs(id) ON DELETE CASCADE, series_zstd BLOB NOT NULL
);
CREATE TABLE backtest_trades (
 id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES backtest_runs(id) ON DELETE CASCADE,
 trade_date INTEGER NOT NULL, signal_date INTEGER NOT NULL, symbol TEXT NOT NULL,
 action TEXT NOT NULL CHECK(action IN ('BUY','SELL','BUY_REJECTED','SELL_REJECTED','FORCED_DELIST')),
 reason TEXT NOT NULL DEFAULT '', price REAL, shares REAL, amount REAL, commission REAL, stamp_duty REAL, target_weight REAL
);
CREATE INDEX trade_dates ON backtest_trades(run_id,trade_date);
CREATE INDEX trade_actions ON backtest_trades(run_id,action);
CREATE TABLE backtest_holdings (
 run_id TEXT NOT NULL REFERENCES backtest_runs(id) ON DELETE CASCADE,
 trade_date INTEGER NOT NULL, holdings_json TEXT NOT NULL, PRIMARY KEY(run_id,trade_date)
);
