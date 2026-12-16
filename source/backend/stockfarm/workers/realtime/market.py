"""Market collector subprocess: JSON status lines out, commands in on stdin.

Commands: ``manual 1`` / ``manual 0``. EOF on stdin (API exit) stops the worker.
"""

import asyncio
import json
import logging
import pickle
import sqlite3
import sys

from stockfarm.workers.pipe import write_all
from functools import partial

from stockfarm.services.realtime.collector import MarketCollector
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.watchlists import priority_symbols

REPORT_EVERY = 1.0


async def _commands(collector: MarketCollector, stop: asyncio.Event, report, receipts):
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            stop.set()
            return
        if line.startswith("{"):
            receipts.put_nowait(json.loads(line))
            continue
        command = line.split()
        if command[:1] == ["foreground"] and collector.priority:
            collector.foreground = set(command[1:])
            collector.refresh_priority()
        if command[:1] == ["manual"] and len(command) == 2:
            collector.set_manual(command[1] == "1")
            report.set()


async def amain():
    receipts = asyncio.Queue(maxsize=1)

    lock = asyncio.Lock()

    async def submit(operation, *args):
        async with lock:
            raw = pickle.dumps((operation, args, {}), protocol=5)
            # Header and body must not interleave with the status reporter.
            print("MINUTES", len(raw), flush=True)
            write_all(sys.stdout.buffer, raw)
            reply = await receipts.get()
            if "error" in reply:
                raise RuntimeError(reply["error"])

    collector = MarketCollector(
        data_directory() / "metadata.db",
        submit_minutes=partial(submit, "minutes"),
        submit_repair=partial(submit, "fill_minutes"),
        priority="--priority" in sys.argv,
    )
    stop = asyncio.Event()
    report = asyncio.Event()
    collector.start()
    reader = asyncio.create_task(_commands(collector, stop, report, receipts))
    try:
        while not stop.is_set():
            await collector.update_session()
            if collector.priority:
                try:
                    collector.watched, collector.indices = await asyncio.to_thread(
                        priority_symbols, data_directory()
                    )
                    collector.refresh_priority()
                except (OSError, sqlite3.Error):
                    logging.getLogger(__name__).exception("Cannot update watchlist")
                    collector.market.error = "自选分组读取失败"
            message = collector.summary()
            sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
            sys.stdout.flush()
            report.clear()
            try:
                await asyncio.wait_for(report.wait(), REPORT_EVERY)
            except TimeoutError:
                pass
    finally:
        reader.cancel()
        await collector.close()


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        asyncio.run(amain())
    except (KeyboardInterrupt, BrokenPipeError):
        pass


if __name__ == "__main__":
    main()
