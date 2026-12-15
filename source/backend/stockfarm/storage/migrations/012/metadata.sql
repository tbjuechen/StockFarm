CREATE TABLE input_state (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    instance TEXT NOT NULL
) STRICT;
INSERT INTO input_state VALUES(1,lower(hex(randomblob(16))));
CREATE TABLE change_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset TEXT NOT NULL,
    first_date INTEGER NOT NULL,
    last_date INTEGER NOT NULL
) STRICT;
CREATE TRIGGER factor_listing_insert AFTER INSERT ON instruments WHEN NEW.asset_type='STOCK'
BEGIN
    INSERT INTO change_log(dataset,first_date,last_date) VALUES('listing',coalesce(NEW.list_date,0),99991231);
END;
CREATE TRIGGER factor_listing_change AFTER UPDATE ON instruments
WHEN OLD.list_date IS NOT NEW.list_date OR OLD.delist_date IS NOT NEW.delist_date
    OR OLD.symbol IS NOT NEW.symbol OR OLD.asset_type IS NOT NEW.asset_type
BEGIN
    INSERT INTO change_log(dataset,first_date,last_date) VALUES('listing',0,99991231);
END;
CREATE TRIGGER factor_calendar_insert AFTER INSERT ON trading_calendar WHEN NEW.exchange='SH' AND NEW.is_open=1
BEGIN
    INSERT INTO change_log(dataset,first_date,last_date) VALUES('calendar',NEW.trade_date,99991231);
END;
CREATE TRIGGER factor_calendar_change AFTER UPDATE ON trading_calendar WHEN NEW.exchange='SH' AND NEW.is_open<>OLD.is_open
BEGIN
    INSERT INTO change_log(dataset,first_date,last_date) VALUES('calendar',NEW.trade_date,99991231);
END;
