"""Durable task decisions. A human decision is never a goal or plan confirmation."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
from sqlite3 import Connection
from time import time_ns
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from reproagent.domain.enums import TaskStatus, WaitingReason
from reproagent.domain.models import (
    ArtifactRef, BudgetLimits, ExecutionScope, GoalCardVersion, PlanDraft, VersionRef, canonical_json_sha256,
)
from reproagent.domain.ports import ApprovalDecision, ApprovalRequest, ApprovalRevisionRequired, ApprovalUnavailable, RunContext
from reproagent.domain.state_machine import ApprovedVersion, NotFound
from reproagent.infrastructure.agent.outbound import OutboundDenied, OutboundPolicy
from reproagent.infrastructure.storage.budget_ledger import Amounts, _snapshot, effective_limits
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.jobs import ClaimedJob, JobRepository
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository, _write_draft

from .commands import CommandConflict, TaskCommand, change_status, check_revision, perform, put, setting
from .task_control import fail_active_jobs, park_uncertain


Action = Literal["allow", "deny", "extend", "retry", "abandon", "request_revision"]
Source = Literal["sandbox_operation", "budget_exhausted", "recovery_uncertain", "plan_change"]
_ACTIONS = {
    "sandbox_operation": ["allow", "deny"], "budget_exhausted": ["extend", "deny"],
    "recovery_uncertain": ["retry", "abandon"], "plan_change": ["request_revision", "deny"],
}


class DecisionInput(TaskCommand):
    action: Action
    reason: str | None = Field(default=None, min_length=1, max_length=1000, pattern=r"\S")
    limits: BudgetLimits | None = None
    request_limit: int | None = Field(default=None, strict=True, ge=1, le=2**31 - 1)

    @model_validator(mode="after")
    def validate_limits(self):
        supplied = [value for value in (self.limits, self.request_limit) if value is not None]
        if len(supplied) > (1 if self.action == "extend" else 0):
            raise ValueError("An extension requires exactly one new absolute limit or budget.")
        if self.limits and any(n is not None and n > 2**53 - 1 for n in self.limits.model_dump().values()):
            raise ValueError("Limits exceed the supported range.")
        return self


class RequestBudget(BaseModel):
    used: int
    limit: int
    minimum: int
    restart: bool
    approved_limit: int | None = None


class BudgetOffer(BaseModel):
    dimension: str
    previous: int
    proposed: int
    owner: str
    scope: str | None = None


class Approval(BaseModel):
    offer: BudgetOffer | None = None
    task_id: str
    request_id: str
    source: Source
    revision: int
    status: Literal["pending", "resolved", "expired", "superseded"]
    reason: str
    created_at: int
    expires_at: int | None = None
    run_id: str | None = None
    goal_version: VersionRef | None = None
    package_version: VersionRef | None = None
    current_budget: BudgetLimits | None = None
    request_budget: RequestBudget | None = None
    requested_budget: BudgetLimits | None = None
    requested_scope: ExecutionScope | None = None
    artifacts: list[ArtifactRef] = []
    allowed_actions: list[Action]
    decision: Action | None = None
    decision_reason: str | None = None
    decided_at: int | None = None
    approved_limits: BudgetLimits | None = None
    resumed_run_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def historical_operation(cls, data):
        # Keep old audit records readable without reactivating a retired provider's pending requests.
        if isinstance(data, dict) and data.get("source") == "codex":
            data = {**data, "source": "sandbox_operation"}
            if data.get("status") == "pending":
                data.update(status="superseded", allowed_actions=[])
        return data


def _key(task_id, request_id):
    return "approval:" + canonical_json_sha256([task_id, request_id])


def _limits(db, task_id):
    extra = setting(db, "budget_extension:" + task_id)
    if extra:
        return BudgetLimits.model_validate(extra["limits"])
    row = db.execute("""
        SELECT json_extract(g.snapshot_json,'$.budget') FROM tasks t JOIN goal_versions g
        ON (g.task_id,g.goal_id,g.version)=(t.task_id,t.goal_id,t.goal_version)
        WHERE t.task_id=?
    """, (task_id,)).fetchone()
    return BudgetLimits.model_validate_json(row[0]) if row else None


def _live(db, task_id, run_id, now):
    return db.execute("""
        SELECT 1 FROM jobs WHERE task_id=? AND coalesce(run_id,job_id)=?
           AND status='RUNNING' AND cancel_requested_at IS NULL AND lease_expires_at>?
    """, (task_id, run_id, now)).fetchone()


def _approval_run_id(db, task_id, context_id):
    row = db.execute("SELECT run_id FROM jobs WHERE task_id=? AND coalesce(run_id,job_id)=? LIMIT 1",
                     (task_id, context_id)).fetchone()
    return row[0] if row else None


def _parked_for_review(task, item):
    return (item.source == "plan_change" and item.expires_at is None
            and task.waiting_reason is WaitingReason.PLAN_CHANGE)


_UNITS = {
    "requests": ("外发请求", "次"), "iterations": ("迭代", "次"), "search_rounds": ("检索", "轮"),
    "tokens": ("模型用量", " Token"), "cost_usd_micros": ("费用", " 微美元"),
    "record_bytes": ("运行记录", " 字节"), "execution_ms": ("执行时限", " 毫秒"),
    "sandbox_ttl_ms": ("沙箱保留时长", " 毫秒"), "download_requests": ("依赖下载", "次"),
    "download_bytes": ("依赖下载", " 字节"), "download_seconds": ("累计下载时间", " 秒"),
    "research_steps": ("本次研究循环", "步"),
}


def _live_owner(db, task_id, run_id, now):
    if run_id:
        row = db.execute("""
            SELECT job_id, worker_id FROM jobs WHERE task_id=? AND coalesce(run_id,job_id)=?
            AND status='RUNNING' AND lease_expires_at>? AND cancel_requested_at IS NULL
        """, (task_id, run_id, now)).fetchone()
    else:
        row = db.execute("SELECT turn_id FROM clarification_turns WHERE task_id=? AND status='generating'",
                         (task_id,)).fetchone()
    return canonical_json_sha256(list(row)) if row else None


def _decide_offer(path, db, item, command, now):
    offer = item.offer
    if command.limits or command.request_limit is not None:
        raise CommandConflict("invalid_transition", "请仅确认当前显示的追加额度。")
    _require_scope(db, item.task_id, offer.scope)
    if command.action == "deny":
        if item.run_id:
            fail_active_jobs(db, item.task_id, now)
            change_status(path, db, item.task_id, "FAILED", now,
                          run_id=_approval_run_id(db, item.task_id, item.run_id))
        return
    key = offer.dimension
    if key == "requests":
        grant = setting(db, "outbound:" + item.task_id)
        if not grant or grant["limit"] != offer.previous:
            raise CommandConflict("invalid_transition", "外发额度已变更。")
        OutboundPolicy.increase_limit(path, db, item.task_id, offer.proposed, now)
    elif not key.startswith("download_") and key != "research_steps":
        limits = effective_limits(db, item.task_id)
        name = "sandbox_ttl_ms" if key == "sandbox_ttl_ms" else "max_" + key
        if getattr(limits, name) != offer.previous:
            raise CommandConflict("invalid_transition", "任务配额已变更。")
        item.approved_limits = limits.model_copy(update={name: offer.proposed})
        put(db, "budget_extension:" + item.task_id, {
            "limits": item.approved_limits.model_dump(), "clarification": item.run_id is None,
        }, now)


def live_approver(path, task_id, job=None):
    run_id = (job.run_id or job.job_id) if job else None

    async def approve(dimension, previous, proposed):
        request_id = "live-" + uuid4().hex
        key = _key(task_id, request_id)
        label, unit = _UNITS[dimension]
        with closing(connect(path)) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time_ns() // 1_000_000
            task = TaskRepository(path).get_task(task_id, connection=db)
            owner = _live_owner(db, task_id, run_id, now)
            if not owner or (job and owner != canonical_json_sha256([job.job_id, job.worker_id])):
                raise ApprovalUnavailable("The lease or clarification ended.")
            grant = setting(db, "outbound:" + task_id) or {}
            offer = BudgetOffer(dimension=dimension, previous=previous, proposed=proposed,
                                owner=owner, scope=grant.get("scope"))
            item = Approval(
                task_id=task_id, request_id=request_id, revision=task.revision, source="budget_exhausted",
                status="pending", reason=f"{label}额度不足。将上限从 {previous:,}{unit} 增至 {proposed:,}{unit}？"
                "同意后从当前步骤继续，已用额度保留。拒绝将停止本次运行。",
                allowed_actions=["extend", "deny"], offer=offer, run_id=run_id, created_at=now,
                current_budget=effective_limits(db, task_id), goal_version=task.goal_version,
                package_version=task.package_version,
            )
            put(db, key, item.model_dump(mode="json"), now)
            db.execute("COMMIT")
        while True:
            await asyncio.sleep(0.25)
            with closing(connect(path)) as db:
                db.execute("BEGIN")
                task = TaskRepository(path).get_task(task_id, connection=db)
                item = _current(Approval.model_validate(setting(db, key)), task, time_ns() // 1_000_000, db)
                if item.status == "resolved" and item.decision == "extend":
                    return
                if item.status != "pending":
                    raise ApprovalUnavailable("追加预算被拒绝或请求已失效。")
    return approve


def _current(item, task, now, db):
    if item.status != "pending":
        return item
    if item.expires_at is not None and now >= item.expires_at:
        item.status = "expired"
    elif item.offer:
        if (item.revision != task.revision or _pausing(db, task.task_id)
                or _live_owner(db, item.task_id, item.run_id, now) != item.offer.owner):
            item.status = "superseded"
    elif (item.revision != task.revision
          or (item.source == "sandbox_operation" and _pausing(db, task.task_id))
          or (not _parked_for_review(task, item) and not _live(db, task.task_id, item.run_id, now))):
        item.status = "superseded"
    if item.status != "pending":
        item.allowed_actions = []
    return item


def _pausing(db, task_id):
    return (setting(db, "control:" + task_id) or {}).get("pending_action") == "pause"


def _waiting(db, task):
    source = task.waiting_reason
    stop = setting(db, "budget_stop:" + task.task_id) or {}
    grant = setting(db, "outbound:" + task.task_id)
    restart = source == "budget_exhausted" and stop.get("dimension") == "requests"
    # Clarifications and URL imports have no running job. Completed inputs remain
    # available for a manual retry, including tasks failed by older workers.
    idle = (task.status in ("CREATED", "FAILED", "COMPLETED")
            or source in ("confirm_goal", "confirm_package", "research_followup"))
    if grant and (restart or (idle and grant["used"] >= grant["limit"] and not stop)):
        if db.execute("SELECT 1 FROM clarification_turns WHERE task_id=? AND status='generating'",
                      (task.task_id,)).fetchone():
            return None
        budget = RequestBudget(used=grant["used"], limit=grant["limit"], restart=restart,
                               minimum=stop.get("minimum") or grant["used"] + 1)
        stage = "研究" if stop.get("stage") == "RESEARCHING" else "执行"
        job = db.execute("SELECT run_id FROM jobs WHERE task_id=? AND job_id=?",
                         (task.task_id, stop.get("job_id"))).fetchone()
        reason = (f"已用 {budget.used} / {budget.limit} 次外发请求，额度不足。是否增加预算？"
                  "模型逻辑请求、检索和资料读取共用此额度。"
                  + (f"追加后将从已确认版本重新开始{stage}阶段，可能产生额外费用。拒绝将终止任务。"
                     if restart else "有待提交的链接时，追加后继续导入。已结束的任务保持原状态。"))
        return Approval(
            task_id=task.task_id, request_id=f"requests-{task.revision}-{grant.get('revision', 1)}-{budget.limit}",
            source="budget_exhausted", status="pending", revision=task.revision, reason=reason,
            created_at=int(task.updated_at.timestamp() * 1000), request_budget=budget, run_id=job[0] if job else None,
            allowed_actions=["extend", "deny"],
            goal_version=task.goal_version, package_version=task.package_version,
            current_budget=_limits(db, task.task_id),
        )
    if source not in ("budget_exhausted", "recovery_uncertain"):
        return None
    reason = {
        "budget_exhausted": "预算不足，请核对新上限。超限维度为 " + stop.get("dimension", "研究预算"),
        "recovery_uncertain": "原断点无法安全续接。重试将从已确认版本重新开始该阶段，可能产生新费用。",
    }[source]
    if source == "recovery_uncertain":
        evidence = setting(db, "recovery:" + task.task_id)
        if evidence:
            detail = {
                "missing_publication": "原 Worker 未保存完成结果",
                "checkpoint_mismatch": "检查点与原作业摘要不一致",
                "artifact_mismatch": "检查点引用的工件缺失或摘要不一致",
                "invalid_publication": "保存的发布结果格式无效",
            }[evidence["cause"]]
            reason += f"{detail}。作业 {evidence['job_id']}，操作 {evidence['operation_id']}。"
            if evidence["checkpoint_sha256"]:
                reason += f"原检查点 SHA-256 为 {evidence['checkpoint_sha256']}。"
    proposed = None
    if source == "budget_exhausted":
        snapshot = _snapshot(db, task.task_id, None)
        fields = {}
        for key, used in snapshot.used.model_dump().items():
            name = "max_" + key
            previous = getattr(snapshot.limits, name)
            if previous is not None and (key in snapshot.exhausted or key == stop.get("dimension")):
                fields[name] = max(previous * 2, (used or 0) + 1, stop.get("minimum") or 1)
        proposed = snapshot.limits.model_copy(update=fields)
        reason += "。原作业已结束，无法原地续跑。同意后将按已确认的版本重新开始该阶段。"
    latest = db.execute("SELECT run_id FROM runs WHERE task_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",
                        (task.task_id,)).fetchone()
    return Approval(
        task_id=task.task_id, request_id=f"{source.value}-{task.revision}", source=source, status="pending",
        revision=task.revision, reason=reason, created_at=int(task.updated_at.timestamp() * 1000),
        allowed_actions=_ACTIONS[source], current_budget=_limits(db, task.task_id), requested_budget=proposed,
        goal_version=task.goal_version, package_version=task.package_version, run_id=latest[0] if latest else None,
    )


def _require_scope(db, task_id, expected):
    grant = setting(db, "outbound:" + task_id)
    if (grant["scope"] if grant else None) != expected:
        raise OutboundDenied("外发配置已变化，无法恢复或批准请求。")


def _check_extension(previous, proposed, dimension, used: Amounts, *, execution: bool):
    if not previous or previous.sandbox_ttl_ms != proposed.sandbox_ttl_ms:
        raise CommandConflict("invalid_transition", "追加预算不能改变沙箱保留时间。")
    if any(n is not None and n > 2**53 - 1 for n in proposed.model_dump().values()):
        raise CommandConflict("invalid_transition", "预算上限超出支持范围。")
    previous, proposed = previous.resolved(), proposed.resolved()
    increased = set()
    for key, amount in previous.model_dump().items():
        new = getattr(proposed, key)
        if new == amount:
            continue
        if new is None or amount is None or new < amount:
            raise CommandConflict("invalid_transition", "不能调低上限或改变计费限制方式。")
        increased.add(key)
    if not increased or (dimension and "max_" + dimension not in increased):
        raise CommandConflict("invalid_transition", "请提高耗尽维度的上限并确保各项额度可用。")
    # A single settlement can exhaust multiple limits, but the stop records only the first.
    required = {"record_bytes", "tokens", "cost_usd_micros", "iterations", "execution_ms" if execution else "search_rounds"}
    for key, consumed in used.model_dump().items():
        limit = getattr(proposed, "max_" + key)
        if limit is None:
            continue
        if consumed is None:
            raise CommandConflict("invalid_transition", "历史模型费用未知，无法核对费用上限。请配置费率后新建任务。")
        if limit < consumed or (limit == consumed and (key in required or key == dimension)):
            raise CommandConflict("invalid_transition", f"请提高 {key} 上限，覆盖已结算用量并为恢复留出余额。")


def _restart(path, db, task, item, command, now):
    task_id = task.task_id
    if db.execute("""
        SELECT 1 FROM jobs WHERE task_id=? AND status IN ('RUNNING','QUEUED')
        UNION ALL SELECT 1 FROM sandboxes WHERE task_id=? AND status NOT IN ('DESTROYED','STOPPED')
        UNION ALL SELECT 1 FROM budget_ledger WHERE task_id=? AND settled_at IS NULL
    """, (task_id, task_id, task_id)).fetchone():
        raise CommandConflict("invalid_transition", "请先核实活动负载和未结算预留。")
    stop = setting(db, "budget_stop:" + task_id) or {}
    latest = db.execute("""
        SELECT kind FROM jobs WHERE task_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1
    """, (task_id,)).fetchone()
    was_researching = (latest is not None and latest[0] == "research") or task.package_version is None
    stage = stop.get("stage") or ("RESEARCHING" if was_researching else "EXECUTING")
    execution = stage == "EXECUTING"
    version = task.package_version if execution else task.goal_version
    if not version:
        raise CommandConflict("invalid_transition", "没有可重试的已确认版本。")
    if command.action == "extend" and not item.request_budget:
        budget = _snapshot(db, task_id, None)
        _check_extension(item.current_budget, command.limits, stop.get("dimension"), budget.used, execution=execution)
        put(db, "budget_extension:" + task_id, {"limits": command.limits.model_dump()}, now)
        db.execute("DELETE FROM settings WHERE key=?", ("budget_stop:" + task_id,))
        item.approved_limits = command.limits
    run_id = None
    if execution:
        run_id = "run-" + uuid4().hex
        db.execute("""
            INSERT INTO runs(run_id,task_id,kind,package_id,package_version,created_at,updated_at)
            VALUES (?,?,'execute',?,?,?,?)
        """, (run_id, task_id, version.object_id, version.version, now, now))
    payload = {"package_version" if execution else "goal_version": version.model_dump(),
               "approval_request_id": item.request_id, "source_run_id": item.run_id}
    if not execution:
        # A budget stop or uncertain recovery must retry the same research intent.
        previous = db.execute("""
            SELECT payload_json FROM jobs WHERE task_id=? AND kind='research'
            ORDER BY created_at DESC,rowid DESC LIMIT 1
        """, (task_id,)).fetchone()
        previous_payload = json.loads(previous[0]) if previous else {}
        feedback = stop.get("research_feedback") or previous_payload.get("research_feedback")
        # A pending user request can exhaust the budget before a new job is inserted.
        if feedback and feedback["goal_version"] == version.model_dump():
            payload["research_feedback"] = feedback
        elif previous_payload.get("goal_version") == version.model_dump():
            for field in ("blocker_research", "conversation", "revalidate"):
                if field in previous_payload:
                    payload[field] = previous_payload[field]
    if item.approved_limits or item.current_budget:
        payload["approved_budget"] = (item.approved_limits or item.current_budget).model_dump()
    db.execute("""
        INSERT INTO jobs(job_id,task_id,run_id,operation_id,kind,payload_json,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?)
    """, ("job-" + uuid4().hex, task_id, run_id, "approval:" + item.request_id,
          "execute" if execution else "research", json.dumps(payload), now, now))
    item.resumed_run_id = run_id
    change_status(path, db, task_id, stage, now, run_id=run_id)


def apply_reviewed_budget(db: Connection, approved: ApprovedVersion, now: int) -> None:
    confirmation = approved.confirmation
    task_id, target = confirmation.task_id, confirmation.target
    key = "budget_review:" + task_id
    review = setting(db, key)
    if review is None:
        return
    db.execute("DELETE FROM settings WHERE key=?", (key,))
    draft = VersionRef.model_validate(review["draft"])
    proposed = BudgetLimits.model_validate(review["limits"])
    if (confirmation.target_kind != review["kind"] or target.object_id != draft.object_id
            or target.version < draft.version or approved.snapshot.budget != proposed):
        return

    previous = BudgetLimits.model_validate(review["previous"])
    used = _snapshot(db, task_id, None).used
    _check_extension(previous, proposed, None, used, execution=confirmation.target_kind == "package")
    put(db, "budget_extension:" + task_id, {"limits": proposed.model_dump()}, now)


def _retire_for_review(db, task_id, now):
    db.execute("""
        UPDATE jobs SET status='CANCELLED',cancel_requested_at=?,worker_id=NULL,lease_expires_at=NULL,updated_at=?
        WHERE task_id=? AND status IN ('QUEUED','RUNNING')
    """, (now, now, task_id))
    db.execute("""
        UPDATE runs SET status='CANCELLED',updated_at=? WHERE task_id=? AND status IN ('QUEUED','PROVISIONING','RUNNING')
    """, (now, task_id))


def _revise(path, db, task, item, now):
    # Research uses a job ID even if the task still has a historical execution package.
    if task.package_version is not None and _approval_run_id(db, task.task_id, item.run_id):
        kind, model = "plan", PlanDraft
    else:
        kind, model = "goal", GoalCardVersion
    row = db.execute("SELECT snapshot_json FROM review_drafts WHERE task_id=? AND kind=?",
                     (task.task_id, kind)).fetchone()
    if not row:
        raise CommandConflict("invalid_transition", "原草稿不可用，不能自动换版。")
    original = model.model_validate_json(row[0])
    fields = original.model_dump(exclude={"content_hash"})
    fields["version"] += 1
    if kind == "plan" and item.requested_scope is not None:
        fields["execution_scope"] = item.requested_scope.model_dump()
    budget = _snapshot(db, task.task_id, None)
    proposed = item.requested_budget
    if proposed == budget.limits:
        proposed = None
    if proposed is not None:
        _check_extension(budget.limits, proposed, None, budget.used, execution=kind == "plan")
    fields["budget"] = (proposed or budget.limits).model_dump()
    draft = model.freeze(**fields)
    _write_draft(db, draft)
    budget_review = "budget_review:" + task.task_id
    if proposed is not None:
        put(db, budget_review, {
            "kind": "package" if kind == "plan" else "goal", "draft": draft.reference().model_dump(),
            "previous": budget.limits.model_dump(), "limits": proposed.model_dump(),
        }, now)
    else:
        db.execute("DELETE FROM settings WHERE key=?", (budget_review,))
    EventRepository(path).append(
        event_id=uuid4().hex, task_id=task.task_id, type=f"{kind}.updated",
        timestamp=now, payload={"version": draft.reference().model_dump()}, connection=db,
    )
    _retire_for_review(db, task.task_id, now)
    change_status(path, db, task.task_id, "WAITING_USER", now,
                  reason="confirm_package" if kind == "plan" else "confirm_goal")


class SQLiteApprovalBridge:
    def __init__(
        self, path: Path, *, lifetime_ms: int = 120_000,
        job: ClaimedJob | None = None, policy: OutboundPolicy | None = None,
    ):
        self.path = path
        self.lifetime_ms = lifetime_ms
        self.job = job
        self.policy = policy

    def list(self, task_id: str) -> list[Approval]:
        with closing(connect(self.path)) as db:
            db.execute("BEGIN")
            task = TaskRepository(self.path).get_task(task_id, connection=db)
            now = time_ns() // 1_000_000
            rows = db.execute("""
                SELECT value_json FROM settings WHERE key GLOB 'approval:*'
                 AND json_extract(value_json,'$.task_id')=? ORDER BY updated_at DESC,rowid DESC
            """, (task_id,))
            items = [_current(Approval.model_validate_json(row[0]), task, now, db) for row in rows]
            waiting = _waiting(db, task)
            if waiting and not any(item.request_id == waiting.request_id for item in items):
                items.insert(0, waiting)
            return items

    def decide(self, task_id, request_id, command: DecisionInput, *, scope=None):
        def apply(db, task, now):
            key = _key(task_id, request_id)
            saved = setting(db, key)
            item = _current(Approval.model_validate(saved), task, now, db) if saved else _waiting(db, task)
            if not item or item.request_id != request_id:
                raise NotFound("该任务没有此审批请求。")
            if item.status == "expired":
                raise CommandConflict("approval_expired", "请求已过期。")
            if item.status == "resolved":
                raise CommandConflict("approval_resolved", "该审批已处理。")
            check_revision(task, command)
            if item.status != "pending" or command.action not in item.allowed_actions:
                raise CommandConflict("invalid_transition", "当前请求不允许此操作。")
            if command.action in ("allow", "extend", "retry"):
                _require_scope(db, task_id, scope)
            if not command.reason and item.source != "budget_exhausted":
                raise CommandConflict("invalid_transition", "请提供本次操作的决策理由。")
            if command.action == "extend" and not item.offer and not command.limits and command.request_limit is None:
                if item.request_budget:
                    req = item.request_budget
                    command.request_limit = min(2**31 - 1, max(req.limit * 2, req.minimum))
                elif item.requested_budget:
                    command.limits = item.requested_budget
                else:
                    raise CommandConflict("invalid_transition", "当前没有可用的追加方案。")
            if item.offer:
                _decide_offer(self.path, db, item, command, now)
            elif command.action == "extend" and bool(item.request_budget) != (command.request_limit is not None):
                raise CommandConflict("invalid_transition", "请核对本次需要追加的预算类型。")
            elif command.action == "extend" and item.request_budget:
                if command.request_limit < item.request_budget.minimum:
                    raise CommandConflict("invalid_transition", f"新上限至少为 {item.request_budget.minimum} 次。")
                OutboundPolicy.increase_limit(self.path, db, task_id, command.request_limit, now)
                item.request_budget.approved_limit = command.request_limit
                if item.request_budget.restart:
                    _restart(self.path, db, task, item, command, now)
                    db.execute("DELETE FROM settings WHERE key=?", ("budget_stop:" + task_id,))
            elif command.action in ("extend", "retry"):
                _restart(self.path, db, task, item, command, now)
            elif command.action == "request_revision":
                _revise(self.path, db, task, item, now)
            elif item.source == "sandbox_operation" and command.action == "deny":
                # The worker can die before its next poll. Commit the stop with the decision.
                run_id = _approval_run_id(db, task_id, item.run_id)
                fail_active_jobs(db, task_id, now)
                change_status(self.path, db, task_id, "FAILED", now, run_id=run_id)
            elif _parked_for_review(task, item):
                run_id = _approval_run_id(db, task_id, item.run_id)
                change_status(self.path, db, task_id, "FAILED", now, run_id=run_id)
            elif not saved and not (item.request_budget and not item.request_budget.restart):
                change_status(self.path, db, task_id, "FAILED", now, run_id=item.run_id)
            item.status, item.allowed_actions = "resolved", []
            item.decision, item.decided_at = command.action, now
            item.decision_reason = command.reason or ("同意追加预算" if command.action == "extend" else "拒绝追加预算")
            result = item.model_dump(mode="json")
            put(db, key, result, now)
            return result
        return perform(self.path, task_id, "decision", command, apply, target=request_id)

    def register(self, context: RunContext, request: ApprovalRequest) -> Approval:
        with closing(connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            task = TaskRepository(self.path).get_task(context.task_id, connection=db)
            now = time_ns() // 1_000_000
            key = _key(task.task_id, request.request_id)
            if self.job:
                if context.revision is not None and context.revision != task.revision:
                    raise ApprovalUnavailable("The approved revision changed.")
                if not db.execute("""
                    SELECT 1 FROM jobs WHERE job_id=? AND worker_id=? AND task_id=? AND run_id=?
                      AND status='RUNNING' AND lease_expires_at>? AND cancel_requested_at IS NULL
                """, (self.job.job_id, self.job.worker_id, task.task_id, context.run_id, now)).fetchone():
                    raise ApprovalUnavailable("The original execution lease has ended.")
                self._check_pause(db, task.task_id, now)
            existing = setting(db, key)
            if existing:
                item = Approval.model_validate(existing)
                if (item.reason, item.requested_scope, item.requested_budget, item.artifacts, item.run_id) != (
                    request.description, request.requested_scope, request.requested_budget, list(request.artifacts),
                    context.run_id,
                ):
                    raise ApprovalUnavailable("The request ID is already bound to another request.")
                if (item.revision != task.revision
                        or (not _parked_for_review(task, item) and not _live(db, task.task_id, item.run_id, now))
                        or (item.expires_at is not None and now >= item.expires_at)):
                    raise ApprovalUnavailable("The request is no longer active.")
                return _current(item, task, now, db)
            if task.status not in ("RESEARCHING", "EXECUTING") or not _live(db, task.task_id, context.run_id, now):
                raise ApprovalUnavailable("An active job is required.")
            source = "plan_change" if request.requested_scope or request.requested_budget else "sandbox_operation"
            revision, expires_at = task.revision, now + self.lifetime_ms
            if source == "plan_change":
                _retire_for_review(db, task.task_id, now)
                revision = change_status(self.path, db, task.task_id, "WAITING_USER", now,
                                         reason="plan_change", run_id=_approval_run_id(db, task.task_id, context.run_id))
                expires_at = None
            item = Approval(
                task_id=task.task_id, request_id=request.request_id, revision=revision, source=source,
                status="pending", reason=request.description, allowed_actions=_ACTIONS[source],
                goal_version=task.goal_version, package_version=task.package_version, run_id=context.run_id,
                created_at=now, expires_at=expires_at, requested_scope=request.requested_scope,
                current_budget=_limits(db, task.task_id),
                requested_budget=request.requested_budget, artifacts=list(request.artifacts),
            )
            put(db, key, item.model_dump(mode="json"), now)
            db.execute("COMMIT")
            return item

    async def request_approval(self, context: RunContext, request: ApprovalRequest) -> ApprovalDecision:
        while True:
            if context.tool_call_allowed and not context.tool_call_allowed():
                raise ApprovalUnavailable("The job no longer owns its authorization.")
            item = await asyncio.to_thread(self.register, context, request)
            if item.source == "plan_change" and item.expires_at is None:
                raise ApprovalRevisionRequired("The task is waiting for a new goal or plan review.")
            if item.status != "pending":
                return ApprovalDecision(approved=item.decision == "allow", detail=item.decision_reason or item.status)
            await asyncio.sleep(0.25)

    def _check_pause(self, db, task_id, now):
        if _pausing(db, task_id):
            # An in-memory sandbox is not a resumable publication checkpoint.
            park_uncertain(self.path, db, task_id, now)
            db.execute("COMMIT")
            raise ApprovalRevisionRequired("Paused during an uncheckpointed operation.")

    async def claim_operation(self, context: RunContext, request: ApprovalRequest) -> None:
        job = self.job
        if not job or (job.task_id, job.run_id) != (context.task_id, context.run_id):
            raise ApprovalUnavailable("The approval is not bound to this job.")
        with JobRepository(self.path).active_lease(job) as (db, now):
            self._check_pause(db, job.task_id, now)
            task = TaskRepository(self.path).get_task(job.task_id, connection=db)
            key = _key(job.task_id, request.request_id)
            saved = setting(db, key)
            if not saved or setting(db, "dispatch:" + key):
                raise ApprovalUnavailable("Missing or already consumed approval.")
            item = Approval.model_validate(saved)
            if (
                task.status != "EXECUTING" or task.revision != item.revision or job.run_id != item.run_id
                or task.package_version != item.package_version or task.goal_version != item.goal_version
                # Historic approvals can be displayed, but only current operations can be dispatched.
                or item.decision != "allow" or saved["source"] != "sandbox_operation" or item.status != "resolved"
                or item.expires_at is None or now >= item.expires_at
                or item.reason != request.description or item.artifacts != list(request.artifacts)
                or request.requested_scope or request.requested_budget or setting(db, "budget_stop:" + job.task_id)
            ):
                raise ApprovalUnavailable("This operation is no longer authorized.")
            if self.policy:
                self.policy.check_current(db, job.task_id)
            put(db, "dispatch:" + key, {
                "request_id": item.request_id, "job_id": job.job_id, "run_id": item.run_id,
                "claimed_at": now, "wait_ms": item.decided_at - item.created_at,
            }, now)

    async def record_result(self, context: RunContext, request_id: str, digest: str) -> None:
        if not self.job or (self.job.task_id, self.job.run_id) != (context.task_id, context.run_id):
            raise ApprovalUnavailable("The result is not bound to this job.")
        with JobRepository(self.path).active_lease(self.job) as (db, now):
            key = "dispatch:" + _key(context.task_id, request_id)
            claim = setting(db, key)
            if not claim or claim["job_id"] != self.job.job_id or "result_sha256" in claim:
                raise ApprovalUnavailable("Missing or already completed operation.")
            put(db, key, {**claim, "result_sha256": digest, "finished_at": now}, now)
