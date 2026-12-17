import json
import os
import sys
import traceback
from pathlib import Path

from stockfarm.services.backtest.simulation import simulate
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.backtests import dump, save


def event(kind, **fields):
    print("SF_EVENT " + json.dumps({"kind": kind, **fields}), flush=True)


def guard_strategy_io(event, args):
    """Also check indirect calls through imported libraries in this worker."""
    if event == "open":
        flags = args[2] or 0
        if not flags & (
            os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        ):
            return
    elif not event.startswith(
        (
            "socket.",
            "sqlite3.connect",
            "subprocess.",
            "os.system",
            "os.remove",
            "os.rename",
            "os.mkdir",
            "os.rmdir",
            "os.exec",
            "os.spawn",
        )
    ):
        return
    frame = sys._getframe(1)
    while frame:
        if frame.f_code.co_filename == "strategy.py":
            raise PermissionError(
                f"策略禁止文件写入、数据库、子进程和联网操作 ({event})"
            )
        frame = frame.f_back


def main():
    path = Path(sys.argv[1])
    root = data_directory()
    snap = json.loads(path.read_text())
    if snap["mode"] == "python":
        sys.addaudithook(guard_strategy_io)
    result = simulate(
        root, snap, lambda step, message: event("progress", step=step, message=message)
    )
    event("commit")
    if sys.stdin.readline().strip() != "COMMIT":
        raise RuntimeError("未收到提交许可")
    if snap["selecting"]:
        path.write_text(dump(result))
    else:
        save(root, sys.argv[2], result)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - report script failures to supervisor
        event("error", message=traceback.format_exc()[-6000:])
        sys.exit(1)
