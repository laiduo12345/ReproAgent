"""Public REST models for the task lifecycle."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from reproagent.application.task_control import Controls
from reproagent.application.run_actions import CloneOrigin
from reproagent.infrastructure.agent.settings import CredentialCode
from reproagent.domain.enums import ExecutionStage, ResearchMode, RunStatus, TaskStatus, WaitingReason
from reproagent.domain.research_outcome import ResearchStatus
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
    TaskMessage,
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
    research_status: ResearchStatus | None = None


class TaskDetail(TaskSummary):
    research_chat: bool | None = None
    initial_message: TaskMessage | None = None
    clarification_id: NonEmptyStr | None = None
    created_at: UtcDatetime
    revision: NonNegativeInt
    goal_version: VersionRef | None = None
    package_version: VersionRef | None = None
    latest_run_id: NonEmptyStr | None = None
    controls: Controls | None = None
    origin: CloneOrigin | None = None


class SandboxUsage(BaseModel):
    used: NonNegativeInt
    capacity: NonNegativeInt


class DashboardSummary(BaseModel):
    waiting_confirmation: NonNegativeInt
    executing: NonNegativeInt
    queued: NonNegativeInt
    sandbox_usage: SandboxUsage


UserText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50_000)]


class TaskCreateRequest(BaseModel):
    expected_model_fingerprints: dict[Literal["research", "execution"], NonEmptyStr] | None = None
    model_selection: dict[Literal["research", "execution"], NonEmptyStr] | None = None
    prompt: UserText | None = None


class OfflineConsent(BaseModel):
    state: Literal["offline"]


class OutboundGrant(BaseModel):
    state: Literal["active", "mismatch", "exhausted"]
    scope: NonEmptyStr
    notice: NonEmptyStr
    at: UtcDatetime
    used: NonNegativeInt
    limit: NonNegativeInt


class ConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewed: VersionRef
    expected_revision: NonNegativeInt


class MessageCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: UserText
    attachment_ids: list[NonEmptyStr] | None = Field(None, max_length=126)
    reviewed_goal: ConfirmationRequest | None = None


class EnvironmentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: UserText
    value: UserText | None


class GoalUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: NonNegativeInt
    goal: UserText | None = None
    observed_behavior: UserText | None = None
    expected_behavior: UserText | None = None
    environment: list[EnvironmentUpdate] | None = None
    reproduction_steps: list[UserText | None] | None = None
    constraints: list[UserText | None] | None = None
    acceptance_criteria: list[UserText | None] | None = Field(default=None, min_length=1)
    research_mode: ResearchMode | None = None
    specified_solution: UserText | None = None
    budget: BudgetLimits | None = None

    @model_validator(mode="after")
    def require_goal_change(self) -> Self:
        if not any(getattr(self, key) is not None for key in self.model_fields_set - {"expected_revision"}):
            raise ValueError("at least one goal field must be supplied")
        if (self.research_mode is ResearchMode.SPECIFIED) != (self.specified_solution is not None):
            raise ValueError("submit specified mode and its core method together")
        if self.environment and len({entry.name for entry in self.environment}) != len(self.environment):
            raise ValueError("environment names must be unique")
        return self


class UrlImportRequest(BaseModel):
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_048)]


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



class PlanConfirmationRequest(ConfirmationRequest):
    selected_candidate_ids: list[NonEmptyStr] = Field(min_length=1)


class ConfirmationResponse(BaseModel):
    task: TaskDetail
    confirmation: Confirmation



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
        "model_revision_conflict", "invalid_model_settings", CredentialCode,
        "idempotency_conflict", "stale_revision", "invalid_transition",
        "approval_resolved", "approval_expired",
        "outbound_consent_required", "outbound_denied", "sandbox_conflict",
        "not_found", "stale_confirmation", "confirmation_conflict", "invalid_cursor",
        "attachment_too_large", "invalid_workspace_input", "unsupported_url", "import_failed", "adapter_unavailable",
        "budget_revision_conflict", "service_unauthorized", "origin_denied", "local_only", "https_required",
    ]
    message: NonEmptyStr
    scope: str | None = None


class ApiError(BaseModel):
    detail: ApiErrorDetail
