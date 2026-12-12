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


STAGES = [
    "登录",
    "交易日历",
    "证券资料",
    "交易状态",
    "行业分类",
    "校验",
    "写入",
    "提交",
]


async def run_download(path, manager, run):
    await manager.execute(
        run,
        [sys.executable, "-u", "-m", "stockfarm.workers.metadata.download"],
        {
            **os.environ,
            "STOCKFARM_DATA_DIR": str(path.parent),
            "STOCKFARM_RUN_ID": run.id,
        },
    )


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
    def __init__(self, manager):
        self.manager = manager
        self.pending = None
        self.path = data_directory() / "metadata.db"
        self.running = False
        self.error = None
        self.requested = asyncio.Event()

    def request(self):
        if self.running or self.requested.is_set():
            return False
        self.pending = self.manager.register("沪深 A 股元数据", "手动", STAGES)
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
        cancelled_at = None
        while True:
            delay = None
            if auto:
                snapshot = await asyncio.to_thread(current, self.path)
                if cancelled_at:
                    snapshot = {"synced_at": cancelled_at}
                delay = (
                    900 if self.error else next_delay(snapshot, datetime.now(SHANGHAI))
                )
            if delay != 0:
                try:
                    await asyncio.wait_for(self.requested.wait(), timeout=delay)
                except TimeoutError:
                    pass
            run = self.pending or self.manager.register(
                "沪深 A 股元数据", "自动", STAGES
            )
            self.pending = None
            self.requested.clear()
            self.running = True
            self.error = None
            try:
                if run.stop.is_set():
                    run.finish("cancelled", "已取消，未启动下载")
                else:
                    await run_download(self.path, self.manager, run)
                cancelled_at = run.finished_at if run.state == "cancelled" else None
                logger.info("Metadata refresh: %s", run.state)
            except Exception as exc:
                self.error = str(exc)
                logger.exception("Metadata refresh failed, retaining cached data")
            finally:
                self.running = False
