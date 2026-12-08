import json
import unittest
from datetime import UTC, datetime, timedelta, timezone

from pydantic import ValidationError

from reproagent.domain.enums import (
    FactLevel,
    ResearchMode,
    RunStatus,
    SandboxStatus,
    TaskStatus,
    VerificationStageStatus,
    VerificationVerdict,
    WaitingReason,
)
from reproagent.domain.models import (
    ArtifactRef,
    BaselineExperiment,
    BudgetLimits,
    CandidateSolution,
    Confirmation,
    EnvironmentSpec,
    ExecutionScope,
    GoalCardVersion,
    GoalFact,
    IssuePackageVersion,
    OracleFile,
    RunManifest,
    SolutionAttempt,
    SourceEvidence,
    Task,
    VerificationOracle,
    VerificationResult,
    VerificationStage,
    canonical_json_bytes,
    canonical_json_sha256,
)
from reproagent.domain.ports import BaselineOutcome, RunContext, RunnerEvent, VerificationRunner

NOW = datetime(2026, 12, 7, 8, tzinfo=UTC)
BUDGET = BudgetLimits(
    max_search_rounds=3, max_iterations=2, max_execution_ms=10_000,
    sandbox_ttl_ms=30_000, max_tokens=4096, max_cost_usd_micros=100_000,
)
ENVIRONMENT = EnvironmentSpec(
    base_image="python:3.12", python_version="3.12", dependencies=("pandas==2.2.3",),
    cpu_millicores=1000, memory_bytes=512 * 1024**2,
)
ARTIFACT = ArtifactRef(artifact_id="artifact-1", sha256="a" * 64, size_bytes=120)
EVIDENCE = SourceEvidence(
    evidence_id="source-1", source_url="https://example.org/issue",
    retrieved_at=NOW, excerpt="Some integer values were rounded.", artifact=ARTIFACT,
)
PASSED = VerificationStage(status=VerificationStageStatus.PASSED)
NOT_RUN = VerificationStage(status=VerificationStageStatus.NOT_RUN)
NOT_REPRODUCED = VerificationStage(status=VerificationStageStatus.FAILED, detail="Wrong symptom")


def make_goal(**changes):
    fact = GoalFact(value="Read the nullable integer column", level=FactLevel.CONFIRMED,
                    source_refs=("message-1",))
    return GoalCardVersion.freeze(**({
        "task_id": "task-1", "goal_id": "goal-1", "version": 1, "created_at": NOW,
        "goal": fact, "observed_behavior": fact, "expected_behavior": fact,
        "acceptance_criteria": (fact,), "research_mode": ResearchMode.AUTO_DISCOVER,
        "budget": BUDGET,
    } | changes))


def make_oracle(**changes):
    return VerificationOracle.freeze(**({
        "oracle_id": "oracle-1", "files": (OracleFile(path="tests/check.py", artifact=ARTIFACT),),
        "failure_assertions": ("large ID is rounded",),
        "acceptance_assertions": ("large ID is unchanged",),
        "regression_assertions": ("null remains null",),
    } | changes))


def make_package(**changes):
    return IssuePackageVersion.freeze(**({
        "task_id": "task-1", "package_id": "package-1", "version": 3, "created_at": NOW,
        "goal_version": make_goal().reference(), "observed_behavior": "ID rounded",
        "expected_behavior": "ID unchanged", "reproduction_steps": ("run sample.py",),
        "environment_spec": ENVIRONMENT, "source_evidence": (EVIDENCE,),
        "candidates": (
            CandidateSolution(candidate_id="a", title="Explicit nullable dtype",
                              steps=("Set dtype on read",), evidence_ids=("source-1",)),
            CandidateSolution(candidate_id="b", title="Read as text before converting",
                              steps=("Set the input column to string",), derivation="Avoid float inference"),
        ),
        "selected_candidate_ids": ("a",), "verification_oracle": make_oracle(),
        "execution_scope": ExecutionScope(writable_paths=("src",)), "budget": BUDGET,
    } | changes))


def make_baseline(package):
    return BaselineExperiment(
        baseline_id="baseline-1", task_id=package.task_id, run_id="run-1",
        package_version=package.reference(), status=RunStatus.FINISHED, reproduced=False,
    )


def make_verification(**changes):
    return VerificationResult(**({
        "verification_id": "verification-1", "baseline_id": "baseline-1",
        "verdict": VerificationVerdict.NOT_REPRODUCED, "environment_setup": PASSED,
        "baseline_reproduction": NOT_REPRODUCED, "fix_verification": NOT_RUN,
    } | changes))


class CanonicalJsonTests(unittest.TestCase):
    def test_fixed_sha256_vector_and_key_order(self):
        expected = "43258cff783fe7036d8a43033f830adfc60ec037382473548ac742b888292777"
        self.assertEqual(canonical_json_sha256({"b": 2, "a": 1}), expected)
        self.assertEqual(canonical_json_sha256({"a": 1, "b": 2}), expected)

    def test_utf8_null_and_ordered_arrays(self):
        self.assertEqual(canonical_json_bytes({"值": (2, None)}), '{"值":[2,null]}'.encode())
        self.assertNotEqual(canonical_json_sha256([1, 2]), canonical_json_sha256([2, 1]))
        self.assertNotEqual(canonical_json_sha256({}), canonical_json_sha256({"key": None}))

    def test_unsupported_values_are_rejected(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                canonical_json_bytes({"nested": [value]})
        for value in ({"nested": {1: "invalid key"}}, b"bytes", {1, 2}, NOW):
            with self.subTest(value=value), self.assertRaises(TypeError):
                canonical_json_bytes(value)


class DomainModelTests(unittest.TestCase):
    def test_all_core_models_round_trip_as_json(self):
        goal = make_goal()
        package = make_package()
        baseline = make_baseline(package)
        verification = make_verification()
        attempt = SolutionAttempt(
            attempt_id="attempt-1", baseline_id=baseline.baseline_id, candidate_id="a",
            run_id="run-2", sandbox_id="sandbox-1", status=RunStatus.QUEUED,
        )
        manifest = RunManifest(
            task_id=package.task_id, run_id=baseline.run_id, package_version=package.reference(),
            baseline_id=baseline.baseline_id, environment_spec=package.environment_spec,
            oracle_id=package.verification_oracle.oracle_id,
            oracle_bundle_hash=package.verification_oracle.bundle_hash,
            replay_commands=(("python", "sample.py"),),
        )
        confirmation = Confirmation(
            confirmation_id="confirmation-1", task_id=goal.task_id, target_kind="goal",
            target=goal.reference(), confirmed_at=NOW, channel="conversation",
        )
        task = Task(task_id="task-1", created_at=NOW, updated_at=NOW, goal_version=goal.reference())
        models = (task, goal, EVIDENCE, package.candidates[0], package, package.verification_oracle,
                  confirmation, baseline, attempt, verification, manifest)
        for model in models:
            with self.subTest(model=type(model).__name__):
                self.assertEqual(type(model).model_validate_json(model.model_dump_json()), model)

    def test_nested_models_and_collections_are_immutable(self):
        steps = ["Original step"]
        candidate = CandidateSolution(candidate_id="c", title="Proposal", steps=steps, derivation="basis")
        steps[0] = "Changed original input"
        self.assertEqual(candidate.steps, ("Original step",))
        package = make_package()
        with self.assertRaises(ValidationError):
            package.budget.max_tokens = 1
        with self.assertRaises(ValidationError):
            package.verification_oracle.files[0].artifact.sha256 = "b" * 64
        self.assertTrue(package.has_valid_digest())

    def test_waiting_state_and_wire_values(self):
        task = Task(task_id="task-1", created_at=NOW, updated_at=NOW,
                    status=TaskStatus.WAITING_USER, waiting_reason=WaitingReason.CONFIRM_GOAL)
        payload = json.loads(task.model_dump_json())
        self.assertEqual(payload["status"], "WAITING_USER")
        self.assertEqual(payload["waiting_reason"], "confirm_goal")
        self.assertEqual(SandboxStatus.EXPIRED.value, "EXPIRED")
        self.assertEqual(ResearchMode.SPECIFIED.value, "specified")
        self.assertEqual(ResearchMode.AUTO_DISCOVER.value, "auto_discover")
        for status, reason in (("WAITING_USER", None), ("EXECUTING", "confirm_goal")):
            with self.subTest(status=status), self.assertRaises(ValidationError):
                Task.model_validate(payload | {"status": status, "waiting_reason": reason})

    def test_verification_status_is_independent_of_run_status(self):
        baseline = make_baseline(make_package())
        result = make_verification()
        self.assertEqual(baseline.status.value, "FINISHED")
        self.assertEqual(result.verdict.value, "NOT_REPRODUCED")
        self.assertIsNone(result.attempt_id)
        self.assertEqual(result.fix_verification.status.value, "NOT_RUN")
        with self.assertRaises(ValidationError):
            make_verification(verdict=VerificationVerdict.VERIFIED_CONDITIONAL)

    def test_attribution_and_specified_research_mode(self):
        with self.assertRaises(ValidationError):
            GoalFact(value="Claim without a source", level=FactLevel.INFERRED)
        self.assertIsNone(GoalFact(value=None, level=FactLevel.UNKNOWN).value)
        with self.assertRaises(ValidationError):
            make_goal(research_mode=ResearchMode.SPECIFIED)
        selected = make_goal(research_mode=ResearchMode.SPECIFIED, specified_solution="message-1")
        self.assertNotEqual(selected.content_hash, make_goal().content_hash)

    def test_utc_and_creation_metadata(self):
        local_time = NOW.astimezone(timezone(timedelta(hours=8)))
        self.assertEqual(make_goal(created_at=local_time).model_dump_json(), make_goal().model_dump_json())
        self.assertEqual(make_package(created_at=NOW + timedelta(seconds=1)).content_hash,
                         make_package().content_hash)
        with self.assertRaises(ValidationError):
            make_goal(created_at=NOW.replace(tzinfo=None))

    def test_hash_fields_are_required_when_loading_frozen_models(self):
        for model, field in ((make_goal(), "content_hash"), (make_package(), "content_hash"),
                             (make_oracle(), "bundle_hash")):
            with self.subTest(model=type(model).__name__), self.assertRaises(ValidationError):
                type(model).model_validate_json(model.model_dump_json(exclude={field}))

    def test_goal_and_package_changes_are_detected_on_reload(self):
        goal = make_goal().model_dump(mode="json")
        goal["expected_behavior"]["value"] = "Changed behavior"
        with self.assertRaisesRegex(ValidationError, "content_hash does not match"):
            GoalCardVersion.model_validate_json(json.dumps(goal))

        package = make_package()
        for changes in ({"selected_candidate_ids": ["b"]},
                        {"execution_scope": {"writable_paths": ["."]}},
                        {"budget": BUDGET.model_dump() | {"max_tokens": 9000}}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValidationError, "content_hash"):
                IssuePackageVersion.model_validate_json(json.dumps(package.model_dump(mode="json") | changes))

    def test_oracle_binds_file_contents_and_the_package_binds_the_oracle(self):
        package = make_package()
        tampered = package.model_dump(mode="json")
        tampered["verification_oracle"]["files"][0]["artifact"]["sha256"] = "b" * 64
        with self.assertRaisesRegex(ValidationError, "bundle_hash does not match"):
            IssuePackageVersion.model_validate_json(json.dumps(tampered))

        changed_artifact = ArtifactRef(artifact_id="artifact-1", sha256="b" * 64, size_bytes=120)
        changed_oracle = make_oracle(files=(OracleFile(path="tests/check.py", artifact=changed_artifact),))
        self.assertNotEqual(package.verification_oracle.bundle_hash, changed_oracle.bundle_hash)
        self.assertNotEqual(package.content_hash, make_package(verification_oracle=changed_oracle).content_hash)
        with self.assertRaisesRegex(ValidationError, "content_hash does not match"):
            IssuePackageVersion.model_validate(package.model_dump() | {"verification_oracle": changed_oracle})

    def test_oracle_files_are_sorted_and_require_portable_relative_paths(self):
        first = OracleFile(path="tests/a.py", artifact=ARTIFACT)
        last = OracleFile(path="tests/b.py", artifact=ARTIFACT)
        self.assertEqual(make_oracle(files=(last, first)).bundle_hash,
                         make_oracle(files=(first, last)).bundle_hash)
        for path in ("../check.py", "/check.py", "C:/check.py", "tests\\check.py", "tests/./check.py"):
            with self.subTest(path=path), self.assertRaises(ValidationError):
                OracleFile(path=path, artifact=ARTIFACT)
        with self.assertRaises(ValidationError):
            make_oracle(files=(first, first))

    def test_confirmation_binds_identity_version_digest_and_content(self):
        package = make_package()
        confirmation = Confirmation(
            confirmation_id="confirmation-2", task_id=package.task_id, target_kind="package",
            target=package.reference(), confirmed_at=NOW, channel="button",
        )
        self.assertTrue(confirmation.matches(package))
        for changes in ({"version": 4}, {"package_id": "other"}, {"task_id": "other"},
                        {"selected_candidate_ids": ("b",)}):
            with self.subTest(changes=changes):
                self.assertFalse(confirmation.matches(make_package(**changes)))
        self.assertFalse(confirmation.matches(make_goal()))
        with self.assertRaises(ValidationError):
            make_package(selected_candidate_ids=("not-a-candidate",))
        self.assertFalse(confirmation.matches(package.model_copy(update={"selected_candidate_ids": ("b",)})))


class VerificationRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_baseline_port_can_return_a_verdict_without_a_solution_attempt(self):
        events = []

        async def collect(event):
            events.append(event)

        class FakeVerifier:
            async def run_baseline(self, context, package):
                await context.emit_event(RunnerEvent(type="baseline.finished", message="Wrong symptom"))
                return BaselineOutcome(
                    experiment=make_baseline(package), environment_setup=PASSED,
                    baseline_reproduction=NOT_REPRODUCED, terminal_result=make_verification(),
                )

            async def verify_attempt(self, context, package, baseline, attempt):
                raise AssertionError("a terminal baseline never schedules a solution attempt")

        package = make_package()
        runner: VerificationRunner = FakeVerifier()
        result = await runner.run_baseline(RunContext(task_id=package.task_id, run_id="run-1",
                                                     emit_event=collect), package)
        self.assertEqual(result.experiment.package_version, package.reference())
        self.assertIsNotNone(result.terminal_result)
        self.assertIsNone(result.terminal_result.attempt_id)
        self.assertEqual(result.terminal_result.verdict, VerificationVerdict.NOT_REPRODUCED)
        self.assertEqual([event.type for event in events], ["baseline.finished"])
