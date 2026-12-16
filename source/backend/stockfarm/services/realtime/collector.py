"""Slow full-market batch collector. Runs in its own process, never in the API."""

import asyncio
import logging
import sqlite3
from pathlib import Path
from time import monotonic, time_ns

import httpx

from stockfarm.providers.tencent.intraday import (
    BATCH_ENDPOINTS,
    BATCH_SIZE,
    fetch_batch,
)
from stockfarm.storage.repositories.instruments.catalog import market_symbols

from .market import MarketPool, RequestClock
from .nodes import FETCH_ERRORS, Node, NodePolicy, older
from .repair import MinuteRepair
from .session import MarketHours

logger = logging.getLogger(__name__)


class MarketCollector(NodePolicy):
    def __init__(
        self,
        metadata_path: Path | None = None,
        *,
        submit_minutes=None,
        submit_repair=None,
        priority=False,
        batch_endpoints=BATCH_ENDPOINTS,
        batch_size=BATCH_SIZE,
        clock_interval=1.0,
        market_hours: MarketHours | None = None,
        closed_interval=10.0,
        jitter=0.3,
        node_cooldown=5.0,
        rate_limit_cooldown=30.0,
        max_node_cooldown=300.0,
    ):
        self.priority = priority
        self.foreground = set()
        self.watched = set()
        self.indices = set()
        self.submit_minutes = submit_minutes
        self.metadata_path = metadata_path
        self.market_hours = market_hours or (
            MarketHours(metadata_path) if metadata_path else None
        )
        self.closed_interval = closed_interval
        self.jitter = jitter
        self.node_cooldown = node_cooldown
        self.rate_limit_cooldown = rate_limit_cooldown
        self.max_node_cooldown = max_node_cooldown
        self.client = httpx.AsyncClient(
            timeout=3, limits=httpx.Limits(keepalive_expiry=10.0)
        )
        self.market = MarketPool(batch_size=batch_size)
        self.clock = RequestClock(interval=clock_interval)
        self.batch_nodes = [Node(host, host) for host in batch_endpoints]
        self.closed = False
        self.manual = False
        self.last_success_at = None
        self.wake = asyncio.Event()
        self.task = None
        self.repair_task = None
        self.repair = (
            MinuteRepair(metadata_path.with_name("intraday.db"), submit_repair)
            if submit_repair and metadata_path
            else None
        )

    @property
    def paused(self):
        return self.closed and not self.manual

    def _session(self, closed: bool, manual: bool | None = None):
        previous = (self.closed, self.manual)
        self.closed = closed
        if not closed:
            self.manual = False
        elif manual is not None:
            self.manual = manual
        if previous != (self.closed, self.manual):
            self.wake.set()

    async def update_session(self):
        if self.market_hours is not None:
            self._session(not await self.market_hours.is_open())

    def set_manual(self, enabled: bool):
        self._session(self.closed, enabled and self.closed)

    def start(self):
        self.task = asyncio.create_task(self._loop())
        if self.repair:
            self.repair_task = asyncio.create_task(self.repair.run(self))

    def refresh_priority(self):
        symbols = self.foreground | self.indices | self.watched
        self.market.reload(sorted(symbols))
        if symbols and not self.paused and not self.market.last_size:
            self.wake.set()

    async def _loop(self):
        reload_at = 0.0
        while True:
            self.wake.clear()
            delay = 5.0
            try:
                await self.update_session()
                if not self.paused:
                    if (
                        not self.priority
                        and self.metadata_path is not None
                        and monotonic() >= reload_at
                    ):
                        symbols = await asyncio.to_thread(
                            market_symbols, self.metadata_path
                        )
                        self.market.reload(symbols)
                        reload_at = monotonic() + (60 if symbols else 5)
                    delay = await self._batch()
            except (OSError, sqlite3.Error):
                logger.exception("Market universe unavailable")
                self.market.error = "证券池读取失败"
            if delay > 0:
                try:
                    await asyncio.wait_for(self.wake.wait(), delay)
                except TimeoutError:
                    pass

    async def _batch(self):
        now = monotonic()
        node = next((n for n in self.batch_nodes if n.cooldown_until <= now), None)
        if not node:
            return max(0.1, min(n.cooldown_until for n in self.batch_nodes) - now)
        if not self.market.symbols:
            return 5.0
        await self.clock.acquire()
        await self.update_session()
        if self.paused:
            return 5.0
        self.batch_nodes.remove(node)
        self.batch_nodes.append(node)
        symbols = self.market.batch()
        if not symbols:
            return 5.0
        market = self.market
        market.host = node.name
        market.last_size = len(symbols)
        market.last_received = 0
        try:
            data = await fetch_batch(self.client, symbols, node.name)
        except FETCH_ERRORS as exc:
            market.error = self._mark_failure(node, exc, monotonic(), "market")
        else:
            self._mark_success(node)
            market.error = ""
            market.last_received = len(data)
            market.last_success_at = time_ns() // 1_000_000
            self.last_success_at = market.last_success_at
            if data and self.submit_minutes:
                try:
                    await self.submit_minutes(data, market.last_success_at)
                    if self.repair:
                        self.repair.enqueue(data, urgent=self.foreground)
                except RuntimeError:
                    market.error = "分时写入失败，本批未保存"
                    logger.exception("Cannot persist market minutes")
            for symbol, item in data.items():
                old = market.snapshots.get(symbol)
                if old and older(item, old):
                    continue
                market.snapshots[symbol] = item
        return self.closed_interval if self.closed else 0.0

    def summary(self):
        return {
            "sources": {
                "foreground": len(self.foreground),
                "watchlist": len(self.watched),
                "indices": len(self.indices),
            }
            if self.priority
            else None,
            "closed": self.closed,
            "manual": self.manual,
            "paused": self.paused,
            "interval": None
            if self.paused
            else self.closed_interval
            if self.closed
            else self.clock.interval,
            "last_success_at": self.last_success_at,
            "market": self.market.status(self.batch_nodes),
        }

    async def close(self):
        if self.repair_task:
            self.repair_task.cancel()
            await asyncio.gather(self.repair_task, return_exceptions=True)
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.client.aclose()
