"""Validate the approved Oracle bundle and execute its report inside a sandbox."""

from dataclasses import dataclass
from hashlib import sha256
import json
from io import BytesIO
from pathlib import Path
import tarfile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from reproagent.domain.models import (
    ArtifactRef, AssertionResult, IssuePackageVersion, NonEmptyStr, OracleFile, RelativePath, VerificationOracle,
)
from reproagent.domain.ports import ArtifactIntegrityError, ArtifactStore, SandboxProvider

from .evidence import Deadline, publish_command
from .replay import oracle_argv


ORACLE_ROOT = "/oracle"
MANIFEST = "verification.json"
MAX_MANIFEST_BYTES = 32 * 1024
MAX_INPUT_BYTES = 64 * 1024**2
MAX_FILES = 128

# This process runs before any test code, using the sandbox's isolated Python interpreter.
_VERIFY_MOUNT = """
import hashlib, json, os, stat, sys
from pathlib import Path

root = Path(sys.argv[1])
digests = {}
for name in json.loads(sys.argv[2]):
    path = root / name
    if not stat.S_ISREG(path.lstat().st_mode) or not path.resolve().is_relative_to(root):
        sys.exit("Expected a regular Oracle file.")
    if not os.statvfs(path).f_flag & os.ST_RDONLY:
        sys.exit("Oracle must be mounted read-only.")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(65536), b""):
            digest.update(chunk)
    digests[name] = digest.hexdigest()
print(json.dumps(digests))
"""


class OracleEvidenceError(ArtifactIntegrityError):
    """The Oracle cannot provide trustworthy verification evidence."""


class _Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    script: RelativePath
    inputs: tuple[RelativePath, ...] = ()


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: NonEmptyStr
    passed: StrictBool
    expected: NonEmptyStr | None = None
    observed: NonEmptyStr | None = None


class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assertions: tuple[_Check, ...] = Field(min_length=1)


@dataclass(frozen=True)
class FrozenOracle:
    specification: VerificationOracle
    script: str
    inputs: tuple[OracleFile, ...]
    isolated: bool = False


class OracleFreezer:
    def __init__(self, sandbox: SandboxProvider, artifacts: ArtifactStore) -> None:
        self._sandbox = sandbox
        self._artifacts = artifacts

    async def _bytes(self, artifact: ArtifactRef, limit: int) -> bytes:
        if artifact.size_bytes > limit:
            raise OracleEvidenceError("A frozen Oracle input exceeds its size limit.")
        data = bytearray()
        async for chunk in self._artifacts.iter_bytes(artifact.artifact_id):
            data.extend(chunk)
            if len(data) > artifact.size_bytes:
                raise OracleEvidenceError("A frozen Oracle input exceeds the approved size.")
        if len(data) != artifact.size_bytes or sha256(data).hexdigest() != artifact.sha256:
            raise OracleEvidenceError("A frozen Oracle file differs from its approved artifact.")
        return bytes(data)

    async def freeze(self, package: IssuePackageVersion) -> FrozenOracle:
        # Approval already created a canonical digest. Never re-freeze changed files.
        oracle = package.verification_oracle
        if not package.has_valid_digest() or not oracle.has_valid_digest():
            raise OracleEvidenceError("Package or Oracle digest differs from the approved version.")
        if len(oracle.files) > MAX_FILES or sum(len(file.path.encode()) for file in oracle.files) > MAX_MANIFEST_BYTES:
            raise OracleEvidenceError("The Oracle bundle contains too many paths.")
        files = {file.path: file for file in oracle.files}
        groups = (
            oracle.failure_assertions,
            (*oracle.acceptance_assertions, *oracle.regression_assertions),
        )
        if any(len(set(group)) != len(group) for group in groups):
            raise OracleEvidenceError("Oracle assertion IDs must be unique within each phase.")
        for file in oracle.files:
            if await self._artifacts.verify_integrity(file.artifact.artifact_id) != file.artifact:
                raise OracleEvidenceError(f"Oracle artifact reference changed: {file.path}")
        if oracle.public_inputs:
            from reproagent.application.public_inputs import references
            for ref in set(references(oracle.public_inputs)):
                if await self._artifacts.verify_integrity(ref.artifact_id) != ref:
                    raise OracleEvidenceError("Public input differs from its approved snapshot.")
            await self._sandbox.configure_inputs()
        if MANIFEST in files:
            try:
                manifest = _Manifest.model_validate_json(await self._bytes(files[MANIFEST].artifact, MAX_MANIFEST_BYTES))
            except ValidationError as error:
                raise OracleEvidenceError("Invalid frozen Oracle manifest.") from error
        elif len(files) == 1:
            manifest = _Manifest(schema_version=1, script=next(iter(files)))
        else:
            raise OracleEvidenceError("A multi-file Oracle requires verification.json.")
        if manifest.script not in files or not manifest.script.endswith(".py"):
            raise OracleEvidenceError("The Oracle entrypoint must be a frozen Python file.")
        if (
            not set(manifest.inputs) <= files.keys() - {MANIFEST, manifest.script}
            or len(set(manifest.inputs)) != len(manifest.inputs)
        ):
            raise OracleEvidenceError("Workspace inputs must refer to distinct frozen bundle files.")
        inputs = tuple(files[path] for path in manifest.inputs)
        if sum(file.artifact.size_bytes for file in inputs) > MAX_INPUT_BYTES:
            raise OracleEvidenceError("Frozen workspace inputs exceed the workspace limit.")
        return FrozenOracle(oracle, manifest.script, inputs, package.execution_scope.experiment is not None)

    async def mount(self, sandbox_id: str, frozen: FrozenOracle) -> None:
        for item in frozen.specification.files:
            await self._sandbox.mount_readonly(sandbox_id, item.path, item.artifact)

    async def input_archive(self, frozen: FrozenOracle) -> bytes | Path:
        """Copy only approved project files. The experiment never receives the Oracle."""
        if frozen.specification.public_inputs:
            return await self._sandbox.public_archive(frozen.specification.public_inputs, frozen.inputs)
        buffer = BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:") as archive:
            for item in frozen.inputs:
                data = await self._bytes(item.artifact, MAX_INPUT_BYTES)
                info = tarfile.TarInfo(item.path)
                info.size = len(data)
                archive.addfile(info, BytesIO(data))
        return buffer.getvalue()

    async def seed_baseline(self, sandbox_id: str, frozen: FrozenOracle) -> None:
        if frozen.specification.public_inputs:
            await self._sandbox.seed_public(sandbox_id, await self.input_archive(frozen))
            return
        for item in frozen.inputs:
            data = await self._bytes(item.artifact, MAX_INPUT_BYTES)
            await self._sandbox.write_file(sandbox_id, item.path, data)

    async def check_mount(self, sandbox_id: str, frozen: FrozenOracle, deadline: Deadline, *, files=None) -> None:
        selected = frozen.specification.files if files is None else files
        expected = {file.path: file.artifact.sha256 for file in selected}
        result = await self._sandbox.exec_cmd(
            sandbox_id,
            ("python", "-IS" if frozen.isolated else "-I", "-B", "-c", _VERIFY_MOUNT, ORACLE_ROOT, json.dumps(list(expected))),
            timeout_ms=deadline.remaining_ms(),
        )
        try:
            if not result.exit_code and not result.truncated and json.loads(result.stdout) == expected:
                return
        except (ValueError, UnicodeError):
            pass
        raise OracleEvidenceError("Oracle file digests or read-only mount do not match the approved bundle.")

    async def run(
        self, sandbox_id: str, frozen: FrozenOracle, phase: Literal["baseline", "fix"],
        deadline: Deadline, evidence: list[ArtifactRef],
    ) -> tuple[AssertionResult, ...]:
        await self.check_mount(sandbox_id, frozen, deadline)
        argv = oracle_argv(f"{ORACLE_ROOT}/{frozen.script}", phase, isolated=frozen.isolated)
        result = await self._sandbox.exec_cmd(sandbox_id, argv, timeout_ms=deadline.remaining_ms())
        log = await publish_command(self._artifacts, f"oracle.{phase}", argv, result)
        evidence.append(log)
        await self.check_mount(sandbox_id, frozen, deadline)
        if result.truncated or result.exit_code not in (0, 1):
            raise OracleEvidenceError("Oracle execution failed or returned truncated evidence.")
        try:
            report = _Report.model_validate_json(result.stdout)
        except ValidationError as error:
            raise OracleEvidenceError("Oracle did not return a valid assertion report.") from error
        specification = frozen.specification
        approved = (
            specification.failure_assertions if phase == "baseline"
            else (*specification.acceptance_assertions, *specification.regression_assertions)
        )
        checks = {item.id: item for item in report.assertions}
        if len(report.assertions) != len(approved) or set(checks) != set(approved):
            raise OracleEvidenceError("Oracle assertion IDs differ from the approved bundle.")
        if (result.exit_code == 0) != all(item.passed for item in checks.values()):
            raise OracleEvidenceError("Oracle exit code disagrees with its assertion report.")
        return tuple(
            AssertionResult(
                assertion_id=name, passed=checks[name].passed, expected=checks[name].expected,
                observed=checks[name].observed, evidence=log,
            )
            for name in approved
        )
