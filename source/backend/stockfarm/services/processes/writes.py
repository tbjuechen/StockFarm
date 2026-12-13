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

    async def close(self):
        process, self.process = self.process, None
        if process is not None:
            process.stdin.close()
            await process.wait()

    async def relay(self, run, worker, size: int):
        if not 0 < size <= 128 * 1024**2:
            raise ValueError("写入批次长度异常")
        if self.turn.locked():
            run.log("等待写库进程处理上一批")
        async with self.turn:
            if run.stop.is_set():
                return
            if self.process is None or self.process.returncode is not None:
                self.process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-u",
                    "-m",
                    "stockfarm.workers.backfill.writer",
                    stdin=PIPE,
                    stdout=PIPE,
                )
            writer = self.process
            if run.writer_pid != writer.pid:
                run.writer_pid = writer.pid
                run.log(f"共享写库进程 · PID {writer.pid}")
            try:
                writer.stdin.write(f"{size}\n".encode())
                while size:
                    chunk = await worker.stdout.readexactly(min(size, 256 * 1024))
                    writer.stdin.write(chunk)
                    await writer.stdin.drain()
                    size -= len(chunk)
                line = await writer.stdout.readline()
                if line == b"COMMIT?\n":
                    # No yield between the cancellation check and authorization.
                    writer.stdin.write(
                        b"ROLLBACK\n" if run.stop.is_set() else b"COMMIT\n"
                    )
                    # Once authorized, finish draining this receipt even when the
                    # downloader is cancelled. Do not kill an authorized commit.
                    receipt = asyncio.create_task(writer.stdout.readline())
                    try:
                        line = await asyncio.shield(receipt)
                    except asyncio.CancelledError:
                        line = await receipt
                        if line:
                            activity.add(*json.loads(line)["sqlite"])
                        raise
                if not line:
                    raise RuntimeError("写库进程退出，请核对已提交批次")
                reply = json.loads(line)
                activity.add(*reply["sqlite"])
            except BaseException:
                # A partial frame or interrupted transaction must never leak
                # into the next run. SQLite rolls back an uncommitted batch.
                if writer.returncode is None:
                    try:
                        writer.kill()
                    except ProcessLookupError:
                        pass
                await writer.wait()
                self.process = None
                raise
            if not run.stop.is_set():
                worker.stdin.write(line)
                await worker.stdin.drain()
