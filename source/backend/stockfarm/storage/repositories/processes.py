"""Durable run summaries and append-only logs, independent of the data transaction."""

import json
from time import time_ns

from stockfarm.storage.backends.sqlite import connection


def append(db, summary, entries):
    db.execute(
        """INSERT INTO process_runs(id,started_at,finished_at,summary) VALUES(?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET finished_at=excluded.finished_at,summary=excluded.summary""",
        (
            summary["id"],
            summary["started_at"],
            summary["finished_at"],
            json.dumps(summary, ensure_ascii=False),
        ),
    )
    db.executemany(
        "INSERT INTO process_logs(run_id,time,level,message) VALUES(?,?,?,?)",
        (
            (summary["id"], entry["time"], entry["level"], entry["message"])
            for entry in entries
        ),
    )


class History:
    def __init__(self, path):
        self.path = path

    def record(self, summary, entry):
        with connection(self.path) as db, db:
            append(db, summary, [entry])

    def recover(self):
        with (
            connection(self.path) as db,
            connection(self.path.with_name("metadata.db")) as meta,
            db,
        ):
            pending = db.execute(
                "SELECT summary FROM process_runs WHERE finished_at IS NULL"
            ).fetchall()
            for (raw,) in pending:
                run = json.loads(raw)
                committed = meta.execute(
                    "SELECT last_sync_at FROM metadata_versions WHERE run_id=? LIMIT 1",
                    (run["id"],),
                ).fetchone()
                state = "failed"
                message = "上次服务异常退出，任务中断"
                if committed:
                    state = "succeeded"
                    message = "已从元数据版本确认事务提交"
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

    def page(self, scope="all", limit=100, offset=0):
        clause = {
            "active": "WHERE finished_at IS NULL",
            "finished": "WHERE finished_at IS NOT NULL",
            "all": "",
        }[scope]
        with connection(self.path) as db:
            db.execute("BEGIN")
            total, active = db.execute(
                "SELECT count(*),count(*)-count(finished_at) FROM process_runs"
            ).fetchone()
            rows = db.execute(
                f"SELECT summary FROM process_runs {clause} ORDER BY started_at DESC,rowid DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
            return {
                "total": total,
                "active": active,
                "items": [json.loads(row[0]) for row in rows],
            }

    def detail(self, run_id):
        with connection(self.path) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT summary FROM process_runs WHERE id=?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            logs = db.execute(
                "SELECT time,level,message FROM process_logs WHERE run_id=? ORDER BY seq",
                (run_id,),
            )
            return {
                **json.loads(row[0]),
                "logs": [
                    {"time": t, "level": level, "message": msg}
                    for t, level, msg in logs
                ],
            }
