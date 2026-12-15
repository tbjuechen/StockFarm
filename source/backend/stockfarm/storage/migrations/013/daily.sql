CREATE INDEX bars_unchecked ON bars_1d(trade_date,instrument_id) WHERE factors_checked=0;
CREATE INDEX suspensions_unchecked ON daily_suspensions(trade_date,instrument_id) WHERE factors_checked=0;
