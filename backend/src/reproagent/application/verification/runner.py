"""Reproduce the approved failure, then judge the candidate in a fresh sandbox."""

import shlex
from time import monotonic
from uuid import uuid4

from reproagent.domain.enums import ExecutionStage, RunStatus, VerificationStageStatus as Stage, VerificationVerdict as Verdict
from reproagent.domain.models import (
    ArtifactRef, BaselineExperiment, ExecutionScope, IssuePackageVersion, SolutionAttempt, VerificationResult,
    VerificationStage,
)
from reproagent.domain.ports import (
    ArtifactIntegrityError, ArtifactNotFound, ArtifactStore, BaselineOutcome, RunContext, RunnerEvent,
    SandboxError, SandboxProvider,
)

from .evidence import Deadline, publish_command
from .oracle import OracleEvidenceError, OracleFreezer


_BOUNDARIES = (
    "Applies only to the approved environment, reproduction inputs and frozen assertions.",
    "Other environments and behavior outside the approved assertions were not verified.",
)
_BOUNDARY_ERRORS = (SandboxError, TimeoutError, ArtifactIntegrityError, ArtifactNotFound)


def conditions(package: IssuePackageVersion) -> tuple[str, ...]:
    environment = package.environment_spec
    oracle = package.verification_oracle
    entries = [f"Image: {environment.base_image}", f"Oracle: {oracle.oracle_id} ({oracle.bundle_hash})"]
    if environment.python_version:
        entries.append(f"Python: {environment.python_version}")
    if environment.dependencies:
        entries.append("Dependencies: " + ", ".join(environment.dependencies))
    return tuple(entries)


def error_verdict(error: Exception) -> Verdict:
    # A sandbox adapter can classify its own preflight error without importing it into this layer.
    if isinstance(error, SandboxError) and getattr(error, "verdict", None) == Verdict.ENVIRONMENT_UNSUPPORTED:
        return Verdict.ENVIRONMENT_UNSUPPORTED
    return Verdict.INCONCLUSIVE


def reproduction_argv(steps: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    try:
        commands = tuple(tuple(shlex.split(step)) for step in steps)
    except ValueError as error:
        raise OracleEvidenceError("The approved reproduction commands are not valid argv.") from error
    if any(not command or not command[0] for command in commands):
        raise OracleEvidenceError("The approved reproduction commands contain an empty command.")
    return commands


class BaselineRunner:
    def __init__(self, sandbox: SandboxProvider, artifacts: ArtifactStore, oracle: OracleFreezer) -> None:
        self._sandbox = sandbox
        self._artifacts = artifacts
        self._oracle = oracle

    async def run_baseline(self, context: RunContext, package: IssuePackageVersion) -> BaselineOutcome:
        baseline_id = uuid4().hex
        sandbox_id = None
        image_digest = None
        setup = VerificationStage(status=Stage.NOT_RUN)
        reproduction = VerificationStage(status=Stage.NOT_RUN)
        setup_is_ready = False
        evidence: list[ArtifactRef] = []
        verdict: Verdict | None = None
        snapshot_id = None
        try:
            if package.task_id != context.task_id:
                raise OracleEvidenceError("The approved package belongs to a different task.")
            commands = reproduction_argv(package.reproduction_steps)
            frozen = await self._oracle.freeze(package)
            await context.emit_event(RunnerEvent(
                type=ExecutionStage.ENVIRONMENT_SETUP, message="Preparing a clean baseline sandbox.",
            ))
            scope = package.execution_scope.model_copy(update={
                "writable_paths": tuple(dict.fromkeys(
                    (*package.execution_scope.writable_paths, *(item.path for item in frozen.inputs))
                )),
            })
            setup_started = monotonic()
            sandbox_id = await self._sandbox.create(
                package.environment_spec, scope, ttl_ms=package.budget.sandbox_ttl_ms,
            )
            image_digest = self._sandbox.image_digest(sandbox_id)
            await self._sandbox.disable_network(sandbox_id)
            await self._oracle.mount(sandbox_id, frozen)
            deadline = Deadline(package.budget.max_execution_ms)
            await self._oracle.check_mount(sandbox_id, frozen, deadline)
            await self._oracle.seed_baseline(sandbox_id, frozen)
            setup_elapsed_ms = round((monotonic() - setup_started) * 1000)
            setup = VerificationStage(
                status=Stage.PASSED,
                detail=f"Prepared baseline and checked the frozen Oracle in {setup_elapsed_ms} ms.",
            )
            setup_is_ready = True
            await context.emit_event(RunnerEvent(
                type=ExecutionStage.BASELINE_REPRODUCTION, message="Running the approved reproduction commands.",
            ))

            observed = False
            signature = package.observed_behavior.strip()
            if not signature:
                raise OracleEvidenceError("The approved original failure signature is empty.")
            for argv in commands:
                result = await self._sandbox.exec_cmd(sandbox_id, argv, timeout_ms=deadline.remaining_ms())
                log = await publish_command(self._artifacts, "baseline.trigger", argv, result)
                evidence.append(log)
                if result.truncated:
                    raise OracleEvidenceError("The baseline output is incomplete.")
                if result.exit_code:
                    observed = any(signature in stream.decode("utf-8", "replace") for stream in (result.stdout, result.stderr))
                    break

            if observed:
                assertions = await self._oracle.run(sandbox_id, frozen, "baseline", deadline, evidence)
                observed = all(item.passed for item in assertions)
            else:
                assertions = ()
            if observed:
                deadline.remaining_ms()
                snapshot_id = await self._sandbox.snapshot(sandbox_id)
                reproduction = VerificationStage(
                    status=Stage.PASSED, detail="Original failure matched and the baseline snapshot was frozen.",
                    assertions=assertions, artifacts=tuple(evidence),
                )
            else:
                verdict = Verdict.NOT_REPRODUCED
                reproduction = VerificationStage(
                    status=Stage.FAILED, detail="The approved original failure was not reproduced.",
                    assertions=assertions, artifacts=tuple(evidence),
                )
        except _BOUNDARY_ERRORS as error:
            verdict = error_verdict(error)
            status = Stage.FAILED if verdict is Verdict.ENVIRONMENT_UNSUPPORTED else Stage.INCONCLUSIVE
            failed = VerificationStage(status=status, detail=str(error), artifacts=tuple(evidence))
            if setup_is_ready:
                reproduction = failed
            else:
                setup = failed
        finally:
            if sandbox_id is not None:
                await self._sandbox.destroy(sandbox_id)

        experiment = BaselineExperiment(
            baseline_id=baseline_id, task_id=context.task_id, run_id=context.run_id,
            package_version=package.reference(), sandbox_id=sandbox_id,
            status=RunStatus.FINISHED if verdict in (None, Verdict.NOT_REPRODUCED) else RunStatus.FAILED,
            reproduced=True if snapshot_id else False if verdict is Verdict.NOT_REPRODUCED else None,
            snapshot_id=snapshot_id, artifacts=tuple(evidence),
        )
        terminal = None
        if verdict is not None:
            terminal = VerificationResult(
                verification_id=uuid4().hex, baseline_id=baseline_id, verdict=verdict,
                environment_setup=setup, baseline_reproduction=reproduction,
                fix_verification=VerificationStage(status=Stage.NOT_RUN),
                conditions=conditions(package), unverified_boundaries=_BOUNDARIES,
            )
        await context.emit_event(RunnerEvent(
            type="verification.baseline", message=reproduction.detail or setup.detail or "Baseline ended.",
            artifacts=tuple(evidence),
        ))
        return BaselineOutcome(
            experiment=experiment, environment_setup=setup, baseline_reproduction=reproduction,
            terminal_result=terminal, image_digest=image_digest,
        )


class IndependentVerifier:
    """Implementation of the shared VerificationRunner port."""

    def __init__(self, sandbox: SandboxProvider, artifacts: ArtifactStore) -> None:
        self._sandbox = sandbox
        self._oracle = OracleFreezer(sandbox, artifacts)
        self._baseline = BaselineRunner(sandbox, artifacts, self._oracle)

    async def run_baseline(self, context: RunContext, package: IssuePackageVersion) -> BaselineOutcome:
        return await self._baseline.run_baseline(context, package)

    async def verify_attempt(
        self, context: RunContext, package: IssuePackageVersion, baseline: BaselineOutcome, attempt: SolutionAttempt,
    ) -> VerificationResult:
        sandbox_id = None
        evidence: list[ArtifactRef] = []
        setup = baseline.environment_setup
        experiment = baseline.experiment
        try:
            if (
                baseline.terminal_result is not None or experiment.reproduced is not True
                or baseline.environment_setup.status is not Stage.PASSED
                or baseline.baseline_reproduction.status is not Stage.PASSED
                or experiment.task_id != context.task_id or package.task_id != context.task_id
                or experiment.run_id != context.run_id or attempt.run_id != context.run_id
                or experiment.package_version != package.reference()
                or attempt.baseline_id != experiment.baseline_id
                or attempt.candidate_id not in package.selected_candidate_ids
                or attempt.status is not RunStatus.FINISHED
            ):
                raise OracleEvidenceError("The completed candidate does not match a reproduced baseline and approved package.")

            frozen = await self._oracle.freeze(package)
            # Read the current assigned candidate workspace, not an externally supplied snapshot ID.
            snapshot_id = await self._sandbox.snapshot(attempt.sandbox_id)
            # Hand the same quota slot to the verifier. Only workspace bytes survive.
            await self._sandbox.destroy(attempt.sandbox_id)
            fresh = await self._sandbox.clone(
                snapshot_id, ExecutionScope(), ttl_ms=package.budget.sandbox_ttl_ms,
            )
            if fresh in {experiment.sandbox_id, attempt.sandbox_id}:
                raise OracleEvidenceError("The provider did not return a fresh verification sandbox.")
            sandbox_id = fresh
            await self._sandbox.disable_network(sandbox_id)
            await self._oracle.mount(sandbox_id, frozen)
            deadline = Deadline(package.budget.max_execution_ms)
            assertions = await self._oracle.run(sandbox_id, frozen, "fix", deadline, evidence)
            passed = all(item.passed for item in assertions)
            verdict = Verdict.VERIFIED_CONDITIONAL if passed else Verdict.REPRODUCED_UNRESOLVED
            stage = VerificationStage(
                status=Stage.PASSED if passed else Stage.FAILED,
                detail="All approved assertions passed." if passed else "An approved acceptance or regression assertion failed.",
                assertions=assertions, artifacts=tuple(evidence),
            )
        except _BOUNDARY_ERRORS as error:
            verdict = error_verdict(error)
            if verdict is Verdict.ENVIRONMENT_UNSUPPORTED:
                setup = VerificationStage(status=Stage.FAILED, detail=str(error))
                stage = VerificationStage(status=Stage.NOT_RUN, artifacts=tuple(evidence))
            else:
                stage = VerificationStage(status=Stage.INCONCLUSIVE, detail=str(error), artifacts=tuple(evidence))
        finally:
            if sandbox_id is not None:
                await self._sandbox.destroy(sandbox_id)
        await context.emit_event(RunnerEvent(
            type="verification.fix", message=stage.detail or setup.detail or "Verification ended.",
            artifacts=tuple(evidence),
        ))
        return VerificationResult(
            verification_id=uuid4().hex, baseline_id=experiment.baseline_id, attempt_id=attempt.attempt_id,
            verdict=verdict, environment_setup=setup, baseline_reproduction=baseline.baseline_reproduction,
            fix_verification=stage, conditions=conditions(package), unverified_boundaries=_BOUNDARIES,
        )
