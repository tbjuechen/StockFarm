"""Isolated factor calculation. The supervisor grants a single final commit."""

import json
import sys

from stockfarm.services.factors.engine import compute, preview, publish
from stockfarm.storage.backends.sqlite import data_directory


def progress(done, total, month):
    print(
        "SF_EVENT",
        json.dumps(
            {
                "kind": "progress",
                "step": 1,
                "message": f"{month} · 已校验 {done}/{total} 个月",
            }
        ),
        flush=True,
    )


def main():
    root = data_directory()
    if sys.argv[1] == "preview":
        print(json.dumps(preview(root, **json.load(sys.stdin)), allow_nan=False))
        return
    result = compute(root, sys.argv[1], progress)
    print('SF_EVENT {"kind":"commit"}', flush=True)
    if sys.stdin.readline().strip() != "COMMIT":
        raise RuntimeError("未获发布许可")
    publish(root, result)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, KeyError, OSError) as exc:
        print(str(exc), flush=True)
        sys.exit(1)
