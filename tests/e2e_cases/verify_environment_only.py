"""Prove a variable-only repair can be submitted, verified and replayed without a patch."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from reproagent.application.verification import IndependentVerifier
from reproagent.application.verification.oracle import OracleFreezer
from reproagent.application.verification.replay import replay
from reproagent.domain.enums import RunStatus
from reproagent.domain.models import ExecutionScope, ExperimentPolicy, IssuePackageVersion, SolutionAttempt
from reproagent.domain.ports import RunContext
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from reproagent.infrastructure.storage import LocalArtifactStore, migrate

from verify_golden import approved_package, export_evidence


async def run(root):
    db = root / "tasks.sqlite3"
    migrate(db)
    store = LocalArtifactStore(db)
    case = dict(
        case_id="environment-only",
        environment=dict(base_image="python:3.11-slim-bookworm", python_minor=[3, 11]),
        baseline=dict(command=["python", "-I", "-B", "run.py"], expected_error="missing configuration"),
        reference_fix=dict(title="Configure the application", allowed_files=[], expected_stdout="ready", patch="none"),
        oracle=dict(id="mode", failure_assertions=["missing"], acceptance_assertions=["configured"],
                    regression_assertions=[]),
    )
    data = {
        "case.json": json.dumps(case).encode(),
        "run.py": b"import os\nassert os.getenv('APP_MODE') == 'ready', 'missing configuration'\nprint('ready')",
        "verification.json": b'{"schema_version":1,"script":"check.py","inputs":["run.py"]}',
        "check.py": b"""
import json, subprocess, sys
r = subprocess.run([sys.executable, '-I', '-B', 'run.py'], capture_output=True)
original = sys.argv[1] == 'baseline'
ok = (r.returncode == 1 and b'missing configuration' in r.stderr) if original else (
    r.returncode == 0 and r.stdout.strip() == b'ready')
print(json.dumps({'assertions': [{'id': 'missing' if original else 'configured', 'passed': ok}]}))
sys.exit(0 if ok else 1)
""",
    }
    original = await approved_package(store, case, data, ("reference",))
    fields = original.model_dump(exclude={"content_hash"})
    scope = ExecutionScope(experiment=ExperimentPolicy(variables=("APP_MODE",)))
    fields["execution_scope"] = scope
    package = IssuePackageVersion.freeze(**fields)

    async def emit(event):
        print(event.message, flush=True)

    context = RunContext(task_id=package.task_id, run_id=uuid4().hex, emit_event=emit)
    async with DockerSandboxProvider(artifacts=store) as provider:
        oracle = OracleFreezer(provider, store)
        raw = await oracle.input_archive(await oracle.freeze(package))
        sid = await provider.open_experiment(package.environment_spec, scope, raw, ttl_ms=120000)
        await provider.prepare_repair(sid, scope, ())
        await provider.freeze_experiment(sid)
        await provider.destroy(sid)
        verifier = IndependentVerifier(provider, store)
        baseline = await verifier.run_baseline(context, package)
        assert baseline.experiment.reproduced, baseline.terminal_result
        sid = await provider.clone(baseline.experiment.snapshot_id, scope, repair=True, ttl_ms=120000)
        await provider.prepare_repair(sid, scope, ())
        provider.configure_variable(sid, "APP_MODE", "ready")
        diff, lock = await provider.freeze_experiment(sid)
        assert not diff
        attempt = SolutionAttempt(
            run_id=context.run_id, sandbox_id=sid, candidate_id="reference", attempt_id=uuid4().hex,
            baseline_id=baseline.experiment.baseline_id, status=RunStatus.FINISHED,
            environment_lock=lock, snapshot_id=await provider.snapshot(sid),
        )
        result = await verifier.verify_attempt(context, package, baseline, attempt)
        assert result.verdict.value == "VERIFIED_CONDITIONAL", result
        await export_evidence(root, context, package, baseline, store, [attempt], [result], provider.frozen_wheelhouse)
    with ZipFile(root / "reproduction.zip") as archive:
        assert "changes.patch" not in archive.namelist()
        archive.extractall(root / "offline")
    assert replay(root / "offline")["verdict"] == result.verdict.value
    print("PASS: environment-only ZIP v2")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))
