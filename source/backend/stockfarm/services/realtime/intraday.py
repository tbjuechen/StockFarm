"""One expiring async poller per visible instrument, shared by all tabs."""

import asyncio
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

import httpx

from stockfarm.providers.tencent.intraday import fetch


@dataclass
class Subscription:
    expires: float
    snapshot: dict | None = None
    error: bool = False
    version: str = ""


class IntradayFeed:
    def __init__(self, interval=1.0, ttl=6.0):
        self.interval = interval
        self.ttl = ttl
        self.client = httpx.AsyncClient(timeout=3)
        self.active = {}
        self.tasks = set()

    def heartbeat(self, symbol, version=""):
        sub = self.active.get(symbol)
        if sub is None:
            sub = self.active[symbol] = Subscription(monotonic() + self.ttl)
            task = asyncio.create_task(self.poll(symbol, sub))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        sub.expires = monotonic() + self.ttl
        return {
            "snapshot": sub.snapshot if sub.version != version else None,
            "error": sub.error,
            "version": sub.version,
        }

    async def poll(self, symbol, sub):
        try:
            while monotonic() < sub.expires:
                start = monotonic()
                try:
                    new = await fetch(self.client, symbol)
                    old = sub.snapshot
                    if old and (new["bar"]["trade_date"], new["time"]) < (
                        old["bar"]["trade_date"],
                        old["time"],
                    ):
                        raise ValueError("stale quote")
                    if old != new:
                        sub.snapshot = new
                        sub.version = uuid4().hex
                    sub.error = False
                except (
                    httpx.HTTPError,
                    ValueError,
                    TypeError,
                    KeyError,
                    IndexError,
                    AttributeError,
                    OverflowError,
                ):
                    sub.error = True
                await asyncio.sleep(max(0, start + self.interval - monotonic()))
        finally:
            self.active.pop(symbol, None)

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.client.aclose()
