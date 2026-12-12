"""Public result of a single research job, independent of the executable draft."""

from typing import Literal

from pydantic import BaseModel

from .models import NonEmptyStr, SourceEvidence, UtcDatetime

type ResearchStatus = Literal["reviewable", "not_found", "needs_input", "budget_exhausted", "failed"]


class ResearchOutcome(BaseModel, frozen=True, str_strip_whitespace=True, hide_input_in_errors=True):
    job_id: NonEmptyStr
    status: ResearchStatus
    created_at: UtcDatetime
    sources: tuple[SourceEvidence, ...] = ()
    questions: tuple[NonEmptyStr, ...] = ()
    warnings: tuple[NonEmptyStr, ...] = ()
    retry_reason: Literal["additional_context", "budget_authorization", "technical_error"] | None = None
