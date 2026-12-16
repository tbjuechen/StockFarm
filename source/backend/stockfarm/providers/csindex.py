"""Official end-of-day index constituent files."""

import re
from datetime import datetime

import httpx
import xlrd

SIZES = {"000300": 300, "000905": 500, "000906": 800, "000852": 1000, "000016": 50}
URL = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/{}cons.xls"


def sufficient_members(count, size):
    return 99 * size <= 100 * count <= 100 * size


def parse(code, rows):
    members = {}
    days = set()
    for row in rows:
        day, index, _, _, ticker, name, _, exchange = row[:8]
        suffix = {"上海证券交易所": "SH", "深圳证券交易所": "SZ"}[exchange]
        if index != code or not re.fullmatch(r"[0-9]{6}", ticker) or not name:
            raise ValueError("成分表内容不匹配")
        days.add(datetime.strptime(day, "%Y%m%d").date())
        symbol = f"{ticker}.{suffix}"
        if symbol in members:
            raise ValueError("成分重复")
        members[symbol] = name
    if len(days) != 1 or not sufficient_members(len(members), SIZES[code]):
        raise ValueError("成分表不完整")
    return int(days.pop().strftime("%Y%m%d")), members


def fetch(code):
    if code not in SIZES:
        raise ValueError("不支持的指数代码")
    chunks = []
    size = 0
    with httpx.stream("GET", URL.format(code), timeout=10) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > 16 * 1024 * 1024:
                raise ValueError("成分文件超过 16 MiB")
            chunks.append(chunk)
    sheet = xlrd.open_workbook(file_contents=b"".join(chunks)).sheet_by_index(0)
    return parse(code, (sheet.row_values(i) for i in range(1, sheet.nrows)))
