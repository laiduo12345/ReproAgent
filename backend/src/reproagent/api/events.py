"""Event models shared by the history endpoint and SSE data frames."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, Field, RootModel

from reproagent.domain.enums import ExecutionStage, RunStatus
from reproagent.domain.models import (
    ArtifactRef,
    NonEmptyStr,
    NonNegativeInt,
    PositiveInt,
    UtcDatetime,
    VersionRef,
)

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


class ReportReady(_RunEnvelope):
    type: Literal["report.ready"]
    payload: ReportReadyPayload


class TaskEvent(
    RootModel[
        Annotated[
            TaskStatusChanged
            | MessageAdded
            | GoalUpdated
            | PlanUpdated
            | ResearchOutcomePublished
            | ExecutionStageChanged
            | LogEvent
            | ReportReady,
            Field(discriminator="type"),
        ]
    ]
):
    """An event whose type determines the payload schema."""

    @classmethod
    def from_stored(cls, event: StoredEvent) -> "TaskEvent":
        return cls.model_validate({
            "event_id": event.event_id, "seq": event.seq, "task_id": event.task_id, "run_id": event.run_id,
            "timestamp": datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=event.timestamp),
            "type": event.type, "payload": event.payload,
        })


class EventPage(BaseModel):
    items: list[TaskEvent]
    next_cursor: NonEmptyStr | None
