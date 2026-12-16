"""FIFO admission to the shared SQLite writer, with no market data in the task queue."""

import asyncio
import json
import sys
from asyncio.subprocess import PIPE

from stockfarm.storage.backends.sqlite import activity


class WriteQueue:
    def __init__(self):
        # asyncio.Lock queues waiters in arrival order. Each producer waits for
        # its receipt before sending more, so even slow disks bound memory use.
        self.turn = asyncio.Lock()
        self.process = None
        self.paused = False

        self.monitor: asyncio.Task | None = None

    async def _ensure_writer(self):
        if self.paused:
            raise RuntimeError("离线初始化期间写入已暂停")
        if self.process is None or self.process.returncode is not None:
            self.process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-u",
                "-m",
                "stockfarm.workers.backfill.writer",
                stdin=PIPE,
                stdout=PIPE,
            )

    async def start(self):
        await self._ensure_writer()
        self.monitor = asyncio.create_task(self._monitor())

    async def _monitor(self):
        # Relay can also replace a dead writer immediately for the next batch.
        while True:
            process = self.process
            if process is not None:
                await process.wait()
            await asyncio.sleep(1)
            async with self.turn:
                await self._ensure_writer()

    def status(self):
        alive = self.process is not None and self.process.returncode is None
        return {"pid": self.process.pid if alive else None, "busy": self.turn.locked()}

    async def pause(self):
        # Prevent new relays before waiting for an admitted batch to finish.
        self.paused = True
        async with self.turn:
            await self.close()

    async def resume(self):
        self.paused = False
        await self.start()

    async def close(self):
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
            self.monitor = None
        process, self.process = self.process, None
        if process is not None:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                process.kill()
                await process.wait()

    async def relay(self, run, worker, size: int):
        if not 0 < size <= 128 * 1024**2:
            raise ValueError("写入批次长度异常")
        # Resident market polling has no cancellable download run.
        if run is not None and self.turn.locked():
            run.log("等待写库进程处理上一批")
            await run.flush_history()
        async with self.turn:
            if run is not None and run.stop.is_set():
                return
            await self._ensure_writer()
            writer = self.process
            if run is not None and run.writer_pid != writer.pid:
                run.writer_pid = writer.pid
                run.log(f"共享写库进程 · PID {writer.pid}")
                await run.flush_history()
            completed = False
            try:
                writer.stdin.write(f"{size}\n".encode())
                while size:
                    chunk = await worker.stdout.readexactly(min(size, 256 * 1024))
                    writer.stdin.write(chunk)
                    await writer.stdin.drain()
                    size -= len(chunk)
                line = await writer.stdout.readline()
                if line in (b"COMMIT?\n", b"COMMIT?\r\n"):
                    # No yield between the cancellation check and authorization.
                    writer.stdin.write(
                        b"ROLLBACK\n"
                        if run is not None and run.stop.is_set()
                        else b"COMMIT\n"
                    )
                    await writer.stdin.drain()
                    # Once authorized, finish draining this receipt even when the
                    # downloader is cancelled. Do not kill an authorized commit.
                    receipt = asyncio.create_task(writer.stdout.readline())
                    try:
                        line = await asyncio.shield(receipt)
                    except asyncio.CancelledError:
                        line = await receipt
                        if line:
                            completed = True
                            activity.add(*json.loads(line)["sqlite"])
                        raise
                if not line:
                    raise RuntimeError("写库进程退出，请核对已提交批次")
                reply = json.loads(line)
                activity.add(*reply["sqlite"])
            except BaseException:
                # A partial frame or interrupted transaction must never leak
                # into the next run. SQLite rolls back an uncommitted batch.
                if completed:
                    raise
                if writer.returncode is None:
                    try:
                        writer.kill()
                    except ProcessLookupError:
                        pass
                await writer.wait()
                self.process = None
                raise
            if run is None or not run.stop.is_set():
                worker.stdin.write(line)
                await worker.stdin.drain()
