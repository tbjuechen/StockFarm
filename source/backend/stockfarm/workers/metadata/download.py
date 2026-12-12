"""Single-use process for the blocking BaoStock SDK."""

from datetime import datetime
from zoneinfo import ZoneInfo

from stockfarm.providers.baostock.metadata import download
from stockfarm.services.metadata.snapshot import normalize
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.instruments.metadata import publish


def sync():
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    snapshot = normalize(*download(today))
    publish(data_directory() / "metadata.db", snapshot)


if __name__ == "__main__":
    sync()
