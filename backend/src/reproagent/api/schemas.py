"""Public REST models for the task lifecycle draft."""

from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reproagent.domain.enums import RunStatus, TaskStatus, WaitingReason
from reproagent.domain.models import (
    ArtifactRef,
    BudgetLimits,
    CandidateSolution,
    Confirmation,
    EnvironmentSpec,
    ExecutionScope,
    NonEmptyStr,
    NonNegativeInt,
    OracleSpec,
    SourceEvidence,
    UtcDatetime,
    VerificationResult,
    VersionRef,
)


class TaskState(BaseModel):
    status: TaskStatus
    waiting_reason: WaitingReason | None = None

    @model_validator(mode="after")
    def check_waiting_reason(self) -> Self:
        if (self.status is TaskStatus.WAITING_USER) != (self.waiting_reason is not None):
            raise ValueError("waiting_reason is required for WAITING_USER and absent otherwise")
        return self


class TaskSummary(TaskState):
    id: NonEmptyStr
    title: NonEmptyStr
    updated_at: UtcDatetime


class TaskDetail(TaskSummary):
    created_at: UtcDatetime
    revision: NonNegativeInt
    goal_version: VersionRef | None = None
    package_version: VersionRef | None = None
    latest_run_id: NonEmptyStr | None = None


class SandboxUsage(BaseModel):
    used: NonNegativeInt
    capacity: NonNegativeInt


class DashboardSummary(BaseModel):
    waiting_confirmation: NonNegativeInt
    executing: NonNegativeInt
    queued: NonNegativeInt
    sandbox_usage: SandboxUsage


class TaskCreateRequest(BaseModel):
    prompt: NonEmptyStr | None = None


class MessageCreateRequest(BaseModel):
    text: NonEmptyStr


class TaskMessage(BaseModel):
    message_id: NonEmptyStr
    role: Literal["user", "assistant"]
    text: NonEmptyStr
    created_at: UtcDatetime


class PlanDraft(BaseModel):
    reference: VersionRef
    goal_version: VersionRef
    observed_behavior: NonEmptyStr
    expected_behavior: NonEmptyStr
    reproduction_steps: list[NonEmptyStr] = Field(min_length=1)
    environment_spec: EnvironmentSpec
    source_evidence: list[SourceEvidence]
    candidates: list[CandidateSolution] = Field(min_length=1)
    verification_oracle: OracleSpec
    execution_scope: ExecutionScope
    budget: BudgetLimits


class ConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewed: VersionRef
    expected_revision: NonNegativeInt


class PlanConfirmationRequest(ConfirmationRequest):
    selected_candidate_ids: list[NonEmptyStr] = Field(min_length=1)


class ConfirmationResponse(BaseModel):
    task: TaskDetail
    confirmation: Confirmation


class ExecutionStage(StrEnum):
    ENVIRONMENT_SETUP = "environment_setup"
    BASELINE_REPRODUCTION = "baseline_reproduction"
    SOLUTION_EXECUTION = "solution_execution"
    INDEPENDENT_VERIFICATION = "independent_verification"


class RunProgress(BaseModel):
    run_id: NonEmptyStr
    status: RunStatus
    stage: ExecutionStage | None = None


class ReportResponse(BaseModel):
    run_id: NonEmptyStr
    report: ArtifactRef
    verification: VerificationResult
    artifacts: list[ArtifactRef]
    reproduction_package: ArtifactRef | None = None


class ApiErrorDetail(BaseModel):
    code: Literal[
        "not_found", "stale_confirmation", "confirmation_conflict", "invalid_cursor", "not_implemented"
    ]
    message: NonEmptyStr


class ApiError(BaseModel):
    detail: ApiErrorDetail
