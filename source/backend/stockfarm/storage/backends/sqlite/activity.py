"""Logical SQLite activity, counted per API call without tracing SQL or row values."""

import sqlite3
from threading import Lock

_lock = Lock()
_reads = _changes = 0


def add(reads, changes):
    global _reads, _changes
    with _lock:
        _reads += reads
        _changes += changes


def counts():
    with _lock:
        return _reads, _changes


class MeasuredConnection(sqlite3.Connection):
    def execute(self, sql, *args, **kwargs):
        before = self.total_changes
        cursor = super().execute(sql, *args, **kwargs)
        reads = int(
            cursor.description is not None
            and not sql.lstrip().upper().startswith("PRAGMA")
        )
        if reads or self.total_changes != before:
            add(reads, self.total_changes - before)
        return cursor

    def executemany(self, sql, *args, **kwargs):
        before = self.total_changes
        cursor = super().executemany(sql, *args, **kwargs)
        add(0, self.total_changes - before)
        return cursor
