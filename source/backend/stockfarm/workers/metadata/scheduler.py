"""One API process owns one metadata download at a time."""

import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.instruments.metadata import current

SHANGHAI = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger("uvicorn.error")


async def run_download(path):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "stockfarm.workers.metadata.download",
        env={**os.environ, "STOCKFARM_DATA_DIR": str(path.parent)},
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=600)
    except TimeoutError as exc:
        raise RuntimeError("BaoStock download exceeded 10 minutes") from exc
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        detail = stderr.decode(errors="replace").strip().splitlines()
        raise RuntimeError(detail[-1][:300] if detail else "Metadata download failed")


def next_delay(snapshot, now):
    if not snapshot:
        return 0
    synced = datetime.fromtimestamp(snapshot["synced_at"] / 1000, SHANGHAI)
    # Refresh once before opening and once after publication of daily data.
    slots = [
        synced.replace(hour=h, minute=m, second=0, microsecond=0)
        for h, m in ((8, 30), (18, 0))
    ]
    target = next(
        (slot for slot in slots if slot > synced), slots[0] + timedelta(days=1)
    )
    return max(0, (target - now).total_seconds())


class MetadataScheduler:
    def __init__(self):
        self.path = data_directory() / "metadata.db"
        self.running = False
        self.error = None
        self.requested = asyncio.Event()

    def request(self):
        if self.running or self.requested.is_set():
            return False
        self.requested.set()
        return True

    async def status(self):
        return {
            "running": self.running or self.requested.is_set(),
            "error": self.error,
            "snapshot": await asyncio.to_thread(current, self.path),
        }

    async def run(self):
        auto = os.getenv("STOCKFARM_METADATA_AUTO", "1") != "0"
        while True:
            delay = None
            if auto:
                snapshot = await asyncio.to_thread(current, self.path)
                delay = (
                    900 if self.error else next_delay(snapshot, datetime.now(SHANGHAI))
                )
            if delay != 0:
                try:
                    await asyncio.wait_for(self.requested.wait(), timeout=delay)
                except TimeoutError:
                    pass
            self.requested.clear()
            self.running = True
            self.error = None
            try:
                await run_download(self.path)
                logger.info("BaoStock metadata updated")
            except Exception as exc:
                self.error = str(exc)
                logger.exception("Metadata refresh failed, retaining cached data")
            finally:
                self.running = False
