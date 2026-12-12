"""Initialize StockFarm storage without starting the network services."""

import argparse
import sqlite3
from pathlib import Path

from .backends.sqlite import VERSION, initialize_databases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, help="Override STOCKFARM_DATA_DIR")
    args = parser.parse_args()
    try:
        paths = initialize_databases(args.data_dir)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        parser.exit(1, f"Database initialization failed: {error}\n")
    for path in paths:
        print(f"Ready (schema v{VERSION}): {path}")


if __name__ == "__main__":
    main()
