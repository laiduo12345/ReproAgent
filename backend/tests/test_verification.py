"""Verify the M1 verdicts, evidence, and sandbox boundaries without Docker."""

import json
from datetime import UTC, datetime
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from reproagent.application.verification import IndependentVerifier, ReportBuilder, ReproductionPackager
from reproagent.application.verification.replay import oracle_argv
from reproagent.application.verification.report import chunks
from reproagent.domain.enums import RunStatus, VerificationStageStatus, VerificationVerdict
from reproagent.domain.models import (
    BudgetLimits, CandidateSolution, EnvironmentSpec, ExecutionScope, IssuePackageVersion,
    OracleFile, RunManifest, SolutionAttempt, VerificationOracle, VersionRef,
)
from reproagent.domain.ports import ArtifactIntegrityError, CommandResult, RunContext, SandboxError, SandboxTimeout
from reproagent.infrastructure.storage.artifacts import LocalArtifactStore
from reproagent.infrastructure.storage.database import migrate


def result(stdout=b"", *, code=0, stderr=b"", truncated=False):
    return CommandResult(exit_code=code, elapsed_ms=1, stdout=stdout, stderr=stderr, truncated=truncated)


def assertion_report(*items, code=0):
    return result(json.dumps({"assertions": [{"id": name, "passed": passed} for name, passed in items]}).encode(), code=code)


class FakeSandbox:
    def __init__(self):
        self.calls = []
        self.mounted = {}
        self.trigger = result(code=1, stderr=b"expected original failure")
        self.baseline = assertion_report(("reproduced", True))
        self.fix = assertion_report(("fixed", True), ("preserved", True))
        self.fail_mount_after_fix = False
        self.fix_has_run = False
        self.setup_error = None

    async def create(self, environment, scope, *, ttl_ms):
        if self.setup_error:
            raise self.setup_error
        self.calls.append(("create", scope.writable_paths))
        return "baseline"

    def image_digest(self, sandbox_id):
        return "d" * 64

    async def exec_cmd(self, sandbox_id, argv, *, timeout_ms):
        self.calls.append(("exec", sandbox_id, argv[-1]))
        if argv[:4] == ("python", "-I", "-B", "-c") and argv[-2] == "/oracle":
            if self.fail_mount_after_fix and self.fix_has_run:
                return result(code=1)
            refs = self.mounted[sandbox_id]
            return result(json.dumps({path: artifact.sha256 for path, artifact in refs.items()}).encode())
        if argv[-1] == "baseline":
            return self.baseline
        if argv[-1] == "fix":
            self.fix_has_run = True
            if isinstance(self.fix, Exception):
                raise self.fix
            return self.fix
        return self.trigger

    async def write_file(self, sandbox_id, path, content):
        self.calls.append(("write", sandbox_id, path, content))

    async def disable_network(self, sandbox_id):
        self.calls.append(("offline", sandbox_id))

    async def mount_readonly(self, sandbox_id, path, artifact):
        self.calls.append(("readonly", sandbox_id, path))
        self.mounted.setdefault(sandbox_id, {})[path] = artifact

    async def snapshot(self, sandbox_id):
        self.calls.append(("snapshot", sandbox_id))
        return sandbox_id + "-snapshot"

    async def clone(self, snapshot_id, scope, *, ttl_ms):
        self.calls.append(("clone", snapshot_id, scope))
        return "clean-verifier"

    async def destroy(self, sandbox_id):
        self.calls.append(("destroy", sandbox_id))


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(sys.platform == "linux", "Oracle execution uses Linux containers")
    def test_oracle_passes_its_openblas_limit_to_child_processes(self):
        with TemporaryDirectory() as directory:
            script = Path(directory) / "oracle.py"
            script.write_text(
                "import os, subprocess, sys\n"
                "print(sys.argv[1], os.environ['OPENBLAS_NUM_THREADS'], flush=True)\n"
                "child = [sys.executable, '-I', '-B', '-c', \"import os; print(os.environ['OPENBLAS_NUM_THREADS'])\"]\n"
                "subprocess.run(child, check=True)\n",
                encoding="utf-8",
            )
            command = oracle_argv(str(script), "fix")
            result = subprocess.run(
                (sys.executable, *command[1:]), env={**os.environ, "OPENBLAS_NUM_THREADS": "24"},
                check=True, capture_output=True, text=True, timeout=10,
            )
        self.assertEqual(result.stdout.splitlines(), ["fix 1", "1"])

    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        database = self.root / "test.sqlite"
        migrate(database)
        self.artifacts = LocalArtifactStore(database)
        self.sandbox = FakeSandbox()
        self.verifier = IndependentVerifier(self.sandbox, self.artifacts)

        async def publish(content):
            async def chunks():
                yield content
            return await self.artifacts.publish(chunks(), media_type="application/octet-stream")

        self.oracle_script = await publish(b"approved oracle")
        oracle = VerificationOracle.freeze(
            oracle_id="approved-oracle",
            files=(
                OracleFile(path="oracle.py", artifact=self.oracle_script),
                OracleFile(path="sample.csv", artifact=await publish(b"id\n1\n")),
                OracleFile(path="verification.json", artifact=await publish(
                    b'{"schema_version": 1, "script": "oracle.py", "inputs": ["sample.csv"]}'
                )),
            ),
            failure_assertions=("reproduced",), acceptance_assertions=("fixed",),
            regression_assertions=("preserved",),
        )
        self.package = IssuePackageVersion.freeze(
            package_id="package", task_id="task", version=1, created_at=datetime.now(UTC),
            goal_version=VersionRef(object_id="goal", version=1, content_hash="0" * 64),
            observed_behavior="expected original failure", expected_behavior="fixed",
            reproduction_steps=("python reproduce.py",),
            environment_spec=EnvironmentSpec(
                base_image="python:3.12-slim", cpu_millicores=500, memory_bytes=128 * 1024**2,
            ),
            execution_scope=ExecutionScope(writable_paths=("reproduce.py",)),
            candidates=(CandidateSolution(
                candidate_id="fix", title="Fix", steps=("apply patch",), derivation="test fixture",
            ),),
            selected_candidate_ids=("fix",), verification_oracle=oracle,
            budget=BudgetLimits(max_search_rounds=1, max_iterations=1, max_execution_ms=5_000, sandbox_ttl_ms=60_000, max_tokens=100),
        )
        self.events = []

        async def emit(event):
            self.events.append(event)

        self.context = RunContext(task_id="task", run_id="run", emit_event=emit)

    async def verify(self, baseline):
        return await self.verifier.verify_attempt(
            self.context, self.package, baseline,
            SolutionAttempt(
                attempt_id="attempt", baseline_id=baseline.experiment.baseline_id, candidate_id="fix",
                run_id="run", sandbox_id="candidate", status=RunStatus.FINISHED, snapshot_id="untrusted-snapshot-id",
            ),
        )

    def manifest(self, baseline, verification, **updates):
        return RunManifest(
            task_id=self.context.task_id, run_id=self.context.run_id,
            package_version=self.package.reference(), baseline_id=baseline.experiment.baseline_id,
            attempt_id=verification.attempt_id, environment_spec=self.package.environment_spec,
            image_digest=baseline.image_digest,
            oracle_id=self.package.verification_oracle.oracle_id,
            oracle_bundle_hash=self.package.verification_oracle.bundle_hash, **updates,
        )

    async def test_replay_archive_preserves_published_evidence_and_projects_a_safe_manifest(self):
        baseline = await self.verifier.run_baseline(self.context, self.package)
        verification = await self.verify(baseline)
        patch = await self.artifacts.publish(chunks(b"approved diff"), media_type="text/x-diff")
        attempt = SolutionAttempt(
            attempt_id=verification.attempt_id, baseline_id=baseline.experiment.baseline_id,
            candidate_id="fix", run_id="run", sandbox_id="candidate", status=RunStatus.FINISHED, patch=patch,
        )
        report = await ReportBuilder(self.artifacts).build_report(
            self.context, self.package, baseline, (attempt,), (verification,),
        )
        manifest = self.manifest(
            baseline, verification, patch=patch,
            replay_commands=(("/home/runtime-user/fix.py", "--token", "private-test-token"),),
            conditions=("C:\\Users\\runtime-user\\secrets",),
            unverified_boundaries=("Authorization: Bearer private-test-token",),
        )
        export = await ReproductionPackager(self.artifacts).build_package(manifest, report)
        self.assertEqual(await self.artifacts.verify_integrity(export.artifact_id), export)
        data = b"".join([item async for item in self.artifacts.iter_bytes(export.artifact_id)])
        with ZipFile(BytesIO(data)) as archive:
            self.assertIsNone(archive.testzip())
            public_bytes = archive.read("run-manifest.json")
            for marker in (b"runtime-user", b"private-test-token", b"/home/"):
                self.assertNotIn(marker, public_bytes)
            public = json.loads(public_bytes)
            self.assertEqual(public["image_digest"], baseline.image_digest)
            self.assertEqual(public["patch"]["sha256"], patch.sha256)
            self.assertEqual(public["oracle_bundle_hash"], self.package.verification_oracle.bundle_hash)
            self.assertEqual(public["replay_commands"], [["python3", "replay.py"]])
            self.assertEqual(archive.read("changes.patch"), b"approved diff")
            exported_report = json.loads(archive.read("report.json"))
            self.assertEqual(exported_report["verifications"], [verification.model_dump(mode="json")])
            for ref in (*baseline.experiment.artifacts, *verification.fix_verification.artifacts, self.oracle_script):
                self.assertIn(f"artifacts/{ref.sha256}", archive.namelist())

    async def test_corrupted_evidence_cannot_publish_an_archive(self):
        self.sandbox.trigger = result(code=1, stderr=b"unrelated failure")
        baseline = await self.verifier.run_baseline(self.context, self.package)
        verification = baseline.terminal_result
        report = await ReportBuilder(self.artifacts).build_report(self.context, self.package, baseline, (), (verification,))
        manifest = self.manifest(baseline, verification)
        export = await ReproductionPackager(self.artifacts).build_package(manifest, report)
        data = b"".join([part async for part in self.artifacts.iter_bytes(export.artifact_id)])
        with ZipFile(BytesIO(data)) as archive:
            self.assertNotIn("changes.patch", archive.namelist())
            public = json.loads(archive.read("run-manifest.json"))
            self.assertEqual(public["verdict"], "NOT_REPRODUCED")
            self.assertEqual(public["image_digest"], baseline.image_digest)
        evidence = baseline.experiment.artifacts[0]
        artifact_dir = self.root / "artifacts"
        (artifact_dir / evidence.artifact_id).write_bytes(b"damaged evidence")
        before = set(artifact_dir.iterdir())
        with self.assertRaises(ArtifactIntegrityError):
            await ReproductionPackager(self.artifacts).build_package(manifest, report)
        self.assertEqual(set(artifact_dir.iterdir()), before)

    async def test_missing_failure_terminates_without_a_snapshot(self):
        self.sandbox.trigger = result(code=1, stderr=b"different failure")
        baseline = await self.verifier.run_baseline(self.context, self.package)
        self.assertEqual(baseline.terminal_result.verdict, VerificationVerdict.NOT_REPRODUCED)
        self.assertEqual(baseline.image_digest, "d" * 64)
        self.assertEqual(baseline.terminal_result.fix_verification.status, VerificationStageStatus.NOT_RUN)
        self.assertFalse(baseline.experiment.reproduced)
        self.assertFalse(any(call[0] == "snapshot" for call in self.sandbox.calls))
        self.assertEqual(self.sandbox.calls[-1], ("destroy", "baseline"))

    async def test_both_trigger_and_frozen_failure_assertion_must_match(self):
        self.sandbox.baseline = assertion_report(("reproduced", False), code=1)
        baseline = await self.verifier.run_baseline(self.context, self.package)
        self.assertEqual(baseline.terminal_result.verdict, VerificationVerdict.NOT_REPRODUCED)
        self.assertEqual(baseline.baseline_reproduction.assertions[0].assertion_id, "reproduced")

    async def test_approved_candidate_is_checked_in_a_fresh_readonly_container(self):
        baseline = await self.verifier.run_baseline(self.context, self.package)
        self.assertIsNone(baseline.terminal_result)
        self.assertEqual(baseline.image_digest, "d" * 64)
        self.assertEqual(baseline.experiment.snapshot_id, "baseline-snapshot")
        self.assertIn(("write", "baseline", "sample.csv", b"id\n1\n"), self.sandbox.calls)
        self.assertEqual(len(baseline.experiment.artifacts), 2)
        verification = await self.verify(baseline)
        self.assertEqual(verification.verdict, VerificationVerdict.VERIFIED_CONDITIONAL)
        for stage in (verification.environment_setup, verification.baseline_reproduction, verification.fix_verification):
            self.assertEqual(stage.status, VerificationStageStatus.PASSED)
        self.assertEqual([item.assertion_id for item in verification.fix_verification.assertions], ["fixed", "preserved"])
        self.assertIn(("clone", "candidate-snapshot", ExecutionScope()), self.sandbox.calls)
        self.assertLess(self.sandbox.calls.index(("destroy", "candidate")),
                        self.sandbox.calls.index(("clone", "candidate-snapshot", ExecutionScope())))
        self.assertIn(("readonly", "clean-verifier", "oracle.py"), self.sandbox.calls)
        self.assertEqual(self.sandbox.calls.count(("exec", "clean-verifier", "fix")), 1)
        self.assertEqual(self.sandbox.calls[-1], ("destroy", "clean-verifier"))

    async def test_regression_failure_is_a_conclusive_unresolved_attempt(self):
        baseline = await self.verifier.run_baseline(self.context, self.package)
        self.sandbox.fix = assertion_report(("fixed", True), ("preserved", False), code=1)
        verification = await self.verify(baseline)
        self.assertEqual(verification.verdict, VerificationVerdict.REPRODUCED_UNRESOLVED)
        self.assertEqual(verification.fix_verification.status, VerificationStageStatus.FAILED)

    async def test_missing_assertions_timeout_and_changed_mount_are_inconclusive(self):
        baseline = await self.verifier.run_baseline(self.context, self.package)
        for response, mount_changes in (
            (assertion_report(("fixed", True)), False),
            (assertion_report(("fixed", True), ("preserved", False)), False),
            (SandboxTimeout("timed out"), False),
            (TimeoutError("provider command timed out"), False),
            (assertion_report(("fixed", True), ("preserved", True)), True),
        ):
            with self.subTest(response=response, mount_changes=mount_changes):
                self.sandbox.fix = response
                self.sandbox.fix_has_run = False
                self.sandbox.fail_mount_after_fix = mount_changes
                verification = await self.verify(baseline)
                self.assertEqual(verification.verdict, VerificationVerdict.INCONCLUSIVE)
                self.assertEqual(self.sandbox.calls[-1], ("destroy", "clean-verifier"))

    async def test_changed_oracle_artifact_and_digest_never_start_a_sandbox(self):
        changed = self.package.verification_oracle.model_copy(update={"bundle_hash": "0" * 64})
        changed_package = self.package.model_copy(update={"verification_oracle": changed})
        outcome = await self.verifier.run_baseline(self.context, changed_package)
        self.assertEqual(outcome.terminal_result.verdict, VerificationVerdict.INCONCLUSIVE)
        (self.root / "artifacts" / self.oracle_script.artifact_id).write_bytes(b"tampered")
        outcome = await self.verifier.run_baseline(self.context, self.package)
        self.assertEqual(outcome.terminal_result.verdict, VerificationVerdict.INCONCLUSIVE)
        self.assertEqual(self.sandbox.calls, [])

    async def test_unsupported_environment_never_runs_a_trigger(self):
        class Unsupported(SandboxError):
            verdict = VerificationVerdict.ENVIRONMENT_UNSUPPORTED

        self.sandbox.setup_error = Unsupported("Docker unavailable")
        baseline = await self.verifier.run_baseline(self.context, self.package)
        self.assertEqual(baseline.terminal_result.verdict, VerificationVerdict.ENVIRONMENT_UNSUPPORTED)
        self.assertIsNone(baseline.image_digest)
        self.assertEqual(baseline.environment_setup.status, VerificationStageStatus.FAILED)
        self.assertEqual(baseline.baseline_reproduction.status, VerificationStageStatus.NOT_RUN)
        self.assertEqual(self.sandbox.calls, [])
