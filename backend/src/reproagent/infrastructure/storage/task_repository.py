"""SQLite task state, versioned reviews, and atomic transition commits."""

import json
import sqlite3
from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from reproagent.domain.models import (
    Confirmation,
    GoalCardVersion,
    IssuePackageVersion,
    PlanDraft,
    Task,
    TaskMessage,
    VersionRef,
    canonical_json_bytes,
)
from reproagent.domain.research_outcome import ResearchOutcome
from reproagent.domain.state_machine import (
    ApprovedVersion,
    ConfirmGoal,
    ConfirmPlan,
    ConfirmationConflict,
    NotFound,
    ReviewDraft,
    StaleConfirmation,
    TaskChange,
    Transition,
    transition,
)

from .database import connect
from .events import EventRepository
from .resources import retained_bytes

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)


def record_research_outcome(
    db: sqlite3.Connection, events: EventRepository, task_id: str, revision: int, outcome: ResearchOutcome,
) -> None:
    """Publish the outcome and its notification in the task transition's transaction."""
    db.execute(
        "INSERT INTO research_outcomes VALUES (?, ?, ?, ?)",
        (outcome.job_id, task_id, revision, outcome.model_dump_json()),
    )
    if outcome.status != "reviewable":
        events.append(
            event_id=uuid4().hex, task_id=task_id, type="research.outcome",
            timestamp=_at_to_millis(outcome.created_at),
            payload={"job_id": outcome.job_id, "status": outcome.status}, connection=db,
        )


class TaskRepository:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = path

    def create_task(
        self, task_id: str, *, at: datetime, connection: sqlite3.Connection | None = None,
    ) -> Task:
        now = _at_to_millis(at)
        timestamp = _from_millis(now)
        task = Task(task_id=task_id, created_at=timestamp, updated_at=timestamp)
        database = nullcontext(connection) if connection is not None else closing(connect(self.path))
        with database as db:
            db.execute(
                "INSERT INTO tasks (task_id, created_at, updated_at) VALUES (?, ?, ?)",
                (task_id, now, now),
            )
        return task

    def get_task(self, task_id: str, *, connection: sqlite3.Connection | None = None) -> Task:
        database = nullcontext(connection) if connection is not None else closing(connect(self.path))
        with database as db:
            return _read_task(db, task_id)

    def get_goal_draft(
        self, task_id: str, *, connection: sqlite3.Connection | None = None,
    ) -> GoalCardVersion | None:
        database = nullcontext(connection) if connection is not None else closing(connect(self.path))
        with database as db:
            return _read_draft(db, task_id, "goal", GoalCardVersion)

    def add_message(self, task_id: str, message: TaskMessage, *, connection: sqlite3.Connection) -> None:
        connection.execute(
            """INSERT INTO messages (message_id, task_id, role, text, attachments_json, source_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (message.message_id, task_id, message.role, message.text,
             json.dumps([item.model_dump() for item in message.attachments], ensure_ascii=False),
             message.source.model_dump_json() if message.source else None, _at_to_millis(message.created_at)),
        )

    def list_messages(self, task_id: str, *, connection: sqlite3.Connection | None = None) -> list[TaskMessage]:
        database = nullcontext(connection) if connection is not None else closing(connect(self.path))
        with database as db:
            rows = db.execute(
                """SELECT message_id, role, text, created_at, attachments_json, source_json,
                          CASE WHEN t.status IN ('stopped','failed') THEN t.status END, t.retry_of, t.steps_json
                   FROM messages m LEFT JOIN clarification_turns t ON t.reply_id=m.message_id
                   WHERE m.task_id = ? ORDER BY seq""", (task_id,),
            ).fetchall()
        return [
            TaskMessage(
                message_id=message_id, role=role, text=text, created_at=_from_millis(created),
                attachments=json.loads(attachments), source=json.loads(source) if source else None,
                generation_status=generation_status, retry_of=retry_of,
                generation_steps=tuple(json.loads(steps)) if steps else None,
            )
            for message_id, role, text, created, attachments, source, generation_status, retry_of, steps in rows
        ]

    def get_plan_draft(self, task_id: str) -> PlanDraft | None:
        with closing(connect(self.path)) as db:
            return _read_draft(db, task_id, "plan", PlanDraft)

    def get_goal_version(self, task_id: str, reference: VersionRef) -> GoalCardVersion:
        with closing(connect(self.path)) as db:
            row = db.execute(
                """SELECT snapshot_json FROM goal_versions
                   WHERE task_id = ? AND goal_id = ? AND version = ? AND content_hash = ?""",
                (task_id, reference.object_id, reference.version, reference.content_hash),
            ).fetchone()
        return _load_version(row, task_id, reference, GoalCardVersion)

    def get_package_version(self, task_id: str, reference: VersionRef) -> IssuePackageVersion:
        with closing(connect(self.path)) as db:
            row = db.execute(
                """SELECT snapshot_json FROM package_versions
                   WHERE task_id = ? AND package_id = ? AND version = ? AND content_hash = ?""",
                (task_id, reference.object_id, reference.version, reference.content_hash),
            ).fetchone()
        return _load_version(row, task_id, reference, IssuePackageVersion)

    def commit_transition(
        self,
        task_id: str,
        expected_revision: int,
        change: TaskChange,
        *,
        at: datetime,
        connection: sqlite3.Connection | None = None,
    ) -> Transition:
        """Compare and advance one revision, joining a caller's write transaction when supplied."""

        if connection is not None and not connection.in_transaction:
            raise ValueError("The supplied connection must have an open transaction.")
        now = _at_to_millis(at)
        database = nullcontext(connection) if connection is not None else closing(connect(self.path))
        with database as db:
            if connection is None:
                db.execute("BEGIN IMMEDIATE")
            task = _read_task(db, task_id)
            if task.revision != expected_revision:
                raise StaleConfirmation("The task revision has changed.")

            current_draft = None
            if isinstance(change, (GoalCardVersion, ConfirmGoal)):
                current_draft = _read_draft(db, task_id, "goal", GoalCardVersion)
            elif isinstance(change, (PlanDraft, ConfirmPlan)):
                current_draft = _read_draft(db, task_id, "plan", PlanDraft)

            result = transition(task, change, at=_from_millis(now), current_draft=current_draft)
            if isinstance(change, ConfirmPlan) and (limit := current_draft.environment_spec.disk_bytes):
                if retained_bytes(db, task_id) >= limit:
                    raise ConfirmationConflict("任务文件已达到磁盘上限，请先调整磁盘额度。")
            if result.draft is not None:
                _write_draft(db, result.draft)
            if result.approved is not None:
                _write_approval(db, result.approved, now, change)

            _update_task(db, result.task, expected_revision, now)
            if result.approved is not None:
                origin = change.source_run_id if isinstance(change, ConfirmPlan) else None
                _enqueue(db, result.approved.confirmation, now, source_run_id=origin)

            if connection is None:
                db.execute("COMMIT")
            return result


def _at_to_millis(at: datetime) -> int:
    return (at - _EPOCH) // _MILLISECOND


def _from_millis(value: int) -> datetime:
    return _EPOCH + value * _MILLISECOND


def _read_task(db: sqlite3.Connection, task_id: str) -> Task:
    row = db.execute(
        """
        SELECT t.status, t.waiting_reason, t.revision, t.created_at, t.updated_at,
               g.goal_id, g.version, g.content_hash, p.package_id, p.version, p.content_hash
          FROM tasks t
          LEFT JOIN goal_versions g
            ON (g.task_id, g.goal_id, g.version) = (t.task_id, t.goal_id, t.goal_version)
          LEFT JOIN package_versions p
            ON (p.task_id, p.package_id, p.version) = (t.task_id, t.package_id, t.package_version)
         WHERE t.task_id = ?
        """,
        (task_id,),
    ).fetchone()
    if row is None:
        raise NotFound("The task does not exist.")

    return _task_from_row(task_id, row)


def _task_from_row(task_id: str, row: tuple) -> Task:
    status, reason, revision, created, updated, *references = row
    return Task(
        task_id=task_id, status=status, waiting_reason=reason, revision=revision,
        created_at=_from_millis(created), updated_at=_from_millis(updated),
        goal_version=_version_ref(*references[:3]), package_version=_version_ref(*references[3:]),
    )


def _version_ref(object_id: str | None, version: int | None, digest: str | None) -> VersionRef | None:
    if object_id is None:
        return None
    return VersionRef(object_id=object_id, version=version, content_hash=digest)


def _read_draft[D: (GoalCardVersion, PlanDraft)](
    db: sqlite3.Connection, task_id: str, kind: str, model: type[D]
) -> D | None:
    row = db.execute(
        """SELECT object_id, version, content_hash, snapshot_json
           FROM review_drafts WHERE task_id = ? AND kind = ?""",
        (task_id, kind),
    ).fetchone()
    if row is None:
        return None

    object_id, version, digest, payload = row
    draft = model.model_validate_json(payload)
    if draft.task_id != task_id or draft.reference() != _version_ref(object_id, version, digest):
        raise sqlite3.DatabaseError("The stored draft does not match its index.")
    return draft


def _load_version[V: (GoalCardVersion, IssuePackageVersion)](
    row: tuple[str] | None, task_id: str, reference: VersionRef, model: type[V]
) -> V:
    if row is None:
        raise NotFound("The confirmed version does not exist.")
    version = model.model_validate_json(row[0])
    if version.task_id != task_id or version.reference() != reference:
        raise sqlite3.DatabaseError("The stored snapshot does not match its version reference.")
    return version


def _write_draft(db: sqlite3.Connection, draft: ReviewDraft) -> None:
    reference = draft.reference()
    if isinstance(draft, PlanDraft):
        db.execute("INSERT INTO plan_history VALUES (?,?,?)", (draft.task_id, draft.version, draft.model_dump_json()))
    db.execute(
        """
        INSERT INTO review_drafts (task_id, kind, object_id, version, content_hash, snapshot_json)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT (task_id, kind) DO UPDATE SET
            object_id = excluded.object_id, version = excluded.version,
            content_hash = excluded.content_hash, snapshot_json = excluded.snapshot_json
        """,
        (
            draft.task_id, "goal" if isinstance(draft, GoalCardVersion) else "plan",
            reference.object_id, reference.version, reference.content_hash, draft.model_dump_json(),
        ),
    )


def _write_approval(db: sqlite3.Connection, approved: ApprovedVersion, now: int, change) -> None:
    snapshot, record = approved.snapshot, approved.confirmation
    common = (
        snapshot.task_id, record.target.object_id, record.target.version, record.target.content_hash,
        snapshot.model_dump_json(), _at_to_millis(snapshot.created_at),
    )
    if isinstance(snapshot, GoalCardVersion):
        goal_id, package_id = snapshot.goal_id, None
        db.execute(
            """INSERT INTO goal_versions
               (task_id, goal_id, version, content_hash, snapshot_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            common,
        )
    else:
        goal_id, package_id = None, snapshot.package_id
        db.execute(
            """INSERT INTO package_versions
               (task_id, package_id, version, content_hash, snapshot_json, created_at,
                goal_id, goal_version, goal_content_hash)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (*common, snapshot.goal_version.object_id, snapshot.goal_version.version,
             snapshot.goal_version.content_hash),
        )
    if record.channel == "automatic":
        # Keep delegated input additions separate from explicit human approvals.
        db.execute("INSERT INTO settings VALUES (?,?,?)", (
            f"input-authorization:{record.task_id}:{record.target.version}",
            canonical_json_bytes({"source_run_id": change.source_run_id, "target": record.target.model_dump()}).decode(),
            now,
        ))
        return
    db.execute(
        """
        INSERT INTO confirmations
            (confirmation_id, task_id, target_kind, goal_id, package_id, target_version,
             target_content_hash, channel, confirmed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record.confirmation_id, record.task_id, record.target_kind, goal_id, package_id,
            record.target.version, record.target.content_hash, record.channel, now,
        ),
    )


def _update_task(db: sqlite3.Connection, task: Task, expected_revision: int, now: int) -> None:
    goal, package = task.goal_version, task.package_version
    cursor = db.execute(
        """
        UPDATE tasks SET status = ?, waiting_reason = ?, revision = ?, updated_at = ?,
                         goal_id = ?, goal_version = ?, package_id = ?, package_version = ?
         WHERE task_id = ? AND revision = ?
        """,
        (
            task.status, task.waiting_reason, task.revision, now,
            goal.object_id if goal else None, goal.version if goal else None,
            package.object_id if package else None, package.version if package else None,
            task.task_id, expected_revision,
        ),
    )
    if cursor.rowcount != 1:
        raise StaleConfirmation("The task revision has changed.")


def _enqueue(db: sqlite3.Connection, record: Confirmation, now: int, *, source_run_id=None) -> None:
    target = record.target
    run_id = None
    if record.target_kind == "package":
        kind = "execute"
        run_id = f"run-{record.confirmation_id}"
        db.execute(
            """INSERT INTO runs
               (run_id, task_id, kind, package_id, package_version, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (run_id, record.task_id, kind, target.object_id, target.version, now, now),
        )
    else:
        kind = "research"

    data = {f"{record.target_kind}_version": target.model_dump()}
    if source_run_id:
        data["source_run_id"] = source_run_id
    payload = canonical_json_bytes(data).decode()
    db.execute(
        """
        INSERT INTO jobs (job_id, task_id, run_id, operation_id, kind, payload_json,
                          created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            f"job-{record.confirmation_id}", record.task_id, run_id,
            f"{kind}:{target.content_hash}", kind, payload, now, now,
        ),
    )
