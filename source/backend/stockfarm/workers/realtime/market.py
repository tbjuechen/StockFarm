"""Market collector subprocess: JSON status lines out, commands in on stdin.

Commands: ``manual 1`` / ``manual 0``. EOF on stdin (API exit) stops the worker.
"""

import asyncio
import json
import logging
import sys

from stockfarm.services.realtime.collector import MarketCollector
from stockfarm.storage.backends.sqlite import data_directory

REPORT_EVERY = 1.0


async def _commands(collector: MarketCollector, stop: asyncio.Event, report):
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            stop.set()
            return
        command = line.split()
        if command[:1] == ["manual"] and len(command) == 2:
            collector.set_manual(command[1] == "1")
            report.set()


async def amain():
    collector = MarketCollector(data_directory() / "metadata.db")
    stop = asyncio.Event()
    report = asyncio.Event()
    collector.start()
    reader = asyncio.create_task(_commands(collector, stop, report))
    try:
        while not stop.is_set():
            await collector.update_session()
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
