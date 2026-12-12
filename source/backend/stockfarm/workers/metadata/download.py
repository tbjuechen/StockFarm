"""Single-use process for the blocking BaoStock SDK."""

import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from stockfarm.providers.baostock.metadata import download
from stockfarm.services.metadata.snapshot import normalize
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.instruments.metadata import publish


def progress(step, message, **metrics):
    print(
        "SF_EVENT",
        json.dumps({"kind": "progress", "step": step, "message": message, **metrics}),
        flush=True,
    )


def authorize():
    progress(7, "写入完成，等待提交许可")
    print('SF_EVENT {"kind":"commit"}', flush=True)
    if sys.stdin.readline() != "COMMIT\n":
        raise RuntimeError("Commit authorization missing")


def sync():
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    raw = download(today, progress)
    progress(5, "下载完成，校验交易日历与证券覆盖率")
    snapshot = normalize(*raw)
    progress(6, f"正在写入 {len(snapshot.instruments)} 条证券资料")
    publish(
        data_directory() / "metadata.db",
        snapshot,
        before_commit=authorize,
        run_id=os.environ["STOCKFARM_RUN_ID"],
    )


if __name__ == "__main__":
    sync()
