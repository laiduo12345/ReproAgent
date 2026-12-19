"""Read immutable run versions and archived evidence without moving task state."""

from contextlib import closing
from reproagent.infrastructure.storage.database import connect
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from reproagent.domain.enums import RunStatus, VerificationVerdict
from reproagent.domain.models import (
    ArtifactRef, CandidateSolution, SolutionAttempt, SourceEvidence, VerificationResult, VersionRef,
)
from reproagent.domain.state_machine import NotFound

from .tasks import NOT_FOUND, Services


class ArchivedArtifact(ArtifactRef):
    available: bool
    unavailable_reason: Literal["missing", "unreadable", "mismatch"] | None


class RunSummary(BaseModel):
    task_id: str
    run_id: str
    kind: str
    status: RunStatus
    created_at: datetime
    updated_at: datetime
    verdict: VerificationVerdict | None
    confirmation_id: str | None
    source_run_id: str | None = None
    goal_version: VersionRef | None
    package_version: VersionRef | None
    selected_candidate_ids: list[str]
    report: ArchivedArtifact | None
    reproduction_package: ArchivedArtifact | None


class AttemptEvidence(BaseModel):
    attempt: SolutionAttempt
    verification: VerificationResult | None


class RunResources(BaseModel):
    cpu_millicores: int
    memory_bytes: int
    disk_bytes: int | None
    peak_cpu: int | None
    peak_memory: int | None
    peak_disk: int | None
    disk_mode: str | None
    stop: str | None


def _resources(path, task_id, run_id, snapshot):
    if not (spec := snapshot.get("environment_spec")):
        return None
    with closing(connect(path)) as db:
        cpu, memory, disk, mode, stop = db.execute("""
            SELECT max(s.peak_cpu),max(s.peak_memory),CASE WHEN max(s.peak_disk) > coalesce(r.peak_disk,-1)
                        THEN max(s.peak_disk) ELSE r.peak_disk END,
                   max(json_extract(s.quota,'$.disk_mode')),coalesce(r.resource_stop,max(s.resource_stop))
              FROM runs r LEFT JOIN sandboxes s USING(run_id,task_id)
             WHERE r.run_id=? AND r.task_id=?
        """, (run_id, task_id)).fetchone()
    return RunResources(cpu_millicores=spec["cpu_millicores"], memory_bytes=spec["memory_bytes"],
                        disk_bytes=spec.get("disk_bytes"), peak_cpu=cpu, peak_memory=memory,
                        peak_disk=disk, disk_mode=mode, stop=stop)


class RunDetail(RunSummary):
    resources: RunResources | None = None
    candidates: list[CandidateSolution]
    source_evidence: list[SourceEvidence]
    verification: VerificationResult | None
    attempts: list[AttemptEvidence]
    artifacts: list[ArchivedArtifact]


router = APIRouter(prefix="/api/tasks/{id}/runs", responses={404: NOT_FOUND})


def _archive(services: Services, values: list[dict]) -> dict[str, ArchivedArtifact]:
    refs = {}
    for value in values:
        if value:
            ref = ArtifactRef.model_validate(value)
            refs[ref.artifact_id] = ref
    reasons = services.artifacts.availability(refs)
    return {
        key: ArchivedArtifact(**ref.model_dump(), available=reasons[key] is None, unavailable_reason=reasons[key])
        for key, ref in refs.items()
    }


def _summary(row: dict, archive: dict[str, ArchivedArtifact]) -> RunSummary:
    fields = {key: row[key] for key in RunSummary.model_fields}
    for key in ("created_at", "updated_at"):
        fields[key] = datetime.fromtimestamp(row[key] / 1000, UTC)
    for key in ("report", "reproduction_package"):
        if row[key]:
            fields[key] = archive[row[key]["artifact_id"]]
    return RunSummary(**fields)


@router.get("")
def list_runs(id: str, services: Services) -> list[RunSummary]:
    rows = services.queries.runs(id)
    archive = _archive(services, [row[k] for row in rows for k in ("report", "reproduction_package")])
    return [_summary(row, archive) for row in rows]


def _verification_files(result: dict):
    for field in ("environment_setup", "baseline_reproduction", "fix_verification"):
        stage = result[field]
        yield from stage.get("artifacts", [])
        for assertion in stage.get("assertions", []):
            if assertion.get("evidence"):
                yield assertion["evidence"]


@router.get("/{run_id}")
def get_run(id: str, run_id: str, services: Services) -> RunDetail:
    row, = services.queries.runs(id, run_id)
    result, snapshot = row["result"], row["snapshot"]
    manifest = result.get("manifest")
    if manifest and (manifest.get("task_id") != id or manifest.get("run_id") != run_id
                     or manifest.get("package_version") != row["package_version"]):
        raise NotFound("The run manifest does not match this run.")

    selected = row["selected_candidate_ids"]
    candidates = {item["candidate_id"]: item for item in snapshot.get("candidates", [])}
    primary = result.get("verification")
    files = [row["report"], row["reproduction_package"], *result.get("artifacts", [])]
    if primary and manifest and primary["baseline_id"] != manifest["baseline_id"]:
        raise NotFound("The primary verification does not belong to the archived baseline.")
    if primary:
        files.extend(_verification_files(primary))
    # Match by both identities. Verification order can differ from attempt order.
    verifications = {(v["baseline_id"], v["attempt_id"]): v for v in result.get("verifications", [])
                     if v.get("attempt_id")}
    if primary and primary.get("attempt_id"):
        verifications[primary["baseline_id"], primary["attempt_id"]] = primary
    attempts = []
    for attempt in result.get("attempts", []):
        if (attempt["run_id"] != run_id or attempt["candidate_id"] not in selected
                or (manifest and attempt["baseline_id"] != manifest["baseline_id"])):
            continue
        verification = verifications.get((attempt["baseline_id"], attempt["attempt_id"]))
        attempts.append(AttemptEvidence(attempt=attempt, verification=verification))
        files.extend([attempt.get("patch"), *attempt.get("artifacts", [])])
        if verification:
            files.extend(_verification_files(verification))
    if primary and primary.get("attempt_id") and "attempts" in result and not any(
        item.attempt.attempt_id == primary["attempt_id"] and item.attempt.baseline_id == primary["baseline_id"]
        for item in attempts
    ):
        raise NotFound("The primary verification does not match a published attempt.")
    archive = _archive(services, files)
    return RunDetail(
        resources=_resources(services.tasks.path, id, run_id, snapshot),
        **_summary(row, archive).model_dump(), candidates=[candidates[k] for k in selected if k in candidates],
        source_evidence=snapshot.get("source_evidence", []), verification=primary,
        attempts=attempts, artifacts=list(archive.values()),
    )
