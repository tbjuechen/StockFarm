"""Fair scheduling for a single global 1 QPS stream of Tencent requests."""

import asyncio
from collections import deque
from math import ceil
from time import monotonic

from stockfarm.providers.tencent.intraday import BATCH_SIZE


class RequestClock:
    """Rate-limit all Tencent requests globally; at most one detail call queues ahead."""

    def __init__(self, interval: float = 1.0):
        self.interval = interval
        self.details = asyncio.Lock()
        self.turn = asyncio.Lock()
        self.next_start = 0.0

    async def acquire(self, *, detail=False):
        if detail:
            async with self.details:
                await self.acquire()
            return
        async with self.turn:
            remaining = self.next_start - monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)
            self.next_start = monotonic() + self.interval


class MarketPool:
    def __init__(self, batch_size: int = BATCH_SIZE):
        self.batch_size = batch_size
        self.symbols: deque[str] = deque()
        self.snapshots: dict[str, dict] = {}
        self.last_size = 0
        self.last_received = 0
        self.host = ""
        self.error = ""
        self.last_success_at = None

    def reload(self, symbols: list[str]):
        # Keep the current rotation position when metadata is refreshed.
        universe = set(symbols)
        self.symbols = deque(s for s in self.symbols if s in universe)
        existing = set(self.symbols)
        self.symbols.extend(s for s in symbols if s not in existing)
        for s in self.snapshots.keys() - universe:
            del self.snapshots[s]

    def batch(self) -> list[str]:
        count = min(len(self.symbols), self.batch_size)
        selected = []
        for _ in range(count):
            selected.append(self.symbols[0])
            self.symbols.rotate(-1)
        return selected

    def status(self, nodes=(), now: float | None = None):
        current = monotonic() if now is None else now
        node_list = []
        healthy = 0
        for node in nodes:
            remaining = max(0.0, node.cooldown_until - current)
            if remaining > 0:
                node_list.append(
                    {
                        "name": node.name,
                        "state": "cooldown",
                        "cooldown": ceil(remaining),
                        "error": node.last_error,
                    }
                )
            else:
                healthy += 1
                node_list.append(
                    {
                        "name": node.name,
                        "state": "ok",
                        "cooldown": 0,
                        "error": "",
                    }
                )
        return {
            "size": len(self.symbols),
            "cached": len(self.snapshots),
            "batch_size": self.batch_size,
            "requested": self.last_size,
            "received": self.last_received,
            "node": self.host,
            "healthy_nodes": healthy,
            "total_nodes": len(nodes),
            "nodes": node_list,
            "last_success_at": self.last_success_at,
            "error": self.error,
            "qps": 1,
        }
