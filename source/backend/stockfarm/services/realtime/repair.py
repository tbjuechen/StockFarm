"""Check each market symbol once per quote minute, outside the batch loop."""

import asyncio
import logging
import sqlite3
from collections import OrderedDict
from datetime import datetime
from time import monotonic, time_ns

from stockfarm.providers.tencent.intraday import ENDPOINTS, fetch
from stockfarm.storage.repositories import minutes

from .market import RequestClock
from .nodes import FETCH_ERRORS
from .session import SHANGHAI

logger = logging.getLogger(__name__)


def today():
    return int(datetime.now(SHANGHAI).strftime("%Y%m%d"))


class MinuteRepair:
    def __init__(self, path, submit):
        self.path = path
        self.submit = submit
        self.pending = OrderedDict()
        self.checked = {}
        self.retry = {}
        self.day = None
        self.clock = RequestClock(1.0)
        self.endpoint = 0

    def enqueue(self, batch):
        day = today()
        if self.day != day:
            self.pending.clear()
            self.checked.clear()
            self.retry.clear()
            self.day = day
        now = monotonic()
        for symbol, item in batch.items():
            minute = int(item["time"][:5].replace(":", ""))
            if (
                item["bar"]["trade_date"] == day
                and minute > 930
                and self.checked.get(symbol, 0) < minute
                and self.retry.get(symbol, 0) <= now
            ):
                self.pending[symbol] = minute

    async def step(self, collector):
        symbol, minute = self.pending.popitem(last=False)
        day = self.day
        if not await asyncio.to_thread(minutes.missing, self.path, symbol, day, minute):
            self.checked[symbol] = minute
            return
        await self.clock.acquire()
        if collector.paused or day != today():
            return
        self.retry[symbol] = monotonic() + 300
        _, url = ENDPOINTS[self.endpoint]
        self.endpoint = (self.endpoint + 1) % len(ENDPOINTS)
        result = await fetch(collector.client, symbol, url)
        if result["bar"]["trade_date"] != day:
            return
        points = [p for p in result["points"] if int(p["time"]) < minute]
        if points:
            await self.submit(symbol, day, points, time_ns() // 1_000_000)

    async def run(self, collector):
        while True:
            if collector.paused or not self.pending:
                await asyncio.sleep(0.25)
                continue
            try:
                await self.step(collector)
            except (*FETCH_ERRORS, OSError, sqlite3.Error, RuntimeError):
                logger.warning("Minute repair failed", exc_info=True)
                await asyncio.sleep(2)
