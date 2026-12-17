"""Fetch A-share SW2021 and Eastmoney L1/L2/L3 industry classifications."""

import re
import time

import httpx

from .f10 import URL, retry_delay

A_SHARE_SYMBOL = re.compile(r"^(6\d{5}\.SH|[03]\d{5}\.SZ)$")
PAGE_SIZE = 500


def _split_levels(text: str | None) -> tuple[str, str, str] | None:
    if not text:
        return None
    parts = [part.strip() for part in str(text).split("-")]
    if not parts or not parts[0]:
        return None
    l1 = parts[0]
    l2 = parts[1] if len(parts) > 1 else ""
    l3 = parts[2] if len(parts) > 2 else ""
    return l1, l2, l3


def fetch_industries(
    client: httpx.Client | None = None,
) -> dict[str, dict[str, tuple[str, str, str]]]:
    """Fetch full A-share industry snapshots for sw2021 and em2016 schemes."""
    sw2021: dict[str, tuple[str, str, str]] = {}
    em2016: dict[str, tuple[str, str, str]] = {}

    own = client is None
    http = client or httpx.Client(timeout=20, follow_redirects=True)
    try:
        page = 1
        total_pages = 1
        while page <= total_pages:
            params = {
                "reportName": "RPT_F10_BASIC_ORGINFO",
                "columns": "SECUCODE,BOARD_NAME_LEVEL,EM2016",
                "filter": '(SECURITY_TYPE_CODE in ("058001001","058001008"))',
                "pageSize": PAGE_SIZE,
                "pageNumber": page,
                "source": "HSF10",
                "client": "PC",
            }
            payload = None
            for attempt in range(4):
                try:
                    response = http.get(URL, params=params)
                    if response.status_code == 429:
                        delay = retry_delay(response.headers.get("Retry-After", "5"))
                        time.sleep(min(delay, 10))
                        continue
                    response.raise_for_status()
                    payload = response.json()
                    break
                except (httpx.HTTPError, ValueError):
                    if attempt == 3:
                        raise
                    time.sleep(0.5 * (attempt + 1))
            if not payload or not payload.get("result"):
                raise ValueError(f"东方财富行业数据第 {page} 页返回异常")
            result = payload["result"]
            total_pages = int(result.get("pages") or 1)
            for row in result.get("data") or ():
                symbol = str(row.get("SECUCODE") or "").strip().upper()
                if not A_SHARE_SYMBOL.fullmatch(symbol):
                    continue
                if levels := _split_levels(row.get("BOARD_NAME_LEVEL")):
                    sw2021[symbol] = levels
                if levels := _split_levels(row.get("EM2016")):
                    em2016[symbol] = levels
            page += 1
    finally:
        if own:
            http.close()

    if not sw2021 and not em2016:
        raise ValueError("东方财富未返回有效沪深 A 股行业分类")
    return {"sw2021": sw2021, "em2016": em2016}
