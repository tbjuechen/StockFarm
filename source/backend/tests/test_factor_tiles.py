import numpy as np
import pytest

from stockfarm.storage.repositories.factors import uid
from stockfarm.storage.repositories.tiles import blocks, read, save, summary, verify


def test_partial_bucket_and_corruption(tmp_path):
    v = uid()
    a = np.arange(390, dtype=float).reshape(3, 130)
    b = np.zeros(a.shape, dtype=np.uint8)
    b[2, 129] = 2
    a[2, 129] = np.nan
    stats = summary([20261210, 20261211, 20261214], a, b, b)
    with blocks(tmp_path, v, True) as db, db:
        save(db, "first", stats, a, b, commit=False)
        verify(db, "first", stats)
    with blocks(tmp_path, v) as db:
        verify(db, "first", stats)
        for got, expected in zip(read(db, "first", stats), (a, b), strict=True):
            np.testing.assert_equal(got, expected)
        np.testing.assert_equal(read(db, "first", stats, 129)[0][:, 0], a[:, 129])
        assert np.isnan(read(db, "first", stats, 130)[0]).all()
    with blocks(tmp_path, v, True) as db:
        db.execute("UPDATE tiles SET data=x'00' WHERE bucket=1")
        with pytest.raises(ValueError, match="校验"):
            verify(db, "first", stats)
        with pytest.raises(ValueError, match="校验"):
            read(db, "first", stats)
    with blocks(tmp_path, v, True) as db, db:
        db.execute("DELETE FROM tiles WHERE bucket=0")
        with pytest.raises(ValueError, match="校验"):
            verify(db, "first", stats)
        with pytest.raises(ValueError, match="校验"):
            read(db, "first", stats)
