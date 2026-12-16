"""Shanghai local polling windows for the A-share dashboard."""

import asyncio
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from stockfarm.storage.repositories.calendars.month import trading_day

SHANGHAI = ZoneInfo("Asia/Shanghai")


class MarketHours:
    def __init__(self, path: Path):
        self.path = path
        self._minute = None
        self._open = False
        self._lock = asyncio.Lock()

    async def is_open(self, now: datetime | None = None) -> bool:
        local = now.astimezone(SHANGHAI) if now else datetime.now(SHANGHAI)
        clock = local.time()
        # Include auction results published shortly after each session closes.
        if not (time(9, 15) <= clock < time(11, 31) or time(13) <= clock < time(15, 2)):
            return False

        # Share one lookup per minute across tabs and symbols. Recheck after metadata sync.
        minute = local.replace(second=0, microsecond=0)
        async with self._lock:
            if self._minute != minute:
                day = int(local.strftime("%Y%m%d"))
                opened = await asyncio.to_thread(trading_day, self.path, day)
                self._open = local.weekday() < 5 if opened is None else opened
                self._minute = minute
            return self._open
