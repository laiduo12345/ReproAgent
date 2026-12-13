"""Stable values shared by the domain, storage, and API adapters."""

from enum import StrEnum


class TaskStatus(StrEnum):
    CREATED = "CREATED"
    WAITING_USER = "WAITING_USER"
    RESEARCHING = "RESEARCHING"
    EXECUTING = "EXECUTING"
    PAUSED = "PAUSED"
    CANCELLING = "CANCELLING"
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class WaitingReason(StrEnum):
    CONFIRM_GOAL = "confirm_goal"
    CONFIRM_PACKAGE = "confirm_package"
    BUDGET_EXHAUSTED = "budget_exhausted"
    PLAN_CHANGE = "plan_change"
    RECOVERY_UNCERTAIN = "recovery_uncertain"
    RESEARCH_FOLLOWUP = "research_followup"


class RunStatus(StrEnum):
    QUEUED = "QUEUED"
    PROVISIONING = "PROVISIONING"
    RUNNING = "RUNNING"
    FINISHED = "FINISHED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ExecutionStage(StrEnum):
    ENVIRONMENT_SETUP = "environment_setup"
    BASELINE_REPRODUCTION = "baseline_reproduction"
    SOLUTION_EXECUTION = "solution_execution"
    INDEPENDENT_VERIFICATION = "independent_verification"


class SandboxStatus(StrEnum):
    CREATING = "CREATING"
    READY = "READY"
    ACTIVE = "ACTIVE"
    STOPPED = "STOPPED"
    EXPIRED = "EXPIRED"
    DESTROYED = "DESTROYED"


class VerificationVerdict(StrEnum):
    VERIFIED_CONDITIONAL = "VERIFIED_CONDITIONAL"
    REPRODUCED_UNRESOLVED = "REPRODUCED_UNRESOLVED"
    NOT_REPRODUCED = "NOT_REPRODUCED"
    INCONCLUSIVE = "INCONCLUSIVE"
    ENVIRONMENT_UNSUPPORTED = "ENVIRONMENT_UNSUPPORTED"


class VerificationStageStatus(StrEnum):
    NOT_RUN = "NOT_RUN"
    PASSED = "PASSED"
    FAILED = "FAILED"
    INCONCLUSIVE = "INCONCLUSIVE"


class FactLevel(StrEnum):
    CONFIRMED = "confirmed"
    INFERRED = "inferred"
    UNKNOWN = "unknown"


class ResearchMode(StrEnum):
    SPECIFIED = "specified"
    AUTO_DISCOVER = "auto_discover"
