import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_MARKET_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_INCREMENTAL_AUTO", "0")
    monkeypatch.setenv("STOCKFARM_FACTOR_AUTO", "0")
