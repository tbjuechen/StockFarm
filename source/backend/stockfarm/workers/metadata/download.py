"""Single-use process for the blocking BaoStock SDK."""

import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from stockfarm.providers.baostock.metadata import download
from stockfarm.services.metadata.selection import (
    ALL,
    Dataset,
    MetadataStep,
    selected_steps,
)
from stockfarm.services.metadata.snapshot import normalize
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.backends.sqlite.activity import counts
from stockfarm.storage.repositories.instruments.metadata import publish, references


def progress(step: int, message: str, **metrics: object) -> None:
    print(
        "SF_EVENT",
        json.dumps(
            {
                "kind": "progress",
                "sqlite": counts(),
                "step": step,
                "message": message,
                **metrics,
            }
        ),
        flush=True,
    )


def authorize(report=progress) -> None:
    report(MetadataStep.COMMIT, "写入完成，等待提交许可")
    print('SF_EVENT {"kind":"commit"}', flush=True)
    if sys.stdin.readline() != "COMMIT\n":
        raise RuntimeError("Commit authorization missing")


def sync(selected: Sequence[Dataset], *, batch_commit=None) -> None:
    path = data_directory() / "metadata.db"
    steps = selected_steps(selected)

    def report(step, message, **metrics):
        if batch_commit:
            progress(0, message)
        else:
            progress(steps.index(step), message, **metrics)

    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    raw = download(today, report, selected, *references(path, selected))
    report(MetadataStep.VALIDATE, "下载完成，校验所选数据")
    snapshot = normalize(*raw, selected=selected)
    report(MetadataStep.WRITE, "正在写入所选数据")
    publish(
        path,
        snapshot,
        before_commit=batch_commit or (lambda: authorize(report)),
        selected=selected,
        run_id=os.environ["STOCKFARM_RUN_ID"] + (":metadata" if batch_commit else ""),
    )


if __name__ == "__main__":
    sync(sys.argv[1:] or ALL)
