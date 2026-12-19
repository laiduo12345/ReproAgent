"""Publish the structured report consumed by the API and replay exporter."""

from collections.abc import AsyncIterator

from reproagent.domain.enums import VerificationVerdict
from reproagent.domain.models import (
    ArtifactRef, IssuePackageVersion, SolutionAttempt, VerificationResult, canonical_json_bytes,
)
from reproagent.domain.ports import ArtifactStore, BaselineOutcome, RunContext, RunnerError


async def chunks(data: bytes) -> AsyncIterator[bytes]:
    yield data


def environment_changes(original, candidate, *, include_variable_values=True) -> list[str]:
    def versions(lock):
        packages = {("Debian " if f.filename.endswith(".deb") else "Python ") + f.name: f.version
                    for f in lock.files}
        return {**packages, **{"环境变量 " + key: value for key, value in lock.variables}}

    before, after = versions(original), versions(candidate)
    return [
        name if not include_variable_values and name.startswith("环境变量 ")
        else f"{name}  {before.get(name, '未设置')} → {after.get(name, '未设置')}"
        for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)
    ]


class ReportBuilder:
    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def build_report(
        self, context: RunContext, package: IssuePackageVersion, baseline: BaselineOutcome,
        attempts: tuple[SolutionAttempt, ...], results: tuple[VerificationResult, ...],
    ) -> ArtifactRef:
        experiment = baseline.experiment
        if (
            not results or context.task_id != package.task_id or context.task_id != experiment.task_id
            or context.run_id != experiment.run_id or package.reference() != experiment.package_version
            or any(item.baseline_id != experiment.baseline_id or item.run_id != context.run_id for item in attempts)
            or any(item.baseline_id != experiment.baseline_id for item in results)
            or {item.attempt_id for item in results if item.attempt_id is not None}
            != {item.attempt_id for item in attempts}
        ):
            raise RunnerError("Report inputs do not match the approved run and baseline.")
        primary = next(
            (item for item in results if item.verdict is VerificationVerdict.VERIFIED_CONDITIONAL), results[0],
        )
        payload = {
            "schema_version": 1,
            "task_id": context.task_id,
            "run_id": context.run_id,
            "baseline": experiment.model_dump(mode="json"),
            "baseline_logs": [item.model_dump(mode="json") for item in experiment.artifacts],
            "attempts": [item.model_dump(mode="json") for item in attempts],
            "primary_verification_id": primary.verification_id,
            "verifications": [item.model_dump(mode="json") for item in results],
            "replay": {
                "targets": {c.candidate_id: c.target.model_dump(mode="json") for c in package.candidates if c.target},
                "oracle": package.verification_oracle.model_dump(mode="json"),
                "environment_spec": package.environment_spec.model_dump(mode="json"),
                "reproduction_steps": package.reproduction_steps,
                "observed_behavior": package.observed_behavior,
                "failure_assessment": baseline.assessment.model_dump(mode="json") if baseline.assessment else None,
                "max_execution_ms": package.budget.max_execution_ms,
            },
        }
        if experiment.environment_lock:
            payload["environment_changes"] = {
                item.attempt_id: environment_changes(experiment.environment_lock, item.environment_lock)
                for item in attempts if item.environment_lock
            }
        return await self._artifacts.publish(chunks(canonical_json_bytes(payload)), media_type="application/json")
