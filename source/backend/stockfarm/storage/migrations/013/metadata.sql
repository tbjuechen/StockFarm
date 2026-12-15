CREATE INDEX status_suspended ON instrument_status(trade_date,instrument_id) WHERE is_trading=0;
