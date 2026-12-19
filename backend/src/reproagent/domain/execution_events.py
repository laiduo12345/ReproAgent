"""Public, replayable execution facts. Tool arguments and output stay in the sandbox or artifacts."""
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .enums import ExecutionStage, VerificationVerdict
from .models import NonEmptyStr, NonNegativeInt, PositiveInt


class ExecutionActivity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: NonEmptyStr = Field(default_factory=lambda: uuid4().hex)
    kind: NonEmptyStr
    status: Literal["started", "completed", "warning", "denied", "failed", "skipped", "info"]
    # The worker binds operations to one visit to a stage, or to one candidate attempt.
    group_id: NonEmptyStr | None = None
    stage: ExecutionStage | Literal["report"] | None = None
    attempt_id: NonEmptyStr | None = None
    candidate_id: NonEmptyStr | None = None
    candidate_title: str | None = None
    candidate_index: PositiveInt | None = None
    candidate_count: PositiveInt | None = None
    recheck: bool | None = None
    exit_code: int | None = None
    elapsed_ms: NonNegativeInt | None = None
    log_artifact_id: NonEmptyStr | None = None
    passed: NonNegativeInt | None = None
    total: NonNegativeInt | None = None
    verdict: VerificationVerdict | None = None
