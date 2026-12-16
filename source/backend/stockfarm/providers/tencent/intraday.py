"""Tencent minute series and the quote bundled with the same response."""

from datetime import datetime
from enum import IntEnum
from math import isfinite
from time import time_ns

import httpx

ENDPOINTS = (
    ("ifzq.gtimg.cn", "https://ifzq.gtimg.cn/appstock/app/minute/query"),
    (
        "proxy.finance.qq.com",
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/minute/query",
    ),
    ("web.ifzq.gtimg.cn", "https://web.ifzq.gtimg.cn/appstock/app/minute/query"),
)
URL = ENDPOINTS[0][1]


class QuoteField(IntEnum):
    """Offsets in Tencent's qt array. Prices in yuan, time in Shanghai local time."""

    CODE = 2
    CLOSE = 3
    PREV_CLOSE = 4
    OPEN = 5
    VOLUME = 6
    TIMESTAMP = 30
    HIGH = 33
    LOW = 34
    TURNOVER_TEN_THOUSAND_YUAN = 37
    TURNOVER_PERCENT = 38
    LIMIT_UP = 47
    LIMIT_DOWN = 48


def number(value: str) -> float:
    n = float(value)
    if not isfinite(n) or n < 0 or n * 10000 > 2**63 - 1:
        raise ValueError("invalid quote")
    return n


def volume_multiplier(code: str) -> int:
    # Tencent reports STAR Market volume in shares, other A shares in lots.
    return 1 if code.startswith(("sh688", "sh689")) else 100


def parse_quote(quote: list[str], code: str) -> dict:
    if (
        not isinstance(quote, (list, tuple))
        or len(quote) <= QuoteField.TURNOVER_PERCENT
    ):
        raise ValueError("incomplete Tencent quote")
    stamp = quote[QuoteField.TIMESTAMP]
    if not isinstance(stamp, str) or len(stamp) != 14:
        raise ValueError("invalid Tencent timestamp")
    raw_volume = int(quote[QuoteField.VOLUME])
    if raw_volume < 0 or raw_volume * volume_multiplier(code) > 2**63 - 1:
        raise ValueError("invalid quote volume")
    shares = raw_volume * volume_multiplier(code)
    rate = quote[QuoteField.TURNOVER_PERCENT]
    dt = datetime.strptime(stamp, "%Y%m%d%H%M%S")
    if quote[QuoteField.CODE] != code[2:]:
        raise ValueError("mismatched quote")
    close = number(quote[QuoteField.CLOSE])
    prev = number(quote[QuoteField.PREV_CLOSE])
    opening = number(quote[QuoteField.OPEN])
    high = number(quote[QuoteField.HIGH])
    low = number(quote[QuoteField.LOW])
    if not (prev and 0 < low <= close <= high and low <= opening <= high):
        raise ValueError("invalid price")
    # Limit prices are optional. Do not infer board-specific limits from yesterday's close.
    upper = lower = None
    if code != "sh000001" and len(quote) > QuoteField.LIMIT_DOWN:
        try:
            up = number(quote[QuoteField.LIMIT_UP])
            down = number(quote[QuoteField.LIMIT_DOWN])
        except (ValueError, TypeError):
            pass
        else:
            if 0 < down <= low <= high <= up and down < up:
                upper, lower = up, down
    return {
        "time": dt.strftime("%H:%M:%S"),
        "bar": {
            "trade_date": int(stamp[:8]),
            "open": opening,
            "limit_up": upper,
            "limit_down": lower,
            "high": high,
            "low": low,
            "close": close,
            "prev_close": prev,
            "volume": shares,
            "turnover": number(quote[QuoteField.TURNOVER_TEN_THOUSAND_YUAN]) * 10000,
            "turnover_rate": number(rate) / 100 if rate else None,
        },
    }


def parse(payload: dict, code: str) -> dict:
    item = payload["data"][code]
    quote = item["qt"][code]
    series = item["data"]
    result = parse_quote(quote, code)
    if str(result["bar"]["trade_date"]) != series["date"]:
        raise ValueError("mismatched quote")
    points = []
    previous = 0
    previous_amount = 0
    for row in series["data"]:
        # Minute rows carry cumulative volume in the quote unit and cumulative turnover in yuan.
        minute, price, raw_volume, amount = row.split()[:4]
        if (
            len(minute) != 4
            or not minute.isascii()
            or not minute.isdigit()
            or int(minute[2:]) >= 60
        ):
            raise ValueError("invalid minute time")
        if not ("0930" <= minute <= "1130" or "1300" <= minute <= "1500"):
            continue
        volume = int(raw_volume) * volume_multiplier(code)
        price = number(price)
        amount = number(amount)
        if (
            not price
            or not previous <= volume <= 2**63 - 1
            or amount < previous_amount
            or (points and minute <= points[-1]["time"])
        ):
            raise ValueError("invalid minute")
        points.append(
            {
                "time": minute,
                "price": price,
                "volume": volume - previous,
                "turnover": amount,
                "average": amount / volume
                if volume and not (code.startswith(("sh000", "sz399")))
                else None,
            }
        )
        previous = volume
        previous_amount = amount
    if not points:
        raise ValueError("empty intraday data")
    result["points"] = points
    return result


async def fetch(client, symbol, url=URL):
    digits, exchange = symbol.split(".")
    code = exchange.lower() + digits
    response = await client.get(url, params={"code": code, "_": time_ns() // 1_000_000})
    response.raise_for_status()
    return parse(response.json(), code)


BATCH_ENDPOINTS = ("qt.gtimg.cn", "web.sqt.gtimg.cn")
BATCH_SIZE = 500


async def fetch_batch(
    client: httpx.AsyncClient, symbols: list[str], host: str
) -> dict[str, dict]:
    if not 0 < len(symbols) <= BATCH_SIZE:
        raise ValueError("invalid batch size")
    requested = {}
    for symbol in symbols:
        digits, exchange = symbol.split(".")
        requested[exchange.lower() + digits] = symbol
    response = await client.get(f"https://{host}/q=" + ",".join(requested))
    response.raise_for_status()
    snapshots = {}
    # Decode before splitting fields. GBK names may contain 0x7e as a trailing byte.
    for line in response.content.decode("gb18030", errors="replace").split(";"):
        key, sep, data = line.strip().partition('="')
        code = key.removeprefix("v_")
        if not sep or code not in requested:
            continue
        try:
            snapshots[requested[code]] = parse_quote(
                data.removesuffix('"').split("~"), code
            )
        except (ValueError, TypeError, IndexError, OverflowError):
            # Suspended stocks and pre-open placeholders can have zero OHLC.
            continue
    if not snapshots:
        raise ValueError("empty quote batch")
    return snapshots
