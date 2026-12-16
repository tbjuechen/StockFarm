"""Stable event positions and JSON transfer keys shared by workers and supervisor."""

from typing import TypedDict

DOWNLOAD = 1
RECONCILE = 2
DIRECT_DONE = 2
RECONCILED_DONE = 3
PIPELINE_QLIB = 3
PIPELINE_IMPORT = PIPELINE_QLIB + DOWNLOAD
PIPELINE_DONE = PIPELINE_QLIB + DIRECT_DONE


class TransferMetrics(TypedDict, total=False):
    release: str
    rows: int
    pages: int
    total: int | None
    cursor: str
    started_at: int
    received_at: int
    finished_at: int
    unit: str
    phase: str
    range: str
    active: list[str]
    requests: int
    download_ms: int
    write_ms: int
    batch_size: int
    reused: int
    committed: int
    records: int
    bars: int
    factors: int
    suspended: int
    missing: int
    skipped: int
    failed: int
    message: str
