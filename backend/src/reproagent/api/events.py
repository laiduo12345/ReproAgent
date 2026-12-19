"""Event models shared by the history endpoint and SSE data frames."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, Field, RootModel

from reproagent.domain.enums import ExecutionStage, RunStatus
from reproagent.domain.execution_events import ExecutionActivity
from reproagent.domain.models import (
    ArtifactRef,
    NonEmptyStr,
    NonNegativeInt,
    PositiveInt,
    UtcDatetime,
    VersionRef,
)
from reproagent.domain.research_events import ResearchAuditTool, research_progress
from reproagent.infrastructure.storage.events import StoredEvent
from reproagent.domain.research_outcome import ResearchStatus

from .schemas import TaskState


class _Envelope(BaseModel):
    event_id: NonEmptyStr
    seq: PositiveInt
    task_id: NonEmptyStr
    run_id: NonEmptyStr | None = None
    timestamp: UtcDatetime


class _RunEnvelope(_Envelope):
    run_id: NonEmptyStr


class TaskStatusPayload(TaskState):
    revision: NonNegativeInt


class MessagePayload(BaseModel):
    message_id: NonEmptyStr


class VersionPayload(BaseModel):
    version: VersionRef


class ExecutionStagePayload(BaseModel):
    stage: ExecutionStage
    status: RunStatus


class LogPayload(BaseModel):
    message: NonEmptyStr
    channel: Literal["stdout", "stderr", "system"] | None = None
    activity: ExecutionActivity | None = None


class ReportReadyPayload(BaseModel):
    report: ArtifactRef


class TaskStatusChanged(_Envelope):
    type: Literal["task.status_changed"]
    payload: TaskStatusPayload


class MessageAdded(_Envelope):
    type: Literal["message.added"]
    payload: MessagePayload


class GoalUpdated(_Envelope):
    type: Literal["goal.updated"]
    payload: VersionPayload


class PlanUpdated(_Envelope):
    type: Literal["plan.updated"]
    payload: VersionPayload


class ResearchOutcomePayload(BaseModel):
    job_id: NonEmptyStr
    status: ResearchStatus


class ResearchOutcomePublished(_Envelope):
    run_id: None = None
    type: Literal["research.outcome"]
    payload: ResearchOutcomePayload


class ExecutionStageChanged(_RunEnvelope):
    type: Literal["execution.stage_changed"]
    payload: ExecutionStagePayload


class LogEvent(_RunEnvelope):
    type: Literal["log"]
    payload: LogPayload


class ResearchProgressPayload(BaseModel):
    job_id: NonEmptyStr | None
    stage: Literal["research"]
    kind: Literal["tool", "source", "degraded", "empty", "lookup_failed", "round", "feedback_summary"]
    summary: NonEmptyStr
    tool: ResearchAuditTool | None = None
    outcome: Literal["completed", "denied", "failed"] | None = None


class ResearchProgress(_Envelope):
    run_id: None = None
    type: Literal["research.progress"]
    payload: ResearchProgressPayload


class ReportReady(_RunEnvelope):
    type: Literal["report.ready"]
    payload: ReportReadyPayload


class ModelChangedPayload(BaseModel):
    role: Literal["research", "execution"]
    revision: int


class ModelChanged(_Envelope):
    run_id: None = None
    type: Literal["model.changed"]
    payload: ModelChangedPayload


class TaskEvent(
    RootModel[
        Annotated[
            TaskStatusChanged
            | ModelChanged
            | MessageAdded
            | GoalUpdated
            | PlanUpdated
            | ResearchOutcomePublished
            | ExecutionStageChanged
            | LogEvent
            | ResearchProgress
            | ReportReady,
            Field(discriminator="type"),
        ]
    ]
):
    """An event whose type determines the payload schema."""

    @classmethod
    def from_stored(cls, event: StoredEvent) -> "TaskEvent":
        kind, payload = event.type, event.payload
        # Older workers stored research tool audits as system logs before a run existed.
        if kind == "log" and event.run_id is None and payload.get("channel") == "system":
            message = payload.get("message")
            if isinstance(message, str):
                audit = research_progress("tool_audit", message, None)
                if audit is not None:
                    kind, payload = "research.progress", audit
        return cls.model_validate({
            "event_id": event.event_id, "seq": event.seq, "task_id": event.task_id, "run_id": event.run_id,
            "timestamp": datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=event.timestamp),
            "type": kind, "payload": payload,
        })


class EventPage(BaseModel):
    items: list[TaskEvent]
    next_cursor: NonEmptyStr | None
