"""Disposable binary cache. Publish a release only after both packages validate."""

import json
import os
import sqlite3
import tarfile
from collections.abc import Callable
from pathlib import Path

import httpx

from .releases import (
    BASIC,
    FEATURE,
    calendar,
    delta_files,
    digest,
    fetch,
    files,
    read_series,
)


def rebuild(cache: sqlite3.Connection, paths: list[Path], tag: str) -> bytes:
    market, basic = paths
    cache.execute("DELETE FROM series")
    raw = b""
    checks = {}
    manifest = {}
    for path, prefix in [(market, "qlib_bin"), (basic, "daily_basic")]:
        for name, data in files(path, prefix):
            if name == "calendars/day.txt" and path == market:
                raw = data
            elif name == "manifest.json" and path == basic:
                manifest = json.loads(data)
            elif name == "checksums.sha256" and path == basic:
                checks = {
                    n: h
                    for h, n in (line.split() for line in data.decode().splitlines())
                }
            elif match := FEATURE.fullmatch(name):
                code, field = match.groups()
                symbol = f"{code[2:]}.{code[:2].upper()}"
                cache.execute(
                    "INSERT INTO series(symbol,field,data) VALUES (?,?,?)",
                    (symbol, field, data),
                )
    days = calendar(raw)
    if (
        manifest.get("dataset") != "daily_basic"
        or manifest["base_calendar_sha256"] != digest(raw)
        or manifest["base_calendar_count"] != len(days)
        or manifest["base_calendar_end"] != tag
        or manifest["source_max_date"] != tag
        or raw.splitlines()[-1].decode() != tag
        or not set(BASIC) <= set(manifest["features"])
    ):
        raise ValueError("行情和估值包日历或版本不匹配")
    expected = {n for n in manifest["files"] if FEATURE.fullmatch(n)}
    if not expected:
        raise ValueError("估值包未找到沪深指标序列")
    factors = 0
    for symbol, field, data in cache.execute("SELECT symbol,field,data FROM series"):
        read_series(data, len(days))
        if field == "factor":
            factors += 1
        else:
            code, exchange = symbol.split(".")
            name = f"features/{exchange.lower()}{code}/{field}.day.bin"
            if name not in expected or digest(data) != checks[name]:
                raise ValueError(f"估值序列校验失败 {symbol} {field}")
            expected.remove(name)
    if expected or not factors or not checks:
        raise ValueError("Qlib 配套文件不完整")
    return raw


def extend(
    cache: sqlite3.Connection, paths: list[Path], tag: str, base: str, raw: bytes
) -> bytes:
    result = None
    for path, dataset in zip(paths, ("market", "daily_basic"), strict=True):
        new, changes, payload = delta_files(path, dataset, tag, base, raw)
        if result and result != new:
            raise ValueError("增量包交易日历不一致")
        result = new
        days = calendar(new)
        for item in changes:
            match = FEATURE.fullmatch(item["path"])
            if not match or match[2] not in (
                ("factor",) if dataset == "market" else BASIC
            ):
                continue
            code, field = match.groups()
            symbol = f"{code[2:]}.{code[:2].upper()}"
            prior = cache.execute(
                "SELECT data FROM series WHERE symbol=? AND field=?", (symbol, field)
            ).fetchone()
            start, size = item["payload_offset"], item["payload_size"]
            data = payload[start : start + size]
            if (
                item["operation"] == "append"
                and prior
                and digest(prior[0]) == item["expected_old_sha256"]
            ):
                data = prior[0] + data
            elif item["operation"] != "create" or prior:
                raise ValueError("增量文件基线不匹配")
            if digest(data) != item["new_sha256"]:
                raise ValueError("增量文件校验失败")
            read_series(data, len(days))
            cache.execute(
                "INSERT OR REPLACE INTO series(symbol,field,data) VALUES (?,?,?)",
                (symbol, field, data),
            )
    if not result or result.splitlines()[-1].decode() != tag:
        raise ValueError("增量日期不正确")
    return result


def prepare(
    cache: sqlite3.Connection,
    root: Path,
    tag: str,
    report: Callable,
    log: Callable,
    full: bool = False,
) -> tuple[list[int], str]:
    cache.execute(
        "CREATE TABLE IF NOT EXISTS series(symbol TEXT,field TEXT,data BLOB, PRIMARY KEY(symbol,field)) WITHOUT ROWID"
    )
    cache.execute(
        "CREATE TABLE IF NOT EXISTS release(tag TEXT, calendar BLOB, baseline TEXT)"
    )
    current = cache.execute("SELECT tag,calendar,baseline FROM release").fetchone()
    if current:
        base, old, baseline = current
        if base > tag:
            raise ValueError("拒绝将 Qlib 缓存降级到旧版本")
        if not full and base == tag:
            log(f"复用已校验版本 {tag}")
            return calendar(old), baseline
        if not full:
            try:
                log(f"校验配套增量 {base} → {tag}")
                paths = fetch(root, tag, True, report)
                with cache:
                    raw = extend(cache, paths, tag, base, old)
                    cache.execute("UPDATE release SET tag=?,calendar=?", (tag, raw))
                return calendar(raw), baseline
            except (
                tarfile.TarError,
                ValueError,
                KeyError,
                OSError,
                httpx.HTTPError,
                EOFError,
            ) as exc:
                log(f"增量不可用，改用配套全量包 · {type(exc).__name__}")
    paths = fetch(root, tag, False, report)
    log(f"正在校验全量行情和估值 {tag}")
    try:
        with cache:
            raw = rebuild(cache, paths, tag)
            cache.execute("DELETE FROM release")
            cache.execute(
                "INSERT INTO release(tag,calendar,baseline) VALUES (?,?,?)",
                (tag, raw, tag),
            )
    except (tarfile.TarError, ValueError, KeyError, EOFError):
        # Never delete user-supplied local files. An invalid downloaded pair
        # must not poison all subsequent attempts at the same release.
        if not os.getenv("STOCKFARM_QLIB_DIR"):
            for path in paths:
                path.unlink(missing_ok=True)
        raise
    return calendar(raw), tag
