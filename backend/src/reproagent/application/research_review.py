"""User-initiated research under a frozen goal. Execution blockers use a separate flow."""

from contextlib import closing
from datetime import UTC, datetime
import json
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from reproagent.domain.models import GoalCardVersion, PlanDraft, TaskMessage, VersionRef
from reproagent.infrastructure.agent.outbound import OutboundDenied
from reproagent.infrastructure.storage.budget_defaults import task_resources
from reproagent.infrastructure.storage.budget_ledger import _snapshot
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository, _read_draft, _write_draft

from .commands import CommandConflict, TaskCommand, change_status, check_revision, perform, put, setting


class ResearchFeedback(TaskCommand):
    goal_version: VersionRef
    draft_version: VersionRef | None = None
    research_job_id: str | None = Field(None, min_length=1, max_length=128)
    feedback: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    keep_candidate_ids: tuple[str, ...] = ()
    action: Literal["research", "revise_goal"] = "research"

    @model_validator(mode="after")
    def validate_target(self):
        if (self.draft_version is None) == (self.research_job_id is None):
            raise ValueError("Reference exactly one reviewed draft or unanswered research round.")
        if len(set(self.keep_candidate_ids)) != len(self.keep_candidate_ids):
            raise ValueError("Candidate IDs must be unique.")
        return self


def _archive(db, task_id, ref):
    row = db.execute("SELECT snapshot_json FROM plan_history WHERE task_id=? AND version=?",
                     (task_id, ref.version)).fetchone()
    draft = PlanDraft.model_validate_json(row[0]) if row else None
    if not draft or draft.reference() != ref or draft.task_id != task_id:
        raise CommandConflict("invalid_transition", "找不到本次补研引用的历史草稿。")
    return draft


def reviewed_plan(path, task_id, feedback):
    if not feedback.get("draft_version"):
        return None
    with closing(connect(path)) as db:
        return _archive(db, task_id, VersionRef.model_validate(feedback["draft_version"]))


def _target(db, task, command):
    if task.status != "WAITING_USER" or task.goal_version != command.goal_version:
        raise CommandConflict("invalid_transition", "请核对当前冻结目标和审阅阶段。")
    if command.draft_version and task.waiting_reason == "confirm_package":
        draft = _read_draft(db, task.task_id, "plan", PlanDraft)
        if draft and draft.reference() == command.draft_version and draft.goal_version == task.goal_version:
            return draft, None
    if command.research_job_id and task.waiting_reason == "research_followup":
        row = db.execute("""
            SELECT o.job_id,j.payload_json FROM research_outcomes o JOIN jobs j USING(task_id,job_id)
            WHERE o.task_id=? ORDER BY o.task_revision DESC LIMIT 1
        """, (task.task_id,)).fetchone()
        if row and row[0] == command.research_job_id:
            payload = json.loads(row[1])
            if payload.get("goal_version") == task.goal_version.model_dump():
                prior = payload.get("research_feedback", {})
                ref = prior.get("draft_version")
                return (_archive(db, task.task_id, VersionRef.model_validate(ref)) if ref else None), prior
    raise CommandConflict("stale_revision", "草稿或研究轮次已经变化。")


def submit_feedback(path, task_id, command: ResearchFeedback, scope):
    def apply(db, task, now):
        check_revision(task, command)
        grant = setting(db, "outbound:" + task_id)
        if (grant["scope"] if grant else None) != scope:
            raise OutboundDenied("请核对原任务的外发授权。")
        draft, prior = _target(db, task, command)
        candidates = {c.candidate_id for c in draft.candidates} if draft else set()
        if not set(command.keep_candidate_ids) <= candidates:
            raise CommandConflict("invalid_transition", "保留项必须属于审阅中的草稿。")
        db.execute("DELETE FROM review_drafts WHERE task_id=? AND kind='plan'", (task_id,))
        feedback = command.model_dump(mode="json")
        if prior:
            feedback["draft_version"] = prior.get("draft_version")
            feedback["keep_candidate_ids"] = command.keep_candidate_ids or prior.get("keep_candidate_ids", [])
            feedback["feedback"] = (prior["feedback"] + "\n" + command.feedback)[-4000:]
        at = datetime.fromtimestamp(now / 1000, UTC)
        note = TaskMessage(message_id=uuid4().hex, created_at=at, role="user", text=command.feedback)
        TaskRepository(path).add_message(task_id, note, connection=db)
        events = EventRepository(path)
        events.append(event_id=uuid4().hex, task_id=task_id, type="message.added",
                      payload={"message_id": note.message_id}, timestamp=now, connection=db)
        job_id = None
        reason = None
        if command.action == "revise_goal":
            current = _read_draft(db, task_id, "goal", GoalCardVersion)
            if not current or current.reference() != task.goal_version:
                raise CommandConflict("invalid_transition", "找不到原确认目标。")
            data = current.model_dump(exclude={"content_hash"})
            data.update(version=current.version + 1, created_at=at)
            updated = GoalCardVersion.freeze(**data)
            _write_draft(db, updated)
            events.append(event_id=uuid4().hex, task_id=task_id, type="goal.updated",
                          payload={"version": updated.reference().model_dump()}, timestamp=now, connection=db)
            status, reason = "WAITING_USER", "confirm_goal"
        else:
            budget = _snapshot(db, task_id, None)
            exhausted = budget.research_exhausted_dimension
            if exhausted:
                put(db, "budget_stop:" + task_id, {"stage": "RESEARCHING", "dimension": exhausted,
                                                  "research_feedback": feedback}, now)
                status, reason = "WAITING_USER", "budget_exhausted"
            else:
                job_id = "job-" + uuid4().hex
                payload = {"goal_version": command.goal_version.model_dump(), "research_feedback": feedback}
                db.execute("""
                    INSERT INTO jobs(job_id,task_id,operation_id,kind,payload_json,created_at,updated_at)
                    VALUES (?,?,?,'research',?,?,?)
                """, (job_id, task_id, "feedback:" + command.command_id, json.dumps(payload), now, now))
                status = "RESEARCHING"
        revision = change_status(path, db, task_id, status, now, reason=reason)
        return dict(task_id=task_id, revision=revision, status=status, waiting_reason=reason, job_id=job_id)

    return perform(path, task_id, "research_feedback", command, apply)


def next_plan(db, draft):
    latest, = db.execute("SELECT coalesce(max(version),0) FROM plan_history WHERE task_id=?",
                         (draft.task_id,)).fetchone()
    limits = task_resources(db, draft.task_id)
    # A verification-only plan must retain the previously approved repair binding.
    if draft.verification_oracle.recheck:
        limits = None
    if not limits and draft.version > latest:
        return draft
    fields = draft.model_dump(exclude={"content_hash"})
    fields["version"] = max(draft.version, latest + 1)
    if limits:
        fields["environment_spec"].update(limits.model_dump())
    return PlanDraft.freeze(**fields)
