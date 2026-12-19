
"""Publish a reviewable plan, then run and report the approved experiments."""

from dataclasses import dataclass, replace
from uuid import uuid4

from reproagent.application.blocker_research import BlockerResearch
from reproagent.application.failure_analysis import failed_stages
from reproagent.domain.enums import ExecutionStage, RunStatus, VerificationStageStatus, VerificationVerdict
from reproagent.domain.execution_events import ExecutionActivity
from reproagent.domain.models import (
    ArtifactRef,
    GoalCardVersion,
    IssuePackageVersion,
    OracleSpec,
    PlanDraft,
    RunManifest,
    SolutionAttempt,
    VerificationResult,
    VerificationStage,
)
from reproagent.domain.ports import (
    BudgetDimension,
    ExecutionBlocker,
    ExecutionRunner,
    ExecutionOutcome,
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
from reproagent.domain.research_outcome import ExecutionResearchSource, ResearchStatus
from reproagent.infrastructure.mcp.inputs import redact


@dataclass(frozen=True, slots=True)
class RunOutput:
    verification: VerificationResult
    report: ArtifactRef
    reproduction_package: ArtifactRef
    manifest: RunManifest
    attempts: tuple[SolutionAttempt, ...]
    verifications: tuple[VerificationResult, ...]
    blocker_research: BlockerResearch | None = None

    def payload(self) -> dict:
        return {
            "verification": self.verification.model_dump(mode="json"),
            "report": self.report.model_dump(mode="json"),
            "reproduction_package": self.reproduction_package.model_dump(mode="json"),
            "manifest": self.manifest.model_dump(mode="json"),
            "artifacts": [item.model_dump(mode="json") for item in self.manifest.artifacts],
            "attempts": [item.model_dump(mode="json") for item in self.attempts],
            "verifications": [item.model_dump(mode="json") for item in self.verifications],
            **({"blocker_research": self.blocker_research.model_dump(mode="json")} if self.blocker_research else {}),
        }


@dataclass(frozen=True, slots=True)
class ResearchWork:
    status: ResearchStatus
    result: ResearchResult
    draft: PlanDraft | None = None
    exhausted_dimension: BudgetDimension | None = None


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

    def analyzes_failures(self) -> bool:
        return hasattr(self.research, "autonomous") and self.research.autonomous(bind=False) is True

    async def draft_plan(self, context: RunContext, goal: GoalCardVersion) -> ResearchWork:
        limits = context.approved_budget or goal.budget
        if not limits.research_round_limit:
            return ResearchWork("budget_exhausted", ResearchResult(evidence=(), candidates=()))
        result = await self.research.research(context, goal)
        if result.budget_exhausted:
            # Feedback can use its final search without making another reservation.
            dimension = "search_rounds" if context.research_feedback else None
            return ResearchWork("budget_exhausted", result, exhausted_dimension=dimension)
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

    async def draft_after_blocker(
        self, context: RunContext, goal: GoalCardVersion, package: IssuePackageVersion, blocker: ExecutionBlocker,
    ) -> ResearchWork:
        autonomous = self.analyzes_failures()
        if goal.specified_solution is not None and not autonomous:
            return ResearchWork("needs_input", ResearchResult(evidence=(), candidates=(), questions=(
                "指定方法执行受阻。请补充实现条件，或重新确认其他方法。",
            )))
        # Raw agent command logs stay private. Only independent measurements and the submitted
        # patch are eligible for masked, task-bound reads during autonomous failure analysis.
        allowed = {key for d in blocker.diagnostics if d.get("failure_kind") or d.get("kind") == "baseline_reproduction"
                   for key in (*d.get("logs", ()), d.get("patch_artifact"))}
        evidence = tuple(ref for ref in blocker.artifacts if autonomous and ref.artifact_id in allowed)
        summary = ("Independent verification failed." if blocker.kind == "verification_failed"
                   else "The approved candidate was blocked during execution.")
        blocker = replace(blocker, description=summary, artifacts=evidence)
        result = await self.research.research_blocker(replace(context, confirmed_goal=goal), package, blocker)
        if result.analysis_only:
            return ResearchWork("analyzed", result)
        if result.budget_exhausted:
            return ResearchWork("budget_exhausted", result, exhausted_dimension="search_rounds")
        if not result.candidates:
            return ResearchWork("not_found" if result.no_solution else "needs_input", result)
        if autonomous:
            if not (result.oracle_draft and result.environment_spec and result.reproduction_steps and result.proposed_scope):
                raise RunnerError("A complete revised draft is required.")
            oracle = result.oracle_draft
        else:
            oracle = OracleSpec.model_validate(package.verification_oracle.model_dump(include=set(OracleSpec.model_fields)))
        draft = PlanDraft.freeze(
            draft_id=package.package_id, task_id=package.task_id, version=package.version + 1,
            goal_version=package.goal_version, observed_behavior=package.observed_behavior,
            expected_behavior=package.expected_behavior,
            reproduction_steps=result.reproduction_steps if autonomous else package.reproduction_steps,
            environment_spec=result.environment_spec if autonomous else package.environment_spec,
            source_evidence=result.evidence, candidates=result.candidates,
            execution_scope=result.proposed_scope if autonomous else package.execution_scope,
            budget=package.budget if result.supplemented else (context.approved_budget or package.budget),
            verification_oracle=oracle,
        )
        return ResearchWork("reviewable", result, draft)

    async def execute(self, context: RunContext, package: IssuePackageVersion) -> RunOutput:
        saved = {r.candidate_id: r for r in package.verification_oracle.recheck}
        if saved:
            await self.sandbox.prepare_recheck(package)
        elif package.execution_scope.experiment:
            await self.execution.prepare_environment(context, package)
        baseline = await self.verification.run_baseline(context, package)
        if not saved and package.execution_scope.experiment and baseline.missing_module:
            # A missing import before the target fault may be an incomplete setup. Give the
            # agent one bounded retry with the same approved scope and cumulative budgets.
            await context.emit_event(RunnerEvent.progress(
                "retry", "触发脚本缺少依赖，将补齐环境后重试。", status="warning",
            ))
            await self.execution.prepare_environment(context, package, missing=baseline.missing_module)
            baseline = await self.verification.run_baseline(context, package)
        attempts: list[SolutionAttempt] = []
        results: list[VerificationResult] = []
        blockers: list[ExecutionBlocker] = []
        if baseline.terminal_result is not None:
            results.append(baseline.terminal_result)
        else:
            snapshot = baseline.experiment.snapshot_id
            if not baseline.experiment.reproduced or snapshot is None:
                raise RunnerError("The baseline did not provide a reproduced snapshot or a terminal result.")
            context = replace(context, baseline_failure=baseline.assessment)
            titles = {item.candidate_id: item.title for item in package.candidates}
            for index, candidate_id in enumerate(package.selected_candidate_ids, 1):
                # The first repair round starts with provisioning the candidate workspace.
                if not saved and context.charge_iteration is not None:
                    await context.charge_iteration(candidate_id, 1)
                title = " ".join(redact(titles[candidate_id]).split())[:160]
                attempt_id = uuid4().hex
                candidate = ExecutionActivity(
                    kind="stage", status="started", attempt_id=attempt_id, candidate_id=candidate_id,
                    candidate_title=title, candidate_index=index, candidate_count=len(package.selected_candidate_ids),
                    recheck=bool(saved),
                )
                await context.emit_event(RunnerEvent(
                    activity=candidate,
                    type=ExecutionStage.SOLUTION_EXECUTION, message=(
                        f"复用已冻结的修复，仅重新验证 · {title}" if saved else f"正在执行修复方案 · {title}"
                    ),
                ))
                if saved:
                    repair = saved[candidate_id]
                    sandbox_id, restored = await self.sandbox.restore_repair(package, repair)
                else:
                    sandbox_id = await self.sandbox.clone(
                        snapshot, package.execution_scope, ttl_ms=package.budget.sandbox_ttl_ms, repair=True,
                    )
                try:
                    attempt = SolutionAttempt(
                        attempt_id=attempt_id,
                        baseline_id=baseline.experiment.baseline_id,
                        candidate_id=candidate_id,
                        run_id=context.run_id,
                        sandbox_id=sandbox_id,
                        status=RunStatus.RUNNING,
                    )
                    if saved:
                        outcome = ExecutionOutcome(attempt=attempt.model_copy(update={
                            "snapshot_id": restored, "patch": repair.patch,
                            "environment_lock": repair.candidate, "status": RunStatus.FINISHED,
                            "artifacts": (repair.patch,) if repair.patch else (),
                        }))
                    else:
                        outcome = await self.execution.run_attempt(context, package, attempt)
                    sandbox_id = outcome.attempt.sandbox_id
                    attempts.append(outcome.attempt)
                    if outcome.blocker is None:
                        await context.emit_event(RunnerEvent(
                            type=ExecutionStage.INDEPENDENT_VERIFICATION,
                            activity=candidate.model_copy(update={"step_id": uuid4().hex}),
                            message=f"正在独立验证修复方案 · {title}",
                        ))
                        result = await self.verification.verify_attempt(
                            context, package, baseline, outcome.attempt,
                        )
                        if result.verdict == VerificationVerdict.REPRODUCED_UNRESOLVED:
                            stage = result.fix_verification
                            blockers.append(ExecutionBlocker(
                                attempt_id=attempt.attempt_id, description=stage.detail or "Independent verification failed.",
                                artifacts=stage.artifacts, kind="verification_failed",
                            ))
                    else:
                        if (
                            outcome.blocker.attempt_id != attempt.attempt_id or outcome.attempt.attempt_id != attempt.attempt_id
                            or not set(outcome.blocker.artifacts) <= set(outcome.attempt.artifacts)
                        ):
                            raise RunnerError("Execution blocker or its evidence does not belong to the current attempt.")
                        blockers.append(outcome.blocker)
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
                    verification = result.fix_verification
                    status = {
                        VerificationStageStatus.PASSED: "completed",
                        VerificationStageStatus.FAILED: "failed",
                        VerificationStageStatus.NOT_RUN: "skipped",
                        VerificationStageStatus.INCONCLUSIVE: "warning",
                    }[verification.status]
                    checks = verification.assertions
                    await context.emit_event(RunnerEvent.progress(
                        "attempt_result", {
                            "completed": "方案已在当前条件下通过独立验证。",
                            "failed": "独立验证未通过。", "warning": "独立验证的证据不足。",
                            "skipped": "修复受阻，未执行独立验证。" if outcome.blocker else "未执行独立检查。",
                        }[status],
                        status=status, verdict=result.verdict,
                        passed=sum(item.passed for item in checks) if checks else None,
                        total=len(checks) or None, exit_code=verification.exit_code,
                    ))
                    results.append(result)
                finally:
                    await self.sandbox.destroy(sandbox_id)

        await context.emit_event(RunnerEvent.progress(
            "report", "正在汇总验证证据并生成报告。", status="started",
        ))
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
            schema_version=3 if oracle.public_inputs else (2 if package.execution_scope.experiment else 1),
            input_disk_bytes=self.sandbox.input_limit if oracle.public_inputs else None,
            baseline_lock=baseline.experiment.environment_lock,
            candidate_lock=chosen.environment_lock if chosen else None,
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
        followup = None
        if any(r.verdict != VerificationVerdict.VERIFIED_CONDITIONAL for r in results) and self.analyzes_failures():
            followup = failed_stages(package, context.run_id, results, attempts, blockers)
        elif primary.verdict != VerificationVerdict.VERIFIED_CONDITIONAL and blockers:
            blocker = replace(blockers[0], source_run_id=context.run_id)
            followup = BlockerResearch(package_version=package.reference(), blocker=blocker,
                                       source=ExecutionResearchSource(run_id=context.run_id, attempt_id=blocker.attempt_id,
                                                                      kind=blocker.kind))
        return RunOutput(primary, report, reproduction_package, manifest, tuple(attempts), tuple(results), followup)
