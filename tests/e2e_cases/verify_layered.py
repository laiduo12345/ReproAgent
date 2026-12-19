"""Docker integration: rule crash, approval of a rule-only revision, exploration and offline replay."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from reproagent.application.agents.terminals import ObservationDraft
from reproagent.application.verification import IndependentVerifier, ReportBuilder, ReproductionPackager
from reproagent.application.verification.oracle import OracleFreezer
from reproagent.application.verification.replay import replay
from reproagent.application.verification.report import chunks
from reproagent.domain.enums import RunStatus
from reproagent.domain.models import (
    BusinessRule, ChangeTarget, ExecutionScope, ExperimentPolicy, FailureAssessment,
    IssuePackageVersion, OracleFile, SolutionAttempt, VerificationOracle,
)
from reproagent.domain.ports import RunContext
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from reproagent.infrastructure.storage import LocalArtifactStore, migrate
from reproagent.worker.workflow import Workflow
from verify_golden import approved_package


class Matcher:
    async def assess(self, package, step, result, log):
        assert b"missing configuration" in result.stderr and result.exit_code == 1
        return FailureAssessment(decision="same", reason="missing config", stream="stderr",
                                 excerpt="AssertionError: missing configuration", step=step,
                                 exit_code=1, evidence=log)


async def supplement(context, package, sample):
    assert sample["stdout"].startswith("value=")
    return ObservationDraft(reason="Parse value after the delimiter.",
                            observed="def observed(stdout, stderr): return [int(stdout.split('=')[1])]")


async def run(root):
    db = root / "tasks.sqlite3"
    migrate(db)
    store = LocalArtifactStore(db)
    case = dict(
        case_id="layered",
        environment=dict(base_image="python:3.11-slim-bookworm", python_minor=[3, 11]),
        baseline=dict(command=["python", "run.py"], expected_error="missing configuration"),
        reference_fix=dict(title="Set mode", allowed_files=[], expected_stdout="six squared", patch="none"),
        oracle=dict(id="mode", failure_assertions=[], acceptance_assertions=["business.1"], regression_assertions=[]),
    )
    data = {
        "case.json": b"{}",
        "run.py": b"import os\nassert os.getenv('APP_MODE') == 'on', 'missing configuration'\nprint('value=', 6*6)",
        "verification.json": b'{"schema_version":1,"script":"expected.py","inputs":["run.py"]}',
        "expected.py": b"def expected(): return [1/0]",
    }
    original = await approved_package(store, case, data, ("reference",))
    fields = original.model_dump(exclude={"content_hash"})
    scope = ExecutionScope(experiment=ExperimentPolicy(variables=("APP_MODE",)))
    fields["execution_scope"] = scope
    fields["candidates"][0]["target"] = ChangeTarget(variables=(("APP_MODE", "on"),))
    spec = fields.pop("verification_oracle")
    del spec["bundle_hash"]
    spec["rules"] = (BusinessRule(input="6", mode="exploratory", basis="square the input"),)
    package = IssuePackageVersion.freeze(**fields, verification_oracle=VerificationOracle.freeze(**spec))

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
        verifier = IndependentVerifier(provider, store, matcher=Matcher())
        baseline = await verifier.run_baseline(context, package)
        assert baseline.experiment.reproduced, baseline.terminal_result
        sid = await provider.clone(baseline.experiment.snapshot_id, scope, repair=True, ttl_ms=120000)
        await provider.prepare_repair(sid, scope, ())
        provider.configure_variable(sid, "APP_MODE", "on")
        diff, lock = await provider.freeze_experiment(sid)
        assert not diff
        attempt = SolutionAttempt(
            run_id=context.run_id, sandbox_id=sid, candidate_id="reference", attempt_id=uuid4().hex,
            baseline_id=baseline.experiment.baseline_id, status=RunStatus.FINISHED,
            environment_lock=lock, snapshot_id=await provider.snapshot(sid),
        )
        result = await verifier.verify_attempt(context, package, baseline, attempt)
        assert result.fix_verification.failure_kind == "rule_error", result
        assert result.fix_verification.assertions[-1].passed
        saved = result.fix_verification.frozen_repair
    ref = await store.publish(chunks(b"def expected(): return [6**2]"), media_type="text/x-python")
    spec["files"] = tuple(f for f in package.verification_oracle.files if f.path != "expected.py") + (
        OracleFile(path="expected.py", artifact=ref),)
    fields["version"] = 2
    updated = IssuePackageVersion.freeze(**fields, verification_oracle=VerificationOracle.freeze(**spec, recheck=(saved,)))
    context = RunContext(task_id=updated.task_id, run_id=uuid4().hex, emit_event=emit)
    async with DockerSandboxProvider(artifacts=store) as provider:
        workflow = Workflow(
            research=None, execution=None, sandbox=provider,
            verification=IndependentVerifier(provider, store, supplement=supplement),
            reports=ReportBuilder(store),
            packager=ReproductionPackager(store, wheelhouse=provider.frozen_wheelhouse),
        )
        output = await workflow.execute(context, updated)
        assert output.verification.verdict.value == "VERIFIED_CONDITIONAL", output.verification
        with (root / "recheck.zip").open("wb") as stream:
            async for block in store.iter_bytes(output.reproduction_package.artifact_id):
                stream.write(block)
    with ZipFile(root / "recheck.zip") as archive:
        archive.extractall(root / "offline")
    assert replay(root / "offline")["verdict"] == "VERIFIED_CONDITIONAL"
    print("PASS: rule-only recheck, exploratory reader, offline replay")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))
