import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from reproagent.application.orchestrator import ReviewContext, TaskOrchestrator
from reproagent.domain.enums import TaskStatus, WaitingReason
from reproagent.domain.models import PlanDraft, Task, VersionRef
from reproagent.domain.ports import ClarificationResult, ConversationMessage, FactUpdate
from reproagent.domain.state_machine import (
    ConfirmationConflict,
    ConfirmGoal,
    ConfirmPlan,
    FinishTask,
    NotFound,
    StaleConfirmation,
    transition,
)
from reproagent.infrastructure.storage import connect, migrate
from reproagent.infrastructure.storage.task_repository import TaskRepository

from test_domain_contracts import NOW, make_goal, make_package


def make_plan(goal=None, **changes):
    package = make_package()
    reviewed = package.model_dump(exclude={
        "package_id", "created_at", "selected_candidate_ids", "content_hash",
    })
    reviewed["verification_oracle"] = package.verification_oracle.model_dump(
        exclude={"oracle_id", "bundle_hash", "schema_version"}
    )
    if goal is not None:
        reviewed["goal_version"] = goal.reference()
    return PlanDraft.freeze(**(reviewed | {"draft_id": "plan-1"} | changes))


def review(task, draft):
    return ReviewContext(reviewed=draft.reference(), expected_revision=task.revision)


class StateMachineTests(unittest.TestCase):
    def test_m1_flow_is_deterministic_and_requires_the_reviewed_draft(self):
        task = Task(task_id="task-1", created_at=NOW, updated_at=NOW)
        goal = make_goal()
        plan = make_plan(goal)
        confirm_goal = ConfirmGoal(reviewed=goal.reference(), confirmation_id="g", channel="button")
        confirm_plan = ConfirmPlan(
            reviewed=plan.reference(), selected_candidate_ids=("a",), confirmation_id="p"
        )
        steps = (
            (goal, None, TaskStatus.WAITING_USER, WaitingReason.CONFIRM_GOAL),
            (confirm_goal, goal, TaskStatus.RESEARCHING, None),
            (plan, None, TaskStatus.WAITING_USER, WaitingReason.CONFIRM_PACKAGE),
            (confirm_plan, plan, TaskStatus.EXECUTING, None),
            (FinishTask.COMPLETE, None, TaskStatus.COMPLETED, None),
        )
        for revision, (change, draft, status, reason) in enumerate(steps, start=1):
            with self.subTest(status=status, reason=reason):
                result = transition(task, change, current_draft=draft, at=NOW)
                self.assertEqual(result, transition(task, change, current_draft=draft, at=NOW))
                self.assertEqual((result.task.status, result.task.waiting_reason), (status, reason))
                self.assertEqual(result.task.revision, revision)
                task = result.task
        self.assertEqual(task.goal_version, goal.reference())
        self.assertEqual(task.package_version.version, plan.version)

    def test_forbidden_transitions(self):
        created = Task(task_id="task-1", created_at=NOW, updated_at=NOW)
        goal = make_goal()
        plan = make_plan(goal)
        waiting = transition(created, goal, at=NOW).task
        approve_goal = ConfirmGoal(reviewed=goal.reference(), confirmation_id="g", channel="button")
        approve_plan = ConfirmPlan(
            reviewed=plan.reference(), selected_candidate_ids=("a",), confirmation_id="p"
        )
        researching = transition(waiting, approve_goal, at=NOW, current_draft=goal).task
        waiting_plan = transition(researching, plan, at=NOW).task
        executing = transition(waiting_plan, approve_plan, at=NOW, current_draft=plan).task
        failed = transition(waiting, FinishTask.FAIL, at=NOW).task
        completed = transition(executing, FinishTask.COMPLETE, at=NOW).task

        invalid = (
            (created, approve_goal), (created, approve_plan), (created, plan),
            (waiting, approve_plan), (waiting, FinishTask.COMPLETE), (waiting_plan, approve_goal),
            (researching, approve_plan), (failed, goal), (failed, FinishTask.FAIL),
            (completed, FinishTask.FAIL),
        )
        for task, change in invalid:
            with self.subTest(state=task.status, change=type(change).__name__):
                with self.assertRaises(ConfirmationConflict):
                    transition(task, change, at=NOW)
        with self.assertRaises(NotFound):
            transition(waiting, approve_goal, at=NOW)

    def test_plan_for_another_confirmation_cannot_be_published_or_approved(self):
        goal = make_goal()
        active_goal = make_goal(version=2)
        plan = make_plan(goal)
        task = Task(
            task_id="task-1", status=TaskStatus.RESEARCHING, created_at=NOW, updated_at=NOW,
            goal_version=active_goal.reference(),
        )
        with self.assertRaises(StaleConfirmation):
            transition(task, plan, at=NOW)
        waiting = task.model_copy(update={
            "status": TaskStatus.WAITING_USER, "waiting_reason": WaitingReason.CONFIRM_PACKAGE,
        })
        change = ConfirmPlan(
            reviewed=plan.reference(), selected_candidate_ids=("a",), confirmation_id="p"
        )
        with self.assertRaises(StaleConfirmation):
            transition(waiting, change, at=NOW, current_draft=plan)


class ConfirmationIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "reproagent.sqlite3"
        migrate(self.path)
        self.repo = TaskRepository(self.path)
        self.orchestrator = TaskOrchestrator(self.repo)
        self.created = self.repo.create_task("task-1", at=NOW)
        self.goal = make_goal()
        self.message = ConversationMessage(message_id="message-2", role="user", text="确认，开始研究。")

    def publish(self, task, draft):
        return self.repo.commit_transition(task.task_id, task.revision, draft, at=NOW).task

    def open_plan_review(self):
        waiting = self.publish(self.created, self.goal)
        researching = self.orchestrator.confirm_goal(waiting.task_id, review(waiting, self.goal)).task
        draft = make_plan(self.goal)
        return self.publish(researching, draft), draft

    def test_two_gates_persist_confirmed_versions_and_queue_inputs(self):
        waiting_goal = self.publish(self.created, self.goal)
        self.assertEqual(self.repo.get_goal_draft(waiting_goal.task_id), self.goal)
        with self.assertRaises(NotFound):
            self.repo.get_goal_version(waiting_goal.task_id, self.goal.reference())

        gate_one = self.orchestrator.confirm_goal_from_message(
            waiting_goal.task_id, self.message, ClarificationResult(confirms_goal=True),
            reviewed_goal=review(waiting_goal, self.goal),
        )
        self.assertEqual(gate_one.approved.confirmation.channel, "conversation")
        self.assertTrue(gate_one.approved.confirmation.matches(self.goal))
        waiting_plan = self.publish(gate_one.task, make_plan(self.goal))
        plan = self.repo.get_plan_draft(waiting_plan.task_id)
        gate_two = self.orchestrator.confirm_plan(
            waiting_plan.task_id, review(waiting_plan, plan), ("b",)
        )
        package = gate_two.approved.snapshot
        self.assertEqual(gate_two.approved.confirmation.channel, "button")
        self.assertTrue(gate_two.approved.confirmation.matches(package))
        self.assertEqual(package.selected_candidate_ids, ("b",))
        self.assertEqual(package.goal_version, self.goal.reference())
        self.assertEqual(package.execution_scope, plan.execution_scope)
        self.assertEqual(package.budget, plan.budget)
        self.assertEqual(
            package.verification_oracle.model_dump(exclude={"oracle_id", "bundle_hash", "schema_version"}),
            plan.verification_oracle.model_dump(),
        )
        self.assertNotEqual(package.reference(), plan.reference())
        self.assertEqual(gate_two.task.revision, 4)

        reopened = TaskRepository(self.path)
        self.assertEqual(reopened.get_task(gate_two.task.task_id), gate_two.task)
        self.assertEqual(reopened.get_goal_version(gate_two.task.task_id, self.goal.reference()), self.goal)
        self.assertEqual(reopened.get_package_version(gate_two.task.task_id, package.reference()), package)
        self.assertEqual(reopened.get_plan_draft(gate_two.task.task_id), plan)
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(
                db.execute("SELECT target_kind, channel FROM confirmations ORDER BY rowid").fetchall(),
                [("goal", "conversation"), ("package", "button")],
            )
            run_id, package_id, version, status = db.execute(
                "SELECT run_id, package_id, package_version, status FROM runs"
            ).fetchone()
            self.assertEqual((package_id, version, status), (package.package_id, package.version, "QUEUED"))
            jobs = db.execute(
                "SELECT kind, status, run_id, payload_json FROM jobs ORDER BY rowid"
            ).fetchall()
            self.assertEqual(
                [(kind, status, run, json.loads(payload)) for kind, status, run, payload in jobs],
                [
                    ("research", "QUEUED", None, {"goal_version": self.goal.reference().model_dump()}),
                    ("execute", "QUEUED", run_id, {"package_version": package.reference().model_dump()}),
                ],
            )

    def test_stale_or_tampered_user_confirmation_has_no_effect(self):
        v1 = self.publish(self.created, self.goal)
        goal_v2 = make_goal(version=2)
        v2 = self.publish(v1, goal_v2)
        with self.assertRaises(StaleConfirmation):
            self.orchestrator.confirm_goal_from_message(
                v1.task_id, self.message, ClarificationResult(confirms_goal=True),
                reviewed_goal=review(v1, self.goal),
            )

        tampered = goal_v2.reference().model_copy(update={"content_hash": "f" * 64})
        other_task = make_goal(task_id="other", version=2)
        for reference in (self.goal.reference(), tampered, other_task.reference()):
            with self.subTest(reference=reference), self.assertRaises(StaleConfirmation):
                self.orchestrator.confirm_goal(
                    v2.task_id, ReviewContext(reviewed=reference, expected_revision=v2.revision)
                )
        self.assertEqual(self.repo.get_task(v2.task_id), v2)
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM confirmations").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone(), (0,))

    def test_only_explicit_user_confirmation_with_context_has_an_effect(self):
        waiting_goal = self.publish(self.created, self.goal)
        context = review(waiting_goal, self.goal)
        explicit = ClarificationResult(confirms_goal=True)
        with_edit = replace(explicit, fact_updates=(FactUpdate(field_path="goal", fact=self.goal.goal),))
        for message, clarification, reviewed in (
            (self.message, ClarificationResult(), context),
            (self.message, explicit, None),
            (self.message, with_edit, context),
            (replace(self.message, role="assistant"), explicit, context),
        ):
            with self.subTest(clarification=clarification, role=message.role, reviewed=reviewed):
                self.assertIsNone(self.orchestrator.confirm_goal_from_message(
                    waiting_goal.task_id, message, clarification, reviewed_goal=reviewed
                ))
        self.assertEqual(self.repo.get_task(waiting_goal.task_id), waiting_goal)

    def test_tampered_plan_and_invalid_selection_do_not_queue_execution(self):
        waiting, plan = self.open_plan_review()
        newer = make_plan(self.goal, version=plan.version + 1, expected_behavior="Changed expectation")
        current = self.publish(waiting, newer)
        bad_hash = VersionRef(object_id=newer.draft_id, version=newer.version, content_hash="f" * 64)
        for reference in (plan.reference(), bad_hash):
            with self.subTest(reference=reference), self.assertRaises(StaleConfirmation):
                self.orchestrator.confirm_plan(
                    current.task_id, ReviewContext(reviewed=reference, expected_revision=current.revision), ("a",)
                )
        for selection in ((), ("a", "a"), ("unknown",)):
            with self.subTest(selection=selection), self.assertRaises(ConfirmationConflict):
                self.orchestrator.confirm_plan(current.task_id, review(current, newer), selection)
        self.assertEqual(self.repo.get_task(current.task_id), current)
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM package_versions").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT kind FROM jobs").fetchall(), [("research",)])

    def test_concurrent_confirmations_accept_the_revision_once(self):
        waiting = self.publish(self.created, self.goal)
        context = review(waiting, self.goal)
        barrier = Barrier(2)

        def confirm():
            contender = TaskOrchestrator(TaskRepository(self.path))
            barrier.wait(timeout=5)
            try:
                contender.confirm_goal(waiting.task_id, context)
            except StaleConfirmation as exc:
                return exc.code
            return "confirmed"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = [pool.submit(confirm) for _ in range(2)]
            self.assertCountEqual([future.result(timeout=10) for future in outcomes], [
                "confirmed", "stale_confirmation",
            ])
        self.assertEqual(self.repo.get_task(waiting.task_id).revision, waiting.revision + 1)
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM confirmations").fetchone(), (1,))
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone(), (1,))

    def test_job_insert_failure_rolls_back_the_whole_execution_transition(self):
        waiting, draft = self.open_plan_review()
        with closing(connect(self.path)) as db:
            db.executescript("""
                CREATE TRIGGER fail_execute_job BEFORE INSERT ON jobs WHEN NEW.kind = 'execute'
                BEGIN
                    SELECT RAISE(ABORT, 'test queue failure');
                END;
            """)
        context = review(waiting, draft)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "test queue failure"):
            self.orchestrator.confirm_plan(waiting.task_id, context, ("a",))

        self.assertEqual(self.repo.get_task(waiting.task_id), waiting)
        self.assertEqual(self.repo.get_plan_draft(waiting.task_id), draft)
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM package_versions").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT target_kind FROM confirmations").fetchall(), [("goal",)])
            self.assertEqual(db.execute("SELECT kind FROM jobs").fetchall(), [("research",)])
            db.execute("DROP TRIGGER fail_execute_job")
        self.assertEqual(
            self.orchestrator.confirm_plan(waiting.task_id, context, ("a",)).task.status,
            TaskStatus.EXECUTING,
        )
