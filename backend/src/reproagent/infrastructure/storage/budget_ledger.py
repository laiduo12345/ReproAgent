"""Task-wide admission and a read-only breakdown by Run. All amounts use integer units."""

from contextlib import closing
import json
from pathlib import Path
from sqlite3 import Connection
from time import time_ns
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel

from reproagent.domain.models import BudgetLimits, BudgetUsage
from reproagent.domain.ports import BudgetDimension, BudgetExceeded, RunnerError
from reproagent.domain.research_outcome import ExecutionResearchSource, ResearchOutcome
from reproagent.domain.state_machine import NotFound

from .budget_defaults import initial_budget
from .live_budget import current
from .database import connect
from .events import EventRepository
from .jobs import ClaimedJob, JobRepository, LeaseLost
from .task_repository import _from_millis, record_research_outcome


Category = Literal["model", "search", "compute"]


class BudgetReconciliationConflict(RuntimeError):
    """The reservation cannot be settled at the recorded estimate."""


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
    record_bytes: int = 0
    search_rounds: int
    iterations: int
    execution_ms: int
    tokens: int
    cost_usd_micros: int | None


class BudgetReconciliation(BaseModel):
    reason: str
    reconciled_at: int
    worker_settled_at: int | None = None


class ModelCharge(BaseModel):
    role: Literal["research", "execution"]
    provider: str
    model: str
    model_id: str
    selection_revision: int
    rate: int | None
    host_rate: bool
    reported_model: str | None = None
    prompt_tokens: int | None = None
    cached_prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_tokens: int | None = None


class Charge(BaseModel):
    model_info: ModelCharge | None = None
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
    reconciliation: BudgetReconciliation | None = None


class TaskBudget(BaseModel):
    task_id: str
    run_id: str | None
    limits: BudgetLimits
    used: Amounts
    reserved: Amounts
    remaining: Amounts
    exhausted: list[BudgetDimension]
    charges: list[Charge]

    @property
    def research_exhausted_dimension(self) -> BudgetDimension | None:
        for dimension in ("tokens", "search_rounds", "iterations", "cost_usd_micros"):
            if dimension in self.exhausted:
                return dimension
        if self.limits.max_cost_usd_micros is not None and self.remaining.cost_usd_micros is None:
            return "cost_usd_micros"
        return None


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
    return (BudgetLimits.model_validate_json(raw) if raw else initial_budget(db, task_id)).resolved()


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
               reserved_at,settled_at,COALESCE(settled_cost_known,cost_known),elapsed_ms,download_ms,scheduling_ms,r.value_json,m.value_json
          FROM budget_ledger b LEFT JOIN settings m ON m.key='model-charge:' || b.reservation_id
          LEFT JOIN settings r ON r.key='budget-reconciliation:' || b.reservation_id
         WHERE task_id=? ORDER BY reserved_at,b.rowid
    """, (task_id,)):
        rid, op, run, category, basis, raw, start, end, known, elapsed, download, scheduling, reconciliation, model_info = row
        usage = BudgetUsage.model_validate_json(raw).model_dump()
        if not known:
            usage["cost_usd_micros"] = None
        charges.append(Charge(
            model_info=ModelCharge.model_validate_json(model_info) if model_info else None,
            reservation_id=rid, operation_id=op, run_id=run, category=category,
            status="settled" if end is not None else "reserved",
            measurement="estimated" if basis or end is None else "actual", estimate_basis=basis,
            amounts=Amounts(**usage), reserved_at=start, settled_at=end, elapsed_ms=elapsed,
            download_ms=download, scheduling_ms=scheduling,
            reconciliation=BudgetReconciliation.model_validate_json(reconciliation) if reconciliation else None,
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

    def require_model_budget(self, job: ClaimedJob) -> None:
        """Stop before a sandbox side effect if the preceding request spent the exact balance."""
        with JobRepository(self.path).active_lease(job) as (db, now):
            budget = _snapshot(db, job.task_id, job.run_id)
            dimensions = ("tokens", "cost_usd_micros")
            if job.kind == "execute":
                dimensions += ("iterations",)
            for key in dimensions:
                if key in budget.exhausted:
                    if not current.get():
                        self._stop(db, job.task_id, key, now)
                    break
            else:
                return
        raise BudgetExceeded(key)

    async def ensure(self, task_id, key, amount=1):
        gate = current.get()
        if not gate:
            raise BudgetExceeded(key)
        snapshot = self.read(task_id)
        left = getattr(snapshot.remaining, key)
        if left is None:
            if getattr(snapshot.limits, "max_" + key) is not None:
                raise RunnerError("缺少模型费率，无法在费用上限内继续。")
            return
        if left < amount:
            limit = getattr(snapshot.limits, "max_" + key)
            required = getattr(snapshot.used, key) + getattr(snapshot.reserved, key) + amount
            await gate.extend(key, limit, required)

    async def reserve(self, **kwargs):
        gate = current.get()
        if gate:
            await gate.ready()
        while True:
            try:
                return self._reserve(**kwargs)
            except BudgetExceeded as error:
                if not gate:
                    raise
                if error.dimension == "cost_usd_micros" and not kwargs.get("cost_known", True):
                    raise RunnerError("缺少模型费率，无法在费用上限内继续。") from error
                await self.ensure(kwargs["task_id"], error.dimension,
                                  max(1, getattr(kwargs["estimate"], error.dimension)))

    def grow(self, task_id, reservation_id, dimension, amount):
        """Grow only the live reservation, accounting for concurrent reservations."""
        with closing(connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            snapshot = _snapshot(db, task_id, None)
            charge = next(c for c in snapshot.charges if c.reservation_id == reservation_id)
            old = getattr(charge.amounts, dimension)
            if charge.status != "reserved" or not 0 < amount <= getattr(snapshot.remaining, dimension):
                raise BudgetReconciliationConflict("Cannot grow an inactive or overdrawn reservation.")
            db.execute("UPDATE budget_ledger SET estimate_json=json_set(estimate_json,?,?) WHERE reservation_id=?",
                       ("$." + dimension, old + amount, reservation_id))
            db.execute("COMMIT")

    def _reserve(self, *, task_id: str, run_id: str | None, operation_id: str, estimate: BudgetUsage,
                      category: Category = "compute", cost_known: bool = True,
                      job: ClaimedJob | None = None, model_info: dict | None = None) -> str:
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
                # Retrieved material still needs a model turn. Do not send another lookup
                # if the task cannot reserve any tokens or priced usage for that turn.
                no_model_budget = category == "search" and key in ("tokens", "cost_usd_micros") and left == 0
                if unpriced or no_model_budget or (left is not None and amount > left):
                    if not current.get():
                        self._stop(db, task_id, key, now)
                        db.execute("COMMIT")
                    raise BudgetExceeded(key)
            reservation = uuid4().hex
            db.execute("""
                INSERT INTO budget_ledger(reservation_id,task_id,run_id,operation_id,estimate_json,
                                           category,cost_known,reserved_at)
                VALUES (?,?,?,?,?,?,?,?)
            """, (reservation, task_id, run_id, operation_id, estimate.model_dump_json(), category, cost_known, now))
            if model_info:
                db.execute("INSERT INTO settings VALUES (?,?,?)", (
                    "model-charge:" + reservation, ModelCharge(**model_info).model_dump_json(), now,
                ))
            db.execute("COMMIT")
            return reservation

    def reconcile_estimate(self, db: Connection, task_id: str, reservation_id: str, *, reason: str, now: int) -> Charge:
        row = db.execute("""
            SELECT b.settled_at, j.status
              FROM budget_ledger b LEFT JOIN jobs j ON j.task_id=b.task_id AND j.run_id IS b.run_id
               AND (instr(b.operation_id,'job:' || j.job_id || ':')=1 OR b.operation_id='execution:' || j.job_id)
             WHERE b.task_id=? AND b.reservation_id=?
        """, (task_id, reservation_id)).fetchone()
        if row is None:
            raise NotFound("Unknown budget reservation for this task.")
        settled, job_status = row
        if settled is not None:
            raise BudgetReconciliationConflict("这笔预算预留已经结算。")
        if job_status not in ("FAILED", "CANCELLED") or db.execute("""
            SELECT 1 FROM jobs WHERE task_id=? AND status IN ('QUEUED','RUNNING')
            UNION ALL SELECT 1 FROM sandboxes WHERE task_id=? AND status NOT IN ('DESTROYED','STOPPED')
        """, (task_id, task_id)).fetchone():
            raise BudgetReconciliationConflict("只能核销已停止的 Worker 作业，请先核实活动作业和沙箱。")
        db.execute("""
            UPDATE budget_ledger SET usage_json=estimate_json,estimate_basis=?,settled_at=? WHERE reservation_id=?
        """, ("人工核销，沿用原预留", now, reservation_id))
        record = BudgetReconciliation(reason=reason, reconciled_at=now)
        db.execute("INSERT INTO settings(key,value_json,updated_at) VALUES (?,?,?)",
                   ("budget-reconciliation:" + reservation_id, record.model_dump_json(), now))
        return next(charge for charge in _snapshot(db, task_id, None).charges if charge.reservation_id == reservation_id)

    async def settle(self, reservation_id: str, usage: BudgetUsage, *, estimate_basis: str | None = None,
                     elapsed_ms: int | None = None, download_ms: int | None = None,
                     scheduling_ms: int | None = None, timed_out: bool = False, records_exhausted: bool = False,
                     cost_known: bool | None = None, reported_model: str | None = None,
                     token_details: dict[str, int] | None = None) -> None:
        with closing(connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            reconciliation_key = "budget-reconciliation:" + reservation_id
            row = db.execute("""
                SELECT task_id,usage_json,estimate_basis,COALESCE(settled_cost_known,cost_known),r.value_json
                  FROM budget_ledger
                  LEFT JOIN settings r ON r.key=? WHERE reservation_id=?
            """, (reconciliation_key, reservation_id)).fetchone()
            if not row:
                raise NotFound("Unknown budget reservation.")
            task_id, previous_usage, previous_basis, previous_cost_known, raw = row
            reconciliation = BudgetReconciliation.model_validate_json(raw) if raw else None
            awaiting_worker = reconciliation is not None and reconciliation.worker_settled_at is None
            if previous_usage is not None and not awaiting_worker:
                if (BudgetUsage.model_validate_json(previous_usage) != usage or previous_basis != estimate_basis
                        or (cost_known is not None and bool(previous_cost_known) != cost_known)):
                    raise ValueError("Conflicting budget settlement.")
                return
            now = time_ns() // 1_000_000
            if reported_model or token_details:
                details = dict(token_details or {})
                if reported_model:
                    details["reported_model"] = reported_model
                db.execute("UPDATE settings SET value_json=json_patch(value_json,?) WHERE key=?",
                           (json.dumps(details), "model-charge:" + reservation_id))
            if awaiting_worker:
                db.execute("UPDATE settings SET value_json=json_set(value_json,'$.worker_settled_at',?),updated_at=? WHERE key=?",
                           (now, now, reconciliation_key))
            db.execute("""
                UPDATE budget_ledger SET usage_json=?,estimate_basis=?,settled_at=?,elapsed_ms=?,
                       download_ms=?,scheduling_ms=?,settled_cost_known=? WHERE reservation_id=?
            """, (usage.model_dump_json(), estimate_basis, now, elapsed_ms, download_ms, scheduling_ms,
                  cost_known, reservation_id))
            # Keep a provider overrun in full. It cannot be erased by rejecting the bill.
            budget = _snapshot(db, task_id, None)
            over = []
            if records_exhausted:
                self._stop(db, task_id, "record_bytes", now)
            if timed_out:
                self._stop(db, task_id, "execution_ms", now)
            for key, amount in usage.model_dump().items():
                limit = getattr(budget.limits, "max_" + key)
                if amount and limit is not None and (getattr(budget.used, key) or 0) > limit:
                    if current.get():
                        over.append(key)
                    else:
                        self._stop(db, task_id, key, now)
                        break
            db.execute("COMMIT")
        for key in over:
            await self.ensure(task_id, key)

    def stop_requests(self, job: ClaimedJob, minimum: int) -> None:
        with JobRepository(self.path).active_lease(job) as (db, now):
            self._stop(db, job.task_id, "requests", now, minimum=minimum)

    def _stop(self, db: Connection, task_id: str, dimension: str, now: int, *, minimum: int | None = None) -> None:
        row = db.execute("SELECT status FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row[0] not in ("RESEARCHING", "EXECUTING"):
            return
        job = db.execute("""
            UPDATE jobs SET status='FAILED', worker_id=NULL, lease_expires_at=NULL, updated_at=?
            WHERE task_id=? AND status IN ('QUEUED','RUNNING')
            RETURNING job_id,run_id,kind,json_extract(payload_json,'$.blocker_research.source')
        """, (now, task_id)).fetchone()
        if job and job[1]:
            db.execute("UPDATE runs SET status='FAILED',updated_at=? WHERE run_id=? AND task_id=?",
                       (now, job[1], task_id))
        revision, = db.execute("""
            UPDATE tasks SET status='WAITING_USER',waiting_reason='budget_exhausted',revision=revision+1,
                             updated_at=? WHERE task_id=? RETURNING revision
        """, (now, task_id)).fetchone()
        db.execute("""
            INSERT OR REPLACE INTO settings VALUES (?,json_object('dimension',?,'stage',?,'job_id',?,'minimum',?),?)
        """, ("budget_stop:" + task_id, dimension, row[0], job[0] if job else None, minimum, now))
        events = EventRepository(self.path)
        if job and job[2] == "research":
            # Budget admission and provider overruns retire the lease before Worker._finish.
            outcome = ResearchOutcome(
                job_id=job[0], status="budget_exhausted", created_at=_from_millis(now),
                retry_reason="budget_authorization",
                source_execution=ExecutionResearchSource.model_validate_json(job[3]) if job[3] else None,
            )
            record_research_outcome(db, events, task_id, revision, outcome)
        events.append(
            event_id=uuid4().hex, task_id=task_id, run_id=job[1] if job else None, type="task.status_changed",
            payload={"status": "WAITING_USER", "waiting_reason": "budget_exhausted", "revision": revision},
            timestamp=now, connection=db,
        )
