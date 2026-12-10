"""Append and replay task events stored in SQLite."""

import json
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .database import connect, resolve_database_path

_EVENT_COLUMNS = "seq, event_id, task_id, run_id, type, timestamp, payload_json"


class DuplicateEventError(ValueError):
    """An event with this ID already exists."""


@dataclass(frozen=True, slots=True)
class StoredEvent:
    """A SQLite event record with a UTC Unix millisecond timestamp."""

    seq: int
    event_id: str
    task_id: str
    run_id: str | None
    type: str
    timestamp: int
    payload: dict[str, Any]


class EventRepository:
    def __init__(self, database: str | Path | None = None) -> None:
        self._database = resolve_database_path(database)

    def append(
        self,
        *,
        event_id: str,
        task_id: str,
        type: str,
        timestamp: int,
        payload: dict[str, Any],
        run_id: str | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> StoredEvent:
        """Append independently or leave commit and rollback to the supplied transaction."""

        if connection is not None and not connection.in_transaction:
            raise ValueError("The supplied connection must have an open transaction.")

        payload_json = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        database = nullcontext(connection) if connection is not None else closing(
            connect(self._database)
        )
        with database as db:
            rows = db.execute(f"""
                INSERT INTO events (event_id, task_id, run_id, type, timestamp, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (event_id) DO NOTHING
                RETURNING {_EVENT_COLUMNS}
            """, (event_id, task_id, run_id, type, timestamp, payload_json)).fetchall()
        if not rows:
            raise DuplicateEventError(f"Event {event_id!r} already exists.")
        return self._decode(rows[0])

    def list_after(
        self, task_id: str, *, after_seq: int = 0, limit: int = 100
    ) -> list[StoredEvent]:
        """Return one page of task events strictly after the global cursor."""

        if after_seq < 0 or limit <= 0:
            raise ValueError("Expected a nonnegative cursor and a positive page size.")
        with closing(connect(self._database)) as db:
            rows = db.execute(f"""
                SELECT {_EVENT_COLUMNS} FROM events
                WHERE task_id = ? AND seq > ?
                ORDER BY seq
                LIMIT ?
            """, (task_id, after_seq, limit)).fetchall()
        return [self._decode(row) for row in rows]

    def get_by_event_id(self, task_id: str, event_id: str) -> StoredEvent | None:
        """Look up a cursor within the task that owns the event."""

        with closing(connect(self._database)) as db:
            row = db.execute(f"""
                SELECT {_EVENT_COLUMNS} FROM events WHERE task_id = ? AND event_id = ?
            """, (task_id, event_id)).fetchone()
        return None if row is None else self._decode(row)

    @staticmethod
    def _decode(row: tuple) -> StoredEvent:
        seq, event_id, task_id, run_id, event_type, timestamp, payload_json = row
        return StoredEvent(
            seq=seq,
            event_id=event_id,
            task_id=task_id,
            run_id=run_id,
            type=event_type,
            timestamp=timestamp,
            payload=json.loads(payload_json),
        )
