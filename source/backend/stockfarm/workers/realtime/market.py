"""Market collector subprocess: JSON status lines out, commands in on stdin.

Commands: ``manual 1`` / ``manual 0``. EOF on stdin (API exit) stops the worker.
"""

import asyncio
import json
import logging
import pickle
import sys

from stockfarm.services.realtime.collector import MarketCollector
from stockfarm.storage.backends.sqlite import data_directory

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
        if command[:1] == ["manual"] and len(command) == 2:
            collector.set_manual(command[1] == "1")
            report.set()


async def amain():
    receipts = asyncio.Queue(maxsize=1)

    async def submit_minutes(batch, received):
        raw = pickle.dumps(("minutes", (batch, received), {}), protocol=5)
        # Header and body must not interleave with the status reporter.
        print("MINUTES", len(raw), flush=True)
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
        reply = await receipts.get()
        if "error" in reply:
            raise RuntimeError(reply["error"])

    collector = MarketCollector(
        data_directory() / "metadata.db", submit_minutes=submit_minutes
    )
    stop = asyncio.Event()
    report = asyncio.Event()
    collector.start()
    reader = asyncio.create_task(_commands(collector, stop, report, receipts))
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
