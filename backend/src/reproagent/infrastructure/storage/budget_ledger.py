"""Task-wide admission and a read-only breakdown by Run. All amounts use integer units."""

from contextlib import closing
from pathlib import Path
from sqlite3 import Connection
from time import time_ns
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel

from reproagent.domain.models import BudgetLimits, BudgetUsage
from reproagent.domain.ports import BudgetDimension, BudgetExceeded
from reproagent.domain.state_machine import NotFound

from .budget_defaults import initial_budget
from .database import connect
from .events import EventRepository
from .jobs import ClaimedJob, LeaseLost


Category = Literal["model", "search", "compute"]


class BudgetOperationReplay(RuntimeError):
    """The job already started this operation and its effects cannot be safely repeated."""


def job_operation(job: ClaimedJob, operation: str) -> str:
    return f"job:{job.job_id}:{operation}"


def has_job_charges(db: Connection, job: ClaimedJob) -> bool:
    prefix = job_operation(job, "")
    return db.execute("""
        SELECT 1 FROM budget_ledger WHERE task_id=? AND run_id IS ?
          AND (substr(operation_id,1,?)=? OR operation_id=?) LIMIT 1
    """, (job.task_id, job.run_id, len(prefix), prefix, "execution:" + job.job_id)).fetchone() is not None


class Amounts(BaseModel):
    search_rounds: int
    iterations: int
    execution_ms: int
    tokens: int
    cost_usd_micros: int | None


class Charge(BaseModel):
    reservation_id: str
    operation_id: str
    run_id: str | None
    category: Category
    status: Literal["reserved", "settled"]
    measurement: Literal["actual", "estimated"]
    estimate_basis: str | None
    amounts: Amounts
    reserved_at: int
    settled_at: int | None
    elapsed_ms: int | None
    download_ms: int | None
    scheduling_ms: int | None


class TaskBudget(BaseModel):
    task_id: str
    run_id: str | None
    limits: BudgetLimits
    used: Amounts
    reserved: Amounts
    remaining: Amounts
    exhausted: list[BudgetDimension]
    charges: list[Charge]


def effective_limits(db: Connection, task_id: str) -> BudgetLimits:
    row = db.execute("""
        SELECT coalesce(json_extract(g.snapshot_json,'$.budget'), json_extract(d.snapshot_json,'$.budget')),
               json_extract(extra.value_json,'$.limits')
          FROM tasks t LEFT JOIN goal_versions g
            ON (t.task_id,t.goal_id,t.goal_version) = (g.task_id,g.goal_id,g.version)
          LEFT JOIN review_drafts d ON d.task_id = t.task_id AND d.kind = 'goal'
          LEFT JOIN settings extra ON extra.key = 'budget_extension:' || t.task_id
         WHERE t.task_id = ?
    """, (task_id,)).fetchone()
    if not row:
        raise NotFound("The task does not exist.")
    raw = row[1] or row[0]
    return BudgetLimits.model_validate_json(raw) if raw else initial_budget(db, task_id)


def _sum(charges: list[Charge], status: str) -> Amounts:
    amounts = [c.amounts for c in charges if c.status == status]
    values = {k: sum(getattr(a, k) or 0 for a in amounts) for k in BudgetUsage.model_fields}
    if any(a.cost_usd_micros is None for a in amounts):
        values["cost_usd_micros"] = None
    return Amounts(**values)


def _snapshot(db: Connection, task_id: str, run_id: str | None) -> TaskBudget:
    limits = effective_limits(db, task_id)
    if run_id is not None and not db.execute(
        "SELECT 1 FROM runs WHERE task_id=? AND run_id=?", (task_id, run_id),
    ).fetchone():
        raise NotFound("The run does not belong to this task.")
    charges = []
    for row in db.execute("""
        SELECT reservation_id,operation_id,run_id,category,estimate_basis,coalesce(usage_json,estimate_json),
               reserved_at,settled_at,cost_known,elapsed_ms,download_ms,scheduling_ms
          FROM budget_ledger WHERE task_id=? ORDER BY reserved_at,rowid
    """, (task_id,)):
        rid, op, run, category, basis, raw, start, end, known, elapsed, download, scheduling = row
        usage = BudgetUsage.model_validate_json(raw).model_dump()
        if not known:
            usage["cost_usd_micros"] = None
        charges.append(Charge(
            reservation_id=rid, operation_id=op, run_id=run, category=category,
            status="settled" if end is not None else "reserved",
            measurement="estimated" if basis or end is None else "actual", estimate_basis=basis,
            amounts=Amounts(**usage), reserved_at=start, settled_at=end, elapsed_ms=elapsed,
            download_ms=download, scheduling_ms=scheduling,
        ))
    used, reserved = _sum(charges, "settled"), _sum(charges, "reserved")
    remaining, exhausted = {}, []
    for key in BudgetUsage.model_fields:
        limit = getattr(limits, "max_" + key)
        a, b = getattr(used, key), getattr(reserved, key)
        remaining[key] = None if None in (limit, a, b) else max(0, limit - a - b)
        if remaining[key] == 0:
            exhausted.append(key)
    blocked = db.execute("SELECT json_extract(value_json,'$.dimension') FROM settings WHERE key=?",
                         ("budget_stop:" + task_id,)).fetchone()
    if blocked and blocked[0] not in exhausted:
        exhausted.append(blocked[0])
    return TaskBudget(
        task_id=task_id, run_id=run_id, limits=limits, used=used, reserved=reserved,
        remaining=Amounts(**remaining), exhausted=exhausted,
        charges=[c for c in charges if run_id is None or c.run_id == run_id],
    )


class SQLiteBudgetLedger:
    def __init__(self, path: Path):
        self.path = path

    def read(self, task_id: str, run_id: str | None = None) -> TaskBudget:
        with closing(connect(self.path)) as db:
            db.execute("BEGIN")
            return _snapshot(db, task_id, run_id)

    async def reserve(self, *, task_id: str, run_id: str | None, operation_id: str, estimate: BudgetUsage,
                      category: Category = "compute", cost_known: bool = True,
                      job: ClaimedJob | None = None) -> str:
        with closing(connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time_ns() // 1_000_000
            if job and not db.execute("""
                SELECT 1 FROM jobs WHERE job_id=? AND task_id=? AND run_id IS ? AND worker_id=?
                AND status='RUNNING' AND lease_expires_at>? AND cancel_requested_at IS NULL
            """, (job.job_id, task_id, run_id, job.worker_id, now)).fetchone():
                raise LeaseLost(job.job_id)
            old = db.execute("""
                SELECT reservation_id,estimate_json,category,cost_known FROM budget_ledger
                WHERE task_id=? AND run_id IS ? AND operation_id=?
            """, (task_id, run_id, operation_id)).fetchone()
            if old:
                if job:
                    raise BudgetOperationReplay(operation_id)
                if (BudgetUsage.model_validate_json(old[1]), old[2], bool(old[3])) != (estimate, category, cost_known):
                    raise ValueError("Different estimate for the same budget operation.")
                return old[0]
            budget = _snapshot(db, task_id, run_id)
            blocked = db.execute("SELECT json_extract(value_json, '$.dimension') FROM settings WHERE key=?",
                                 ("budget_stop:" + task_id,)).fetchone()
            if blocked:
                raise BudgetExceeded(blocked[0])
            for key, amount in estimate.model_dump().items():
                left = getattr(budget.remaining, key)
                unpriced = (key == "cost_usd_micros" and budget.limits.max_cost_usd_micros is not None
                            and (not cost_known or left is None))
                if unpriced or (left is not None and amount > left):
                    self._stop(db, task_id, key, now)
                    db.execute("COMMIT")
                    raise BudgetExceeded(key)
            reservation = uuid4().hex
            db.execute("""
                INSERT INTO budget_ledger(reservation_id,task_id,run_id,operation_id,estimate_json,
                                           category,cost_known,reserved_at)
                VALUES (?,?,?,?,?,?,?,?)
            """, (reservation, task_id, run_id, operation_id, estimate.model_dump_json(), category, cost_known, now))
            db.execute("COMMIT")
            return reservation

    async def settle(self, reservation_id: str, usage: BudgetUsage, *, estimate_basis: str | None = None,
                     elapsed_ms: int | None = None, download_ms: int | None = None,
                     scheduling_ms: int | None = None, timed_out: bool = False) -> None:
        with closing(connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT task_id,usage_json,estimate_basis FROM budget_ledger WHERE reservation_id=?",
                             (reservation_id,)).fetchone()
            if not row:
                raise NotFound("Unknown budget reservation.")
            if row[1] is not None:
                if BudgetUsage.model_validate_json(row[1]) != usage or row[2] != estimate_basis:
                    raise ValueError("Conflicting budget settlement.")
                return
            now = time_ns() // 1_000_000
            db.execute("""
                UPDATE budget_ledger SET usage_json=?,estimate_basis=?,settled_at=?,elapsed_ms=?,
                       download_ms=?,scheduling_ms=? WHERE reservation_id=?
            """, (usage.model_dump_json(), estimate_basis, now, elapsed_ms, download_ms, scheduling_ms, reservation_id))
            # Keep a provider overrun in full. It cannot be erased by rejecting the bill.
            budget = _snapshot(db, row[0], None)
            if timed_out:
                self._stop(db, row[0], "execution_ms", now)
            for key, amount in usage.model_dump().items():
                limit = getattr(budget.limits, "max_" + key)
                if amount and limit is not None and (getattr(budget.used, key) or 0) > limit:
                    self._stop(db, row[0], key, now)
                    break
            db.execute("COMMIT")

    def _stop(self, db: Connection, task_id: str, dimension: str, now: int) -> None:
        row = db.execute("SELECT status FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row[0] not in ("RESEARCHING", "EXECUTING"):
            return
        job = db.execute("""
            UPDATE jobs SET status='FAILED', worker_id=NULL, lease_expires_at=NULL, updated_at=?
            WHERE task_id=? AND status IN ('QUEUED','RUNNING') RETURNING job_id,run_id
        """, (now, task_id)).fetchone()
        if job and job[1]:
            db.execute("UPDATE runs SET status='FAILED',updated_at=? WHERE run_id=? AND task_id=?",
                       (now, job[1], task_id))
        revision, = db.execute("""
            UPDATE tasks SET status='WAITING_USER',waiting_reason='budget_exhausted',revision=revision+1,
                             updated_at=? WHERE task_id=? RETURNING revision
        """, (now, task_id)).fetchone()
        db.execute("""
            INSERT OR REPLACE INTO settings VALUES (?,json_object('dimension',?,'stage',?,'job_id',?),?)
        """, ("budget_stop:" + task_id, dimension, row[0], job[0] if job else None, now))
        EventRepository(self.path).append(
            event_id=uuid4().hex, task_id=task_id, run_id=job[1] if job else None, type="task.status_changed",
            payload={"status": "WAITING_USER", "waiting_reason": "budget_exhausted", "revision": revision},
            timestamp=now, connection=db,
        )
