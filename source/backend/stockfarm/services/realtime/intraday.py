"""One expiring async poller per visible instrument, shared by all tabs."""

import asyncio
import logging
import random
from dataclasses import dataclass, field
from math import ceil
from time import monotonic, time_ns
from uuid import uuid4

import httpx

from stockfarm.providers.tencent.intraday import ENDPOINTS, fetch

logger = logging.getLogger(__name__)

RATE_LIMITED_STATUSES = frozenset({403, 429, 501})
FETCH_ERRORS = (
    httpx.HTTPError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    OverflowError,
)


def describe_error(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 501:
            return "HTTP 501 (WAF 限流)"
        if code == 429:
            return "HTTP 429 (请求过频)"
        if code == 403:
            return "HTTP 403 (访问受限)"
        return f"HTTP {code}"
    if isinstance(exc, httpx.TimeoutException):
        return "请求超时"
    if isinstance(exc, httpx.HTTPError):
        return "网络连接失败"
    if isinstance(exc, ValueError) and str(exc) == "stale quote":
        return "行情时间倒退"
    return "行情数据异常"


def is_rate_limited(exc):
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response.status_code in RATE_LIMITED_STATUSES
    )


@dataclass
class Node:
    name: str
    url: str
    failures: int = 0
    cooldown_until: float = 0.0
    last_error: str = ""


@dataclass
class Subscription:
    expires: float
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    snapshot: dict | None = None
    error: bool = False
    version: str = ""
    node: str = ""
    failures: int = 0
    last_error: str = ""
    next_attempt: float = 0.0
    updated_at: int | None = None


class IntradayFeed:
    def __init__(
        self,
        interval=1.0,
        ttl=6.0,
        *,
        endpoints=ENDPOINTS,
        market_hours=None,
        closed_interval=10.0,
        jitter=0.3,
        max_backoff=30.0,
        node_cooldown=5.0,
        rate_limit_cooldown=30.0,
        max_node_cooldown=300.0,
    ):
        self.interval = interval
        self.ttl = ttl
        self.closed_interval = max(interval, closed_interval)
        self.jitter = jitter
        self.max_backoff = max_backoff
        self.node_cooldown = node_cooldown
        self.rate_limit_cooldown = rate_limit_cooldown
        self.max_node_cooldown = max_node_cooldown
        self.client = httpx.AsyncClient(
            timeout=3,
            limits=httpx.Limits(keepalive_expiry=10.0),
        )
        self.nodes = [Node(name, url) for name, url in endpoints]
        self.active = {}
        self.tasks = set()
        self.market_hours = market_hours
        self.closed = False
        self.manual = False
        self.last_success_at = None
        self.reset_task = None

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
            for sub in self.active.values():
                if not sub.error:
                    sub.next_attempt = 0
                sub.wake.set()

    async def update_session(self):
        if self.market_hours is not None:
            self._session(not await self.market_hours.is_open())

    async def _reset_at_open(self):
        # A manual override must expire even if nobody keeps a dashboard open.
        while self.manual:
            await asyncio.sleep(30)
            await self.update_session()

    def set_manual(self, enabled: bool):
        self._session(self.closed, enabled)
        if (
            self.manual
            and self.market_hours
            and (not self.reset_task or self.reset_task.done())
        ):
            self.reset_task = asyncio.create_task(self._reset_at_open())

    def summary(self):
        subscriptions = [s for s in self.active.values() if s.expires > monotonic()]
        return {
            "closed": self.closed,
            "manual": self.manual,
            "paused": self.paused,
            "interval": None
            if self.paused
            else self.closed_interval
            if self.closed
            else self.interval,
            "symbols": len(subscriptions),
            "errors": sum(s.error for s in subscriptions) if not self.paused else 0,
            "last_success_at": self.last_success_at,
        }

    def _jittered(self, delay):
        if delay <= 0 or not self.jitter:
            return max(0.0, delay)
        low = max(0.1, 1.0 - self.jitter)
        high = 1.0 + self.jitter
        return delay * random.uniform(low, high)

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

    def _mark_success(self, node):
        if node.failures:
            logger.info("Intraday node %s recovered", node.name)
        node.failures = 0
        node.cooldown_until = 0.0
        node.last_error = ""

    def _mark_failure(self, node, exc, now, symbol):
        reason = describe_error(exc)
        node.failures += 1
        node.last_error = reason
        base = self.rate_limit_cooldown if is_rate_limited(exc) else self.node_cooldown
        if base > 0:
            cooldown = min(
                self.max_node_cooldown,
                self._jittered(base * (2 ** min(node.failures - 1, 5))),
            )
            node.cooldown_until = now + cooldown
        else:
            cooldown = 0.0
            node.cooldown_until = now
        logger.warning(
            "Intraday fetch failed for %s on %s: %s (cooldown %.1fs)",
            symbol,
            node.name,
            reason,
            cooldown,
        )
        return reason

    def _status(self, sub, now):
        nodes = []
        healthy = 0
        for node in self.nodes:
            remaining = max(0.0, node.cooldown_until - now)
            if remaining > 0:
                nodes.append(
                    {
                        "name": node.name,
                        "state": "cooldown",
                        "cooldown": ceil(remaining),
                        "error": node.last_error,
                    }
                )
            else:
                healthy += 1
                nodes.append(
                    {
                        "name": node.name,
                        "state": "ok",
                        "cooldown": 0,
                        "error": "",
                    }
                )
        retry_in = round(max(0.0, sub.next_attempt - now), 1) if sub.error else 0.0
        if self.paused:
            state = "paused"
        elif sub.error:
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

    def heartbeat(self, symbol, version="", *, closed=False):
        self._session(closed)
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
            "error": sub.error and not self.paused,
            "version": sub.version,
            "status": self._status(sub, now),
        }

    async def poll(self, symbol, sub):
        try:
            while monotonic() < sub.expires:
                sub.wake.clear()
                if self.paused or sub.next_attempt > monotonic():
                    deadline = (
                        sub.expires
                        if self.paused
                        else min(sub.next_attempt, sub.expires)
                    )
                    try:
                        await asyncio.wait_for(sub.wake.wait(), deadline - monotonic())
                    except TimeoutError:
                        pass
                    continue
                await self.update_session()
                if self.paused or monotonic() >= sub.expires:
                    continue
                start = monotonic()
                succeeded = False
                last_reason = ""
                for node in self._candidates(start):
                    if self.paused:
                        break
                    try:
                        new = await fetch(self.client, symbol, node.url)
                        old = sub.snapshot
                        if old and (new["bar"]["trade_date"], new["time"]) < (
                            old["bar"]["trade_date"],
                            old["time"],
                        ):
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
                        succeeded = True
                        break
                    except FETCH_ERRORS as exc:
                        now = monotonic()
                        last_reason = self._mark_failure(node, exc, now, symbol)
                        sub.node = node.name

                now = monotonic()
                if self.paused:
                    continue
                if succeeded:
                    delay = (
                        self.closed_interval
                        if self.closed
                        else self._jittered(self.interval)
                    )
                    sub.next_attempt = max(now, start + delay)
                else:
                    sub.error = True
                    sub.failures += 1
                    sub.last_error = last_reason
                    delay = self._backoff(sub.failures)
                    soonest = min(node.cooldown_until for node in self.nodes) - now
                    if soonest > delay:
                        delay = min(self.max_backoff, soonest)
                    if self.closed:
                        delay = max(delay, self.closed_interval)
                    sub.next_attempt = now + delay

        finally:
            self.active.pop(symbol, None)

    async def close(self):
        if self.reset_task:
            self.reset_task.cancel()
            await asyncio.gather(self.reset_task, return_exceptions=True)
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.client.aclose()
