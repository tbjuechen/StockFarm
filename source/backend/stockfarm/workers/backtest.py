import json
import sys
import traceback
from pathlib import Path

from stockfarm.services.backtest.simulation import simulate
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.backtests import dump, save


def event(kind, **fields):
    print("SF_EVENT " + json.dumps({"kind": kind, **fields}), flush=True)


def main():
    path = Path(sys.argv[1])
    root = data_directory()
    snap = json.loads(path.read_text())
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
