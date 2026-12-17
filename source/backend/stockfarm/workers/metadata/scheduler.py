"""Independent backfills share a writer. Metadata changes require an idle market."""

import asyncio
import logging
import os
import shutil
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from stockfarm.services.backfill.options import DailyBackfill, FinancialBackfill
from stockfarm.services.backfill.schedule import Schedule
from stockfarm.services.metadata.selection import ALL, stages
from stockfarm.storage.backends.sqlite import data_directory, initialize_databases
from stockfarm.storage.repositories.calendars.month import trading_day
from stockfarm.storage.repositories.instruments.metadata import (
    backfill_readiness,
    current,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger("uvicorn.error")


async def run_download(path, manager, run):
    await manager.execute(
        run,
        [
            sys.executable,
            "-u",
            "-m",
            "stockfarm.workers.metadata.download",
            *run.datasets,
        ],
        {
            **os.environ,
            "STOCKFARM_DATA_DIR": str(path.parent),
            "STOCKFARM_RUN_ID": run.id,
        },
    )


def next_delay(snapshot, now):
    if not snapshot:
        return 0
    synced = datetime.fromtimestamp(snapshot["synced_at"] / 1000, SHANGHAI)
    # Refresh once before opening and once after publication of daily data.
    slots = [
        synced.replace(hour=h, minute=m, second=0, microsecond=0)
        for h, m in ((8, 30), (18, 0))
    ]
    target = next(
        (slot for slot in slots if slot > synced), slots[0] + timedelta(days=1)
    )
    return max(0, (target - now).total_seconds())


class MetadataScheduler:
    def __init__(self, manager):
        self.manager = manager
        self.factors = None
        self.collectors = ()
        self.readers_idle = None
        self.closing = False
        self.uploading = False
        self.pending = None
        self.path = data_directory() / "metadata.db"
        self.settings_path = self.path.with_name("schedule.json")
        self.settings = (
            Schedule.model_validate_json(self.settings_path.read_bytes())
            if self.settings_path.exists()
            else Schedule()
        )
        self.changed = asyncio.Event()
        self.enabled = os.getenv("STOCKFARM_INCREMENTAL_AUTO", "1") != "0"
        self.running = False
        self.error = None
        self.requested = asyncio.Event()
        self.jobs: dict[str, asyncio.Task] = {}
        self.idle = asyncio.Event()
        self.idle.set()

    def configure(self, settings):
        temp = self.settings_path.with_suffix(".tmp")
        temp.write_text(settings.model_dump_json())
        temp.replace(self.settings_path)
        self.settings = settings
        self.changed.set()

    def blocked(self, source: str) -> bool:
        if self.running or self.requested.is_set() or self.uploading:
            return True
        # F10 takes a symbol snapshot and never uses the market writer.
        if source == "f10":
            return bool(self.jobs.keys() & {"offline", "f10"})
        if source in ("bootstrap", "update"):
            return bool(self.jobs.keys() - {"f10"})
        # Composite tasks refresh mappings and use multiple providers.
        if not self.jobs:
            return False
        return (
            source in self.jobs
            or source in ("metadata", "offline")
            or bool(self.jobs.keys() & {"bootstrap", "update", "offline"})
        )

    def launch(self, run):
        source = run.options["source"]
        self.idle.clear()
        self.jobs[source] = asyncio.create_task(self.backfill(run))
        return run.id

    def request(self, datasets=ALL):
        if self.blocked("metadata"):
            return False
        self.pending = self.manager.register(
            "沪深 A 股元数据", "手动", stages(datasets), datasets
        )
        self.requested.set()
        return self.pending.id

    def request_import(self, upload, replace):
        if self.blocked("offline"):
            return False
        run = self.manager.register(
            "离线日 K 初始化", "手动", ["校验文件", "写入数据库", "提交"], ("offline",)
        )
        run.options = {"source": "offline", "replace": replace}
        run.log("全量覆盖" if replace else "初始化日线空库")
        self.idle.clear()
        self.jobs["offline"] = asyncio.create_task(self.import_file(run, upload))
        return run.id

    async def import_file(self, run, upload):
        collectors = [c for c in self.collectors if c.task is not None]
        try:
            for collector in collectors:
                await collector.close()
            if self.readers_idle is not None:
                await self.readers_idle.wait()
            if self.factors:
                await self.factors.drain()
            # The resident writer holds both WAL connections even when idle.
            await self.manager.writes.pause()
            await self.manager.execute(
                run,
                [
                    sys.executable,
                    "-u",
                    "-m",
                    "stockfarm.workers.backfill.offline",
                    str(upload),
                    "replace" if run.options["replace"] else "initialize",
                ],
                {**os.environ, "STOCKFARM_DATA_DIR": str(self.path.parent)},
                timeout=None,
            )
        except Exception:
            logger.exception("Offline initialization interrupted")
        finally:
            try:
                await asyncio.to_thread(
                    shutil.rmtree, upload.parent, ignore_errors=True
                )
                await asyncio.to_thread(initialize_databases, self.path.parent)
                if not self.closing:
                    await self.manager.writes.resume()
                    for collector in collectors:
                        await collector.start()
            finally:
                self.jobs.pop("offline", None)
                if self.factors:
                    self.factors.wake.set()
                self.idle.set()

    def request_pipeline(
        self,
        source: str,
        end: str,
        start: str = "1990-12-19",
        mode: str = "incremental",
        *,
        trigger="手动",
    ):
        if self.blocked(source):
            return False
        stages = ["Qlib 下载与校验", "导入因子与估值", "完成"]
        if source == "bootstrap":
            stages = ["基础元数据", "下载整包", "导入量价", *stages]
        elif source == "update":
            stages = ["基础元数据", "按日更新", "日 K 完成"]
        name = {
            "bootstrap": "一键初始化",
            "update": "每日增量",
            "qlib": "Qlib 因子与估值",
        }[source]
        run = self.manager.register(name, trigger, stages, ("bars_1d",))
        run.options = {
            "source": source,
            "start": start,
            "end": end,
            "mode": mode,
            "strategy": "archive",
            "workers": 1,
        }
        run.log(f"{name} · {start} 至 {end} · {mode}")
        return self.launch(run)

    def request_financial(self, options, *, trigger="手动"):
        if self.blocked("f10"):
            return False
        run = self.manager.register(
            "东方财富 F10 财务回补",
            trigger,
            ["准备", "按年度回补", "完成"],
            ("financial",),
        )
        run.options = {
            "source": "f10",
            "mode": "full" if options.full else "incremental",
            "start": str(options.start),
            "end": str(options.end),
            "workers": options.workers,
            "qps": options.qps,
        }
        run.log(
            f"{options.start} 至 {options.end} · {options.qps} QPS · {options.workers} 并发"
        )
        return self.launch(run)

    def request_daily(self, options, symbol=None, *, trigger="手动"):
        if self.blocked(options.source):
            return False
        if options.source == "qlib":
            return self.request_pipeline(
                "qlib", options.end.isoformat(), options.start.isoformat(), options.mode
            )
        archive = options.source == "tdx"
        run = self.manager.register(
            "通达信日 K 整包"
            if archive
            else f"{symbol} 日 K"
            if symbol
            else "沪深 A 股日 K",
            trigger,
            ["下载整包", "导入量价", "完成"]
            if archive
            else ["连接", "同步日 K", "完成"]
            if symbol
            else ["连接", "按股票下载", "核对交易日", "完成"]
            if options.strategy == "stock"
            else ["连接", "按日回补", "完成"],
            ("bars_1d",),
        )
        run.options = options.model_dump(mode="json")
        if archive:
            run.options.update(strategy="archive", workers=1)
        if symbol:
            run.options["symbol"] = symbol
        run.log(
            f"{options.start} 至 {options.end} · {options.mode} · 通达信整包"
            if archive
            else f"{options.start} 至 {options.end} · {options.mode} · {options.strategy} · {options.workers} 个下载进程"
        )
        return self.launch(run)

    def request_benchmarks(self, symbols, end, mode="incremental"):
        if self.blocked("baostock"):
            return False
        options = DailyBackfill(
            start="1990-12-19", end=end, mode=mode, strategy="stock"
        )
        return self.request_daily(options, symbol=",".join(symbols))

    async def status(self):
        return {
            "running": self.running or self.requested.is_set(),
            "error": self.error,
            "snapshot": await asyncio.to_thread(current, self.path),
        }

    async def backfill(self, run):
        try:
            if run.stop.is_set():
                run.finish("cancelled", "已取消，未启动下载")
                return
            opts = run.options
            archive = opts.get("source") == "tdx"
            module = (
                "financial"
                if opts["source"] == "f10"
                else "qlib"
                if opts.get("source") in ("bootstrap", "update", "qlib")
                else "archive"
                if archive
                else "daily"
            )
            command = [
                sys.executable,
                "-u",
                "-m",
                f"stockfarm.workers.backfill.{module}",
                opts["start"],
                opts["end"],
                opts["mode"],
            ]
            if module == "financial":
                command.extend([str(opts["qps"]), str(opts["workers"])])
            elif module == "qlib":
                command.append(opts["source"])
            elif not archive:
                command.extend([opts["strategy"], str(opts["workers"])])
                if opts.get("symbol"):
                    command.append(opts["symbol"])
            await self.manager.execute(
                run,
                command,
                {
                    **os.environ,
                    "STOCKFARM_DATA_DIR": str(self.path.parent),
                    "STOCKFARM_RUN_ID": run.id,
                    "STOCKFARM_WRITER_PIPE": "1",
                },
                timeout=None,
            )
        except Exception:
            logger.exception("Daily backfill interrupted")
        finally:
            self.jobs.pop(run.options["source"])
            if self.factors:
                self.factors.wake.set()
            if not self.jobs:
                self.idle.set()

    async def schedule_updates(self, now):
        day = now.date()
        due = set()
        settings = self.settings
        clock = now.strftime("%H:%M")
        if (
            settings.daily
            and clock >= settings.daily_time
            and not self.blocked("update")
        ):
            due.add("bars_1d")
        if (
            settings.financial
            and clock >= settings.financial_time
            and not self.blocked("f10")
        ):
            due.add("financial")
        if not due:
            return
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        due -= await asyncio.to_thread(
            self.manager.history.scheduled_since, int(midnight.timestamp() * 1000)
        )
        if not due:
            return
        ready = await asyncio.to_thread(backfill_readiness, self.path)
        if (
            "bars_1d" in due
            and ready["daily"]
            and await asyncio.to_thread(
                trading_day, self.path, int(day.strftime("%Y%m%d"))
            )
            is not False
        ):
            if settings is not self.settings:
                return
            self.request_pipeline(
                "update", day.isoformat(), day.isoformat(), trigger="定时"
            )
        if settings is self.settings and "financial" in due and ready["financial"]:
            self.request_financial(
                FinancialBackfill(start=day.year - 1, end=day.year), trigger="定时"
            )

    async def update_loop(self):
        while True:
            try:
                self.changed.clear()
                await self.schedule_updates(datetime.now(SHANGHAI))
            except Exception:
                logger.exception("Incremental scheduler check failed")
            try:
                await asyncio.wait_for(self.changed.wait(), 30)
            except TimeoutError:
                pass

    async def run(self):
        updates = None
        if self.enabled:
            updates = asyncio.create_task(self.update_loop())
        try:
            await self.metadata_loop()
        finally:
            if updates:
                updates.cancel()
                await asyncio.gather(updates, return_exceptions=True)
            jobs = list(self.jobs.values())
            for task in jobs:
                task.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    async def metadata_loop(self):
        auto = os.getenv("STOCKFARM_METADATA_AUTO", "1") != "0"
        cancelled_at = None
        while True:
            delay = None
            if "offline" in self.jobs:
                await self.idle.wait()
                continue
            if auto:
                snapshot = await asyncio.to_thread(current, self.path)
                if snapshot:
                    # A manual subset must not advance the full refresh schedule.
                    snapshot = (
                        {"synced_at": snapshot["full_sync_at"]}
                        if snapshot["full_sync_at"]
                        else None
                    )
                if cancelled_at:
                    snapshot = {"synced_at": cancelled_at}
                delay = (
                    900 if self.error else next_delay(snapshot, datetime.now(SHANGHAI))
                )
            if delay != 0:
                try:
                    await asyncio.wait_for(self.requested.wait(), timeout=delay)
                except TimeoutError:
                    pass
            if self.jobs:
                await self.idle.wait()
                # A pipeline may have refreshed the snapshot while we waited.
                continue
            run = self.pending or self.manager.register(
                "沪深 A 股元数据", "自动", stages(ALL), ALL
            )
            self.pending = None
            self.requested.clear()
            self.running = True
            self.error = None
            try:
                if run.stop.is_set():
                    run.finish("cancelled", "已取消，未启动下载")
                else:
                    await run_download(self.path, self.manager, run)
                cancelled_at = run.finished_at if run.state == "cancelled" else None
                logger.info("Metadata refresh: %s", run.state)
            except Exception as exc:
                self.error = str(exc)
                logger.exception("Metadata refresh failed, retaining cached data")
            finally:
                self.running = False
                if self.factors:
                    self.factors.wake.set()
