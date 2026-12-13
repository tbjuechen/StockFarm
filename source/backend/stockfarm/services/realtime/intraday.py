"""One expiring async poller per visible instrument, shared by all tabs."""

import asyncio
import logging
import random
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, time_ns
from uuid import uuid4

import httpx

from stockfarm.providers.tencent.intraday import ENDPOINTS, fetch
from stockfarm.storage.repositories.snapshots import intraday as snapshots

from .nodes import FETCH_ERRORS, Node, NodePolicy, node_states, older

logger = logging.getLogger(__name__)


@dataclass
class Subscription:
    expires: float
    snapshot: dict | None = None
    error: bool = False
    version: str = ""
    node: str = ""
    failures: int = 0
    last_error: str = ""
    next_attempt: float = 0.0
    updated_at: int | None = None


class IntradayFeed(NodePolicy):
    def __init__(
        self,
        interval=1.0,
        ttl=6.0,
        *,
        endpoints=ENDPOINTS,
        market_hours=None,
        snapshot_path: Path | None = None,
        jitter=0.3,
        max_backoff=30.0,
        node_cooldown=5.0,
        rate_limit_cooldown=30.0,
        max_node_cooldown=300.0,
    ):
        self.interval = interval
        self.ttl = ttl
        self.jitter = jitter
        self.max_backoff = max_backoff
        self.node_cooldown = node_cooldown
        self.rate_limit_cooldown = rate_limit_cooldown
        self.max_node_cooldown = max_node_cooldown
        self.client = httpx.AsyncClient(
            timeout=3, limits=httpx.Limits(keepalive_expiry=10.0)
        )
        self.nodes = [Node(name, url) for name, url in endpoints]
        self.active = {}
        self.tasks = set()
        self.snapshot_path = snapshot_path
        self.pending_snapshots = {}
        self.snapshot_writer = None
        self.market_hours = market_hours
        self.closed = False
        self.last_success_at = None

    @staticmethod
    def _older(new, old):
        return older(new, old)

    async def update_session(self):
        if self.market_hours is not None:
            self.closed = not await self.market_hours.is_open()

    def summary(self):
        now = monotonic()
        subscriptions = [s for s in self.active.values() if s.expires > now]
        return {
            "closed": self.closed,
            "interval": self.interval,
            "symbols": len(subscriptions),
            "errors": sum(s.error for s in subscriptions),
            "last_success_at": self.last_success_at,
        }

    def _backoff(self, failures):
        base = min(self.max_backoff, self.interval * (2 ** min(failures, 6)))
        return min(self.max_backoff, self._jittered(base))

    def _candidates(self, now):
        ready = [node for node in self.nodes if now >= node.cooldown_until]
        if ready:
            random.shuffle(ready)
            return ready
        # Half-open probe: only try the node closest to leaving cooldown.
        return [min(self.nodes, key=lambda node: node.cooldown_until)]

    def _status(self, sub, now):
        healthy, nodes = node_states(self.nodes, now)
        retry_in = round(max(0.0, sub.next_attempt - now), 1) if sub.error else 0.0
        if sub.error:
            state = "backoff" if retry_in > 0 else "retrying"
        elif sub.updated_at is None:
            state = "connecting"
        else:
            state = "ok"
        return {
            "state": state,
            "node": sub.node,
            "healthy_nodes": healthy,
            "total_nodes": len(self.nodes),
            "failures": sub.failures,
            "retry_in": retry_in,
            "last_error": sub.last_error,
            "updated_at": sub.updated_at,
            "nodes": nodes,
        }

    def heartbeat(self, symbol, version=""):
        now = monotonic()
        sub = self.active.get(symbol)
        if sub is None:
            sub = self.active[symbol] = Subscription(now + self.ttl)
            task = asyncio.create_task(self.poll(symbol, sub))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        sub.expires = now + self.ttl
        return {
            "snapshot": sub.snapshot if sub.version != version else None,
            "source": (
                None
                if sub.snapshot is None
                else "local"
                if sub.error or sub.updated_at is None
                else "tencent"
            ),
            "error": sub.error,
            "version": sub.version,
            "status": self._status(sub, now),
        }

    async def _restore(self, symbol, sub):
        if not self.snapshot_path:
            return
        try:
            if symbol in self.pending_snapshots:
                snapshot, _ = self.pending_snapshots[symbol]
            else:
                snapshot = await asyncio.to_thread(
                    snapshots.load, self.snapshot_path, symbol
                )
            if snapshot:
                sub.snapshot = snapshot
                sub.version = uuid4().hex
        except (sqlite3.Error, ValueError):
            logger.exception("Cannot read local intraday snapshot for %s", symbol)

    async def _write_snapshots(self, path: Path):
        while self.pending_snapshots:
            batch, self.pending_snapshots = self.pending_snapshots, {}
            try:
                await asyncio.to_thread(snapshots.save, path, batch)
            except (sqlite3.Error, ValueError):
                logger.exception("Cannot persist local intraday snapshots")

    def _persist(self, symbol, snapshot, updated_at):
        if self.snapshot_path is not None and snapshot.get("points"):
            self.pending_snapshots[symbol] = (snapshot, updated_at)
            if self.snapshot_writer is None or self.snapshot_writer.done():
                self.snapshot_writer = asyncio.create_task(
                    self._write_snapshots(self.snapshot_path)
                )

    async def poll(self, symbol, sub):
        try:
            await self._restore(symbol, sub)
            while monotonic() < sub.expires:
                start = monotonic()
                if sub.next_attempt > start:
                    await asyncio.sleep(min(sub.next_attempt, sub.expires) - start)
                    continue
                succeeded = False
                last_reason = ""
                for node in self._candidates(start):
                    if monotonic() >= sub.expires:
                        break
                    try:
                        new = await fetch(self.client, symbol, node.url)
                        old = sub.snapshot
                        if old and self._older(new, old):
                            raise ValueError("stale quote")
                        if old != new:
                            sub.snapshot = new
                            sub.version = uuid4().hex
                        self._mark_success(node)
                        sub.error = False
                        sub.failures = 0
                        sub.last_error = ""
                        sub.node = node.name
                        sub.updated_at = time_ns() // 1_000_000
                        self.last_success_at = sub.updated_at
                        if old != new:
                            self._persist(symbol, new, sub.updated_at)
                        succeeded = True
                        break
                    except FETCH_ERRORS as exc:
                        now = monotonic()
                        last_reason = self._mark_failure(node, exc, now, symbol)
                        sub.node = node.name

                now = monotonic()
                if succeeded:
                    sub.next_attempt = max(now, start + self._jittered(self.interval))
                elif not last_reason:
                    continue
                else:
                    sub.error = True
                    sub.failures += 1
                    sub.last_error = last_reason
                    delay = self._backoff(sub.failures)
                    soonest = min(node.cooldown_until for node in self.nodes) - now
                    if soonest > delay:
                        delay = min(self.max_backoff, soonest)
                    sub.next_attempt = now + delay

        finally:
            self.active.pop(symbol, None)

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.snapshot_writer is not None:
            await self.snapshot_writer
        await self.client.aclose()
