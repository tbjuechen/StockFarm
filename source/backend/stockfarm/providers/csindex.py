"""Official end-of-day index constituent files."""

import re
from datetime import datetime

import httpx
import xlrd

SIZES = {"000300": 300, "000905": 500, "000906": 800, "000852": 1000, "000016": 50}
URL = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/{}cons.xls"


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
    if len(days) != 1 or len(members) != SIZES[code]:
        raise ValueError("成分表不完整")
    return int(days.pop().strftime("%Y%m%d")), members


def fetch(code):
    response = httpx.get(URL.format(code), timeout=10)
    response.raise_for_status()
    sheet = xlrd.open_workbook(file_contents=response.content).sheet_by_index(0)
    return parse(code, (sheet.row_values(i) for i in range(1, sheet.nrows)))
