
import asyncio
import json
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic
from zipfile import ZipFile
from unittest.mock import AsyncMock

from fastmcp import Client
from fastmcp.exceptions import ToolError

from reproagent.api.events import TaskEvent
from reproagent.application.agents.research import ResearchAgent
from reproagent.application.orchestrator import TaskOrchestrator
from reproagent.domain.enums import TaskStatus, WaitingReason
from reproagent.domain.models import BudgetUsage
from reproagent.domain.ports import RunnerError
from reproagent.domain.state_machine import FinishTask
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.mcp.research import PublicResearch, create_research_server
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore, connect, migrate
from reproagent.infrastructure.storage.budget_ledger import BudgetOperationReplay, SQLiteBudgetLedger, job_operation
from reproagent.infrastructure.storage.jobs import JobRepository, LeaseLost
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.service import Worker
from reproagent.worker.stubs import FakeAgentRunner, FakeReportPublisher, FakeSandbox, FakeVerifier
from reproagent.worker.workflow import Workflow

from test_domain_contracts import NOW, make_goal
from test_task_orchestration import review


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "worker.sqlite3"
        migrate(self.database)
        self.tasks = TaskRepository(self.database)
        self.events = EventRepository(self.database)
        self.jobs = JobRepository(self.database)
        self.orchestrator = TaskOrchestrator(self.tasks)
        self.artifacts = LocalArtifactStore(self.database)
        self.sandbox = FakeSandbox()
        self.agent = FakeAgentRunner(self.artifacts, self.sandbox)
        reports = FakeReportPublisher(self.artifacts)
        self.workflow = Workflow(
            research=self.agent, execution=self.agent, sandbox=self.sandbox,
            verification=FakeVerifier(self.sandbox), reports=reports, packager=reports,
        )

    def create_review(self):
        task = self.tasks.create_task("task-1", at=NOW)
        goal = make_goal(task_id=task.task_id)
        reviewed = self.tasks.commit_transition(task.task_id, task.revision, goal, at=NOW).task
        return reviewed, goal

    def enqueue_research(self):
        task, goal = self.create_review()
        return self.orchestrator.confirm_goal(task.task_id, review(task, goal)).task

    def make_worker(self, **options):
        return Worker(self.jobs, self.tasks, self.events, self.workflow, **options)

    def query(self, sql):
        with closing(connect(self.database)) as db:
            return db.execute(sql).fetchall()

    def run_cli_once(self):
        result = subprocess.run(
            [sys.executable, "-m", "reproagent.worker", "--mode", "stub",
             "--db-path", str(self.database), "--once"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_two_workers_can_only_claim_one_job_once(self):
        self.enqueue_research()
        barrier = Barrier(2)

        def claim(worker_id):
            barrier.wait(timeout=5)
            return JobRepository(self.database).claim(worker_id, lease_ms=30_000)

        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = list(executor.map(claim, ("worker-1", "worker-2")))

        (winner,) = [job for job in jobs if job is not None]
        self.assertEqual(self.query("SELECT status, worker_id FROM jobs"), [("RUNNING", winner.worker_id)])

    def test_expired_or_reassigned_lease_cannot_renew_or_commit(self):
        self.enqueue_research()
        first = self.jobs.claim("worker-1", lease_ms=30_000)
        with closing(connect(self.database)) as db:
            db.execute("UPDATE jobs SET lease_expires_at = 0")
        self.assertIsNone(self.jobs.claim("worker-2", lease_ms=30_000))
        with self.assertRaises(LeaseLost):
            self.jobs.renew(first, lease_ms=30_000)
        with self.assertRaises(LeaseLost):
            self.jobs.finish(first, "SUCCEEDED")

        # Simulate the recovery coordinator requeuing the expired lease.
        with closing(connect(self.database)) as db:
            db.execute("UPDATE jobs SET status = 'QUEUED', worker_id = NULL, lease_expires_at = NULL")
        second = self.jobs.claim("worker-2", lease_ms=30_000)
        self.assertEqual(first.job_id, second.job_id)
        with self.assertRaises(LeaseLost):
            self.jobs.finish(first, "FAILED")
        self.jobs.finish(second, "SUCCEEDED")
        self.assertEqual(
            self.query("SELECT status, worker_id, lease_expires_at FROM jobs"),
            [("SUCCEEDED", None, None)],
        )

    async def test_tool_authorization_is_rechecked_and_denial_survives_expired_lease(self):
        task = self.enqueue_research()
        job = self.jobs.claim("worker-1", lease_ms=30_000)
        test = self
        source = AsyncMock(spec=PublicResearch)
        source.search.return_value = []

        class ProbeResearch:
            async def research(self, context, goal):
                server = create_research_server(
                    source, test.artifacts, readable_artifacts=frozenset(),
                    gateway=ToolGateway(context, PolicyGuard("research")),
                )
                async with Client(server) as client:
                    await client.call_tool("search_public", {"query": "initial lookup"})
                    with closing(connect(test.database)) as db:
                        db.execute("UPDATE tasks SET status = 'PAUSED' WHERE task_id = ?", (task.task_id,))
                    with test.assertRaisesRegex(ToolError, "lease no longer authorizes"):
                        await client.call_tool("search_public", {"query": "paused marker"})
                    with closing(connect(test.database)) as db:
                        db.execute("UPDATE tasks SET status = 'CANCELLED' WHERE task_id = ?", (task.task_id,))
                    with test.assertRaisesRegex(ToolError, "lease no longer authorizes"):
                        await client.call_tool("search_public", {"query": "cancelled marker"})
                    with closing(connect(test.database)) as db:
                        db.execute("UPDATE tasks SET status = 'RESEARCHING' WHERE task_id = ?", (task.task_id,))
                        db.execute("UPDATE jobs SET lease_expires_at = 0 WHERE job_id = ?", (job.job_id,))
                    with test.assertRaisesRegex(ToolError, "lease no longer authorizes"):
                        await client.call_tool("search_public", {"query": "expired marker"})
                raise RunnerError("Probe finished")

        self.workflow.research = ProbeResearch()
        with self.assertRaisesRegex(RunnerError, "Probe finished"):
            await self.make_worker()._dispatch(job, task)
        source.search.assert_awaited_once_with("initial lookup", limit=5)
        audits = [TaskEvent.from_stored(record).root for record in self.events.list_after(task.task_id)]
        self.assertEqual([event.payload.outcome for event in audits], ["completed", "denied", "denied", "denied"])
        for event in audits:
            self.assertEqual(event.type, "research.progress")
            self.assertIsNone(event.run_id)
            self.assertEqual(event.payload.job_id, job.job_id)
            self.assertEqual(event.payload.tool, "search_public")

    async def test_call_completed_after_lease_expiry_keeps_only_its_audit(self):
        task = self.enqueue_research()
        job = self.jobs.claim("worker-1", lease_ms=30_000)
        source = AsyncMock(spec=PublicResearch)

        async def expire_during_search(query, *, limit):
            with closing(connect(self.database)) as db:
                db.execute("UPDATE jobs SET lease_expires_at = 0 WHERE job_id = ?", (job.job_id,))
            return []

        source.search.side_effect = expire_during_search
        self.workflow.research = ResearchAgent(AsyncMock(), source, self.artifacts)
        with self.assertRaises(LeaseLost):
            await self.make_worker()._dispatch(job, task)
        source.search.assert_awaited_once()
        # The ordinary research_empty notice cannot be committed with the expired lease.
        (audit,) = self.events.list_after(task.task_id)
        self.assertEqual(audit.type, "research.progress")
        self.assertIsNone(audit.run_id)
        self.assertEqual(audit.payload["job_id"], job.job_id)
        self.assertEqual(audit.payload["tool"], "search_public")
        self.assertEqual(audit.payload["outcome"], "completed")

    async def test_heartbeat_renews_even_while_async_runner_is_blocked(self):
        self.enqueue_research()
        started = Event()
        renewed = Event()
        original_expiry = None
        agent = self.agent
        test = self

        class BlockingResearch:
            async def research(self, context, goal):
                nonlocal original_expiry
                ((original_expiry,),) = test.query("SELECT lease_expires_at FROM jobs")
                started.set()
                if not renewed.wait(timeout=5):
                    raise RunnerError("The lease was not renewed")
                return await agent.research(context, goal)

        def observe():
            self.assertTrue(started.wait(timeout=5))
            deadline = monotonic() + 4
            previous_expiry = original_expiry
            renewals = 0
            while monotonic() < deadline:
                ((expiry,),) = self.query("SELECT lease_expires_at FROM jobs")
                if expiry > previous_expiry:
                    renewals += 1
                    previous_expiry = expiry
                    if renewals == 2:
                        renewed.set()
                        return
                renewed.wait(0.01)
            self.fail("No renewed lease was observed")

        self.workflow.research = BlockingResearch()
        with ThreadPoolExecutor(max_workers=1) as executor:
            observation = executor.submit(observe)
            await self.make_worker(lease_ms=1_500, heartbeat_ms=40).run_once()
            observation.result()
        self.assertEqual(
            self.query("SELECT status, worker_id, lease_expires_at FROM jobs"),
            [("SUCCEEDED", None, None)],
        )

    async def test_heartbeat_interrupts_processing_after_lease_loss(self):
        task = self.enqueue_research()
        started = asyncio.Event()
        interrupted = asyncio.Event()

        class WaitingResearch:
            async def research(self, context, goal):
                try:
                    started.set()
                    await asyncio.Future()
                finally:
                    interrupted.set()

        self.workflow.research = WaitingResearch()
        with self.assertLogs("reproagent.worker.service", level="WARNING"):
            consumer = asyncio.create_task(self.make_worker(lease_ms=1_500, heartbeat_ms=40).run_once())
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                with closing(connect(self.database)) as db:
                    db.execute("UPDATE jobs SET lease_expires_at = 0")
                self.assertTrue(await asyncio.wait_for(consumer, timeout=5))
            finally:
                if not consumer.done():
                    consumer.cancel()

        self.assertTrue(interrupted.is_set())
        self.assertEqual(self.query("SELECT status FROM jobs"), [("RUNNING",)])
        self.assertEqual(self.tasks.get_task(task.task_id), task)

    async def test_expired_metered_job_keeps_unsettled_charge_and_waits_for_recovery(self):
        task = self.enqueue_research()
        job = self.jobs.claim("interrupted", lease_ms=30_000)
        ledger = SQLiteBudgetLedger(self.database)
        operation = job_operation(job, "model:1")
        ticket = await ledger.reserve(task_id=task.task_id, run_id=None, operation_id=operation,
                                      estimate=BudgetUsage(tokens=5), job=job)
        with self.assertRaises(BudgetOperationReplay):
            await ledger.reserve(task_id=task.task_id, run_id=None, operation_id=operation,
                                 estimate=BudgetUsage(tokens=5), job=job)
        with closing(connect(self.database)) as db:
            db.execute("UPDATE jobs SET lease_expires_at=0 WHERE job_id=?", (job.job_id,))
        with self.assertRaises(LeaseLost):
            await ledger.reserve(task_id=task.task_id, run_id=None, operation_id=operation,
                                 estimate=BudgetUsage(tokens=5), job=job)

        self.workflow.research = AsyncMock()
        self.assertFalse(await self.make_worker().run_once())
        self.workflow.research.research.assert_not_called()
        stopped = self.tasks.get_task(task.task_id)
        self.assertEqual((stopped.status, stopped.waiting_reason), (TaskStatus.WAITING_USER, WaitingReason.RECOVERY_UNCERTAIN))
        self.assertEqual(self.query("SELECT status FROM jobs"), [("FAILED",)])
        charge, = ledger.read(task.task_id).charges
        self.assertEqual((charge.reservation_id, charge.status), (ticket, "reserved"))
        await ledger.settle(ticket, BudgetUsage(tokens=8))
        self.assertEqual(ledger.read(task.task_id).used.tokens, 8)

    async def test_exhausted_iterations_stop_before_cloning_next_candidate(self):
        task = self.enqueue_research()
        worker = self.make_worker()
        research = self.agent.research

        async def two_candidates(context, goal):
            result = await research(context, goal)
            first, = result.candidates
            return replace(result, candidates=(first, first.model_copy(update={"candidate_id": "second"})))

        self.agent.research = two_candidates
        await worker.run_once()
        task = self.tasks.get_task(task.task_id)
        plan = self.tasks.get_plan_draft(task.task_id)
        self.orchestrator.confirm_plan(task.task_id, review(task, plan), ("stub-candidate", "second"))
        ledger = SQLiteBudgetLedger(self.database)
        original_attempt = self.agent.run_attempt

        async def spend_remaining_rounds(context, package, attempt):
            result = await original_attempt(context, package, attempt)
            for number in range(2, package.budget.max_iterations + 1):
                await context.charge_iteration(attempt.candidate_id, number)
            return result

        self.agent.run_attempt = spend_remaining_rounds
        self.sandbox.clone = AsyncMock(wraps=self.sandbox.clone)
        self.assertTrue(await worker.run_once())
        self.sandbox.clone.assert_awaited_once()
        self.assertEqual(self.tasks.get_task(task.task_id).waiting_reason, WaitingReason.BUDGET_EXHAUSTED)
        budget = ledger.read(task.task_id)
        self.assertEqual(budget.used.iterations, budget.limits.max_iterations)
        self.assertEqual(budget.reserved.iterations, 0)
        self.assertEqual(self.sandbox._workspaces, {})

    async def test_second_round_cannot_consume_model_when_task_iteration_budget_is_spent(self):
        task = self.enqueue_research()
        worker = self.make_worker()
        await worker.run_once()
        task = self.tasks.get_task(task.task_id)
        plan = self.tasks.get_plan_draft(task.task_id)
        self.orchestrator.confirm_plan(task.task_id, review(task, plan), ("stub-candidate",))
        ledger = SQLiteBudgetLedger(self.database)
        limit = ledger.read(task.task_id).limits.max_iterations
        old = await ledger.reserve(task_id=task.task_id, run_id=None, operation_id="previous-rounds",
                                   estimate=BudgetUsage(iterations=limit - 1))
        await ledger.settle(old, BudgetUsage(iterations=limit - 1))
        model = AsyncMock()

        class RetryingRunner:
            async def run_attempt(self, context, package, attempt):
                await model()
                await context.charge_iteration(attempt.candidate_id, 2)
                await model()

        self.workflow.execution = RetryingRunner()
        self.assertTrue(await worker.run_once())
        model.assert_awaited_once()
        result = self.tasks.get_task(task.task_id)
        self.assertEqual((result.status, result.waiting_reason), (TaskStatus.WAITING_USER, WaitingReason.BUDGET_EXHAUSTED))
        self.assertEqual(ledger.read(task.task_id).used.iterations, limit)
        self.assertEqual(self.sandbox._workspaces, {})

    def test_stub_module_processes_both_confirmed_jobs_and_publishes_report(self):
        review_task, goal = self.create_review()
        self.run_cli_once()
        self.assertEqual(self.query("SELECT job_id FROM jobs"), [])
        self.assertEqual(review_task.waiting_reason, WaitingReason.CONFIRM_GOAL)
        self.orchestrator.confirm_goal(review_task.task_id, review(review_task, goal))

        self.run_cli_once()
        task = self.tasks.get_task(review_task.task_id)
        plan = self.tasks.get_plan_draft(task.task_id)
        self.assertEqual((task.status, task.waiting_reason), (TaskStatus.WAITING_USER, WaitingReason.CONFIRM_PACKAGE))
        self.assertEqual(plan.goal_version, goal.reference())
        self.assertEqual(self.query("SELECT kind FROM jobs"), [("research",)])
        self.orchestrator.confirm_plan(task.task_id, review(task, plan), ("stub-candidate",))

        self.run_cli_once()
        self.assertEqual(self.tasks.get_task(task.task_id).status, TaskStatus.COMPLETED)
        self.assertCountEqual(
            self.query("SELECT kind, status, worker_id, lease_expires_at FROM jobs"),
            [("research", "SUCCEEDED", None, None), ("execute", "SUCCEEDED", None, None)],
        )
        ((status, verdict, payload),) = self.query("SELECT status, verification_verdict, result_json FROM runs")
        self.assertEqual((status, verdict), ("FINISHED", "INCONCLUSIVE"))
        result = json.loads(payload)
        self.assertEqual([attempt["candidate_id"] for attempt in result["attempts"]], ["stub-candidate"])
        for key in ("report", "reproduction_package"):
            reference = result[key]
            artifact = self.database.parent / "artifacts" / reference["artifact_id"]
            self.assertEqual(artifact.stat().st_size, reference["size_bytes"])
        with ZipFile(BytesIO(artifact.read_bytes())) as archive:
            self.assertEqual(json.loads(archive.read("report.json"))["mode"], "stub")
            self.assertEqual(json.loads(archive.read("manifest.json")), result["manifest"])

        events = self.events.list_after(task.task_id)
        for event in events:
            TaskEvent.model_validate({
                "seq": event.seq, "event_id": event.event_id, "task_id": event.task_id,
                "run_id": event.run_id, "type": event.type, "payload": event.payload,
                "timestamp": datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=event.timestamp),
            })
        self.assertIn("plan.updated", [event.type for event in events])
        self.assertEqual(events[-2].payload, {"report": result["report"]})
        self.assertEqual(events[-1].payload["status"], "COMPLETED")

    async def test_execution_exception_fails_job_and_run_and_releases_candidate_workspace(self):
        class BrokenExecution:
            async def run_attempt(self, context, package, attempt):
                raise RunnerError("Adapter error")

        task = self.enqueue_research()
        worker = self.make_worker()
        await worker.run_once()
        task = self.tasks.get_task(task.task_id)
        plan = self.tasks.get_plan_draft(task.task_id)
        self.orchestrator.confirm_plan(task.task_id, review(task, plan), ("stub-candidate",))
        self.workflow.execution = BrokenExecution()

        with self.assertLogs("reproagent.worker.service", level="ERROR"):
            self.assertTrue(await worker.run_once())

        self.assertEqual(
            self.query("SELECT status, worker_id, lease_expires_at FROM jobs WHERE kind = 'execute'"),
            [("FAILED", None, None)],
        )
        self.assertEqual(self.query("SELECT status FROM runs"), [("FAILED",)])
        self.assertEqual(self.tasks.get_task(task.task_id).status, TaskStatus.FAILED)
        self.assertEqual(self.sandbox._workspaces, {})
        self.assertFalse(await worker.run_once())

    async def test_stale_task_revision_cannot_publish_worker_plan(self):
        class SupersededResearch:
            async def research(_, context, goal):
                current = self.tasks.get_task(task.task_id)
                self.tasks.commit_transition(
                    task.task_id, current.revision, FinishTask.FAIL, at=datetime.now(UTC),
                )
                return await self.agent.research(context, goal)

        task = self.enqueue_research()
        self.workflow.research = SupersededResearch()
        with self.assertLogs("reproagent.worker.service", level="ERROR"):
            await self.make_worker().run_once()
        self.assertEqual(self.tasks.get_task(task.task_id).revision, task.revision + 1)
        self.assertIsNone(self.tasks.get_plan_draft(task.task_id))
        self.assertEqual(self.events.list_after(task.task_id), [])
        self.assertEqual(self.query("SELECT status FROM jobs"), [("FAILED",)])

    async def test_terminal_effects_roll_back_together(self):
        task = self.enqueue_research()
        with closing(connect(self.database)) as db:
            db.execute("""
                CREATE TRIGGER reject_worker_event BEFORE INSERT ON events
                BEGIN SELECT RAISE(ABORT, 'event storage failed'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            await self.make_worker().run_once()
        self.assertEqual(self.tasks.get_task(task.task_id), task)
        self.assertIsNone(self.tasks.get_plan_draft(task.task_id))
        self.assertEqual(self.query("SELECT status FROM jobs"), [("RUNNING",)])
