"""Download one archive, then commit bounded batches through the daily supervisor."""

import sys
from time import monotonic
from zipfile import ZipFile

from stockfarm.providers.tdx.archive import PriceRow, download, members, prices
from stockfarm.services.metadata.snapshot import day_number
from stockfarm.services.processes.progress import DIRECT_DONE, DOWNLOAD
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.repositories.bars.archive import (
    configure_import,
    equities,
)
from stockfarm.storage.repositories.bars.daily import plan, store
from stockfarm.workers.metadata.download import progress

from .daily import BATCH_SIZE, authorize
from .writer import submit


def received(size: int, total: int | None, offset: int = 0) -> None:
    progress(
        offset,
        f"通达信整包 · {size / 1048576:.1f} MiB",
        transfer={"unit": "bytes", "rows": size, "pages": size, "total": total},
    )


def main(start: str, end: str, mode: str, offset: int = 0) -> None:
    root = data_directory()
    first, last = day_number(start), day_number(end)
    with store(root) as db:
        configure_import(db)
        dates = set(plan(db, first, last).days)
        stocks = equities(db, first, last)
        if not dates or not stocks:
            raise ValueError("所选区间没有待导入的交易日或证券")
        progress(offset, "正在读取通达信沪深京日线完整包")
        path = download(root, lambda size, total: received(size, total, offset))
        with ZipFile(path) as archive:
            files = members(archive)
            symbols = sorted(stocks.keys() & files.keys())
            total = len(symbols)
            if not total:
                raise ValueError("整包未匹配到本地沪深 A 股")
            missing = len(stocks) - total
            progress(
                DOWNLOAD + offset,
                f"匹配 {total} 只股票，区间内 {missing} 只未匹配，保留原数据",
            )
            written = records = 0
            began = monotonic()
            for start_at in range(0, total, BATCH_SIZE):
                group = symbols[start_at : start_at + BATCH_SIZE]
                batch: list[PriceRow] = []
                for symbol in group:
                    stock = stocks[symbol]
                    batch.extend(
                        prices(
                            archive,
                            files[symbol],
                            stock.instrument_id,
                            dates,
                            stock.list_date,
                            stock.delist_date,
                        )
                    )
                if batch:
                    written += submit(
                        db, "tdx", batch, mode == "full", authorize=authorize
                    )
                records += len(batch)
                done = start_at + len(group)
                progress(
                    DOWNLOAD + offset,
                    f"已处理 {done}/{total} 只 · 写入 {written:,} 条",
                    transfer={
                        "unit": "stock",
                        "rows": done,
                        "pages": done,
                        "total": total,
                        "bars": written,
                        "records": records,
                        "missing": missing,
                        "cursor": group[-1],
                        "download_ms": round((monotonic() - began) * 1000),
                    },
                )
            if not records:
                raise ValueError("整包在所选区间内没有可用量价记录，请检查文件更新时间")
            progress(
                DIRECT_DONE + offset,
                f"整包导入完成 · 写入 {written:,} 条日 K · 未匹配 {missing} 只",
            )


if __name__ == "__main__":
    main(*sys.argv[1:])
