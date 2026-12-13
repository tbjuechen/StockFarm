"""Endpoint health shared by the foreground feed and the market collector."""

import logging
import random
from dataclasses import dataclass
from math import ceil

import httpx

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


def older(new, old):
    return (new["bar"]["trade_date"], new["time"]) < (
        old["bar"]["trade_date"],
        old["time"],
    )


@dataclass
class Node:
    name: str
    url: str
    failures: int = 0
    cooldown_until: float = 0.0
    last_error: str = ""


def node_states(nodes, now):
    states = []
    healthy = 0
    for node in nodes:
        remaining = max(0.0, node.cooldown_until - now)
        if remaining > 0:
            states.append(
                {
                    "name": node.name,
                    "state": "cooldown",
                    "cooldown": ceil(remaining),
                    "error": node.last_error,
                }
            )
        else:
            healthy += 1
            states.append(
                {"name": node.name, "state": "ok", "cooldown": 0, "error": ""}
            )
    return healthy, states


class NodePolicy:
    """Cooldown bookkeeping. Hosts set the timing attributes used below."""

    jitter: float
    node_cooldown: float
    rate_limit_cooldown: float
    max_node_cooldown: float

    def _jittered(self, delay):
        if delay <= 0 or not self.jitter:
            return max(0.0, delay)
        low = max(0.1, 1.0 - self.jitter)
        high = 1.0 + self.jitter
        return delay * random.uniform(low, high)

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
