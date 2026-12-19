"""Immutable task snapshots and the versioned data exchanged between adapters."""

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .enums import (
    FactLevel,
    ResearchMode,
    RunStatus,
    TaskStatus,
    VerificationStageStatus,
    VerificationVerdict,
    WaitingReason,
)

NonEmptyStr = Annotated[str, Field(min_length=1)]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
Sha256 = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]+$")]


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_utc)]


def _relative_path(path: str) -> str:
    if any(part in {"", ".", ".."} for part in path.split("/")) or any(
        char in path for char in ("\\", ":", "\0")
    ):
        raise ValueError("expected a relative path with normalized POSIX separators")
    return path


def _workspace_path(path: str) -> str:
    return path if path == "." else _relative_path(path)


RelativePath = Annotated[str, AfterValidator(_relative_path)]
WorkspacePath = Annotated[str, AfterValidator(_workspace_path)]


def _json_value(value: object) -> Any:
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("Canonical JSON object keys must be strings")
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise TypeError(f"Unsupported Canonical JSON value: {type(value).__name__}")


def canonical_json_bytes(value: object) -> bytes:
    """Encode Python JSON values as sorted, compact UTF-8 without NaN or Infinity."""
    return json.dumps(
        _json_value(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def canonical_json_sha256(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", revalidate_instances="always")


class ContextPolicy(_FrozenModel):
    context_window_tokens: int = Field(default=128_000, ge=1024, le=10_000_000)
    effective_context_window_percent: int = Field(default=95, ge=50, le=100)
    micro_compact_trigger_percent: int = Field(default=72, ge=10, le=99)
    auto_compact_trigger_percent: int = Field(default=88, ge=11, le=100)
    model_auto_compact_token_limit: int | None = Field(default=None, ge=256)
    retain_reasoning_content: bool = False

    @model_validator(mode="after")
    def check_thresholds(self) -> Self:
        if self.micro_compact_trigger_percent >= self.auto_compact_trigger_percent:
            raise ValueError("Micro-compaction must precede summary compaction")
        return self


_FREEZE = object()


class _HashedModel(_FrozenModel):
    schema_version: Literal[1] = 1
    _digest_field: ClassVar[str]
    _digest_exclude: ClassVar[frozenset[str]] = frozenset()

    @classmethod
    def freeze(cls, **content: Any) -> Self:
        """Build a new snapshot, computing its digest from validated fields."""
        if cls._digest_field in content:
            raise TypeError(f"freeze computes {cls._digest_field}")
        return cls.model_validate(
            {**content, cls._digest_field: "0" * 64}, context=(_FREEZE, cls)
        )

    def _calculate_digest(self) -> str:
        payload = self.model_dump(mode="json", exclude=self._digest_exclude | {self._digest_field})
        return canonical_json_sha256(payload)

    def has_valid_digest(self) -> bool:
        return getattr(self, self._digest_field) == self._calculate_digest()

    @model_validator(mode="after")
    def _validate_digest(self, info: ValidationInfo) -> Self:
        digest = self._calculate_digest()
        if info.context == (_FREEZE, type(self)):
            object.__setattr__(self, self._digest_field, digest)
        elif getattr(self, self._digest_field) != digest:
            raise ValueError(f"{self._digest_field} does not match the snapshot contents")
        return self


class ArtifactRef(_FrozenModel):
    artifact_id: NonEmptyStr
    sha256: Sha256
    size_bytes: NonNegativeInt


class MessageAttachment(ArtifactRef):
    filename: NonEmptyStr | None = None


class ImportedSource(_FrozenModel):
    url: NonEmptyStr
    platform: Literal["github", "stackoverflow", "web"]
    kind: Literal["issue", "comment", "question", "answer", "pull_request", "discussion", "page"]
    title: NonEmptyStr | None = None
    author: NonEmptyStr | None = None


class TaskMessage(_FrozenModel):
    message_id: NonEmptyStr
    role: Literal["user", "assistant"]
    text: NonEmptyStr
    created_at: UtcDatetime
    attachments: tuple[MessageAttachment, ...] = ()
    source: ImportedSource | None = None
    generation_status: Literal["stopped", "failed"] | None = None
    retry_of: str | None = None
    generation_steps: tuple[str, ...] | None = None

    @field_validator("created_at")
    @classmethod
    def to_milliseconds(cls, value: datetime) -> datetime:
        return value.replace(microsecond=value.microsecond // 1000 * 1000)


class VersionRef(_FrozenModel):
    object_id: NonEmptyStr
    version: PositiveInt
    content_hash: Sha256


DEFAULT_RECORD_BYTES = 1024**3


class BudgetLimits(_FrozenModel):
    # Old, hash-bound goal and plan snapshots must serialize byte-for-byte unchanged.
    max_record_bytes: PositiveInt | None = Field(default=None, exclude_if=lambda value: value is None)

    def resolved(self):
        if self.max_record_bytes is None:
            return self.model_copy(update={"max_record_bytes": DEFAULT_RECORD_BYTES})
        return self

    max_search_rounds: NonNegativeInt
    max_iterations: NonNegativeInt
    max_execution_ms: PositiveInt
    sandbox_ttl_ms: PositiveInt
    max_tokens: NonNegativeInt
    max_cost_usd_micros: NonNegativeInt | None = None

    @property
    def research_round_limit(self) -> int:
        """Static ceiling before applying the task's remaining allowance."""
        if not self.max_iterations or not self.max_tokens or self.max_cost_usd_micros == 0:
            return 0
        return self.max_search_rounds


class BudgetUsage(_FrozenModel):
    record_bytes: NonNegativeInt = 0
    search_rounds: NonNegativeInt = 0
    iterations: NonNegativeInt = 0
    execution_ms: NonNegativeInt = 0
    tokens: NonNegativeInt = 0
    cost_usd_micros: NonNegativeInt = 0


class ExperimentPolicy(_FrozenModel):
    # v2 grants the original upstreams. v3 uses the domestic mirrors shown at review.
    version: Literal[2, 3] = 3
    identity: Literal["container-root"] = "container-root"
    sources: tuple[Literal["pypi", "debian-bookworm"], ...] = Field(default=(), max_length=2)
    variables: tuple[Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")], ...] = Field(default=(), max_length=24)
    max_requests: int = Field(default=1024, ge=1, le=2048)
    max_bytes: int = Field(default=2 << 30, ge=1, le=8 << 30)
    max_seconds: int = Field(default=3600, ge=1, le=3600)

    @model_validator(mode="after")
    def safe_settings(self) -> Self:
        if len(set(self.sources)) != len(self.sources) or len(set(self.variables)) != len(self.variables) or any(
            name.startswith(("LD_", "PYTHON", "PIP_", "DYLD_", "BASH", "GIT_", "GCONV", "LC_"))
            or name in {"PATH", "HOME", "SHELL", "TMPDIR", "ENV", "LANG", "VIRTUAL_ENV", "IFS"}
            or any(part in name for part in ("SECRET", "TOKEN", "PASSWORD", "KEY", "CREDENTIAL"))
            for name in self.variables
        ):
            raise ValueError("Duplicate package source or unsafe environment variable.")
        return self


class LockedPackage(_FrozenModel):
    name: NonEmptyStr
    version: NonEmptyStr
    filename: Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.+%~-]{0,245}\.(whl|deb)$")]
    sha256: Sha256
    source: Literal["pypi", "debian-bookworm", "local"]
    direct: bool


class EnvironmentLock(_FrozenModel):
    image_digest: Sha256
    architecture: NonEmptyStr
    interpreter: NonEmptyStr
    version: NonEmptyStr
    files: tuple[LockedPackage, ...] = ()
    variables: tuple[tuple[str, str], ...] = ()
    fixed: tuple[str, ...] = ()

    @property
    def digest(self) -> str:
        return canonical_json_sha256(self.model_dump(mode="json"))


def _absent(value: object) -> bool:
    return value is None


class ResourceLimits(_FrozenModel):
    """User-owned sandbox limits. Integer units also round-trip through JS."""
    cpu_millicores: int = Field(strict=True, ge=10, le=1_000_000)
    memory_bytes: int = Field(strict=True, ge=6 << 20, le=2**53 - 1)
    disk_bytes: int = Field(strict=True, ge=1 << 20, le=2**53 - 1)


class EnvironmentSpec(_FrozenModel):
    fixed_dependencies: tuple[Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]+==[a-zA-Z0-9.+_-]+$")], ...] = Field(
        default_factory=tuple, max_length=128, exclude_if=lambda pins: not pins,
    )
    base_image: NonEmptyStr
    python_version: NonEmptyStr | None = None
    dependencies: tuple[NonEmptyStr, ...] = ()
    cpu_millicores: PositiveInt
    memory_bytes: PositiveInt
    # Do not introduce a null field into previously signed snapshots.
    disk_bytes: PositiveInt | None = Field(default=None, exclude_if=_absent)


class ExecutionScope(_FrozenModel):
    experiment: ExperimentPolicy | None = Field(default=None, exclude_if=_absent)
    writable_paths: tuple[WorkspacePath, ...] = ()
    setup_network_hosts: tuple[NonEmptyStr, ...] = ()


class Task(_FrozenModel):
    task_id: NonEmptyStr
    created_at: UtcDatetime
    updated_at: UtcDatetime
    status: TaskStatus = TaskStatus.CREATED
    waiting_reason: WaitingReason | None = None
    revision: NonNegativeInt = 0
    goal_version: VersionRef | None = None
    package_version: VersionRef | None = None

    @model_validator(mode="after")
    def _check_waiting_reason(self) -> Self:
        if (self.status is TaskStatus.WAITING_USER) != (self.waiting_reason is not None):
            raise ValueError("waiting_reason is required for WAITING_USER and absent otherwise")
        return self


class GoalFact(_FrozenModel):
    value: NonEmptyStr | None
    level: FactLevel
    source_refs: tuple[NonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def _check_attribution(self) -> Self:
        if self.level is not FactLevel.UNKNOWN and (self.value is None or not self.source_refs):
            raise ValueError("confirmed and inferred facts require a value and a source")
        return self


class EnvironmentFact(GoalFact):
    name: NonEmptyStr


class GoalCardVersion(_HashedModel):
    _digest_field = "content_hash"
    _digest_exclude = frozenset({"created_at"})

    goal_id: NonEmptyStr
    task_id: NonEmptyStr
    version: PositiveInt
    created_at: UtcDatetime
    goal: GoalFact
    observed_behavior: GoalFact
    expected_behavior: GoalFact
    acceptance_criteria: tuple[GoalFact, ...] = Field(min_length=1)
    # Keep this optional on the wire and preserve the digest of pre-existing snapshots.
    independent_acceptance: bool = Field(default_factory=bool, exclude_if=lambda value: not value)
    environment: tuple[EnvironmentFact, ...] = ()
    reproduction_steps: tuple[GoalFact, ...] = ()
    constraints: tuple[GoalFact, ...] = ()
    research_mode: ResearchMode
    specified_solution: NonEmptyStr | None = None
    budget: BudgetLimits
    content_hash: Sha256

    @model_validator(mode="after")
    def _check_research_mode(self) -> Self:
        if (self.research_mode is ResearchMode.SPECIFIED) != (self.specified_solution is not None):
            raise ValueError("specified_solution is required for specified mode and absent otherwise")
        return self

    def reference(self) -> VersionRef:
        return VersionRef(object_id=self.goal_id, version=self.version, content_hash=self.content_hash)


class SourceEvidence(_FrozenModel):
    evidence_id: NonEmptyStr
    source_url: NonEmptyStr
    retrieved_at: UtcDatetime
    excerpt: NonEmptyStr
    locator: NonEmptyStr | None = None
    artifact: ArtifactRef | None = None


class ChangeTarget(_FrozenModel):
    """Exact file set and direct environment changes approved for one candidate."""
    files: tuple[RelativePath, ...] = ()
    dependencies: tuple[Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]+==[a-zA-Z0-9.+_-]+$")], ...] = ()
    variables: tuple[tuple[NonEmptyStr, str], ...] = ()
    remove_dependencies: tuple[NonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        if not any((self.files, self.dependencies, self.variables, self.remove_dependencies)):
            raise ValueError("Specify files or exact dependency or variable changes.")
        return self


class CandidateSolution(_FrozenModel):
    target: ChangeTarget | None = Field(default=None, exclude_if=_absent)
    candidate_id: NonEmptyStr
    title: NonEmptyStr
    steps: tuple[NonEmptyStr, ...] = Field(min_length=1)
    prerequisites: tuple[NonEmptyStr, ...] = ()
    evidence_ids: tuple[NonEmptyStr, ...] = ()
    derivation: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _check_basis(self) -> Self:
        if not self.evidence_ids and self.derivation is None:
            raise ValueError("candidate solutions require cited evidence or a derivation")
        return self


class OracleFile(_FrozenModel):
    path: RelativePath
    artifact: ArtifactRef


class FailureJudgment(_FrozenModel):
    """Only the interpretation and a quotation come from the model."""

    decision: Literal["same", "different", "uncertain"]
    reason: str = Field(min_length=1, max_length=512)
    stream: Literal["stdout", "stderr"] | None = None
    excerpt: str | None = Field(default=None, min_length=1, max_length=512)


class FailureAssessment(FailureJudgment):
    """Bind the judgment to the actual command and immutable log."""

    step: PositiveInt
    exit_code: int
    evidence: ArtifactRef
    confirmation: ArtifactRef | None = Field(default=None, exclude_if=lambda value: value is None)


class FrozenRepair(_FrozenModel):
    failure: FailureAssessment
    source_run_id: NonEmptyStr
    attempt_id: NonEmptyStr
    candidate_id: NonEmptyStr
    binding: Sha256
    workspace: ArtifactRef
    patch: ArtifactRef | None
    baseline: EnvironmentLock
    candidate: EnvironmentLock
    dependencies: tuple[ArtifactRef, ...]


class BusinessRule(_FrozenModel):
    mode: Literal["explicit", "reference", "exploratory"]
    input: NonEmptyStr
    basis: NonEmptyStr


def business_ids(rules):
    return tuple(f"business.{i}" for i in range(1, len(rules) + 1))


class PublicInput(_FrozenModel):
    """The archive is immutable. Source material and generated data keep separate identities."""
    target: RelativePath
    source: NonEmptyStr
    purpose: NonEmptyStr
    archive: ArtifactRef
    file_count: PositiveInt
    unpacked_bytes: NonNegativeInt
    commit: str | None = None
    requested_ref: str = ""
    file_manifest: ArtifactRef | None = Field(default=None, exclude_if=_absent)
    image: str = ""
    parents: tuple[ArtifactRef, ...] = ()
    recipe: ArtifactRef | None = None
    selected: bool = True


class OracleSpec(_FrozenModel):
    public_inputs: tuple[PublicInput, ...] = Field(default_factory=tuple, exclude_if=lambda items: not items)
    recheck: tuple[FrozenRepair, ...] = Field(default_factory=tuple, exclude_if=lambda items: not items)
    rules: tuple[BusinessRule, ...] = Field(default_factory=tuple, exclude_if=lambda items: not items)

    @model_validator(mode="after")
    def check_rules(self) -> Self:
        if self.rules and (self.failure_assertions or self.regression_assertions or
                           self.acceptance_assertions != business_ids(self.rules)):
            raise ValueError("Layered assertions are assigned by the host.")
        return self

    files: tuple[OracleFile, ...] = Field(min_length=1)
    # Empty means derive the fault predicate at runtime. Older packages keep their approved checks.
    failure_assertions: tuple[NonEmptyStr, ...]
    acceptance_assertions: tuple[NonEmptyStr, ...] = Field(min_length=1)
    regression_assertions: tuple[NonEmptyStr, ...] = ()

    @field_validator("files")
    @classmethod
    def _sort_files(cls, files: tuple[OracleFile, ...]) -> tuple[OracleFile, ...]:
        if len({file.path for file in files}) != len(files):
            raise ValueError("Oracle file paths must be unique")
        return tuple(sorted(files, key=lambda file: file.path))


class VerificationOracle(OracleSpec, _HashedModel):
    _digest_field = "bundle_hash"

    oracle_id: NonEmptyStr
    bundle_hash: Sha256


class _PlanContent(_FrozenModel):
    task_id: NonEmptyStr
    goal_version: VersionRef
    observed_behavior: NonEmptyStr
    expected_behavior: NonEmptyStr
    reproduction_steps: tuple[NonEmptyStr, ...] = Field(min_length=1)
    environment_spec: EnvironmentSpec
    source_evidence: tuple[SourceEvidence, ...] = ()
    candidates: tuple[CandidateSolution, ...] = Field(min_length=1)
    execution_scope: ExecutionScope
    budget: BudgetLimits

    @model_validator(mode="after")
    def _check_references(self) -> Self:
        evidence_ids = {evidence.evidence_id for evidence in self.source_evidence}
        candidate_ids = {candidate.candidate_id for candidate in self.candidates}
        if len(evidence_ids) != len(self.source_evidence) or len(candidate_ids) != len(self.candidates):
            raise ValueError("evidence and candidate IDs must be unique within the package")
        if any(not evidence_ids.issuperset(candidate.evidence_ids) for candidate in self.candidates):
            raise ValueError("candidate evidence must be present in the package")
        return self


class PlanDraft(_PlanContent, _HashedModel):
    """The exact plan under review, before choosing candidates and freezing the Oracle."""

    _digest_field = "content_hash"

    draft_id: NonEmptyStr
    version: PositiveInt
    verification_oracle: OracleSpec
    content_hash: Sha256

    def reference(self) -> VersionRef:
        return VersionRef(object_id=self.draft_id, version=self.version, content_hash=self.content_hash)

    def freeze_package(
        self, *, selected_candidate_ids: tuple[str, ...], oracle_id: str, created_at: datetime
    ) -> "IssuePackageVersion":
        content = self.model_dump(include=set(_PlanContent.model_fields))
        return IssuePackageVersion.freeze(
            **content,
            package_id=self.draft_id,
            version=self.version,
            created_at=created_at,
            selected_candidate_ids=selected_candidate_ids,
            verification_oracle=VerificationOracle.freeze(
                oracle_id=oracle_id, **self.verification_oracle.model_dump()
            ),
        )


class IssuePackageVersion(_PlanContent, _HashedModel):
    _digest_field = "content_hash"
    _digest_exclude = frozenset({"created_at"})

    package_id: NonEmptyStr
    version: PositiveInt
    created_at: UtcDatetime
    selected_candidate_ids: tuple[NonEmptyStr, ...] = Field(min_length=1)
    verification_oracle: VerificationOracle
    content_hash: Sha256

    @model_validator(mode="after")
    def _check_selection(self) -> Self:
        saved = self.verification_oracle.recheck
        if saved and (not self.verification_oracle.rules or not self.execution_scope.experiment
                      or set(self.selected_candidate_ids) - {s.candidate_id for s in saved}
                      or len({s.candidate_id for s in saved}) != len(saved)
                      or any(self.repair_binding(s.candidate_id) != s.binding for s in saved)):
            raise ValueError("A verification-only revision must preserve the approved repair.")
        candidate_ids = {candidate.candidate_id for candidate in self.candidates}
        selected_ids = set(self.selected_candidate_ids)
        if not selected_ids <= candidate_ids or len(selected_ids) != len(self.selected_candidate_ids):
            raise ValueError("selected candidate IDs must be unique and present in the package")
        return self

    def reference(self) -> VersionRef:
        return VersionRef(object_id=self.package_id, version=self.version, content_hash=self.content_hash)


    def repair_binding(self, candidate_id):
        candidate = next((c for c in self.candidates if c.candidate_id == candidate_id), None)
        if candidate is None:
            raise ValueError("Unknown repair candidate.")
        inputs = [item.model_dump(mode="json") for item in self.verification_oracle.files
                  if item.path not in {"expected.py", "observed.py", "verification.json"}]
        return canonical_json_sha256({
            **self.model_dump(mode="json", include={"task_id", "goal_version", "reproduction_steps",
                                                    "environment_spec", "execution_scope"}),
            "candidate": candidate.model_dump(mode="json"), "inputs": inputs,
            **({"public_inputs": [i.model_dump(mode="json") for i in self.verification_oracle.public_inputs]}
               if self.verification_oracle.public_inputs else {}),
        })


class Confirmation(_FrozenModel):
    confirmation_id: NonEmptyStr
    task_id: NonEmptyStr
    target_kind: Literal["goal", "package"]
    target: VersionRef
    confirmed_at: UtcDatetime
    channel: Literal["button", "conversation", "automatic"]

    def matches(self, snapshot: GoalCardVersion | IssuePackageVersion) -> bool:
        kind = "goal" if isinstance(snapshot, GoalCardVersion) else "package"
        return (
            self.task_id == snapshot.task_id
            and self.target_kind == kind
            and self.target == snapshot.reference()
            and snapshot.has_valid_digest()
        )


class BaselineExperiment(_FrozenModel):
    environment_lock: EnvironmentLock | None = Field(default=None, exclude_if=_absent)
    baseline_id: NonEmptyStr
    task_id: NonEmptyStr
    run_id: NonEmptyStr
    package_version: VersionRef
    status: RunStatus
    sandbox_id: NonEmptyStr | None = None
    reproduced: bool | None = None
    snapshot_id: NonEmptyStr | None = None
    artifacts: tuple[ArtifactRef, ...] = ()

    @model_validator(mode="after")
    def _check_snapshot(self) -> Self:
        if self.reproduced is True and self.snapshot_id is None:
            raise ValueError("a reproduced baseline requires a frozen snapshot")
        return self


class SolutionAttempt(_FrozenModel):
    environment_lock: EnvironmentLock | None = Field(default=None, exclude_if=_absent)
    attempt_id: NonEmptyStr
    baseline_id: NonEmptyStr
    candidate_id: NonEmptyStr
    run_id: NonEmptyStr
    sandbox_id: NonEmptyStr
    status: RunStatus
    snapshot_id: NonEmptyStr | None = None
    patch: ArtifactRef | None = None
    artifacts: tuple[ArtifactRef, ...] = ()


class AssertionResult(_FrozenModel):
    layer: Literal["system", "business"] | None = Field(default=None, exclude_if=_absent)
    rule: BusinessRule | None = Field(default=None, exclude_if=_absent)
    assertion_id: NonEmptyStr
    passed: bool
    expected: NonEmptyStr | None = None
    observed: NonEmptyStr | None = None
    evidence: ArtifactRef | None = None


class RuleSupplement(_FrozenModel):
    version: PositiveInt
    reason: NonEmptyStr
    source: ArtifactRef
    observation: ArtifactRef
    previous_error: NonEmptyStr | None = None


class VerificationStage(_FrozenModel):
    frozen_repair: FrozenRepair | None = Field(default=None, exclude_if=_absent)
    supplements: tuple[RuleSupplement, ...] = Field(default_factory=tuple, exclude_if=lambda items: not items)
    failure_kind: Literal["environment", "candidate", "original_fault", "business", "rule_error",
                          "insufficient_evidence"] | None = Field(default=None, exclude_if=_absent)
    exit_code: int | None = None
    error_type: NonEmptyStr | None = None
    status: VerificationStageStatus
    detail: NonEmptyStr | None = None
    assertions: tuple[AssertionResult, ...] = ()
    artifacts: tuple[ArtifactRef, ...] = ()


class VerificationResult(_FrozenModel):
    verification_id: NonEmptyStr
    baseline_id: NonEmptyStr
    attempt_id: NonEmptyStr | None = None
    verdict: VerificationVerdict
    environment_setup: VerificationStage
    baseline_reproduction: VerificationStage
    fix_verification: VerificationStage
    conditions: tuple[NonEmptyStr, ...] = ()
    unverified_boundaries: tuple[NonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def _check_stage_consistency(self) -> Self:
        if self.attempt_id is None and (
            self.fix_verification.status is not VerificationStageStatus.NOT_RUN
        ):
            raise ValueError("verification of a fix requires a solution attempt")
        if self.verdict is VerificationVerdict.NOT_REPRODUCED and (
            self.attempt_id is not None
            or self.baseline_reproduction.status is not VerificationStageStatus.FAILED
        ):
            raise ValueError("a non-reproduced baseline ends before a solution attempt")
        if self.verdict is VerificationVerdict.VERIFIED_CONDITIONAL and any(
            stage.status is not VerificationStageStatus.PASSED
            for stage in (self.environment_setup, self.baseline_reproduction, self.fix_verification)
        ):
            raise ValueError("conditional verification requires all three stages to pass")
        return self


class RunManifest(_FrozenModel):
    schema_version: Literal[1, 2, 3] = 1
    input_disk_bytes: PositiveInt | None = Field(default=None, exclude_if=_absent)
    baseline_lock: EnvironmentLock | None = Field(default=None, exclude_if=_absent)
    candidate_lock: EnvironmentLock | None = Field(default=None, exclude_if=_absent)
    task_id: NonEmptyStr
    run_id: NonEmptyStr
    package_version: VersionRef
    baseline_id: NonEmptyStr
    attempt_id: NonEmptyStr | None = None
    environment_spec: EnvironmentSpec
    image_digest: Sha256 | None = None
    oracle_id: NonEmptyStr
    oracle_bundle_hash: Sha256
    patch: ArtifactRef | None = None
    replay_commands: tuple[tuple[NonEmptyStr, ...], ...] = ()
    artifacts: tuple[ArtifactRef, ...] = ()
    conditions: tuple[NonEmptyStr, ...] = ()
    unverified_boundaries: tuple[NonEmptyStr, ...] = ()
