"""Replay the two M2 golden cases through the real Docker provider and independent verifier."""

import argparse
import asyncio
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import shlex
from uuid import uuid4

from reproagent.application.verification import IndependentVerifier, ReportBuilder, ReproductionPackager
from reproagent.application.verification.evidence import publish_command
from reproagent.application.verification.report import chunks
from reproagent.domain.enums import RunStatus
from reproagent.domain.models import (
    BudgetLimits, CandidateSolution, EnvironmentSpec, ExecutionScope, IssuePackageVersion, OracleFile,
    RunManifest, SolutionAttempt, VerificationOracle, VersionRef, canonical_json_sha256,
)
from reproagent.domain.ports import RunContext
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from reproagent.infrastructure.storage import LocalArtifactStore, migrate


ROOT = Path(__file__).resolve().parent
CASES = ("case_numpy_opencv_compat", "case_encoding_or_config")


def frozen_files(directory):
    """Check the committed manifest before publishing any bytes to the artifact store."""
    manifest = json.loads((directory / "oracle-manifest.json").read_bytes())
    files = manifest["files"]
    if canonical_json_sha256(files) != manifest["bundle_hash"]:
        raise ValueError("Oracle manifest hash mismatch")
    data = {}
    for item in files:
        name = item["path"]
        if Path(name).name != name:
            raise ValueError("Expected a flat golden case directory")
        content = (directory / name).read_bytes()
        if sha256(content).hexdigest() != item["sha256"]:
            raise ValueError(f"Frozen asset changed: {name}")
        data[name] = content
    case = json.loads(data["case.json"])
    layout = json.loads(data["verification.json"])
    expected = {"case.json", "verification.json", case["oracle"]["script"], case["entrypoint"], case["input"]}
    if (case["case_id"] != directory.name or manifest["oracle_id"] != case["oracle"]["id"]
            or set(data) != expected or len(files) != len(expected)
            or layout["script"] != case["oracle"]["script"]
            or layout["inputs"] != [case["entrypoint"], case["input"]]):
        raise ValueError("Inconsistent golden case manifest")
    return case, data


async def approved_package(store, case, data, order):
    files = []
    for name, content in data.items():
        artifact = await store.publish(chunks(content), media_type="application/octet-stream")
        files.append(OracleFile(path=name, artifact=artifact))
    spec = case["oracle"]
    oracle = VerificationOracle.freeze(
        oracle_id=spec["id"], files=tuple(files), failure_assertions=tuple(spec["failure_assertions"]),
        acceptance_assertions=tuple(spec["acceptance_assertions"]),
        regression_assertions=tuple(spec["regression_assertions"]),
    )
    environment = case["environment"]
    return IssuePackageVersion.freeze(
        package_id=case["case_id"], task_id=case["case_id"], version=1, created_at=datetime.now(UTC),
        goal_version=VersionRef(object_id="golden-goal", version=1, content_hash=sha256(data["case.json"]).hexdigest()),
        observed_behavior=case["baseline"]["expected_error"],
        expected_behavior=case["reference_fix"]["expected_stdout"],
        reproduction_steps=(shlex.join(case["baseline"]["command"]),),
        environment_spec=EnvironmentSpec(
            base_image=environment["base_image"], python_version=".".join(map(str, environment["python_minor"])),
            cpu_millicores=1000, memory_bytes=384 * 1024**2,
        ),
        execution_scope=ExecutionScope(writable_paths=tuple(case["reference_fix"]["allowed_files"])),
        candidates=tuple(CandidateSolution(
            candidate_id=name, title=case[name + "_fix"]["title"],
            steps=(f"Apply {case[name + '_fix']['patch']}",), derivation=case["case_id"],
        ) for name in order),
        selected_candidate_ids=order, verification_oracle=oracle,
        budget=BudgetLimits(
            max_search_rounds=1, max_iterations=1, max_execution_ms=60_000, sandbox_ttl_ms=120_000, max_tokens=100,
        ),
    )


async def apply_candidate(sandbox, store, sid, directory, case, fix):
    if await sandbox.export_diff(sid):
        raise RuntimeError("Candidate did not start from a clean baseline")
    await sandbox.apply_patch(sid, (directory / fix["patch"]).read_bytes())
    diff = await sandbox.export_diff(sid)
    if not diff:
        raise RuntimeError(f"Empty patch: {fix['patch']}")
    patch = await store.publish(chunks(diff), media_type="text/x-diff")
    command = tuple(case["baseline"]["command"])
    output = await sandbox.exec_cmd(sid, command, timeout_ms=30_000)
    log = await publish_command(store, "candidate.trigger", command, output)
    if (output.truncated or output.exit_code != fix["expected_exit_code"]
            or output.stdout.decode().strip() != fix["expected_stdout"]):
        raise RuntimeError(f"Unexpected patched trigger for {fix['patch']}: {output}")
    return patch, log


async def run_order(directory, output, *, reverse=False):
    case, data = frozen_files(directory)
    order = ("reference", "alternative") if "alternative_fix" in case else ("reference",)
    if reverse:
        order = order[::-1]
    output.mkdir(parents=True, exist_ok=False)
    database = output / "verification.sqlite3"
    migrate(database)
    store = LocalArtifactStore(database)
    package = await approved_package(store, case, data, order)

    async def emit(event):
        print(event.message, flush=True)

    context = RunContext(task_id=package.task_id, run_id=uuid4().hex, emit_event=emit)
    attempts, results = [], []
    async with DockerSandboxProvider(artifacts=store) as sandbox:
        verifier = IndependentVerifier(sandbox, store)
        baseline = await verifier.run_baseline(context, package)
        if not baseline.experiment.reproduced:
            raise RuntimeError(f"Expected the original failure: {baseline.terminal_result}")
        for name in package.selected_candidate_ids:
            fix = case[name + "_fix"]
            sid = await sandbox.clone(
                baseline.experiment.snapshot_id, package.execution_scope, ttl_ms=package.budget.sandbox_ttl_ms,
            )
            patch, log = await apply_candidate(sandbox, store, sid, directory, case, fix)
            attempt = SolutionAttempt(
                attempt_id=uuid4().hex, baseline_id=baseline.experiment.baseline_id, candidate_id=name,
                run_id=context.run_id, sandbox_id=sid, status=RunStatus.FINISHED, patch=patch, artifacts=(log,),
            )
            result = await verifier.verify_attempt(context, package, baseline, attempt)
            checks = [item.passed for item in result.fix_verification.assertions]
            if result.verdict.value != fix["expected_verdict"] or checks != fix["assertion_results"]:
                raise RuntimeError(f"Unexpected independent verdict for {name}: {result}")
            print(f"{directory.name} {name}: {result.verdict.value} {checks} patch={patch.sha256}", flush=True)
            attempts.append(attempt)
            results.append(result)
    if len({a.sandbox_id for a in attempts}) != len(attempts):
        raise RuntimeError("Candidates shared a sandbox")
    await export_evidence(output, context, package, baseline, store, attempts, results)
    return {a.candidate_id: (a.patch.sha256, r.verdict) for a, r in zip(attempts, results, strict=True)}


async def export_evidence(output, context, package, baseline, store, attempts, results):
    report = await ReportBuilder(store).build_report(context, package, baseline, tuple(attempts), tuple(results))
    primary = package.selected_candidate_ids.index("reference")
    manifest = RunManifest(
        task_id=context.task_id, run_id=context.run_id, package_version=package.reference(),
        baseline_id=baseline.experiment.baseline_id, attempt_id=attempts[primary].attempt_id,
        environment_spec=package.environment_spec, image_digest=baseline.image_digest,
        oracle_id=package.verification_oracle.oracle_id, oracle_bundle_hash=package.verification_oracle.bundle_hash,
        patch=attempts[primary].patch, conditions=results[primary].conditions,
        unverified_boundaries=results[primary].unverified_boundaries,
    )
    archive = await ReproductionPackager(store).build_package(manifest, report)
    for name, artifact in (("report.json", report), ("reproduction.zip", archive)):
        with (output / name).open("wb") as target:
            async for block in store.iter_bytes(artifact.artifact_id):
                target.write(block)


async def run(output, cases):
    output.mkdir(parents=True, exist_ok=False)
    for name in cases:
        directory = ROOT / name
        first = await run_order(directory, output / name / "first")
        second = await run_order(directory, output / name / "second", reverse=True)
        if first != second:
            raise RuntimeError(f"Order-dependent patch or verdict in {name}")
    print(f"PASS: {', '.join(cases)}. Evidence: {output}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.output, (args.case,) if args.case else CASES))
