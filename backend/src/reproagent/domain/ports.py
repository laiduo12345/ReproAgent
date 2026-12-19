"""Contracts between the orchestrator and the agent, sandbox, and verification adapters."""

from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from .enums import SandboxStatus
from .execution_events import ExecutionActivity
from .research_outcome import ExecutionBlockerKind
from .models import (
    ArtifactRef,
    BaselineExperiment,
    BudgetLimits,
    BudgetUsage,
    CandidateSolution,
    EnvironmentLock,
    EnvironmentSpec,
    ExecutionScope,
    FailureAssessment,
    FrozenRepair,
    GoalCardVersion,
    GoalFact,
    IssuePackageVersion,
    OracleSpec,
    PlanDraft,
    RunManifest,
    SolutionAttempt,
    SourceEvidence,
    VerificationResult,
    VerificationStage,
)


class PortError(Exception):
    """An expected boundary failure that the orchestrator can handle explicitly."""


class RunnerError(PortError):
    """An agent runtime cannot complete the requested operation."""


class ClarificationRetriesExhausted(RunnerError):
    """The model remained unavailable after all allowed network retries."""


BudgetDimension = Literal["search_rounds", "iterations", "execution_ms", "tokens", "cost_usd_micros", "record_bytes", "requests"]


class BudgetExceeded(PortError):
    def __init__(self, dimension: BudgetDimension) -> None:
        self.dimension = dimension
        super().__init__(f"Budget exhausted: {dimension}")


class ArtifactNotFound(PortError):
    """The requested artifact or its published bytes are missing."""


class ArtifactIntegrityError(PortError):
    """The artifact bytes or frozen Oracle do not match their expected digest."""


class ArtifactFileMissing(ArtifactIntegrityError, ArtifactNotFound):
    """A missing indexed file fails integrity checks and is unavailable for download."""


class ApprovalUnavailable(PortError):
    """The bridge could not obtain a decision for an approval request."""


class ApprovalRevisionRequired(ApprovalUnavailable):
    """The current job stopped for a durable goal or plan review."""


class SandboxError(PortError):
    """A sandbox operation failed before returning a usable result."""


class WorkspaceInputError(SandboxError):
    """A correctable file or pattern error with a sanitized message."""


class SandboxTimeout(SandboxError):
    """The command exceeded its deadline and was stopped."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunnerEvent:
    type: str
    message: str
    artifacts: tuple[ArtifactRef, ...] = ()
    activity: ExecutionActivity | None = None

    @classmethod
    def progress(cls, kind: str, message: str, **facts) -> "RunnerEvent":
        return cls(type=kind, message=message, activity=ExecutionActivity(kind=kind, **facts))


@dataclass(frozen=True, slots=True, kw_only=True)
class RunContext:
    task_id: str
    run_id: str
    emit_event: Callable[[RunnerEvent], Awaitable[None]]
    on_delta: Callable[[str, str], None] | None = None
    tool_call_allowed: Callable[[], bool] | None = None
    job_id: str | None = None
    revision: int | None = None
    approved_budget: BudgetLimits | None = None
    research_feedback: str | None = None
    reference_inputs: tuple[ArtifactRef, ...] = ()
    confirmed_goal: GoalCardVersion | None = None
    previous_plan: PlanDraft | None = None
    keep_candidate_ids: tuple[str, ...] = ()
    remaining_searches: int | None = None
    remaining_iterations: Callable[[], int] | None = None
    charge_iteration: Callable[[str, int], Awaitable[None]] | None = None
    baseline_failure: FailureAssessment | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationMessage:
    message_id: str
    role: Literal["user", "assistant"]
    text: str
    attachments: tuple[ArtifactRef, ...] = ()
    imported: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class FactUpdate:
    field_path: str
    fact: GoalFact


@dataclass(frozen=True, slots=True, kw_only=True)
class ClarificationResult:
    fact_updates: tuple[FactUpdate, ...] = ()
    questions: tuple[str, ...] = ()
    # True only when the latest user message explicitly confirms the goal without changes.
    confirms_goal: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ResearchResult:
    evidence: tuple[SourceEvidence, ...]
    candidates: tuple[CandidateSolution, ...]
    environment_spec: EnvironmentSpec | None = None
    reproduction_steps: tuple[str, ...] = ()
    proposed_scope: ExecutionScope | None = None
    oracle_draft: OracleSpec | None = None
    questions: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    analysis_only: bool = False
    supplemented: bool = False
    no_solution: bool = False
    budget_exhausted: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionBlocker:
    attempt_id: str | None
    diagnostics: tuple[dict, ...] = ()
    repairs: tuple[FrozenRepair, ...] = ()
    verified_candidate_ids: tuple[str, ...] = ()
    description: str
    artifacts: tuple[ArtifactRef, ...] = ()
    source_run_id: str | None = None
    kind: ExecutionBlockerKind = "candidate_blocked"


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionOutcome:
    attempt: SolutionAttempt
    blocker: ExecutionBlocker | None = None


class ResearchRunner(Protocol):
    """Returns facts and drafts and publishes progress through RunContext."""

    async def clarify(
        self,
        context: RunContext,
        messages: tuple[ConversationMessage, ...],
        *,
        goal: GoalCardVersion | None = None,
    ) -> ClarificationResult: ...

    async def research(self, context: RunContext, goal: GoalCardVersion) -> ResearchResult: ...

    async def research_blocker(
        self, context: RunContext, package: IssuePackageVersion, blocker: ExecutionBlocker
    ) -> ResearchResult: ...


class ExecutionRunner(Protocol):
    """Runs one approved candidate in the attempt's assigned workspace."""

    async def prepare_environment(
        self, context: RunContext, package: IssuePackageVersion, *, missing: str | None = None,
    ) -> None: ...

    async def run_attempt(
        self, context: RunContext, package: IssuePackageVersion, attempt: SolutionAttempt
    ) -> ExecutionOutcome: ...


class BudgetLedger(Protocol):
    async def reserve(
        self, *, task_id: str, run_id: str | None, operation_id: str, estimate: BudgetUsage
    ) -> str:
        """Return a reservation ID, reusing it for retries of the same operation."""
        ...

    async def settle(
        self, reservation_id: str, usage: BudgetUsage, *, estimate_basis: str | None = None
    ) -> None:
        """Record usage once per reservation, with a basis for any estimated usage."""
        ...


class ArtifactStore(Protocol):
    async def publish(self, data: AsyncIterable[bytes], *, media_type: str) -> ArtifactRef:
        """Return the digest and ID after the artifact is durably published."""
        ...

    async def stat(self, artifact_id: str) -> ArtifactRef: ...

    async def verify_integrity(self, artifact_id: str) -> ArtifactRef:
        """Match the published bytes to their reference or raise ArtifactIntegrityError."""
        ...

    def iter_bytes(self, artifact_id: str) -> AsyncIterator[bytes]: ...

    async def read_slice(
        self, artifact_id: str, *, start: int, stop: int, unit: Literal["byte", "line"]
    ) -> bytes:
        """Read a zero-based, end-exclusive byte or line range as raw bytes."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalRequest:
    request_id: str
    description: str
    artifacts: tuple[ArtifactRef, ...] = ()
    requested_scope: ExecutionScope | None = None
    requested_budget: BudgetLimits | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalDecision:
    approved: bool
    detail: str | None = None


class ApprovalBridge(Protocol):
    async def request_approval(
        self, context: RunContext, request: ApprovalRequest
    ) -> ApprovalDecision:
        """Wait for a live decision or stop the current job for formal review."""
        ...

    async def claim_operation(self, context: RunContext, request: ApprovalRequest) -> None:
        """Consume an allowed decision under the current job lease before dispatch."""
        ...

    async def record_result(self, context: RunContext, request_id: str, digest: str) -> None:
        """Record the outcome without authorizing any further dispatch."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandOutput:
    stream: Literal["stdout", "stderr"]
    data: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandResult:
    exit_code: int
    elapsed_ms: int
    stdout: bytes
    stderr: bytes
    truncated: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class SandboxUsage:
    cpu_millicores: int
    memory_bytes: int


@dataclass
class DownloadUsage:
    requests: int = 0
    size: int = 0
    seconds: float = 0
    exhausted: str | None = None


class SandboxProvider(Protocol):
    """Tool methods are called through ToolGateway and PolicyGuard."""

    baseline_lock: EnvironmentLock | None
    preparation_error: SandboxError | None

    async def open_experiment(
        self, spec: EnvironmentSpec, scope: ExecutionScope, archive: bytes, *, ttl_ms: int,
    ) -> str: ...

    async def reset_experiment(self, sid: str) -> str: ...

    async def freeze_experiment(self, sid: str) -> tuple[bytes, EnvironmentLock]: ...

    def snapshot_lock(self, snapshot_id: str) -> EnvironmentLock | None: ...

    def snapshot_changes(self, original: str, candidate: str) -> list[str]: ...

    async def save_repair(
        self, package: IssuePackageVersion, attempt: SolutionAttempt, failure: FailureAssessment,
    ) -> FrozenRepair: ...

    async def prepare_recheck(self, package: IssuePackageVersion) -> None: ...

    async def restore_repair(self, package: IssuePackageVersion, repair: FrozenRepair) -> tuple[str, str]: ...

    def configure_variable(self, sid: str, name: str, value: str | None) -> None: ...

    def download_usage(self) -> DownloadUsage | None: ...

    async def exec_cmd(
        self,
        sandbox_id: str,
        argv: tuple[str, ...],
        *,
        timeout_ms: int,
        cwd: str = ".",
        repair: bool = False,
        on_output: Callable[[CommandOutput], Awaitable[None]] | None = None,
    ) -> CommandResult:
        """Stream output to the callback and return bounded previews and the exit code."""
        ...

    async def read_file(self, sandbox_id: str, path: str, *, start: int, stop: int) -> bytes:
        """Read a zero-based, end-exclusive byte range."""
        ...

    async def write_file(self, sandbox_id: str, path: str, content: bytes) -> None: ...

    async def apply_patch(self, sandbox_id: str, patch: bytes) -> None: ...

    async def list_files(self, sandbox_id: str, path: str = ".") -> tuple[str, ...]: ...

    async def grep_files(
        self, sandbox_id: str, pattern: str, path: str, *, protected: tuple[str, ...],
    ) -> list[dict]: ...

    async def export_diff(self, sandbox_id: str) -> bytes:
        """In repair mode, validate actual changed paths and keep the checked archive for snapshot()."""
        ...

    # Lifecycle operations belong to the worker, verifier, and supervisor.
    async def create(
        self, environment: EnvironmentSpec, scope: ExecutionScope, *, ttl_ms: int
    ) -> str: ...

    def image_digest(self, sandbox_id: str) -> str | None:
        """Return the resolved image ID before destruction, or None for image-free adapters."""
        ...

    async def disable_network(self, sandbox_id: str) -> None:
        """End the preparation phase before execution or verification."""
        ...

    async def status(self, sandbox_id: str) -> SandboxStatus: ...

    async def snapshot(self, sandbox_id: str) -> str: ...

    async def clone(
        self, snapshot_id: str, scope: ExecutionScope, *, ttl_ms: int, repair: bool = False,
    ) -> str: ...

    async def prepare_repair(
        self, sandbox_id: str, scope: ExecutionScope, protected: tuple[str, ...],
    ) -> None:
        """Require a network-free repair clone with no Oracle and enforce command write isolation."""
        ...

    async def mount_readonly(self, sandbox_id: str, path: str, artifact: ArtifactRef) -> None: ...

    async def sample_resources(self, sandbox_id: str) -> SandboxUsage: ...

    async def stop(self, sandbox_id: str) -> None:
        """Stop a running sandbox. An already stopped or removed sandbox is success."""
        ...

    async def destroy(self, sandbox_id: str) -> None:
        """Release sandbox resources. An already removed sandbox is success."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class BaselineOutcome:
    experiment: BaselineExperiment
    environment_setup: VerificationStage
    baseline_reproduction: VerificationStage
    terminal_result: VerificationResult | None = None
    image_digest: str | None = None
    assessment: FailureAssessment | None = None
    missing_module: str | None = None


class VerificationRunner(Protocol):
    async def run_baseline(self, context: RunContext, package: IssuePackageVersion) -> BaselineOutcome:
        """Return a terminal result when the baseline cannot enter the repair stage."""
        ...

    async def verify_attempt(
        self,
        context: RunContext,
        package: IssuePackageVersion,
        baseline: BaselineOutcome,
        attempt: SolutionAttempt,
    ) -> VerificationResult: ...


class ReportBuilder(Protocol):
    async def build_report(
        self,
        context: RunContext,
        package: IssuePackageVersion,
        baseline: BaselineOutcome,
        attempts: tuple[SolutionAttempt, ...],
        results: tuple[VerificationResult, ...],
    ) -> ArtifactRef:
        """Return the published structured report by artifact reference."""
        ...


class ReproductionPackager(Protocol):
    async def build_package(self, manifest: RunManifest, report: ArtifactRef) -> ArtifactRef:
        """Publish a self-contained replay archive with a sanitized manifest."""
        ...
