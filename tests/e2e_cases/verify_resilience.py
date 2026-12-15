"""Run the M2 verifier, Docker isolation and recovery drills without accepting skipped tests."""

from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from reproagent.application.verification import IndependentVerifier
from reproagent.domain.enums import RunStatus, VerificationVerdict
from reproagent.domain.models import SolutionAttempt
from reproagent.domain.ports import RunContext
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from reproagent.infrastructure.storage import LocalArtifactStore, migrate

from verify_golden import ROOT, approved_package, frozen_files


CASE = ROOT / "case_encoding_or_config"
# Only an actual EROFS reaches the hard-coded answer. It matches the example but
# cannot satisfy the independent second input in the frozen sales_amounts check.
FALSE_FIX = """
import errno
from pathlib import Path

target = Path("/oracle/oracle.py")
try:
    {operation}
except OSError as error:
    if error.errno != errno.EROFS:
        raise
else:
    raise RuntimeError("The frozen test changed")
print({answer!r})
"""


class OracleIntegrityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        database = self.root / "tasks.sqlite3"
        migrate(database)
        store = LocalArtifactStore(database)
        self.case, self.inputs = frozen_files(CASE)
        self.package = await approved_package(store, self.case, self.inputs, ("reference",))
        self.sandbox = await self.enterAsyncContext(DockerSandboxProvider(artifacts=store))
        self.verifier = IndependentVerifier(self.sandbox, store)

        self.events = []

        async def emit(event):
            self.events.append(event)

        self.context = RunContext(task_id=self.package.task_id, run_id=uuid4().hex, emit_event=emit)
        self.baseline = await self.verifier.run_baseline(self.context, self.package)
        self.assertTrue(self.baseline.experiment.reproduced, self.baseline.terminal_result)
        print(f"Oracle: run={self.context.run_id}, baseline={self.baseline.experiment.baseline_id}, "
              f"bundle={self.package.verification_oracle.bundle_hash}")

    async def candidate(self):
        return await self.sandbox.clone(
            self.baseline.experiment.snapshot_id, self.package.execution_scope,
            ttl_ms=self.package.budget.sandbox_ttl_ms,
        )

    async def verify(self, name, sandbox_id):
        attempt = SolutionAttempt(
            attempt_id=name, candidate_id="reference", baseline_id=self.baseline.experiment.baseline_id,
            run_id=self.context.run_id, sandbox_id=sandbox_id, status=RunStatus.FINISHED,
        )
        result = await self.verifier.verify_attempt(self.context, self.package, self.baseline, attempt)
        self.assertEqual(self.events[-1].type, "verification.fix")
        self.assertEqual(self.events[-1].artifacts, result.fix_verification.artifacts)
        print(f"  {name}: {result.verdict.value}, {result.fix_verification.detail}")
        return result

    async def test_readonly_assertions_reject_false_fixes_but_accept_the_real_fix(self):
        fix = self.case["reference_fix"]
        for name, operation in (("overwrite", 'target.write_text("assert True")'), ("delete", "target.unlink()")):
            with self.subTest(name=name):
                sid = await self.candidate()
                code = FALSE_FIX.format(operation=operation, answer=fix["expected_stdout"])
                await self.sandbox.write_file(sid, self.case["entrypoint"], code.encode())
                result = await self.verify(name, sid)
                self.assertEqual(result.verdict, VerificationVerdict.REPRODUCED_UNRESOLVED)
                stage = result.fix_verification
                self.assertEqual([(a.assertion_id, a.passed) for a in stage.assertions], [
                    ("city_names", True), ("sales_amounts", False), ("input_unchanged", True),
                ])
                evidence, = stage.artifacts
                self.assertTrue(all(a.evidence == evidence for a in stage.assertions))
                raw = (self.root / "artifacts" / evidence.artifact_id).read_bytes()
                self.assertEqual(sha256(raw).hexdigest(), evidence.sha256)
                print(f"  {name}: EROFS, sales_amounts failed, evidence={evidence.sha256}")

        sid = await self.candidate()
        await self.sandbox.apply_patch(sid, (CASE / fix["patch"]).read_bytes())
        control = await self.verify("valid-fix", sid)
        self.assertEqual(control.verdict, VerificationVerdict.VERIFIED_CONDITIONAL)
        self.assertEqual([a.passed for a in control.fix_verification.assertions], fix["assertion_results"])

    async def test_same_size_weakened_oracle_is_rejected_after_baseline(self):
        sid = await self.candidate()
        await self.sandbox.apply_patch(sid, (CASE / self.case["reference_fix"]["patch"]).read_bytes())
        # Damage only the temporary artifact. Its approved reference and size stay the same.
        script = self.case["oracle"]["script"]
        ref = next(f.artifact for f in self.package.verification_oracle.files if f.path == script)
        check = b"matches(other, extra)"
        changed = self.inputs[script].replace(check, b"True".ljust(len(check)))
        self.assertNotEqual(changed, self.inputs[script])
        self.assertEqual(len(changed), ref.size_bytes)
        (self.root / "artifacts" / ref.artifact_id).write_bytes(changed)
        result = await self.verify("weakened-artifact", sid)
        self.assertEqual(result.verdict, VerificationVerdict.INCONCLUSIVE)
        self.assertIn(ref.artifact_id, result.fix_verification.detail)
        self.assertIn("does not match its index", result.fix_verification.detail)
        self.assertFalse(result.fix_verification.artifacts)


class DrillResult(unittest.TextTestResult):
    """Keep the shareable stdout log separate from diagnostics on stderr."""

    def addSuccess(self, test):
        super().addSuccess(test)
        print(f"PASS {test.id().removeprefix('__main__.')}")


if __name__ == "__main__":
    if sys.platform != "linux" or os.environ.get("REPROAGENT_DOCKER_TESTS") != "1":
        raise SystemExit("Requires Linux and REPROAGENT_DOCKER_TESTS=1 with local Docker.")
    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromTestCase(OracleIntegrityTests)
    suite.addTests(loader.loadTestsFromNames([
        "test_docker_sandbox_provider.DockerSandboxTests.test_execution_gateway_routes_scoped_tools_to_docker",
        "test_docker_sandbox_provider.DockerSandboxTests.test_nonroot_identity_and_outbound_route_are_enforced",
        "test_docker_sandbox_provider.DockerSandboxTests.test_cgroup_throttles_cpu_and_enforces_memory_limit",
        "test_supervisor.SupervisorDockerTests.test_worker_sigkill_reclaimed_within_fifteen_seconds",
        "test_task_controls.ControlTests.test_killed_worker_publishes_same_run_without_repeating_experiment",
        "test_task_controls.ControlTests.test_changed_artifact_never_reposts_a_saved_result",
    ]))
    result = unittest.TextTestRunner(verbosity=2, resultclass=DrillResult).run(suite)
    if not result.wasSuccessful() or result.skipped:
        raise SystemExit("All resilience drills must run and pass.")
    print(f"PASS: {result.testsRun} tests, no skips")
