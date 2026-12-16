"""Eastmoney F10 annual windows, paged in a stable order."""

import json
import math
import threading
import time
import zlib
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
TABLES = ("MAINFINADATA",) + tuple(
    prefix + table for prefix in "GBSI" for table in ("BALANCE", "INCOME", "CASHFLOW")
)
PAGE_SIZE = 500


def retry_delay(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            seconds = (date - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            seconds = 60
    return min(3600, max(60, seconds)) if math.isfinite(seconds) else 60


class Client:
    def __init__(self, http: httpx.Client, qps: float):
        self.http = http
        self.interval = 1 / qps
        self.lock = threading.Lock()
        self.ready = 0.0
        self.requests = 0

    def fetch(self, table: str, year: int, page: int):
        params = {
            "sortColumns": "REPORT_DATE,SECUCODE",
            "sortTypes": "-1,1",
            "pageSize": PAGE_SIZE,
            "pageNumber": page,
            "reportName": "RPT_F10_FINANCE_" + table,
            "columns": "ALL",
            "filter": f"(REPORT_DATE>='{year}-01-01')(REPORT_DATE<='{year}-12-31')"
            '(SECURITY_TYPE_CODE in ("058001001","058001008"))',
            "source": "HSF10",
            "client": "PC",
        }
        for attempt in range(4):
            while True:
                with self.lock:
                    now = time.monotonic()
                    delay = self.ready - now
                    if delay <= 0:
                        self.ready = now + self.interval
                        self.requests += 1
                        break
                time.sleep(delay)
            try:
                response = self.http.get(URL, params=params)
                if response.status_code == 429:
                    with self.lock:
                        self.ready = max(
                            self.ready,
                            time.monotonic()
                            + retry_delay(response.headers.get("Retry-After", "60")),
                        )
                response.raise_for_status()
                data = response.json()
                if (
                    data.get("code") == 9201
                    and data.get("message") == "返回数据为空"
                    and page == 1
                ):
                    return {"count": 0, "pages": 1, "data": []}
                if not data.get("success") or not data.get("result"):
                    raise ValueError(f"{table} {year} p{page} {data.get('message')}")
                result = data["result"]
                count = result["count"]
                if result["pages"] != (count + PAGE_SIZE - 1) // PAGE_SIZE or len(
                    result["data"]
                ) != min(PAGE_SIZE, count - (page - 1) * PAGE_SIZE):
                    raise ValueError(f"{table} {year} p{page} 分页不完整")
                return result
            except (httpx.HTTPError, json.JSONDecodeError) as exc:
                if attempt == 3 or (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code in (401, 403)
                ):
                    raise
                time.sleep(2**attempt)
        raise RuntimeError("F10 请求失败")


def page_file(root: Path, table: str, year: int, page: int):
    return root / f"{year}-{table}-{page}.z"


def cached_page(client, root, table, year, page):
    path = page_file(root, table, year, page)
    if path.is_file() and time.time() - path.stat().st_mtime < 86400:
        try:
            return json.loads(zlib.decompress(path.read_bytes()))
        except (ValueError, zlib.error):
            path.unlink()
    result = client.fetch(table, year, page)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_bytes(
            zlib.compress(
                json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode(),
                1,
            )
        )
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return result
