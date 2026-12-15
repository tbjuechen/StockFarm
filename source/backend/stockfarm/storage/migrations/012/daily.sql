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
