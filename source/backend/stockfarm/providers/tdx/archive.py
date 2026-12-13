"""Read only equity day files from the official personal end-of-day package."""

import os
import re
from collections.abc import Callable, Iterator
from math import isfinite
from pathlib import Path
from struct import Struct
from typing import NamedTuple
from zipfile import ZipFile, ZipInfo

import httpx

URL = "https://data.tdx.com.cn/vipdoc/hsjday.zip"
RECORD = Struct("<IIIIIfII")
MEMBER = re.compile(r"(?:vipdoc/)?(sh|sz)/lday/\1(\d{6})\.day")


def download(root: Path, report: Callable[[int, int | None], None]) -> Path:
    local = os.getenv("STOCKFARM_TDX_ZIP")
    if local:
        path = Path(local).expanduser()
        size = path.stat().st_size
        report(size, size)
        return path
    target = root / "hsjday.zip"
    part = target.with_suffix(".zip.part")
    tag = target.with_suffix(".etag")
    headers = {"Accept-Encoding": "identity"}
    if tag.exists() and target.exists():
        headers["If-None-Match"] = tag.read_text().strip()
    with httpx.stream("GET", URL, headers=headers, timeout=60) as response:
        if response.status_code == 304 and target.exists():
            size = target.stat().st_size
            report(size, size)
            return target
        response.raise_for_status()
        total = int(response.headers.get("content-length", 0)) or None
        report(0, total)
        size = 0
        with part.open("wb") as out:
            for chunk in response.iter_bytes(1024 * 1024):
                size += out.write(chunk)
                if size % (8 * 1024 * 1024) == 0:
                    report(size, total)
        if total and size != total:
            raise ValueError("通达信整包下载不完整")
        with ZipFile(part) as archive:
            if not members(archive):
                raise ValueError("整包中未找到沪深日线文件")
        tag.unlink(missing_ok=True)
        part.replace(target)
        if response.headers.get("etag"):
            tag.write_text(response.headers["etag"])
        report(size, size)
    return target


def members(archive: ZipFile) -> dict[str, ZipInfo]:
    result = {}
    for info in archive.infolist():
        match = MEMBER.fullmatch(info.filename.lower().replace("\\", "/"))
        if not match:
            continue
        market, code = match.groups()
        symbol = f"{code}.{market.upper()}"
        if symbol in result:
            raise ValueError(f"整包证券重复 {symbol}")
        result[symbol] = info
    return result


class PriceRow(NamedTuple):
    instrument_id: int
    trade_date: int
    open: int
    high: int
    low: int
    close: int
    volume: int
    amount: int


def prices(
    archive: ZipFile,
    info: ZipInfo,
    instrument_id: int,
    dates: set[int],
    listed: int,
    delisted: int | None,
) -> Iterator[PriceRow]:
    # One record per calendar day at most, even for a century of history.
    if info.file_size % RECORD.size or info.file_size > RECORD.size * 36600:
        raise ValueError(f"日线文件长度异常 {info.filename}")
    previous = 0
    for day, o, h, low, c, amount, shares, _ in RECORD.iter_unpack(archive.read(info)):
        if day <= previous:
            raise ValueError(f"日线日期重复或倒序 {info.filename} {day}")
        previous = day
        if day not in dates or day < listed or (delisted and day >= delisted):
            continue
        if not shares and not amount:
            continue
        if not (
            0 < low <= min(o, c) <= max(o, c) <= h and isfinite(amount) and amount >= 0
        ):
            raise ValueError(f"日线量价异常 {info.filename} {day}")
        # Equities use cents, shares and float32 yuan. Preserve the source precision.
        yield PriceRow(
            instrument_id,
            day,
            o * 100,
            h * 100,
            low * 100,
            c * 100,
            shares,
            round(amount * 100),
        )
