"""Durable run summaries and append-only logs, independent of the data transaction."""

import json
from collections.abc import Iterable
from pathlib import Path
from sqlite3 import Connection
from time import time_ns
from typing import Literal

from stockfarm.storage.backends.sqlite import connection


def append(db: Connection, summary: dict, entries: Iterable[dict]) -> None:
    db.execute(
        """
        INSERT INTO process_runs(id, started_at, finished_at, summary)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (id) DO UPDATE SET
            finished_at = excluded.finished_at, summary = excluded.summary
        """,
        (
            summary["id"],
            summary["started_at"],
            summary["finished_at"],
            json.dumps(summary, ensure_ascii=False),
        ),
    )
    db.executemany(
        "INSERT INTO process_logs(run_id, time, level, message) VALUES (?, ?, ?, ?)",
        (
            (summary["id"], entry["time"], entry["level"], entry["message"])
            for entry in entries
        ),
    )


class History:
    def __init__(self, path: Path) -> None:
        self.path = path

    def record(self, summary: dict, entry: dict) -> None:
        self.record_many([(summary, entry)])

    def record_many(self, records: Iterable[tuple[dict, dict]]) -> None:
        with connection(self.path) as db, db:
            for summary, entry in records:
                append(db, summary, [entry])

    def scheduled_since(self, since: int) -> set[str]:
        with connection(self.path) as db:
            return {
                row[0]
                for row in db.execute(
                    """
                SELECT json_extract(summary, '$.datasets[0]') FROM process_runs
                WHERE started_at >= ? AND json_extract(summary, '$.trigger')='定时'
                """,
                    (since,),
                )
            }

    def recover(self) -> None:
        with (
            connection(self.path) as db,
            connection(self.path.with_name("metadata.db")) as meta,
            db,
        ):
            pending = db.execute(
                "SELECT id, summary FROM process_runs WHERE finished_at IS NULL"
            ).fetchall()
            confirmed = set()
            for start in range(0, len(pending), 256):
                ids = [key for key, _ in pending[start : start + 256]]
                placeholders = ", ".join("?" for _ in ids)
                confirmed.update(
                    key
                    for (key,) in meta.execute(
                        f"SELECT DISTINCT run_id FROM metadata_versions WHERE run_id IN ({placeholders})",
                        ids,
                    )
                )
            for key, raw in pending:
                run = json.loads(raw)
                committed = key in confirmed
                if run.get("datasets") == ["factor"]:
                    with connection(self.path.with_name("factors.db")) as factors:
                        committed = bool(
                            factors.execute(
                                "SELECT 1 FROM factor_releases WHERE run_id=?", (key,)
                            ).fetchone()
                        )
                state = "failed"
                message = "上次服务异常退出，任务中断"
                if committed:
                    state = "succeeded"
                    message = "已从发布版本确认事务提交"
                    run["step"] = len(run["stages"])
                elif run["state"] == "committing":
                    state = "unknown"
                    message = "提交时服务中断，请核对同步版本"
                elif run["state"] == "cancelling":
                    state = "cancelled"
                    message = "取消期间服务退出，未授权提交"
                stamp = time_ns() // 1_000_000
                run.update(state=state, last=message, finished_at=stamp)
                append(
                    db,
                    run,
                    [
                        {
                            "time": stamp,
                            "level": "info" if committed else "warning",
                            "message": message,
                        }
                    ],
                )

    def page(
        self,
        scope: Literal["active", "finished", "all"] = "all",
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, object]:
        clause = {
            "active": "WHERE finished_at IS NULL",
            "finished": "WHERE finished_at IS NOT NULL",
            "all": "",
        }[scope]
        with connection(self.path) as db:
            db.execute("BEGIN")
            total, active = db.execute(
                "SELECT COUNT(*), COUNT(*)-COUNT(finished_at) FROM process_runs"
            ).fetchone()
            rows = db.execute(
                f"SELECT summary FROM process_runs {clause} ORDER BY started_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
            return {
                "total": total,
                "active": active,
                "items": [json.loads(raw) for (raw,) in rows],
            }

    def detail(self, run_id: str) -> dict | None:
        with connection(self.path) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT summary FROM process_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            logs = db.execute(
                "SELECT time, level, message FROM process_logs WHERE run_id = ? ORDER BY seq",
                (run_id,),
            )
            return {
                **json.loads(row[0]),
                "logs": [
                    {"time": t, "level": level, "message": msg}
                    for t, level, msg in logs
                ],
            }

    def metadata_result(self) -> tuple[str, int, bool] | None:
        """Look up the most recent metadata attempt without loading its entire log."""
        with connection(self.path) as db:
            return db.execute("""
                SELECT json_extract(r.summary, '$.state'), COALESCE(r.finished_at,r.started_at),
                       EXISTS (
                           SELECT 1 FROM process_logs l
                           WHERE l.run_id = r.id AND l.message LIKE '%BaoStock 10001011%'
                       )
                FROM process_runs r
                WHERE json_extract(r.summary, '$.datasets[0]') IN ('trading_calendar','instruments','instrument_status','industries')
                  AND json_extract(r.summary, '$.state') <> 'cancelled'
                ORDER BY r.started_at DESC, r.rowid DESC LIMIT 1
            """).fetchone()
