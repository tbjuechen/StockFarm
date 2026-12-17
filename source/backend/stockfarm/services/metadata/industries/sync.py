"""Eastmoney industry snapshot sync and standard PIT CSV import."""

import csv
import io
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

from stockfarm.providers.eastmoney.industries import fetch_industries
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.instruments.industries import (
    import_pit_intervals,
    industry_summary,
    upsert_snapshot,
)
from stockfarm.storage.repositories.watchlists import today

SCHEME_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")


def _parse_day(raw: str, *, allow_empty: bool = False) -> int | None:
    text = raw.strip()
    if not text:
        if allow_empty:
            return None
        raise ValueError("日期不能为空")
    digits = text.replace("-", "").replace("/", "")
    if len(digits) != 8 or not digits.isdigit():
        raise ValueError(f"无效日期格式: {raw}")
    parsed = date.fromisoformat(f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}")
    return int(parsed.strftime("%Y%m%d"))


def _stock_ids(db) -> dict[str, int]:
    return dict(
        db.execute("SELECT symbol, id FROM instruments WHERE asset_type = 'STOCK'")
    )


def sync_eastmoney_industries(root: Path, *, day: int | None = None) -> dict:
    with connection(root / "metadata.db") as db:
        ids = _stock_ids(db)
        if not ids:
            raise ValueError("请先同步证券资料，再同步行业分类")

    fetched = fetch_industries()
    effective = day or today()
    stats = {}
    with connection(root / "metadata.db") as db, db:
        db.execute("BEGIN IMMEDIATE")
        for scheme, entries in fetched.items():
            matched = {
                ids[sym]: levels for sym, levels in entries.items() if sym in ids
            }
            result = upsert_snapshot(db, scheme, effective, matched, "eastmoney")
            stats[scheme] = {
                **result,
                "matched": len(matched),
                "unmatched": len(entries) - len(matched),
            }
        summary = industry_summary(db)
    return {"day": effective, "synced": stats, "summary": summary}


def _pick(row: dict[str, str], *aliases: str) -> str:
    for key in aliases:
        if key in row and row[key] is not None:
            return row[key].strip()
    return ""


def import_industry_csv(
    root: Path,
    text: str,
    *,
    default_scheme: str = "sw2021",
    replace: bool = True,
) -> dict:
    if not SCHEME_NAME.fullmatch(default_scheme):
        raise ValueError("行业体系标识仅支持字母、数字、下划线和短横线")
    cleaned = text.lstrip("\ufeff").strip()
    if not cleaned:
        raise ValueError("CSV 内容为空")

    with connection(root / "metadata.db") as db:
        ids = _stock_ids(db)
        if not ids:
            raise ValueError("请先同步证券资料，再导入历史行业 CSV")

    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        raise ValueError("CSV 缺少表头")
    normalized_headers = {h.strip().lower() for h in reader.fieldnames if h}
    if not (normalized_headers & {"symbol", "ts_code"}):
        raise ValueError("CSV 缺少 symbol 或 ts_code 列")
    if not (normalized_headers & {"level1", "l1", "l1_name"}):
        raise ValueError("CSV 缺少 level1 或 l1 列")
    if not (normalized_headers & {"start_date", "in_date"}):
        raise ValueError("CSV 缺少 start_date 或 in_date 列")

    by_scheme: dict[str, list[tuple[int, str, str, str, int, int | None]]] = (
        defaultdict(list)
    )
    unmatched = 0
    total_rows = 0
    for line_no, raw_row in enumerate(reader, start=2):
        if None in raw_row:
            raise ValueError(f"第 {line_no} 行列数超过表头")
        row = {(k.strip().lower() if k else ""): (v or "") for k, v in raw_row.items()}
        symbol = _pick(row, "symbol", "ts_code").upper()
        if not symbol:
            continue
        total_rows += 1
        pk = ids.get(symbol)
        if pk is None:
            unmatched += 1
            continue
        scheme = _pick(row, "scheme") or default_scheme
        if not SCHEME_NAME.fullmatch(scheme):
            raise ValueError(f"第 {line_no} 行行业体系标识无效: {scheme}")
        l1 = _pick(row, "level1", "l1", "l1_name")
        l2 = _pick(row, "level2", "l2", "l2_name")
        l3 = _pick(row, "level3", "l3", "l3_name")
        if not l1:
            raise ValueError(f"第 {line_no} 行缺少一级行业名称")
        try:
            start = _parse_day(_pick(row, "start_date", "in_date"), allow_empty=False)
            end = _parse_day(_pick(row, "end_date", "out_date"), allow_empty=True)
        except ValueError as exc:
            raise ValueError(f"第 {line_no} 行{exc}") from exc
        by_scheme[scheme].append((pk, l1, l2, l3, start, end))

    if not by_scheme:
        raise ValueError("CSV 中未匹配到本地证券，请检查股票代码格式（如 600000.SH）")

    imported = {}
    with connection(root / "metadata.db") as db, db:
        db.execute("BEGIN IMMEDIATE")
        for scheme, entries in by_scheme.items():
            count = import_pit_intervals(db, scheme, entries, "csv", replace=replace)
            imported[scheme] = count
        summary = industry_summary(db)
    return {
        "rows": total_rows,
        "unmatched": unmatched,
        "imported": imported,
        "summary": summary,
    }
