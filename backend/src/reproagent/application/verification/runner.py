"""Reproduce the approved failure, then judge the candidate in a fresh sandbox."""

import asyncio
import re
import shlex
from time import monotonic
from uuid import uuid4

from reproagent.infrastructure.storage.live_budget import active_timeout
from reproagent.application.agents.failure import FailureMatcher
from reproagent.domain.enums import ExecutionStage, RunStatus, VerificationStageStatus as Stage, VerificationVerdict as Verdict
from reproagent.domain.models import (
    ArtifactRef, AssertionResult, BaselineExperiment, ExecutionScope, IssuePackageVersion, SolutionAttempt, VerificationResult,
    VerificationStage,
)
from reproagent.domain.ports import (
    ArtifactIntegrityError, ArtifactNotFound, ArtifactStore, BaselineOutcome, RunContext, RunnerEvent,
    SandboxError, SandboxProvider,
)

from .evidence import Deadline, publish_command
from .oracle import OracleEvidenceError, OracleFreezer
from .replay import failure_assertion, trigger_fixed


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


async def _trigger(sandbox, artifacts, sandbox_id, commands, deadline, evidence, label):
    for step, argv in enumerate(commands, 1):
        result = await sandbox.exec_cmd(sandbox_id, argv, timeout_ms=deadline.remaining_ms())
        log = await publish_command(artifacts, label, argv, result)
        evidence.append(log)
        if result.truncated:
            raise OracleEvidenceError("The reproduction output is incomplete.")
        if result.exit_code or step == len(commands):
            return step, result, log
    raise OracleEvidenceError("No approved reproduction commands.")


class BaselineRunner:
    def __init__(
        self, sandbox: SandboxProvider, artifacts: ArtifactStore, oracle: OracleFreezer,
        *, matcher: FailureMatcher | None = None,
    ) -> None:
        self._sandbox = sandbox
        self._artifacts = artifacts
        self._oracle = oracle
        self._matcher = matcher

    async def _prepare(self, sandbox_id, frozen, deadline):
        await self._sandbox.disable_network(sandbox_id)
        await self._oracle.mount(sandbox_id, frozen)
        await self._oracle.check_mount(sandbox_id, frozen, deadline)
        await self._oracle.seed_baseline(sandbox_id, frozen)

    async def run_baseline(self, context: RunContext, package: IssuePackageVersion) -> BaselineOutcome:
        baseline_id = uuid4().hex
        sandbox_id = None
        image_digest = None
        setup = VerificationStage(status=Stage.NOT_RUN)
        reproduction = VerificationStage(status=Stage.NOT_RUN)
        exit_code = None
        setup_is_ready = False
        evidence: list[ArtifactRef] = []
        verdict: Verdict | None = None
        snapshot_id = None
        assessment = None
        missing_module = None
        assertions = ()
        try:
            if package.task_id != context.task_id:
                raise OracleEvidenceError("The approved package belongs to a different task.")
            if (context.confirmed_goal and (package.execution_scope.setup_network_hosts or
                    package.execution_scope.experiment and package.execution_scope.experiment.sources) and any(
                item.name.casefold() == "network" and item.value and
                item.value.strip().casefold() in {"none", "offline", "离线", "断网"}
                for item in context.confirmed_goal.environment
            )):
                raise OracleEvidenceError("离线任务不能申请准备阶段联网。")
            if package.execution_scope.experiment and getattr(self._sandbox, "preparation_error", None):
                raise self._sandbox.preparation_error
            commands = reproduction_argv(package.reproduction_steps)
            frozen = await self._oracle.freeze(package)
            derive = not frozen.specification.failure_assertions
            if derive and not self._matcher:
                raise OracleEvidenceError("动态故障断言需要执行 Agent。")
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
            deadline = Deadline(package.budget.max_execution_ms)
            await self._prepare(sandbox_id, frozen, deadline)
            setup_elapsed_ms = round((monotonic() - setup_started) * 1000)
            setup = VerificationStage(
                status=Stage.PASSED,
                detail=f"Prepared baseline and checked the frozen Oracle in {setup_elapsed_ms} ms.",
            )
            setup_is_ready = True
            await context.emit_event(RunnerEvent(
                type=ExecutionStage.BASELINE_REPRODUCTION, message="Running the approved reproduction commands.",
            ))

            pristine = await self._sandbox.snapshot(sandbox_id) if package.execution_scope.experiment else None
            step, result, log = await _trigger(
                self._sandbox, self._artifacts, sandbox_id, commands, deadline, evidence, "baseline.trigger",
            )
            exit_code = result.exit_code
            if self._matcher:
                async with active_timeout(deadline.remaining_ms() / 1000):
                    assessment = await self._matcher.assess(package, step, result, log)
                if assessment.decision == "uncertain":
                    raise OracleEvidenceError(f"无法确认是否为同一故障。{assessment.reason}")
                observed = assessment.decision == "same"
                if not observed and package.execution_scope.experiment and result.exit_code:
                    missing = re.search(rb"ModuleNotFoundError: No module named '([a-zA-Z0-9_.]{1,160})'",
                                        result.stderr[-4096:])
                    if missing:
                        missing_module = missing[1].decode("ascii")
            else:
                # Standalone offline fixtures supply a known literal and have no model or outbound scope.
                signature = package.observed_behavior.strip()
                if not signature:
                    raise OracleEvidenceError("The approved original failure signature is empty.")
                observed = bool(result.exit_code) and any(
                    signature in stream.decode("utf-8", "replace") for stream in (result.stdout, result.stderr)
                )

            if observed and derive:
                # Discard the discovery workspace, including any side effects of the first trigger.
                # Reuse the quota slot, exact image and verified input bytes, never a mutable tag.
                if not image_digest:
                    raise OracleEvidenceError("缺少用于独立复现的镜像摘要。")
                await self._sandbox.destroy(sandbox_id)
                sandbox_id = None
                pinned = package.environment_spec.model_copy(update={"base_image": f"sha256:{image_digest}"})
                sandbox_id = await self._sandbox.create(
                    pinned, scope.model_copy(update={"setup_network_hosts": ()}), ttl_ms=package.budget.sandbox_ttl_ms,
                )
                if self._sandbox.image_digest(sandbox_id) != image_digest:
                    raise OracleEvidenceError("独立复现使用的镜像与首次运行不一致。")
                await self._prepare(sandbox_id, frozen, deadline)
                second_step, repeat, confirmation = await _trigger(
                    self._sandbox, self._artifacts, sandbox_id, commands, deadline, evidence, "baseline.confirm",
                )
                exit_code = repeat.exit_code
                check = failure_assertion(assessment.model_dump(), second_step, repeat.exit_code,
                                          repeat.stdout, repeat.stderr)
                assertions = (AssertionResult(
                    assertion_id=check["id"], passed=check["passed"], expected=check["expected"],
                    observed=check["observed"], evidence=confirmation,
                ),)
                if not check["passed"]:
                    raise OracleEvidenceError("两次复现结果不一致，无法冻结故障特征。" + check["observed"])
                assessment = assessment.model_copy(update={"confirmation": confirmation})
            elif observed:
                assertions = await self._oracle.run(sandbox_id, frozen, "baseline", deadline, evidence)
                observed = all(item.passed for item in assertions)
            if observed:
                deadline.remaining_ms()
                snapshot_id = pristine or await self._sandbox.snapshot(sandbox_id)
                detail = "Original failure matched and the baseline snapshot was frozen."
                if assessment:
                    detail = (
                        f"确认同一故障，独立断言通过。已冻结第 {step} 步 {assessment.stream} 中的"
                        f"「{assessment.excerpt}」。{assessment.reason}"
                    )
                reproduction = VerificationStage(
                    status=Stage.PASSED, detail=detail,
                    assertions=assertions, artifacts=tuple(evidence),
                )
            else:
                verdict = Verdict.NOT_REPRODUCED
                detail = "The approved original failure was not reproduced."
                if assessment:
                    detail = ("独立故障断言未通过。" if assertions else "与目标故障不符。") + assessment.reason
                reproduction = VerificationStage(
                    status=Stage.FAILED, detail=detail, exit_code=exit_code,
                    assertions=assertions, artifacts=tuple(evidence),
                )
        except _BOUNDARY_ERRORS as error:
            verdict = error_verdict(error)
            status = Stage.FAILED if verdict is Verdict.ENVIRONMENT_UNSUPPORTED else Stage.INCONCLUSIVE
            failed = VerificationStage(
                error_type=type(error).__name__, exit_code=exit_code,
                status=status, detail=str(error) or "Baseline verification timed out.", artifacts=tuple(evidence),
                assertions=assertions,
            )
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
            environment_lock=getattr(self._sandbox, "baseline_lock", None),
        )
        terminal = None
        if verdict is not None:
            terminal = VerificationResult(
                verification_id=uuid4().hex, baseline_id=baseline_id, verdict=verdict,
                environment_setup=setup, baseline_reproduction=reproduction,
                fix_verification=VerificationStage(status=Stage.NOT_RUN),
                conditions=conditions(package), unverified_boundaries=_BOUNDARIES,
            )
        # Model reasoning and log excerpts belong in the run report, not the system event stream.
        message = reproduction.detail or setup.detail or "Baseline ended."
        if assessment:
            message = {
                Stage.PASSED: "已确认原故障并冻结基线。",
                Stage.FAILED: "未复现目标故障，已停止修复。",
                Stage.INCONCLUSIVE: "无法确认目标故障，已停止修复。",
            }[reproduction.status]
        await context.emit_event(RunnerEvent(
            type="verification.baseline", message=message,
            artifacts=tuple(evidence),
        ))
        if not snapshot_id and assessment and assessment.decision == "same" and not package.verification_oracle.failure_assertions:
            assessment = None
        return BaselineOutcome(
            experiment=experiment, environment_setup=setup, baseline_reproduction=reproduction,
            terminal_result=terminal, image_digest=image_digest, assessment=assessment, missing_module=missing_module,
        )


class IndependentVerifier:
    """Implementation of the shared VerificationRunner port."""

    def __init__(
        self, sandbox: SandboxProvider, artifacts: ArtifactStore, *, matcher: FailureMatcher | None = None,
    ) -> None:
        self._sandbox = sandbox
        self._artifacts = artifacts
        self._oracle = OracleFreezer(sandbox, artifacts)
        self._baseline = BaselineRunner(sandbox, artifacts, self._oracle, matcher=matcher)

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
                or (not package.verification_oracle.failure_assertions and (
                    not baseline.assessment or baseline.assessment.decision != "same"
                    or not baseline.assessment.confirmation
                ))
            ):
                raise OracleEvidenceError("The completed candidate does not match a reproduced baseline and approved package.")

            frozen = await self._oracle.freeze(package)
            # Read the current assigned candidate workspace, not an externally supplied snapshot ID.
            snapshot_id = await self._sandbox.snapshot(attempt.sandbox_id)
            if package.execution_scope.experiment and (
                snapshot_id != attempt.snapshot_id or attempt.environment_lock is None
                or attempt.environment_lock != self._sandbox.snapshot_lock(snapshot_id)
                or experiment.environment_lock != self._sandbox.baseline_lock
                or attempt.environment_lock.fixed != package.environment_spec.fixed_dependencies
            ):
                raise OracleEvidenceError("Experiment snapshot or environment lock mismatch.")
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
            detail = "All approved assertions passed." if passed else "An approved acceptance or regression assertion failed."
            # OracleFreezer already checked exact agreement between exit status and all assertions.
            exit_code = 0 if passed else 1
            if baseline.assessment:
                failure = baseline.assessment
                commands = reproduction_argv(package.reproduction_steps)[:failure.step]
                step, result, _ = await _trigger(
                    self._sandbox, self._artifacts, sandbox_id, commands, deadline, evidence, "fix.trigger",
                )
                if not trigger_fixed(failure.model_dump(), step, result.exit_code, result.stdout, result.stderr):
                    passed = False
                    exit_code = result.exit_code
                    detail = "重新执行触发命令仍出现原故障特征或命令执行失败。"
            verdict = Verdict.VERIFIED_CONDITIONAL if passed else Verdict.REPRODUCED_UNRESOLVED
            stage = VerificationStage(
                status=Stage.PASSED if passed else Stage.FAILED, exit_code=exit_code,
                detail=detail,
                assertions=assertions, artifacts=tuple(evidence),
            )
        except _BOUNDARY_ERRORS as error:
            verdict = error_verdict(error)
            if verdict is Verdict.ENVIRONMENT_UNSUPPORTED:
                setup = VerificationStage(status=Stage.FAILED, error_type=type(error).__name__, detail=str(error))
                stage = VerificationStage(status=Stage.NOT_RUN, artifacts=tuple(evidence))
            else:
                stage = VerificationStage(
                    status=Stage.INCONCLUSIVE, error_type=type(error).__name__, detail=str(error) or "Verification timed out.", artifacts=tuple(evidence),
                )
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
