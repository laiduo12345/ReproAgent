"""Run the approved pandas example through the real M1 verifier and Docker provider."""

import argparse
import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import tomllib
from uuid import uuid4

from reproagent.application.verification import IndependentVerifier, ReportBuilder, ReproductionPackager
from reproagent.application.verification.report import chunks
from reproagent.domain.enums import RunStatus, VerificationVerdict
from reproagent.domain.models import (
    BudgetLimits, CandidateSolution, EnvironmentSpec, ExecutionScope, IssuePackageVersion,
    OracleFile, RunManifest, SolutionAttempt, VerificationOracle, VersionRef,
)
from reproagent.domain.ports import RunContext
from reproagent.infrastructure.storage.artifacts import LocalArtifactStore
from reproagent.infrastructure.storage.database import migrate


CASE = Path(__file__).resolve().parent

# Keep the original golden checker and its frozen inputs intact. Adapt only its result format.
ADAPTER = r'''
import json
from pathlib import Path
import subprocess
import sys

root = Path(__file__).parent
result = subprocess.run(
    [sys.executable, "-I", "-B", str(root / "oracle.py"),
     "--candidate", "/workspace/reproduce.py", "--csv", str(root / "sample.csv")],
    capture_output=True, text=True,
)
if result.returncode not in (0, 1):
    raise SystemExit(2)
report = json.loads(result.stdout)
checks = report["assertions"]
assert (result.returncode == 0) == all(check["passed"] for check in checks)
if sys.argv[1] == "baseline":
    dtype = next(check["actual"] for check in checks if check["id"] == "id_dtype")
    checks = [{"id": "original_float64", "passed": dtype == "float64", "expected": "float64", "actual": dtype}]

def label(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

assertions = [
    {"id": check["id"], "passed": check["passed"],
     "expected": label(check["expected"]), "observed": label(check["actual"])}
    for check in checks
]
print(json.dumps({"assertions": assertions}, ensure_ascii=False))
raise SystemExit(0 if all(check["passed"] for check in assertions) else 1)
'''


async def approved_package(store: LocalArtifactStore, *, repaired_input: bool = False) -> IssuePackageVersion:
    config = json.loads((CASE / "case.json").read_text(encoding="utf-8"))
    sources = {name: (CASE / name).read_bytes() for name in ("reproduce.py", "sample.csv", "oracle.py")}
    if repaired_input:
        sources["reproduce.py"] = sources["reproduce.py"].replace(
            b"return pd.read_csv(path)", b'return pd.read_csv(path, dtype={"id": "Int64"})',
        )
    sources["checks.py"] = ADAPTER.encode()
    sources["verification.json"] = json.dumps({
        "schema_version": 1, "script": "checks.py", "inputs": ["reproduce.py", "sample.csv"],
    }).encode()
    files = []
    for name, data in sources.items():
        async def chunks():
            yield data

        artifact = await store.publish(chunks(), media_type="application/octet-stream")
        files.append(OracleFile(path=name, artifact=artifact))
    requirements = tomllib.loads((CASE / "uv.lock").read_text(encoding="utf-8"))["package"]
    oracle = VerificationOracle.freeze(
        oracle_id=config["oracle"]["id"], files=tuple(files), failure_assertions=("original_float64",),
        acceptance_assertions=("id_dtype", "missing_values"), regression_assertions=("non_null_integers",),
    )
    return IssuePackageVersion.freeze(
        package_id="pandas-golden", task_id="pandas-demo", version=1, created_at=datetime.now(UTC),
        goal_version=VersionRef(object_id="golden-goal", version=1, content_hash="0" * 64),
        observed_behavior=config["baseline"]["expected_error"],
        expected_behavior=config["reference_fix"]["expected_stdout"],
        reproduction_steps=("python -I -B reproduce.py",),
        environment_spec=EnvironmentSpec(
            base_image="docker.m.daocloud.io/library/python:3.11-slim-bookworm", python_version="3.11",
            dependencies=tuple(f"{item['name']}=={item['version']}" for item in requirements if "source" in item and "registry" in item["source"]),
            cpu_millicores=1000, memory_bytes=384 * 1024**2,
        ),
        execution_scope=ExecutionScope(writable_paths=("reproduce.py",), setup_network_hosts=("docker.m.daocloud.io",)),
        candidates=(CandidateSolution(
            candidate_id="reference", title="Read id as Int64", steps=("Apply reference.patch",),
            derivation="pandas fixture reference fix",
        ),),
        selected_candidate_ids=("reference",), verification_oracle=oracle,
        budget=BudgetLimits(
            max_search_rounds=1, max_iterations=1, max_execution_ms=120_000,
            sandbox_ttl_ms=180_000, max_tokens=100,
        ),
    )


async def export_run(store, wheelhouse, output, context, package, baseline, attempt, result, image_digest):
    report = await ReportBuilder(store).build_report(context, package, baseline, (attempt,), (result,))
    manifest = RunManifest(
        task_id=context.task_id, run_id=context.run_id, package_version=package.reference(),
        baseline_id=baseline.experiment.baseline_id, attempt_id=attempt.attempt_id,
        environment_spec=package.environment_spec, image_digest=image_digest,
        oracle_id=package.verification_oracle.oracle_id, oracle_bundle_hash=package.verification_oracle.bundle_hash,
        patch=attempt.patch, conditions=result.conditions, unverified_boundaries=result.unverified_boundaries,
    )
    with TemporaryDirectory(prefix="reproagent-export-") as directory:
        image = Path(directory) / "image.tar"
        await asyncio.to_thread(
            subprocess.run, ("docker", "--host", "unix:///var/run/docker.sock", "image", "save",
                             "--output", str(image), f"sha256:{image_digest}"),
            check=True, timeout=300,
        )
        archive = await ReproductionPackager(store, wheelhouse=wheelhouse, image_archive=image).build_package(
            manifest, report,
        )
    for filename, artifact in (("report.json", report), ("reproduction.zip", archive)):
        with (output / filename).open("wb") as target:
            async for chunk in store.iter_bytes(artifact.artifact_id):
                target.write(chunk)
    print(f"Published report and reproduction archive: {output}", flush=True)


async def run(wheelhouse: Path, output: Path, *, export: bool = False) -> None:
    from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider

    output.mkdir(parents=True, exist_ok=False)
    database = output / "verification.sqlite3"
    migrate(database)
    store = LocalArtifactStore(database)

    async def emit(event):
        print(event.message, flush=True)

    context = RunContext(task_id="pandas-demo", run_id=output.name, emit_event=emit)
    async with DockerSandboxProvider(wheelhouse=wheelhouse, artifacts=store) as sandbox:
        verifier = IndependentVerifier(sandbox, store)
        already_fixed = await approved_package(store, repaired_input=True)
        early = await verifier.run_baseline(context, already_fixed)
        if early.terminal_result is None or early.terminal_result.verdict != VerificationVerdict.NOT_REPRODUCED:
            raise RuntimeError(f"Expected the baseline to terminate before repair: {early.terminal_result}")
        (output / "baseline-not-reproduced.json").write_text(
            early.terminal_result.model_dump_json(indent=2), encoding="utf-8",
        )
        print("Negative baseline: NOT_REPRODUCED; no repair attempted.", flush=True)

        package = await approved_package(store)
        baseline = await verifier.run_baseline(context, package)
        snapshot_id = baseline.experiment.snapshot_id
        if snapshot_id is None:
            raise RuntimeError(f"The golden failure was not reproduced: {baseline.terminal_result}")
        sandbox_id = await sandbox.clone(snapshot_id, package.execution_scope, ttl_ms=package.budget.sandbox_ttl_ms)
        try:
            await sandbox.apply_patch(sandbox_id, (CASE / "reference.patch").read_bytes())
            patch = None
            if export:
                patch = await store.publish(
                    chunks(await sandbox.export_diff(sandbox_id)), media_type="text/x-diff",
                )
            attempt = SolutionAttempt(
                attempt_id="golden-reference", baseline_id=baseline.experiment.baseline_id,
                candidate_id="reference", run_id=context.run_id, sandbox_id=sandbox_id, status=RunStatus.FINISHED,
                patch=patch,
            )
            result = await verifier.verify_attempt(context, package, baseline, attempt)
        finally:
            await sandbox.destroy(sandbox_id)
        (output / "verification-result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
        if result.verdict is not VerificationVerdict.VERIFIED_CONDITIONAL:
            raise RuntimeError(f"Expected conditional verification: {result}")
        print(f"{result.verdict}: {len(result.fix_verification.assertions)}/3. Evidence: {output}", flush=True)
        if export:
            await export_run(
                store, wheelhouse, output, context, package, baseline, attempt, result,
                sandbox.snapshot_image_digest(snapshot_id),
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheelhouse", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=CASE.parents[2] / "var" / "issue25-verification" / uuid4().hex)
    parser.add_argument("--export-reproduction", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.wheelhouse, args.output, export=args.export_reproduction))
