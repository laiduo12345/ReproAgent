"""Project one run's failed stages into bounded, untrusted research evidence."""
import re

from reproagent.domain.enums import VerificationStageStatus as Status, VerificationVerdict as Verdict
from reproagent.domain.ports import ExecutionBlocker
from reproagent.domain.research_outcome import ExecutionResearchSource
from reproagent.infrastructure.mcp.inputs import redact

from .blocker_research import BlockerResearch


def _summary(value: str | None) -> str | None:
    if not value:
        return None
    text = redact(value)
    text = re.sub(r"(?i)(?:[a-z]:[\\/]|/(?:home|users|mnt|tmp|root|var)/)\S+", "[path]", text)
    text = re.sub(r"\S+@\S+", "[email]", text)
    return " ".join(text.split())[:360]


def handoff(package, run_id, blocker):
    return BlockerResearch(
        package_version=package.reference(),
        source=ExecutionResearchSource(run_id=run_id, attempt_id=blocker.attempt_id, kind=blocker.kind),
        blocker=blocker,
    )


def infrastructure_failure(package, run_id, error, stage):
    return handoff(package, run_id, ExecutionBlocker(
        source_run_id=run_id, attempt_id=None, kind="infrastructure", description=error,
        diagnostics=({"stage": stage, "error_type": error, "exit_code": None, "assertions": []},),
    ))


def failed_stages(package, run_id, results, attempts, blockers):
    by_attempt = {a.attempt_id: a for a in attempts}
    by_candidate = {c.candidate_id: c for c in package.candidates}
    blocked = {b.attempt_id: b for b in blockers if b.kind == "candidate_blocked"}
    diagnostics = []
    evidence = []
    repairs = []
    for result in results:
        if result.verdict == Verdict.VERIFIED_CONDITIONAL:
            continue
        attempt = by_attempt.get(result.attempt_id)
        if result.environment_setup.status in (Status.FAILED, Status.INCONCLUSIVE):
            kind, stage = "environment_setup", result.environment_setup
        elif not attempt:
            kind, stage = "baseline_reproduction", result.baseline_reproduction
        else:
            kind = "candidate_blocked" if attempt.attempt_id in blocked else "verification_failed"
            stage = result.fix_verification
        diagnostic = dict(
            kind=kind, stage={"candidate_blocked": "solution_execution",
                              "verification_failed": "independent_verification"}.get(kind, kind),
            verdict=result.verdict.value, error_type=stage.error_type,
            exit_code=stage.exit_code, summary=_summary(stage.detail),
            assertions=[dict(id=_summary(a.assertion_id), expected=_summary(a.expected), observed=_summary(a.observed))
                        for a in stage.assertions if not a.passed][:12],
        )
        if kind == "baseline_reproduction" and not stage.failure_kind:
            diagnostic["logs"] = [a.artifact_id for a in stage.artifacts]
            evidence.extend(stage.artifacts)
        if stage.failure_kind:
            diagnostic["failure_kind"] = stage.failure_kind
            diagnostic["system_passed"] = [a.assertion_id for a in stage.assertions if a.layer == "system" and a.passed]
            diagnostic["logs"] = [a.artifact_id for a in stage.artifacts]
            evidence.extend(stage.artifacts)
            if stage.frozen_repair:
                repairs.append(stage.frozen_repair)
            if attempt and attempt.patch:
                diagnostic["patch_artifact"] = attempt.patch.artifact_id
                evidence.append(attempt.patch)
        if attempt:
            diagnostic.update(
                attempt_id=attempt.attempt_id, candidate_id=attempt.candidate_id,
                proposed_steps=[_summary(s) for s in by_candidate[attempt.candidate_id].steps[:8]],
                patch={"bytes": attempt.patch.size_bytes, "sha256": attempt.patch.sha256} if attempt.patch else None,
            )
            if attempt.attempt_id in blocked:
                operations = blocked[attempt.attempt_id].diagnostics
                diagnostic["operations"] = [
                    {k: v for k, v in op.items() if k in {"round", "added", "removed", "exit_code"} and type(v) is int}
                    | {"operation": op["operation"]} for op in operations
                    if op.get("operation") in ("apply_patch", "check", "syntax_check", "exec_cmd")
                ]
                for op in operations:
                    if type(op.get("exit_code")) is int:
                        diagnostic["exit_code"] = op["exit_code"]
                    if op.get("error_type"):
                        diagnostic["error_type"] = _summary(op["error_type"])
        diagnostics.append(diagnostic)
    if not diagnostics:
        return None
    return handoff(package, run_id, ExecutionBlocker(
        attempt_id=diagnostics[0].get("attempt_id"), source_run_id=run_id, kind=diagnostics[0]["kind"],
        description="Execution diagnostics", diagnostics=tuple(diagnostics),
        verified_candidate_ids=tuple(by_attempt[r.attempt_id].candidate_id for r in results
                                     if r.verdict == Verdict.VERIFIED_CONDITIONAL and r.attempt_id in by_attempt),
        repairs=tuple(repairs),
        artifacts=tuple(dict.fromkeys([*evidence, *(ref for blocker in blockers for ref in blocker.artifacts)])),
    ))
