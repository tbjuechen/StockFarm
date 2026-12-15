import pytest

from stockfarm.services.factors.identity import CHANGES, code_at, identity, listings
from stockfarm.storage.backends.sqlite import initialize_databases
from stockfarm.storage.repositories.bars.daily import store


@pytest.mark.parametrize("old", CHANGES)
def test_historical_pool_counts_one_security(tmp_path, old):
    initialize_databases(tmp_path)
    new, day = CHANGES[old]
    with store(tmp_path) as db:
        db.executemany(
            """INSERT INTO meta.instruments(symbol,code,name,exchange,asset_type,list_date,status,updated_at)
            VALUES(?,?,?,'SZ','STOCK',19900101,'LISTED',0)""",
            [(s, s[:6], "同名") for s in (new, "000777.SZ")],
        )
        assert len(listings(db)) == 2
        db.execute(
            """INSERT INTO meta.instruments(symbol,code,name,exchange,asset_type,list_date,status,updated_at)
            VALUES(?,?,'同名','SZ','STOCK',19900101,'DELISTED',0)""",
            (old, old[:6]),
        )
        assert listings(db, old) == listings(db, new)
        for date, expected in [(day - 1, old), (day, new), (day + 1, new)]:
            pool = [s for s in listings(db) if s.active(date)]
            assert len(pool) == len({s.security for s in pool}) == 2
            assert {s.symbol for s in pool} == {expected, "000777.SZ"}
            assert code_at(identity(old), date) == expected
        assert db.execute("SELECT count(*) FROM meta.instruments").fetchone() == (3,)
