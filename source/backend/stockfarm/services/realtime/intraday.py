"""Visible instruments subscribe to the priority collector via heartbeats."""

import asyncio
from dataclasses import dataclass
from time import monotonic

from stockfarm.storage.repositories import minutes


@dataclass
class Subscription:
    expires: float


class IntradayFeed:
    def __init__(self, path, market_hours, ttl=6.0):
        self.path = path
        self.market_hours = market_hours
        self.ttl = ttl
        self.active = {}
        self.closed = False
        self.last_success_at = None

    async def update_session(self):
        self.closed = not await self.market_hours.is_open()

    def expire(self):
        now = monotonic()
        for symbol in [s for s, sub in self.active.items() if sub.expires <= now]:
            del self.active[symbol]

    def summary(self):
        self.expire()
        return {
            "closed": self.closed,
            "interval": 1,
            "symbols": len(self.active),
            "errors": 0,
            "last_success_at": self.last_success_at,
        }

    async def heartbeat(self, symbol, version=""):
        self.active[symbol] = Subscription(monotonic() + self.ttl)
        snapshot, current, received = await asyncio.to_thread(
            minutes.snapshot, self.path, symbol, version
        )
        if received:
            self.last_success_at = max(received, self.last_success_at or 0)
        return {
            "snapshot": snapshot,
            "source": "local" if current else None,
            "error": False,
            "version": current,
        }
