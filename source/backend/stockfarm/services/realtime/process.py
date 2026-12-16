"""API-side handle for the market collector subprocess."""

import asyncio
import json
import logging
import sys
from asyncio.subprocess import DEVNULL, PIPE
from time import monotonic

logger = logging.getLogger(__name__)

STALE_AFTER = 5.0
RESTART_DELAY = 2.0


class MarketProcess:
    """Supervise the collector: restart on exit, relay commands, cache its status."""

    def __init__(self, command=None, *, writes=None, feed=None):
        self.feed = feed
        self.writes = writes
        self.command = command or (
            sys.executable,
            "-u",
            "-m",
            "stockfarm.workers.realtime.market",
            *(("--priority",) if feed is not None else ()),
        )
        self.process = None
        self.status = None
        self.reported_at = 0.0
        self.manual = False
        self.task = None
        self.restarts = 0

    async def start(self):
        self.task = asyncio.create_task(self._supervise())

    async def _supervise(self):
        while True:
            try:
                self.process = await asyncio.create_subprocess_exec(
                    *self.command, stdin=PIPE, stdout=PIPE, stderr=DEVNULL
                )
            except OSError:
                logger.exception("Cannot start market collector")
                await asyncio.sleep(RESTART_DELAY)
                continue
            process = self.process
            sent = ()
            if self.manual:
                self._send("manual 1")
            try:
                while line := await process.stdout.readline():
                    if line.startswith(b"MINUTES "):
                        try:
                            await self.writes.relay(None, process, int(line.split()[1]))
                        except (OSError, EOFError, ValueError, RuntimeError):
                            logger.exception("Market batch relay failed")
                            break
                        continue
                    try:
                        self.status = json.loads(line)
                    except ValueError:
                        continue
                    if not self.status.get("closed", True):
                        self.manual = False
                    self.reported_at = monotonic()
                    if self.feed is not None:
                        active = tuple(
                            sorted(
                                s
                                for s, sub in self.feed.active.items()
                                if sub.expires > self.reported_at
                            )
                        )
                        if active != sent:
                            self._send("foreground " + " ".join(active))
                            sent = active
            finally:
                if process.returncode is None:
                    process.stdin.close()
                    try:
                        await asyncio.wait_for(process.wait(), 5)
                    except TimeoutError:
                        process.kill()
                await process.wait()
            self.status = None
            self.restarts += 1
            logger.warning("Market collector exited with %s", process.returncode)
            await asyncio.sleep(RESTART_DELAY)

    def _send(self, line: str):
        process = self.process
        if process is None or process.returncode is not None:
            return
        try:
            process.stdin.write(f"{line}\n".encode())
        except (BrokenPipeError, ConnectionResetError, RuntimeError):
            pass

    def set_manual(self, enabled: bool):
        self.manual = enabled
        self._send(f"manual {int(enabled)}")
        if self.status is not None:
            # Reflect the command immediately. The worker confirms within a second.
            self.status["manual"] = enabled and self.status["closed"]
            self.status["paused"] = self.status["closed"] and not self.status["manual"]

    def summary(self):
        alive = self.process is not None and self.process.returncode is None
        fresh = alive and monotonic() - self.reported_at <= STALE_AFTER
        base = {
            "pid": self.process.pid if alive else None,
            "alive": bool(alive and self.status is not None and fresh),
            "restarts": self.restarts,
        }
        if self.status is None or not fresh:
            return {
                **base,
                "closed": False,
                "manual": False,
                "paused": True,
                "interval": None,
                "last_success_at": None,
                "market": None,
            }
        return {**base, **self.status}

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        process, self.process = self.process, None
        if process is not None and process.returncode is None:
            try:
                process.stdin.close()
                await asyncio.wait_for(process.wait(), 5)
            except (TimeoutError, OSError):
                process.kill()
                await process.wait()
