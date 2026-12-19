"""Explicit repeat intents and independently reviewable copies of frozen goal inputs."""

from contextlib import closing
from datetime import UTC, datetime
import json
from uuid import uuid4

from pydantic import BaseModel, model_validator

from reproagent.domain.models import GoalCardVersion, OracleFile, TaskMessage, VersionRef
from reproagent.domain.ports import ArtifactIntegrityError, ArtifactNotFound
from reproagent.domain.state_machine import NotFound
from reproagent.infrastructure.agent.outbound import OutboundDenied
from reproagent.infrastructure.storage.budget_defaults import freeze_task_defaults, initial_budget
from reproagent.infrastructure.storage.budget_ledger import _snapshot
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository, _at_to_millis

from .commands import CommandConflict, TaskCommand, change_status, check_revision, perform, put, replay_command, setting
from .verification.oracle import MANIFEST
from .workspace_inputs import workspace_inputs


_CLONE_ACTION = "clone"


class RunReplay(TaskCommand):
    package_version: VersionRef


class RunReceipt(BaseModel):
    task_id: str
    source_run_id: str
    run_id: str
    package_version: VersionRef
    revision: int


class CloneCommand(TaskCommand):
    goal_version: VersionRef
    source_run_id: str | None = None
    package_version: VersionRef | None = None

    @model_validator(mode="after")
    def check_source(self):
        if (self.source_run_id is None) != (self.package_version is None):
            raise ValueError("Provide both source_run_id and package_version or neither.")
        return self


class CloneOrigin(BaseModel):
    task_id: str
    goal_version: VersionRef
    source_run_id: str | None
    package_version: VersionRef | None
    copied_inputs: list[str]
    skipped_inputs: list[str]


class CloneReceipt(BaseModel):
    task_id: str
    revision: int
    origin: CloneOrigin


def _binding(db, task_id, run_id, reference):
    row = db.execute("""
        SELECT r.status FROM runs r JOIN package_versions p
          ON (p.task_id,p.package_id,p.version)=(r.task_id,r.package_id,r.package_version)
        LEFT JOIN confirmations c ON c.task_id=p.task_id AND c.package_id=p.package_id
          AND c.target_version=p.version AND c.target_content_hash=p.content_hash
        LEFT JOIN settings a ON a.key='input-authorization:'||p.task_id||':'||p.version
        WHERE r.task_id=? AND r.run_id=? AND p.package_id=? AND p.version=? AND p.content_hash=?
          AND (c.confirmation_id IS NOT NULL OR (json_extract(a.value_json,'$.target.content_hash')=p.content_hash
               AND json_extract(a.value_json,'$.target.object_id')=p.package_id))
    """, (task_id, run_id, reference.object_id, reference.version, reference.content_hash)).fetchone()
    if not row:
        raise NotFound("找不到与该任务及资料包版本匹配的运行。")
    return row[0]


async def rerun(tasks, store, task_id, run_id, command, policy):
    reference = command.package_version
    with closing(connect(tasks.path)) as db:
        _binding(db, task_id, run_id, reference)
    package = tasks.get_package_version(task_id, reference)
    # Hash the frozen inputs without holding the admission transaction.
    intact = True
    from reproagent.application.public_inputs import references
    oracle = package.verification_oracle
    for ref in (*(item.artifact for item in oracle.files), *references(oracle.public_inputs)):
        try:
            if await store.verify_integrity(ref.artifact_id) != ref:
                intact = False
                break
        except (ArtifactNotFound, ArtifactIntegrityError, OSError):
            intact = False
            break

    def apply(db, task, now):
        check_revision(task, command)
        source_status = _binding(db, task_id, run_id, reference)
        if (task.status not in ("COMPLETED", "FAILED", "CANCELLED")
                or source_status not in ("FINISHED", "FAILED", "CANCELLED")
                or task.package_version != reference or task.goal_version != package.goal_version):
            raise CommandConflict("invalid_transition", "只能从已结束的运行重跑当前确认版本。")
        if not intact:
            raise CommandConflict("invalid_transition", "冻结判据或输入已过期或损坏，请克隆并重新确认。")
        grant = setting(db, "outbound:" + task_id)
        if ((grant["scope"] if grant else None) != (policy.scope if policy else None)
                or (grant and grant["used"] >= grant["limit"])):
            raise OutboundDenied("原外发授权已失效或次数不足。")
        if db.execute("""
            SELECT 1 FROM jobs WHERE task_id=? AND status IN ('QUEUED','RUNNING')
            UNION ALL SELECT 1 FROM sandboxes WHERE task_id=? AND status NOT IN ('DESTROYED','STOPPED')
            UNION ALL SELECT 1 FROM budget_ledger WHERE task_id=? AND settled_at IS NULL
        """, (task_id, task_id, task_id)).fetchone():
            raise CommandConflict("invalid_transition", "请先核实活动负载和未结算预留。")
        budget = _snapshot(db, task_id, None)
        remaining = budget.remaining
        if (remaining.iterations < len(package.selected_candidate_ids) or not remaining.execution_ms
                or not remaining.record_bytes or not remaining.tokens or (budget.limits.max_cost_usd_micros is not None
                                            and not remaining.cost_usd_micros)
                or setting(db, "budget_stop:" + task_id)):
            raise CommandConflict("invalid_transition", "原任务剩余额度不足，不能重跑。")
        new_id = "run-" + uuid4().hex
        db.execute("""
            INSERT INTO runs(run_id,task_id,kind,package_id,package_version,created_at,updated_at)
            VALUES (?,?,'rerun',?,?,?,?)
        """, (new_id, task_id, reference.object_id, reference.version, now, now))
        payload = dict(package_version=reference.model_dump(), source_run_id=run_id,
                       approved_budget=budget.limits.model_dump())
        db.execute("""
            INSERT INTO jobs(job_id,task_id,run_id,operation_id,kind,payload_json,created_at,updated_at)
            VALUES (?,?,?,?,'execute',?,?,?)
        """, ("job-" + uuid4().hex, task_id, new_id, "rerun:" + command.command_id, json.dumps(payload), now, now))
        revision = change_status(tasks.path, db, task_id, "EXECUTING", now, run_id=new_id)
        return RunReceipt(task_id=task_id, run_id=new_id, source_run_id=run_id,
                          revision=revision, package_version=reference).model_dump(mode="json")

    return perform(tasks.path, task_id, "rerun", command, apply, target=run_id)


def _new_goal(original, task_id, message_id, at, budget):
    data = original.model_dump(exclude={"content_hash"})
    for field in ("goal", "observed_behavior", "expected_behavior", "acceptance_criteria",
                  "environment", "reproduction_steps", "constraints"):
        facts = data[field] if isinstance(data[field], (list, tuple)) else [data[field]]
        for fact in facts:
            fact["source_refs"] = [message_id] if fact["value"] is not None else []
    data.update(goal_id=uuid4().hex, task_id=task_id, version=1, budget=budget, created_at=at)
    return GoalCardVersion.freeze(**data)


def replay_clone(tasks: TaskRepository, source_id: str, command: CloneCommand) -> dict | None:
    return replay_command(tasks.path, source_id, _CLONE_ACTION, command)


def clone(tasks: TaskRepository, store, source_id, command, policy):
    ref = command.goal_version
    original = tasks.get_goal_version(source_id, ref)
    package = None
    with closing(connect(tasks.path)) as db:
        if command.source_run_id is not None:
            _binding(db, source_id, command.source_run_id, command.package_version)
            package = tasks.get_package_version(source_id, command.package_version)
            if package.goal_version != ref:
                raise NotFound("运行与目标版本不匹配。")
        row = db.execute("""
            SELECT confirmation_id, confirmed_at FROM confirmations WHERE task_id=? AND goal_id=?
              AND target_version=? AND target_content_hash=?
        """, (source_id, ref.object_id, ref.version, ref.content_hash)).fetchone()
        if not row:
            raise NotFound("未找到已确认的来源目标。")
        confirmation_id, confirmed_at = row
        run_inputs = package is not None and any(file.path == MANIFEST for file in package.verification_oracle.files)
        frozen = None if run_inputs else setting(db, "goal-inputs:" + confirmation_id)
        if frozen is not None:
            inputs = tuple(OracleFile.model_validate(item) for item in frozen["files"])
        else:
            messages = [message for message in tasks.list_messages(source_id, connection=db) if message.role == "user"]
            if run_inputs:
                # Match uploaded files from the bundle using both the path and artifact ID.
                uploaded = {(attachment.filename, attachment.artifact_id)
                            for message in messages for attachment in message.attachments}
                inputs = tuple(file for file in package.verification_oracle.files
                               if (file.path, file.artifact.artifact_id) in uploaded)
            else:
                # Older goal confirmations have only a timestamp.
                inputs = workspace_inputs(message for message in messages
                                          if _at_to_millis(message.created_at) <= confirmed_at)

    def apply(db, task, now):
        check_revision(task, command)
        task_id = uuid4().hex
        at = datetime.fromtimestamp(now / 1000, UTC)
        tasks.create_task(task_id, at=at, connection=db)
        freeze_task_defaults(db, task_id, now)
        if policy:
            policy.grant(db, task_id)
        attachments = store.install_inputs(db, prepared, now)
        origin = CloneOrigin(task_id=source_id, goal_version=ref, source_run_id=command.source_run_id,
                             package_version=command.package_version, skipped_inputs=skipped,
                             copied_inputs=[item.filename for item in attachments])
        put(db, "origin:" + task_id, origin.model_dump(mode="json"), now)
        note = TaskMessage(message_id=uuid4().hex, role="user", created_at=at, attachments=attachments,
                           text="克隆目标 · " + (original.goal.value or original.expected_behavior.value))
        tasks.add_message(task_id, note, connection=db)
        goal = _new_goal(original, task_id, note.message_id, at, initial_budget(db, task_id))
        result = tasks.commit_transition(task_id, 0, goal, at=at, connection=db)
        events = EventRepository(tasks.path)
        for kind, payload in (
            ("message.added", {"message_id": note.message_id}),
            ("goal.updated", {"version": goal.reference().model_dump()}),
            ("task.status_changed", {"status": result.task.status, "waiting_reason": result.task.waiting_reason,
                                     "revision": result.task.revision}),
        ):
            events.append(event_id=uuid4().hex, task_id=task_id, type=kind, payload=payload, timestamp=now, connection=db)
        return CloneReceipt(task_id=task_id, revision=result.task.revision, origin=origin).model_dump(mode="json")

    with store.stage_inputs(inputs) as (prepared, skipped):
        return perform(tasks.path, source_id, _CLONE_ACTION, command, apply)
