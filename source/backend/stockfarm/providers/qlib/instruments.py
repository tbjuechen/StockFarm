"""Parse historical index constituent intervals from Qlib archives."""

import os
import re
import tarfile
from datetime import date
from pathlib import Path

import httpx

from .releases import REPO, latest

INDEX_FILES = {
    "csi300.txt": "000300.SH",
    "csi500.txt": "000905.SH",
    "csi800.txt": "000906.SH",
    "csi1000.txt": "000852.SH",
}
STOCK_CODE = re.compile(r"^(SH6\d{5}|SZ[03]\d{5})$", re.IGNORECASE)
MAX_INSTRUMENT_BYTES = 32 * 1024 * 1024


def parse_line(line: str) -> tuple[str, int, int] | None:
    parts = line.strip().split()
    if len(parts) < 3:
        return None
    code, start_text, end_text = parts[0], parts[1], parts[2]
    if not STOCK_CODE.fullmatch(code):
        return None
    symbol = f"{code[2:]}.{code[:2].upper()}"
    start = int(date.fromisoformat(start_text).strftime("%Y%m%d"))
    end = int(date.fromisoformat(end_text).strftime("%Y%m%d"))
    if start > end:
        raise ValueError(f"成分区间日期无效: {line.strip()}")
    return symbol, start, end


def extract_intervals(path: Path) -> dict[str, list[tuple[str, int, int]]]:
    """Read historical index constituent files directly from a Qlib tar.gz archive."""
    found: dict[str, list[tuple[str, int, int]]] = {}
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            if not member.isfile():
                continue
            parts = member.name.split("/")
            if len(parts) < 2 or parts[-2] != "instruments":
                continue
            index_symbol = INDEX_FILES.get(parts[-1])
            if not index_symbol:
                continue
            if member.size > MAX_INSTRUMENT_BYTES:
                raise ValueError(f"Qlib 成分文件超限: {member.name}")
            handle = archive.extractfile(member)
            if handle is None:
                continue
            rows = []
            for raw_line in handle.read().decode("utf-8").splitlines():
                parsed = parse_line(raw_line)
                if parsed is not None:
                    rows.append(parsed)
            found[index_symbol] = rows
    if not found:
        raise ValueError("Qlib 压缩包中未找到指数成分文件")
    return found


def fetch_instruments_archive(root: Path, tag: str | None = None) -> tuple[str, Path]:
    """Fetch only the lightweight qlib_bin_delta.tar.gz (~6-7 MB) unless local dir is configured."""
    resolved_tag = tag or latest()
    local = os.getenv("STOCKFARM_QLIB_DIR")
    if local:
        folder = Path(local)
        for candidate in ("qlib_bin_delta.tar.gz", "qlib_bin.tar.gz"):
            path = folder / candidate
            if path.is_file():
                return resolved_tag, path
        raise FileNotFoundError(
            "本地 Qlib 目录缺少 qlib_bin_delta.tar.gz 或 qlib_bin.tar.gz"
        )

    folder = root / "qlib" / resolved_tag
    folder.mkdir(parents=True, exist_ok=True)
    for candidate in ("qlib_bin_delta.tar.gz", "qlib_bin.tar.gz"):
        cached = folder / candidate
        if cached.is_file():
            return resolved_tag, cached

    target = folder / "qlib_bin_delta.tar.gz"
    part = target.with_suffix(".part")
    with httpx.stream(
        "GET",
        f"{REPO}/download/{resolved_tag}/{target.name}",
        follow_redirects=True,
        timeout=90,
    ) as response:
        response.raise_for_status()
        total = int(response.headers.get("content-length", 0)) or None
        size = 0
        with part.open("wb") as out:
            for chunk in response.iter_bytes(1048576):
                size += out.write(chunk)
        if not size or (total and size != total):
            part.unlink(missing_ok=True)
            raise ValueError("Qlib 成分增量包下载不完整")
        part.replace(target)
    return resolved_tag, target
