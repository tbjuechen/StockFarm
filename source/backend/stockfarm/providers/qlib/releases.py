"""Paired xu-duqing releases. Never extract archive paths to the filesystem."""

import json
import os
import re
import tarfile
from collections.abc import Callable, Iterator
from datetime import date
from hashlib import sha256
from pathlib import Path
from struct import unpack_from

import httpx

REPO = "https://github.com/xu-duqing/investment_data/releases"
PACKS = ("qlib_bin", "daily_basic_qlib_features")
BASIC = (
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dv_ratio",
    "dv_ttm",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
)
FIELDS = ("factor", *BASIC)
FEATURE = re.compile(r"features/(sh6\d{5}|sz[03]\d{5})/([a-z_]+)\.day\.bin")


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def latest() -> str:
    local = os.getenv("STOCKFARM_QLIB_DIR")
    if local:
        tag = Path(local).name
    else:
        response = httpx.head(f"{REPO}/latest", timeout=30, follow_redirects=True)
        response.raise_for_status()
        tag = response.url.path.split("/")[-1]
    if date.fromisoformat(tag).isoformat() != tag:
        raise ValueError("Qlib 版本目录须为 YYYY-MM-DD")
    return tag


def fetch(root: Path, tag: str, delta: bool, report: Callable) -> list[Path]:
    local = os.getenv("STOCKFARM_QLIB_DIR")
    folder = Path(local) if local else root / "qlib" / tag
    paths = [
        folder / (name + ("_delta" if delta else "") + ".tar.gz") for name in PACKS
    ]
    if local:
        if not all(p.is_file() for p in paths):
            raise FileNotFoundError("缺少配套的 Qlib 文件")
        return paths
    folder.mkdir(parents=True, exist_ok=True)
    for path in paths:
        if path.exists():
            continue
        part = path.with_suffix(".part")
        with httpx.stream(
            "GET",
            f"{REPO}/download/{tag}/{path.name}",
            follow_redirects=True,
            timeout=90,
        ) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0)) or None
            size = 0
            with part.open("wb") as out:
                for chunk in response.iter_bytes(1048576):
                    size += out.write(chunk)
                    if size % (8 * 1048576) == 0:
                        report(path.name, size, total)
            if not size or (total and size != total):
                raise ValueError("Qlib 下载不完整")
            report(path.name, size, size)
            part.replace(path)
    return paths


def files(path: Path, prefix: str) -> Iterator[tuple[str, bytes]]:
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.startswith(prefix + "/"):
                continue
            name = member.name[len(prefix) + 1 :]
            match = FEATURE.fullmatch(name)
            if name not in (
                "manifest.json",
                "checksums.sha256",
                "calendars/day.txt",
                "payloads.bin",
            ) and not (
                match and match[2] in (("factor",) if prefix == "qlib_bin" else BASIC)
            ):
                continue
            if member.size > (256_000 if match else 96 * 1024**2):
                raise ValueError(f"Qlib 文件超限 {name}")
            yield name, archive.extractfile(member).read()


def calendar(raw: bytes) -> list[int]:
    days = [
        int(date.fromisoformat(s).strftime("%Y%m%d")) for s in raw.decode().splitlines()
    ]
    if not days or days != sorted(set(days)):
        raise ValueError("Qlib 交易日历为空、重复或倒序")
    return days


def read_series(raw: bytes, length: int) -> int:
    if len(raw) < 8 or len(raw) % 4:
        raise ValueError("Qlib 序列长度异常")
    (offset,) = unpack_from("<f", raw)
    if not offset.is_integer() or offset < 0 or offset + len(raw) // 4 - 1 > length:
        raise ValueError("Qlib 序列超出日历范围")
    return int(offset)


def delta_files(
    path: Path, dataset: str, tag: str, base: str, old: bytes
) -> tuple[bytes, list[dict], bytes]:
    parts = dict(files(path, dataset + "_delta"))
    hashes = {
        name: h
        for h, name in (
            line.split() for line in parts["checksums.sha256"].decode().splitlines()
        )
    }
    for name in ("manifest.json", "payloads.bin"):
        if digest(parts[name]) != hashes[name]:
            raise ValueError("增量包校验失败")
    info = json.loads(parts["manifest.json"])
    tail = info["calendar_append"]
    new = old + ("".join(day + "\n" for day in tail)).encode()
    if (
        not tail
        or info["dataset"] != dataset
        or info["release_tag"] != tag
        or info["base_release_tag"] != base
        or info["calendar_before_sha256"] != digest(old)
        or info["calendar_after_sha256"] != digest(new)
        or info["calendar_after_count"] != len(calendar(new))
    ):
        raise ValueError("增量基线或日历不一致")
    return new, info["files"], parts["payloads.bin"]
