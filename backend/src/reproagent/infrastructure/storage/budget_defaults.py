"""Versioned host defaults and the allowance selected when each task was created."""

from contextlib import closing
from pathlib import Path
from sqlite3 import Connection
from time import time_ns

from pydantic import BaseModel

from reproagent.domain.models import BudgetLimits, PositiveInt, ResourceLimits
from reproagent.domain.state_machine import TransitionError

from .database import connect


class BudgetRevisionConflict(TransitionError):
    code = "budget_revision_conflict"


DEFAULT_RESOURCES = ResourceLimits(cpu_millicores=2000, memory_bytes=4 << 30, disk_bytes=20 << 30)


class BudgetDefaults(BaseModel, frozen=True):
    revision: PositiveInt
    budget: BudgetLimits
    resources: ResourceLimits = DEFAULT_RESOURCES


_DEFAULTS = BudgetDefaults(revision=1, budget=BudgetLimits(
    max_search_rounds=100, max_iterations=300, max_execution_ms=21_600_000,
    sandbox_ttl_ms=21_600_000, max_record_bytes=2 << 30, max_tokens=100_000_000,
).resolved())

# Tasks created before per-task budget snapshots retain their original allowance.
_LEGACY_BUDGET = BudgetLimits(
    max_search_rounds=3, max_iterations=2, max_execution_ms=120_000,
    sandbox_ttl_ms=300_000, max_tokens=20_000,
)


def read_defaults(db: Connection) -> BudgetDefaults:
    row = db.execute("SELECT value_json FROM settings WHERE key = 'budget_defaults'").fetchone()
    current = BudgetDefaults.model_validate_json(row[0]) if row else _DEFAULTS
    return current.model_copy(update={"budget": current.budget.resolved()})


def save_defaults(database: Path, revision: int, budget: BudgetLimits,
                  resources: ResourceLimits | None = None) -> BudgetDefaults:
    with closing(connect(database)) as db:
        db.execute("BEGIN IMMEDIATE")
        current = read_defaults(db)
        if current.revision != revision:
            raise BudgetRevisionConflict("默认配额已更新，请重新读取后核对。")
        updated = BudgetDefaults(revision=revision + 1, budget=budget.resolved(),
                                 resources=resources or current.resources)
        db.execute("""
            INSERT INTO settings (key, value_json, updated_at) VALUES ('budget_defaults', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
        """, (updated.model_dump_json(), time_ns() // 1_000_000))
        db.execute("COMMIT")
        return updated


def freeze_task_defaults(db: Connection, task_id: str, created_at: int) -> None:
    db.execute("INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
               ("budget:" + task_id, read_defaults(db).model_dump_json(), created_at))


def initial_budget(db: Connection, task_id: str) -> BudgetLimits:
    row = db.execute("SELECT value_json FROM settings WHERE key = ?", ("budget:" + task_id,)).fetchone()
    return BudgetDefaults.model_validate_json(row[0]).budget if row else _LEGACY_BUDGET


def initial_resources(db: Connection, task_id: str) -> ResourceLimits | None:
    row = db.execute("SELECT json_extract(value_json, '$.resources') FROM settings WHERE key IN (?,?) "
                     "AND json_extract(value_json, '$.resources') IS NOT NULL",
                     ("budget:" + task_id, "legacy-resources:" + task_id)).fetchone()
    return ResourceLimits.model_validate_json(row[0]) if row and row[0] else None


def task_resources(db: Connection, task_id: str) -> ResourceLimits | None:
    row = db.execute("SELECT value_json FROM settings WHERE key=?", ("resources:" + task_id,)).fetchone()
    return ResourceLimits.model_validate_json(row[0]) if row else initial_resources(db, task_id)
