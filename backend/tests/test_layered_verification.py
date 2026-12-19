"""Independent checks never trust model verdicts, original trigger output or repair self-reports."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from dataclasses import replace
import test_verification as fixtures
from test_autonomous_research import Model
from test_domain_contracts import make_goal
from reproagent.application.agents.research import ResearchAgent
from reproagent.application.failure_analysis import failed_stages
from reproagent.worker.workflow import Workflow
from reproagent.application.agents.terminals import LayeredDraft, ObservationDraft, target_problem
from reproagent.application.research_attempts import SavedPublicSources
from reproagent.application.verification.replay import comparison, rule_values, system_checks
from reproagent.domain.models import (
    BusinessRule, ChangeTarget, EnvironmentLock, ExperimentPolicy, FrozenRepair, IssuePackageVersion, LockedPackage,
    OracleFile, SolutionAttempt, VerificationOracle,
)
from reproagent.domain.ports import RunnerError
from reproagent.domain.enums import RunStatus, VerificationVerdict


class RuleTests(unittest.IsolatedAsyncioTestCase):
    def test_host_comparison_is_strict_and_missing_values_never_pass(self):
        self.assertFalse(comparison("x", True, 1)["passed"])
        self.assertFalse(comparison("x", [[1, 2]], [[2, 1]])["passed"])
        for raw in (b"[]", b"[NaN]", b"{}", b'{"passed":true}', b"[1,2]"):
            with self.assertRaises(ValueError):
                rule_values(raw, 1)

    def test_fixed_dependency_conflict_and_different_candidate(self):
        scope = SimpleNamespace(writable_paths=["requirements.txt"], experiment=ExperimentPolicy())
        target = ChangeTarget(files=("requirements.txt",), dependencies=("opencv_python==4.10",))
        draft = SimpleNamespace(candidates=[SimpleNamespace(target=target)], proposed_scope=scope,
                                environment_spec=SimpleNamespace(fixed_dependencies=["opencv-python==4.9"]))
        self.assertIn("immutable", target_problem(draft))
        lock = dict(image_digest="a", interpreter="python", version="3.11", architecture="amd64",
                    fixed=["opencv-python==4.9"], variables=[], files=[
                        dict(name="opencv-python", version="4.9", direct=True),
                        dict(name="numpy", version="2.1", direct=True)])
        other = dict(lock, files=[lock["files"][0], dict(name="numpy", version="1.26", direct=True)])
        checks = system_checks(lock, other, target.model_dump(), ["requirements.txt"])
        self.assertEqual([c["id"] for c in checks if not c["passed"]], ["system.dependencies"])

    def test_exploration_requires_independent_expectation_and_output_reader(self):
        with self.assertRaises(ValueError):
            ObservationDraft(reason="unsupported", observed="def observed(stdout, stderr): return [42]")
        draft = LayeredDraft(rules=[BusinessRule(mode="reference", input="original", basis="formula")],
                             expected="def expected(): return [1]")
        with self.assertRaises(RunnerError):
            draft.check_entrypoint([])

    def test_reference_rejects_hand_calculated_matrix_but_explicit_fixture_is_allowed(self):
        draft = LayeredDraft(rules=[BusinessRule(mode="reference", input="pixels", basis="weighted channels")],
                             expected="def expected(): return [[[1,2],[3,4]]]",
                             observed="def observed(stdout, stderr): return [list(stdout)]")
        with self.assertRaisesRegex(RunnerError, "runtime"):
            draft.check_entrypoint([])
        draft.rules = (BusinessRule(mode="explicit", input="pixels", basis="user-supplied matrix"),)
        draft.check_entrypoint([])

    async def test_optional_page_does_not_spend_model_retries(self):
        source = AsyncMock()
        source.fetch.side_effect = TimeoutError()
        session = SimpleNamespace(entries={}, run=AsyncMock())
        with self.assertRaises(RunnerError):
            await SavedPublicSources(source, session).fetch("https://example.org")
        session.run.assert_not_called()


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def setup_case(self, mode="reference"):
        await fixtures.VerificationTests.asyncSetUp(self)
        fixtures.VerificationTests.use_matcher(self, excerpt="original failure")
        box = self.sandbox
        self.lock = box.baseline_lock = EnvironmentLock(image_digest="d" * 64, architecture="x86_64",
                                                        interpreter="/usr/bin/python", version="3.12")
        box.snapshot_lock = lambda _: self.lock
        box.snapshot_changes = lambda *_: ["reproduce.py"]
        box.save_repair = AsyncMock(return_value=None)
        fields = self.package.model_dump(exclude={"content_hash"})
        fields["execution_scope"]["experiment"] = ExperimentPolicy()
        self.goal = make_goal(task_id="task")
        fields["goal_version"] = self.goal.reference()
        fields["candidates"][0]["target"] = ChangeTarget(files=("reproduce.py",))
        rule = BusinessRule(mode=mode, input="original image", basis="independent conversion")
        fields["verification_oracle"] = VerificationOracle.freeze(
            oracle_id="checks", files=(OracleFile(path="expected.py", artifact=self.oracle_script),),
            rules=(rule,), failure_assertions=(), acceptance_assertions=("business.1",))
        self.package = IssuePackageVersion.freeze(**fields)
        self.baseline = await self.verifier.run_baseline(self.context, self.package)
        self.attempt = SolutionAttempt(
            attempt_id="one", baseline_id=self.baseline.experiment.baseline_id, candidate_id="fix",
            run_id="run", sandbox_id="candidate", status=RunStatus.FINISHED,
            snapshot_id="candidate-snapshot", environment_lock=self.lock)
        self.sequence = []
        original = box.exec_cmd
        self.outputs = {"expected": b"[42]", "observed": b"[42]"}
        self.sources = []
        self.exits = 0
        self.trigger_stderr = b""

        async def invoke(sid, argv, **kwargs):
            if argv[-1] in self.outputs:
                self.sequence.append(argv[-1])
                return fixtures.result(self.outputs[argv[-1]])
            if argv[-1] == "reproduce.py":
                self.sequence.append("trigger")
                return fixtures.result(b"value=42", code=self.exits, stderr=self.trigger_stderr)
            return await original(sid, argv, **kwargs)

        async def clone(snapshot, scope, **kwargs):
            self.sources.append(snapshot)
            return f"clean-{len(self.sources)}"

        box.clone = clone
        box.exec_cmd = invoke
        self.verifier._oracle.check_mount = AsyncMock()
        self.verifier._supplement = AsyncMock(return_value=ObservationDraft(
            reason="extract integer", observed="def observed(stdout, stderr): return [int(stdout.split('=')[1])]"))

    async def verify(self):
        return await self.verifier.verify_attempt(self.context, self.package, self.baseline, self.attempt)

    async def test_nonzero_without_fault_requires_revised_trigger_not_a_pass(self):
        await self.setup_case()
        self.exits = 2
        self.trigger_stderr = b"missing argument, use --help"
        result = await self.verify()
        self.assertEqual(result.verdict, VerificationVerdict.REPRODUCED_UNRESOLVED)
        self.assertIn("退出码为 2", result.fix_verification.detail)
        self.assertIn("子进程", result.fix_verification.detail)
        self.assertFalse(result.fix_verification.assertions[-1].passed)
        self.assertEqual(self.sequence, ["trigger"])

    async def test_fault_still_present_does_not_suggest_changing_exit_status(self):
        await self.setup_case()
        self.trigger_stderr = b"original failure"
        result = await self.verify()
        self.assertEqual(result.verdict, VerificationVerdict.REPRODUCED_UNRESOLVED)
        self.assertIn("特征仍然存在", result.fix_verification.detail)
        self.assertNotIn("子进程", result.fix_verification.detail)
        self.assertEqual(self.sequence, ["trigger"])

    async def test_wrong_fix_rejected_despite_successful_exit(self):
        await self.setup_case()
        self.outputs["observed"] = b"[43]"
        result = await self.verify()
        self.assertEqual(result.verdict, VerificationVerdict.REPRODUCED_UNRESOLVED)
        self.assertEqual(result.fix_verification.failure_kind, "business")
        self.assertEqual(self.sequence, ["trigger", "expected", "observed"])
        self.assertEqual(self.sources, ["candidate-snapshot", "baseline-snapshot", "candidate-snapshot"])
        self.verifier._supplement.assert_not_called()

    async def test_log_reports_actual_changes_even_when_they_differ_from_the_candidate(self):
        await self.setup_case()
        self.sandbox.snapshot_changes = lambda *_: ["config.yaml"]
        dep = LockedPackage(name="numpy", version="2.1", filename="numpy.whl", sha256="1"*64,
                            source="pypi", direct=True)
        self.attempt = self.attempt.model_copy(update={"environment_lock": self.lock.model_copy(update={
            "files": (dep,), "variables": (("MODE", "not-for-log"),),
        })})
        self.sandbox.snapshot_lock = lambda _: self.attempt.environment_lock
        result = await self.verify()
        self.assertEqual(result.fix_verification.failure_kind, "candidate")
        messages = [e.message for e in self.events if e.type == "verification.changes"]
        self.assertEqual(messages, ["实际文件变更 · config.yaml",
                                    "实际依赖与环境变量变更 · Python numpy  未设置 → 2.1、环境变量 MODE"])
        self.assertNotIn("not-for-log", str(self.events))

    async def test_malformed_rule_preserves_system_checks(self):
        await self.setup_case()
        self.outputs["expected"] = b"{}"
        result = await self.verify()
        self.assertEqual(result.verdict, VerificationVerdict.INCONCLUSIVE)
        self.assertEqual(result.fix_verification.failure_kind, "rule_error")
        self.assertEqual(result.fix_verification.assertions[-1].assertion_id, "system.trigger")
        self.assertTrue(all(item.passed for item in result.fix_verification.assertions))
        self.sandbox.save_repair.assert_awaited_once()

    async def test_analyst_revises_only_rules_and_cannot_access_repair_command_history(self):
        await self.setup_case()
        self.outputs["expected"] = b"{}"
        self.sandbox.save_repair.return_value = FrozenRepair(
            source_run_id="run", attempt_id="one", candidate_id="fix", binding=self.package.repair_binding("fix"),
            failure=self.baseline.assessment, workspace=self.oracle_script, patch=None,
            baseline=self.lock, candidate=self.lock, dependencies=(),
        )
        result = await self.verify()
        failed = failed_stages(self.package, "run", [result], [self.attempt], []).blocker
        private = self.oracle_script.model_copy(update={"artifact_id": "private-execution-log"})
        failed = replace(failed, artifacts=(*failed.artifacts, private))
        rules = [r.model_dump() for r in self.package.verification_oracle.rules]
        observed = "def observed(stdout, stderr): return [int(stdout.split('=')[1])]"
        model = Model(
            ("assess_failure", {"action": "revise_rules", "reason": "Malformed reference list"}),
            ("revise_checks", {"rules": rules, "expected": "def expected(): return [6 * 7]", "observed": observed}),
        )
        workflow = Workflow(research=ResearchAgent(model, None, self.artifacts), execution=None, sandbox=None,
                            verification=None, reports=None, packager=None)
        work = await workflow.draft_after_blocker(self.context, self.goal, self.package, failed)
        self.assertEqual(work.status, "reviewable")
        self.assertNotIn(private.artifact_id, str(model.history))
        self.assertIn(result.fix_verification.artifacts[-1].artifact_id, str(model.history))
        revised = work.draft.freeze_package(selected_candidate_ids=("fix",), oracle_id="v2",
                                            created_at=self.package.created_at)
        self.assertEqual(revised.verification_oracle.recheck, failed.repairs)
        self.assertEqual(revised.candidates, self.package.candidates)
        self.assertNotEqual(revised.content_hash, self.package.content_hash)
        fields = revised.model_dump(exclude={"content_hash"})
        fields["reproduction_steps"] = ["python different.py"]
        with self.assertRaises(ValueError):
            IssuePackageVersion.freeze(**fields)

    async def test_exploratory_check_frozen_before_fresh_rerun(self):
        await self.setup_case("exploratory")
        result = await self.verify()
        self.assertEqual(result.verdict, VerificationVerdict.VERIFIED_CONDITIONAL)
        self.assertEqual(self.sequence, ["trigger", "expected", "trigger", "observed"])
        supplement, = result.fix_verification.supplements
        self.assertIn(supplement.source, result.fix_verification.artifacts)
        self.assertEqual(self.verifier._supplement.await_args.args[2]["stdout"], "value=42")
        self.assertEqual(self.sandbox.mounted["clean-4"]["observed.py"], supplement.source)
        self.assertNotIn("expected.py", self.sandbox.mounted["clean-4"])
        self.assertNotIn("trigger.json", self.sandbox.mounted["clean-2"])

    async def test_exploratory_abstention_never_passes(self):
        await self.setup_case("exploratory")
        self.verifier._supplement.return_value = ObservationDraft(reason="no independent basis")
        result = await self.verify()
        self.assertEqual(result.verdict, VerificationVerdict.INCONCLUSIVE)
        self.assertEqual(result.fix_verification.failure_kind, "insufficient_evidence")

    async def test_drift_blocks_trigger_and_persistent_fault_blocks_business(self):
        await self.setup_case()
        self.sandbox.snapshot_changes = lambda *_: ["other.py"]
        self.assertEqual((await self.verify()).fix_verification.failure_kind, "candidate")
        self.assertEqual(self.sequence, [])
        self.sandbox.snapshot_changes = lambda *_: ["reproduce.py"]
        self.exits = 1
        self.assertEqual((await self.verify()).fix_verification.failure_kind, "original_fault")
        self.assertEqual(self.sequence, ["trigger"])
