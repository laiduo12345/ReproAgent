"""Revision-guarded task commands. The recorded result is part of the same transaction."""

from contextlib import closing
from pathlib import Path
from sqlite3 import Connection
from time import time_ns
from uuid import uuid4
import json

from pydantic import BaseModel, ConfigDict, Field

from reproagent.domain.models import canonical_json_sha256
from reproagent.domain.state_machine import TransitionError
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository


class CommandConflict(TransitionError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class TaskCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,96}$")
    expected_revision: int = Field(strict=True, ge=0)


def setting(db: Connection, key: str):
    row = db.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def put(db: Connection, key: str, value: dict, now: int):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?,?)", (key, json.dumps(value), now))


def change_status(path: Path, db: Connection, task_id: str, status: str, now: int,
                  *, reason: str | None = None, run_id: str | None = None) -> int:
    revision, = db.execute("""
        UPDATE tasks SET status=?,waiting_reason=?,revision=revision+1,updated_at=?
        WHERE task_id=? RETURNING revision
    """, (status, reason, now, task_id)).fetchone()
    EventRepository(path).append(
        event_id=uuid4().hex, task_id=task_id, run_id=run_id, type="task.status_changed",
        timestamp=now, payload={"status": status, "waiting_reason": reason, "revision": revision}, connection=db,
    )
    return revision


def _command_identity(task_id: str, action: str, command: TaskCommand, target: str | None) -> tuple[str, str]:
    key = "command:" + canonical_json_sha256([task_id, action, command.command_id])
    digest = canonical_json_sha256([target, command.model_dump(mode="json")])
    return key, digest


def _stored_command(db: Connection, key: str, digest: str) -> dict | None:
    previous = setting(db, key)
    if previous is not None and previous["digest"] != digest:
        raise CommandConflict("idempotency_conflict", "同一命令编号不能用于不同内容。")
    return previous


def replay_command(path: Path, task_id: str, action: str, command: TaskCommand, *,
                   target: str | None = None) -> dict | None:
    key, digest = _command_identity(task_id, action, command, target)
    with closing(connect(path)) as db:
        previous = _stored_command(db, key, digest)
    return previous["result"] if previous is not None else None


def perform(path: Path, task_id: str, action: str, command: TaskCommand, apply, *, target: str | None = None):
    key, digest = _command_identity(task_id, action, command, target)
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        task = TaskRepository(path).get_task(task_id, connection=db)
        previous = _stored_command(db, key, digest)
        if previous is not None:
            return previous["result"]
        now = time_ns() // 1_000_000
        result = apply(db, task, now)
        put(db, key, {"digest": digest, "result": result}, now)
        db.execute("COMMIT")
        return result


def check_revision(task, command: TaskCommand):
    if command.expected_revision != task.revision:
        raise CommandConflict("stale_revision", "任务已变化，请刷新后重新核对。")
