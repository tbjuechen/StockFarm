"""Tencent minute series and the quote bundled with the same response."""

from datetime import datetime
from math import isfinite
from time import time_ns

ENDPOINTS = (
    ("ifzq.gtimg.cn", "https://ifzq.gtimg.cn/appstock/app/minute/query"),
    (
        "proxy.finance.qq.com",
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/minute/query",
    ),
    ("web.ifzq.gtimg.cn", "https://web.ifzq.gtimg.cn/appstock/app/minute/query"),
)
URL = ENDPOINTS[0][1]


def number(value):
    n = float(value)
    if not isfinite(n) or n < 0:
        raise ValueError("invalid quote")
    return n


def parse(payload, code):
    item = payload["data"][code]
    quote = item["qt"][code]
    series = item["data"]
    stamp = quote[30]
    dt = datetime.strptime(stamp, "%Y%m%d%H%M%S")
    if quote[2] != code[2:] or stamp[:8] != series["date"]:
        raise ValueError("mismatched quote")
    close, prev, opening, high, low = (number(quote[i]) for i in (3, 4, 5, 33, 34))
    if not (prev and 0 < low <= close <= high and low <= opening <= high):
        raise ValueError("invalid price")
    points = []
    previous = 0
    for row in series["data"]:
        minute, price, lots, amount = row.split()[:4]
        if not ("0930" <= minute <= "1130" or "1300" <= minute <= "1500"):
            continue
        volume = int(lots) * 100
        price = number(price)
        if not price or volume < previous or (points and minute <= points[-1]["time"]):
            raise ValueError("invalid minute")
        points.append(
            {
                "time": minute,
                "price": price,
                "volume": volume - previous,
                "average": number(amount) / volume
                if volume and code != "sh000001"
                else None,
            }
        )
        previous = volume
    if not points:
        raise ValueError("empty intraday data")
    return {
        "time": dt.strftime("%H:%M:%S"),
        "bar": {
            "trade_date": int(stamp[:8]),
            "open": opening,
            "high": high,
            "low": low,
            "close": close,
            "prev_close": prev,
            "volume": int(quote[6]) * 100,
            "turnover": number(quote[37]) * 10000,
            "turnover_rate": number(quote[38]) / 100 if quote[38] else None,
        },
        "points": points,
    }


async def fetch(client, symbol, url=URL):
    digits, exchange = symbol.split(".")
    code = exchange.lower() + digits
    response = await client.get(url, params={"code": code, "_": time_ns() // 1_000_000})
    response.raise_for_status()
    return parse(response.json(), code)
