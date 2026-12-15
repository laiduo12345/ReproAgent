
"""Publish a reviewable plan, then run and report the approved experiments."""

from dataclasses import dataclass
from uuid import uuid4

from reproagent.domain.enums import ExecutionStage, RunStatus, VerificationStageStatus, VerificationVerdict
from reproagent.domain.models import (
    ArtifactRef,
    GoalCardVersion,
    IssuePackageVersion,
    PlanDraft,
    RunManifest,
    SolutionAttempt,
    VerificationResult,
    VerificationStage,
)
from reproagent.domain.ports import (
    ExecutionRunner,
    ReportBuilder,
    ReproductionPackager,
    ResearchRunner,
    ResearchResult,
    RunContext,
    RunnerError,
    RunnerEvent,
    SandboxProvider,
    VerificationRunner,
)
from reproagent.domain.research_outcome import ResearchStatus


@dataclass(frozen=True, slots=True)
class RunOutput:
    verification: VerificationResult
    report: ArtifactRef
    reproduction_package: ArtifactRef
    manifest: RunManifest
    attempts: tuple[SolutionAttempt, ...]
    verifications: tuple[VerificationResult, ...]

    def payload(self) -> dict:
        return {
            "verification": self.verification.model_dump(mode="json"),
            "report": self.report.model_dump(mode="json"),
            "reproduction_package": self.reproduction_package.model_dump(mode="json"),
            "manifest": self.manifest.model_dump(mode="json"),
            "artifacts": [item.model_dump(mode="json") for item in self.manifest.artifacts],
            "attempts": [item.model_dump(mode="json") for item in self.attempts],
            "verifications": [item.model_dump(mode="json") for item in self.verifications],
        }


@dataclass(frozen=True, slots=True)
class ResearchWork:
    status: ResearchStatus
    result: ResearchResult
    draft: PlanDraft | None = None


class Workflow:
    def __init__(
        self,
        *,
        research: ResearchRunner,
        execution: ExecutionRunner,
        sandbox: SandboxProvider,
        verification: VerificationRunner,
        reports: ReportBuilder,
        packager: ReproductionPackager,
    ) -> None:
        self.research = research
        self.execution = execution
        self.sandbox = sandbox
        self.verification = verification
        self.reports = reports
        self.packager = packager

    async def draft_plan(self, context: RunContext, goal: GoalCardVersion) -> ResearchWork:
        limits = context.approved_budget or goal.budget
        if not limits.research_round_limit:
            return ResearchWork("budget_exhausted", ResearchResult(evidence=(), candidates=()))
        result = await self.research.research(context, goal)
        if result.budget_exhausted:
            return ResearchWork("budget_exhausted", result)
        if not result.candidates and result.no_solution:
            return ResearchWork("not_found", result)
        if (
            not goal.observed_behavior.value or not goal.expected_behavior.value
            or not result.environment_spec or not result.proposed_scope or not result.oracle_draft
            or not result.reproduction_steps or not result.candidates
        ):
            if result.questions:
                return ResearchWork("needs_input", result)
            raise RunnerError("Research did not provide the fields required for a reviewable plan.")
        draft = PlanDraft.freeze(
            draft_id=f"plan-{goal.goal_id}",
            task_id=goal.task_id,
            version=goal.version,
            goal_version=goal.reference(),
            observed_behavior=goal.observed_behavior.value,
            expected_behavior=goal.expected_behavior.value,
            reproduction_steps=result.reproduction_steps,
            environment_spec=result.environment_spec,
            source_evidence=result.evidence,
            candidates=result.candidates,
            execution_scope=result.proposed_scope,
            budget=limits,
            verification_oracle=result.oracle_draft,
        )
        return ResearchWork("reviewable", result, draft)

    async def execute(self, context: RunContext, package: IssuePackageVersion) -> RunOutput:
        baseline = await self.verification.run_baseline(context, package)
        attempts: list[SolutionAttempt] = []
        results: list[VerificationResult] = []
        if baseline.terminal_result is not None:
            results.append(baseline.terminal_result)
        else:
            snapshot = baseline.experiment.snapshot_id
            if not baseline.experiment.reproduced or snapshot is None:
                raise RunnerError("The baseline did not provide a reproduced snapshot or a terminal result.")
            for candidate_id in package.selected_candidate_ids:
                # The first repair round starts with provisioning the candidate workspace.
                if context.charge_iteration is not None:
                    await context.charge_iteration(candidate_id, 1)
                await context.emit_event(RunnerEvent(
                    type=ExecutionStage.SOLUTION_EXECUTION, message=f"Executing candidate {candidate_id}.",
                ))
                sandbox_id = await self.sandbox.clone(
                    snapshot, package.execution_scope, ttl_ms=package.budget.sandbox_ttl_ms,
                )
                try:
                    attempt = SolutionAttempt(
                        attempt_id=uuid4().hex,
                        baseline_id=baseline.experiment.baseline_id,
                        candidate_id=candidate_id,
                        run_id=context.run_id,
                        sandbox_id=sandbox_id,
                        status=RunStatus.RUNNING,
                    )
                    outcome = await self.execution.run_attempt(context, package, attempt)
                    attempts.append(outcome.attempt)
                    if outcome.blocker is None:
                        await context.emit_event(RunnerEvent(
                            type=ExecutionStage.INDEPENDENT_VERIFICATION,
                            message=f"Verifying candidate {candidate_id}.",
                        ))
                        result = await self.verification.verify_attempt(
                            context, package, baseline, outcome.attempt,
                        )
                    else:
                        result = VerificationResult(
                            verification_id=uuid4().hex,
                            baseline_id=attempt.baseline_id,
                            attempt_id=attempt.attempt_id,
                            verdict=VerificationVerdict.INCONCLUSIVE,
                            environment_setup=baseline.environment_setup,
                            baseline_reproduction=baseline.baseline_reproduction,
                            fix_verification=VerificationStage(
                                status=VerificationStageStatus.NOT_RUN,
                                detail=outcome.blocker.description,
                                artifacts=outcome.blocker.artifacts,
                            ),
                        )
                    results.append(result)
                finally:
                    await self.sandbox.destroy(sandbox_id)

        report = await self.reports.build_report(
            context, package, baseline, tuple(attempts), tuple(results),
        )
        # Preserve selection order for equally ranked results and retain every individual verdict.
        primary = next(
            (item for item in results if item.verdict is VerificationVerdict.VERIFIED_CONDITIONAL),
            results[0],
        )
        chosen = next((attempt for attempt in attempts if attempt.attempt_id == primary.attempt_id), None)
        oracle = package.verification_oracle
        manifest = RunManifest(
            task_id=context.task_id,
            run_id=context.run_id,
            package_version=package.reference(),
            baseline_id=baseline.experiment.baseline_id,
            attempt_id=primary.attempt_id,
            environment_spec=package.environment_spec,
            image_digest=baseline.image_digest,
            oracle_id=oracle.oracle_id,
            oracle_bundle_hash=oracle.bundle_hash,
            patch=chosen.patch if chosen else None,
            artifacts=(
                *baseline.experiment.artifacts,
                *(item.artifact for item in oracle.files),
                *(chosen.artifacts if chosen else ()),
            ),
            conditions=primary.conditions,
            unverified_boundaries=primary.unverified_boundaries,
        )
        reproduction_package = await self.packager.build_package(manifest, report)
        return RunOutput(primary, report, reproduction_package, manifest, tuple(attempts), tuple(results))
