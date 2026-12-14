"""Lightweight availability checks, independent of coverage and sync versions."""

import asyncio
import os
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from time import monotonic, time_ns

import httpx

from stockfarm.providers import csindex as index_files
from stockfarm.providers.eastmoney import f10
from stockfarm.providers.qlib.releases import PACKS, REPO
from stockfarm.providers.tdx.archive import URL
from stockfarm.providers.tencent.intraday import ENDPOINTS, fetch
from stockfarm.services.realtime.nodes import FETCH_ERRORS, describe_error
from stockfarm.storage.repositories.processes import History

TTL = 5 * 60


@dataclass(frozen=True, slots=True)
class Health:
    code: str
    state: str
    detail: str
    checked_at: int | None
    elapsed_ms: int | None = None


def now() -> int:
    return time_ns() // 1_000_000


def baostock(history: History) -> Health:
    result = history.metadata_result()
    if not result:
        return Health("baostock", "unknown", "暂无元数据任务记录", None)
    state, stamp, denied = result
    if state in ("starting", "running", "committing", "cancelling"):
        return Health("baostock", "busy", "元数据任务执行中", stamp)
    if denied:
        return Health(
            "baostock", "restricted", "最近登录被拒绝 · 黑名单 10001011", stamp
        )
    if state != "succeeded":
        return Health("baostock", "unknown", "最近同步未完成，请查看进程日志", stamp)
    if now() - stamp > 900_000:
        return Health("baostock", "unknown", "上次同步成功已超过 15 分钟", stamp)
    return Health("baostock", "ok", "近期元数据同步成功", stamp)


async def tencent(client: httpx.AsyncClient) -> str:
    for name, url in ENDPOINTS:
        try:
            async with asyncio.timeout(1.2):
                result = await fetch(client, "000001.SH", url)
            day = date.fromisoformat(str(result["bar"]["trade_date"]))
            return f"{name} · 分时 {day}"
        except (*FETCH_ERRORS, TimeoutError):
            if url == ENDPOINTS[-1][1]:
                raise
    raise ValueError("no endpoints")


def local_header(path: Path, magic: bytes) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return f.read(len(magic)) == magic


async def header(client: httpx.AsyncClient, url: str, magic: bytes) -> None:
    # Servers may ignore Range. Close as soon as the header arrives.
    async with client.stream(
        "GET", url, headers={"Range": "bytes=0-3", "Accept-Encoding": "identity"}
    ) as response:
        response.raise_for_status()
        data = b""
        async for chunk in response.aiter_bytes():
            data += chunk[: len(magic)]
            if len(data) >= len(magic):
                break
        if not data.startswith(magic):
            raise ValueError("invalid archive header")


async def tdx(client: httpx.AsyncClient) -> str:
    local = os.getenv("STOCKFARM_TDX_ZIP")
    magic = b"PK\x03\x04"
    if local:
        if not await asyncio.to_thread(local_header, Path(local).expanduser(), magic):
            raise OSError
        return "本地 ZIP 文件头正常"
    await header(client, URL, magic)
    return "日线 ZIP 文件头正常"


async def qlib(client: httpx.AsyncClient) -> str:
    local = os.getenv("STOCKFARM_QLIB_DIR")
    if local:
        folder = Path(local)
        tag = folder.name
    else:
        response = await client.head(f"{REPO}/latest")
        response.raise_for_status()
        tag = response.url.path.split("/")[-1]
    if date.fromisoformat(tag).isoformat() != tag:
        raise ValueError("invalid tag")
    magic = b"\x1f\x8b"
    for pack in PACKS:
        name = pack + ".tar.gz"
        if local:
            if not await asyncio.to_thread(local_header, folder / name, magic):
                raise OSError
        else:
            await header(client, f"{REPO}/download/{tag}/{name}", magic)
    return f"{'本地' if local else ''}全量双包 · {tag}"


async def eastmoney(client: httpx.AsyncClient) -> str:
    response = await client.get(
        f10.URL,
        params={
            "reportName": "RPT_F10_FINANCE_MAINFINADATA",
            "columns": "SECUCODE,REPORT_DATE",
            "pageSize": 1,
            "pageNumber": 1,
            "source": "HSF10",
            "client": "PC",
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
        },
    )
    response.raise_for_status()
    row = response.json()["result"]["data"][0]
    if not row["SECUCODE"]:
        raise ValueError
    return f"主要指标 · 报告期 {date.fromisoformat(row['REPORT_DATE'][:10])}"


async def csindex(client: httpx.AsyncClient) -> str:
    await header(client, index_files.URL.format("000300"), bytes.fromhex("d0cf11e0"))
    return "沪深 300 成分表 · XLS 文件头"


async def check(code: str, probe: Awaitable[str]) -> Health:
    start = monotonic()
    state = "ok"
    try:
        async with asyncio.timeout(4):
            detail = await probe
    except (TimeoutError, httpx.TimeoutException):
        state, detail = "error", "检测超时"
    except httpx.HTTPError as exc:
        state = (
            "restricted"
            if isinstance(exc, httpx.HTTPStatusError)
            and exc.response.status_code in (401, 403, 429)
            else "error"
        )
        detail = describe_error(exc)
    except OSError:
        state, detail = "error", "本地全量包缺失或文件头异常"
    except FETCH_ERRORS:
        state, detail = "error", "响应内容或版本格式异常"
    return Health(code, state, detail, now(), round((monotonic() - start) * 1000))


class SourceHealth:
    def __init__(self, history: History):
        self.history = history
        self.lock = asyncio.Lock()
        self.expires = 0.0
        self.results: list[Health] = []

    async def snapshot(self, refresh: bool = False) -> list[Health]:
        # Concurrent manual checks also share one in-flight request.
        previous = self.results
        async with self.lock:
            if monotonic() >= self.expires or (refresh and previous is self.results):
                async with httpx.AsyncClient(
                    follow_redirects=True, timeout=3.5
                ) as client:
                    self.results = await asyncio.gather(
                        check("tencent", tencent(client)),
                        check("tdx", tdx(client)),
                        check("qlib", qlib(client)),
                        check("eastmoney", eastmoney(client)),
                        check("csindex", csindex(client)),
                    )
                self.expires = monotonic() + TTL
        return [*self.results, await asyncio.to_thread(baostock, self.history)]
