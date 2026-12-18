
"""Offline adapters for exercising the Worker without a model, network, or Docker."""

from io import BytesIO
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from reproagent.application.clarification import clarify_offline
from reproagent.domain.enums import ExecutionStage, RunStatus, SandboxStatus, VerificationStageStatus, VerificationVerdict
from reproagent.domain.models import (
    BaselineExperiment,
    CandidateSolution,
    EnvironmentSpec,
    ExecutionScope,
    OracleFile,
    OracleSpec,
    VerificationResult,
    VerificationStage,
    canonical_json_bytes,
    canonical_json_sha256,
)
from reproagent.domain.ports import (
    ArtifactStore,
    BaselineOutcome,
    CommandOutput,
    CommandResult,
    ExecutionOutcome,
    ResearchResult,
    RunnerEvent,
    SandboxError,
    SandboxUsage,
)


async def _bytes(data: bytes):
    yield data


class FakeSandbox:
    """A fixture workspace whose commands return canned output."""

    def __init__(self) -> None:
        self._workspaces: dict[str, dict[str, bytes]] = {}
        self._snapshots: dict[str, dict[str, bytes]] = {}
        self._stopped: set[str] = set()

    def _workspace(self, sandbox_id: str) -> dict[str, bytes]:
        try:
            return self._workspaces[sandbox_id]
        except KeyError:
            raise SandboxError("Stub workspace does not exist.") from None

    async def create(self, environment, scope, *, ttl_ms):
        sandbox_id = uuid4().hex
        self._workspaces[sandbox_id] = {}
        return sandbox_id

    def image_digest(self, sandbox_id: str) -> str | None:
        self._workspace(sandbox_id)
        return None

    async def disable_network(self, sandbox_id):
        self._workspace(sandbox_id)

    async def status(self, sandbox_id):
        if sandbox_id not in self._workspaces:
            return SandboxStatus.DESTROYED
        return SandboxStatus.STOPPED if sandbox_id in self._stopped else SandboxStatus.READY

    async def snapshot(self, sandbox_id):
        files = self._workspace(sandbox_id)
        snapshot_id = canonical_json_sha256({path: data.hex() for path, data in files.items()})
        self._snapshots.setdefault(snapshot_id, files.copy())
        return snapshot_id

    async def clone(self, snapshot_id, scope, *, ttl_ms, repair=False):
        sandbox_id = uuid4().hex
        self._workspaces[sandbox_id] = self._snapshots[snapshot_id].copy()
        return sandbox_id

    async def prepare_repair(self, sandbox_id, scope, protected):
        self._workspace(sandbox_id)

    async def mount_readonly(self, sandbox_id, path, artifact):
        raise SandboxError("Stub workspaces do not support mounts.")

    async def sample_resources(self, sandbox_id):
        self._workspace(sandbox_id)
        return SandboxUsage(cpu_millicores=0, memory_bytes=0)

    async def stop(self, sandbox_id):
        if sandbox_id in self._workspaces:
            self._stopped.add(sandbox_id)

    async def destroy(self, sandbox_id):
        self._workspaces.pop(sandbox_id, None)
        self._stopped.discard(sandbox_id)

    async def exec_cmd(self, sandbox_id, argv, *, timeout_ms, cwd=".", repair=False, on_output=None):
        self._workspace(sandbox_id)
        if sandbox_id in self._stopped:
            raise SandboxError("Stub workspace is stopped.")
        stdout = b"Stub command completed"
        if on_output is not None:
            await on_output(CommandOutput(stream="stdout", data=stdout))
        return CommandResult(exit_code=0, elapsed_ms=0, stdout=stdout, stderr=b"")

    async def read_file(self, sandbox_id, path, *, start, stop):
        return self._workspace(sandbox_id)[path][start:stop]

    async def write_file(self, sandbox_id, path, content):
        self._workspace(sandbox_id)[path] = content

    async def apply_patch(self, sandbox_id, patch):
        raise SandboxError("Stub workspaces do not apply patches.")

    async def list_files(self, sandbox_id, path="."):
        prefix = "" if path == "." else path.rstrip("/") + "/"
        return tuple(sorted(name for name in self._workspace(sandbox_id) if name.startswith(prefix)))

    async def export_diff(self, sandbox_id):
        self._workspace(sandbox_id)
        return b""


class FakeAgentRunner:
    def __init__(self, artifacts: ArtifactStore, sandbox: FakeSandbox) -> None:
        self._artifacts = artifacts
        self._sandbox = sandbox

    async def clarify(self, context, messages, *, goal=None):
        return await clarify_offline(context, messages, goal=goal)

    async def research_blocker(self, context, package, blocker):
        return ResearchResult(evidence=(), candidates=(), questions=("Stub does not revise plans.",))

    async def research(self, context, goal):
        await context.emit_event(RunnerEvent(type="stub", message="Stub research started."))
        if context.previous_plan:
            old = context.previous_plan
            return ResearchResult(
                evidence=old.source_evidence, candidates=old.candidates, proposed_scope=old.execution_scope,
                reproduction_steps=old.reproduction_steps, environment_spec=old.environment_spec,
                oracle_draft=old.verification_oracle, warnings=("离线模式已接收补充要求，仅复用原方案。",),
            )
        oracle = await self._artifacts.publish(
            _bytes(b'raise SystemExit("Stub Oracle: no experiment was run")\n'),
            media_type="text/x-python",
        )
        return ResearchResult(
            evidence=(),
            candidates=(
                CandidateSolution(
                    candidate_id="stub-candidate", title="Simulate the proposed fix",
                    steps=("Run the stub attempt.",), derivation="Deterministic offline fixture",
                ),
            ),
            environment_spec=EnvironmentSpec(
                base_image="python:3.12-slim", python_version="3.12",
                cpu_millicores=1000, memory_bytes=256 * 1024 * 1024,
            ),
            reproduction_steps=("Run the stub baseline.",),
            proposed_scope=ExecutionScope(),
            oracle_draft=OracleSpec(
                files=(OracleFile(path="oracle.py", artifact=oracle),),
                failure_assertions=("Stub baseline is reached.",),
                acceptance_assertions=("Stub attempt is reached.",),
            ),
        )

    async def run_attempt(self, context, package, attempt):
        await context.emit_event(RunnerEvent(type="stub", message="Simulating a solution attempt."))
        await self._sandbox.exec_cmd(
            attempt.sandbox_id, ("stub-attempt",), timeout_ms=package.budget.max_execution_ms,
        )
        return ExecutionOutcome(attempt=attempt.model_copy(update={"status": RunStatus.FINISHED}))


class FakeVerifier:
    def __init__(self, sandbox: FakeSandbox) -> None:
        self._sandbox = sandbox

    async def run_baseline(self, context, package):
        await context.emit_event(RunnerEvent(
            type=ExecutionStage.ENVIRONMENT_SETUP, message="Preparing the stub environment.",
        ))
        sandbox_id = await self._sandbox.create(
            package.environment_spec, package.execution_scope, ttl_ms=package.budget.sandbox_ttl_ms,
        )
        try:
            await self._sandbox.disable_network(sandbox_id)
            await context.emit_event(RunnerEvent(
                type=ExecutionStage.BASELINE_REPRODUCTION, message="Simulating baseline reproduction.",
            ))
            await self._sandbox.exec_cmd(
                sandbox_id, ("stub-baseline",), timeout_ms=package.budget.max_execution_ms,
            )
            snapshot_id = await self._sandbox.snapshot(sandbox_id)
        finally:
            await self._sandbox.destroy(sandbox_id)
        return BaselineOutcome(
            experiment=BaselineExperiment(
                baseline_id=uuid4().hex, task_id=context.task_id, run_id=context.run_id,
                package_version=package.reference(), status=RunStatus.FINISHED,
                reproduced=True, snapshot_id=snapshot_id,
            ),
            environment_setup=VerificationStage(
                status=VerificationStageStatus.PASSED, detail="Simulated environment setup.",
            ),
            baseline_reproduction=VerificationStage(
                status=VerificationStageStatus.PASSED, detail="Simulated baseline reproduction.",
            ),
        )

    async def verify_attempt(self, context, package, baseline, attempt):
        await context.emit_event(RunnerEvent(type="stub", message="Recording the stub verification result."))
        return VerificationResult(
            verification_id=uuid4().hex, baseline_id=attempt.baseline_id, attempt_id=attempt.attempt_id,
            verdict=VerificationVerdict.INCONCLUSIVE,
            environment_setup=baseline.environment_setup,
            baseline_reproduction=baseline.baseline_reproduction,
            fix_verification=VerificationStage(
                status=VerificationStageStatus.NOT_RUN, detail="Stub mode did not execute the Oracle.",
            ),
            unverified_boundaries=("Stub mode does not test the real environment or proposed fix.",),
        )


class FakeReportPublisher:
    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def build_report(self, context, package, baseline, attempts, results):
        data = {
            "mode": "stub",
            "run_id": context.run_id,
            "baseline": baseline.experiment.model_dump(mode="json"),
            "attempts": [attempt.model_dump(mode="json") for attempt in attempts],
            "verifications": [result.model_dump(mode="json") for result in results],
        }
        return await self._artifacts.publish(_bytes(canonical_json_bytes(data)), media_type="application/json")

    async def build_package(self, manifest, report):
        artifact_ids = {artifact.artifact_id for artifact in manifest.artifacts}
        if manifest.patch is not None:
            artifact_ids.add(manifest.patch.artifact_id)
        archive = BytesIO()
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as zip_file:
            zip_file.writestr("manifest.json", manifest.model_dump_json())
            zip_file.writestr("report.json", await self._collect(report.artifact_id))
            for artifact_id in sorted(artifact_ids):
                zip_file.writestr(f"artifacts/{artifact_id}", await self._collect(artifact_id))
        return await self._artifacts.publish(_bytes(archive.getvalue()), media_type="application/zip")

    async def _collect(self, artifact_id):
        return b"".join([part async for part in self._artifacts.iter_bytes(artifact_id)])
