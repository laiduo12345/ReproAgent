"""Deterministic M1 task transitions and the two confirmation guards."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from .enums import TaskStatus, WaitingReason
from .reproduction import offline_trigger_problem
from .models import Confirmation, GoalCardVersion, GoalFact, IssuePackageVersion, PlanDraft, Task, VersionRef


class TransitionError(Exception):
    """Expected failures shared by the API, orchestrator and worker."""


class NotFound(TransitionError):
    code = "not_found"


class StaleConfirmation(TransitionError):
    code = "stale_confirmation"


class ConfirmationConflict(TransitionError):
    code = "confirmation_conflict"


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfirmGoal:
    reviewed: VersionRef
    confirmation_id: str
    channel: Literal["button", "conversation"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfirmPlan:
    reviewed: VersionRef
    selected_candidate_ids: tuple[str, ...]
    confirmation_id: str
    source_run_id: str | None = None


class FinishTask(StrEnum):
    COMPLETE = "complete"
    FAIL = "fail"
    EXECUTION_FOLLOWUP = "execution_followup"
    RESEARCH_FOLLOWUP = "research_followup"
    RESEARCH_BUDGET = "research_budget"


type ReviewDraft = GoalCardVersion | PlanDraft
type TaskChange = ReviewDraft | ConfirmGoal | ConfirmPlan | FinishTask


@dataclass(frozen=True, slots=True)
class ApprovedVersion:
    snapshot: GoalCardVersion | IssuePackageVersion
    confirmation: Confirmation


@dataclass(frozen=True, slots=True)
class Transition:
    task: Task
    draft: ReviewDraft | None = None
    approved: ApprovedVersion | None = None


_GOAL_REVIEW = (TaskStatus.WAITING_USER, WaitingReason.CONFIRM_GOAL)
_PLAN_REVIEW = (TaskStatus.WAITING_USER, WaitingReason.CONFIRM_PACKAGE)
_TRANSITIONS = {
    ((TaskStatus.CREATED, None), GoalCardVersion): _GOAL_REVIEW,
    (_GOAL_REVIEW, GoalCardVersion): _GOAL_REVIEW,
    (_GOAL_REVIEW, ConfirmGoal): (TaskStatus.RESEARCHING, None),
    ((TaskStatus.RESEARCHING, None), PlanDraft): _PLAN_REVIEW,
    (_PLAN_REVIEW, PlanDraft): _PLAN_REVIEW,
    (_PLAN_REVIEW, ConfirmPlan): (TaskStatus.EXECUTING, None),
}
_M1_ACTIVE_STATUSES = {
    TaskStatus.CREATED, TaskStatus.RESEARCHING, TaskStatus.EXECUTING,
}


def transition(
    task: Task, change: TaskChange, *, at: datetime, current_draft: ReviewDraft | None = None
) -> Transition:
    """Return the next task and its writes. Confirmation uses the stored draft."""

    if isinstance(change, FinishTask):
        return _finish(task, change, at)

    state = (task.status, task.waiting_reason)
    next_state = _TRANSITIONS.get((state, type(change)))
    if next_state is None:
        raise ConfirmationConflict(f"{type(change).__name__} is invalid in {state}.")

    status, waiting_reason = next_state
    if isinstance(change, GoalCardVersion) and missing_goal_fields(change):
        status, waiting_reason = TaskStatus.CREATED, None
    next_task = task.model_copy(update={
        "status": status, "waiting_reason": waiting_reason,
        "revision": task.revision + 1, "updated_at": at,
    })
    if isinstance(change, (GoalCardVersion, PlanDraft)):
        _check_new_draft(task, change, current_draft)
        return Transition(next_task, draft=change)

    approved = _approve(task, change, current_draft, at)
    field = "goal_version" if isinstance(change, ConfirmGoal) else "package_version"
    return Transition(
        next_task.model_copy(update={field: approved.snapshot.reference()}),
        approved=approved,
    )


def _finish(task: Task, change: FinishTask, at: datetime) -> Transition:
    waiting_reason = None
    if change is FinishTask.EXECUTION_FOLLOWUP and task.status is TaskStatus.EXECUTING:
        status = TaskStatus.RESEARCHING
    elif change is FinishTask.COMPLETE and task.status is TaskStatus.EXECUTING:
        status = TaskStatus.COMPLETED
    elif change is FinishTask.FAIL and (
        task.status in _M1_ACTIVE_STATUSES or (task.status, task.waiting_reason) in {_GOAL_REVIEW, _PLAN_REVIEW}
    ):
        status = TaskStatus.FAILED
    elif task.status is TaskStatus.RESEARCHING and change in (FinishTask.RESEARCH_FOLLOWUP, FinishTask.RESEARCH_BUDGET):
        status = TaskStatus.WAITING_USER
        waiting_reason = (
            WaitingReason.BUDGET_EXHAUSTED if change is FinishTask.RESEARCH_BUDGET else WaitingReason.RESEARCH_FOLLOWUP
        )
    else:
        raise ConfirmationConflict(f"Cannot {change} a task in {task.status}.")

    return Transition(task.model_copy(update={
        "status": status, "waiting_reason": waiting_reason,
        "revision": task.revision + 1, "updated_at": at,
    }))


def _check_new_draft(task: Task, draft: ReviewDraft, previous: ReviewDraft | None) -> None:
    if draft.task_id != task.task_id or not draft.has_valid_digest():
        raise ConfirmationConflict("The draft does not belong to this task or has an invalid digest.")
    if isinstance(draft, PlanDraft):
        _check_plan_goal(task, draft)
    if previous is not None and (
        draft.reference().object_id != previous.reference().object_id or draft.version <= previous.version
    ):
        raise ConfirmationConflict("A replacement draft must advance the current object's version.")


def _check_plan_goal(task: Task, draft: PlanDraft) -> None:
    if draft.goal_version != task.goal_version:
        raise StaleConfirmation("The plan refers to a different confirmed goal.")


def missing_goal_fields(
    goal: GoalCardVersion | None, updates: dict[str, GoalFact] | None = None,
) -> tuple[str, ...]:
    """Check the same review prerequisites for staged facts and persisted drafts."""
    values = updates or {}
    return tuple(
        name for name in ("observed_behavior", "expected_behavior")
        if not (fact := values.get(name, getattr(goal, name, None))) or not fact.value
    )


def _approve(
    task: Task, change: ConfirmGoal | ConfirmPlan, draft: ReviewDraft | None, at: datetime
) -> ApprovedVersion:
    if draft is None:
        raise NotFound("The current review draft does not exist.")
    if draft.task_id != task.task_id or draft.reference() != change.reviewed or not draft.has_valid_digest():
        raise StaleConfirmation("The reviewed version is no longer current.")

    if isinstance(change, ConfirmGoal) and isinstance(draft, GoalCardVersion):
        if missing_goal_fields(draft):
            raise ConfirmationConflict("The goal needs both observed and expected behavior.")
        snapshot = draft
        target_kind = "goal"
        channel = change.channel
    elif isinstance(change, ConfirmPlan) and isinstance(draft, PlanDraft):
        _check_plan_goal(task, draft)
        if draft.execution_scope.experiment and (problem := offline_trigger_problem(draft.reproduction_steps)):
            raise ConfirmationConflict(problem["message"] + "请在研究对话中要求修改方案后再确认。")
        selected = set(change.selected_candidate_ids)
        if (
            not selected or len(selected) != len(change.selected_candidate_ids)
            or not selected <= {candidate.candidate_id for candidate in draft.candidates}
        ):
            raise ConfirmationConflict("Select one or more unique candidates from the reviewed plan.")
        snapshot = draft.freeze_package(
            selected_candidate_ids=change.selected_candidate_ids,
            oracle_id=f"oracle-{draft.content_hash}",
            created_at=at,
        )
        target_kind = "package"
        channel = "automatic" if change.source_run_id else "button"
    else:
        raise ConfirmationConflict("The draft type does not match the confirmation gate.")

    return ApprovedVersion(snapshot, Confirmation(
        confirmation_id=change.confirmation_id, task_id=task.task_id, target_kind=target_kind,
        target=snapshot.reference(), confirmed_at=at, channel=channel,
    ))
