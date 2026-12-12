import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("STOCKFARM_METADATA_AUTO", "0")
