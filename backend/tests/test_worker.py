
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic
from zipfile import ZipFile
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError

from reproagent.api.events import TaskEvent
from reproagent.api.main import create_app
from reproagent.application.agents.research import ResearchAgent
from reproagent.application.orchestrator import TaskOrchestrator
from reproagent.domain.enums import RunStatus, TaskStatus, WaitingReason
from reproagent.domain.models import BudgetUsage, ExecutionScope
from reproagent.application.agents.errors import LeaseAbort
from reproagent.domain.ports import ExecutionBlocker, ExecutionOutcome, RunnerError
from reproagent.domain.state_machine import FinishTask, StaleConfirmation
from reproagent.infrastructure.agent.adapters import AgentBackendAdapter, AgentTurn
from reproagent.infrastructure.agent.metering import MeteredModel, MeteredSearch
from reproagent.infrastructure.agent.outbound import OutboundPolicy, TaskModel, TaskSearch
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
from test_autonomous_research import Model, plan as revised_plan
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

    async def test_agent_loop_uses_job_binding_ledger_gateway_and_redacted_sse(self):
        import httpx
        from reproagent.api.tasks import stream_events
        from reproagent.application.agents.context import ContextBuilder
        from reproagent.application.agents.loop import AgentLoop
        from reproagent.application.agents.terminals import submit_plan
        from reproagent.domain.ports import ResearchResult
        from reproagent.infrastructure.agent.outbound import OutboundDenied, grant_record
        from reproagent.infrastructure.agent.runtime import model_backend
        from reproagent.infrastructure.agent.turns import JobTurns

        task = self.enqueue_research()
        self.enterContext(patch.dict(os.environ, {
            "REPROAGENT_REQUEST_LIMIT": "4", "REPROAGENT_MODEL_BACKEND": "openai-compatible",
            "REPROAGENT_MODEL_BASE_URL": "http://127.0.0.1/v1", "REPROAGENT_MODEL": "fixture",
            "REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": "1000",
        }, clear=True))
        policy = OutboundPolicy.lookup(self.database)
        with closing(connect(self.database)) as db:
            policy.grant(db, task.task_id)
        self.jobs = JobRepository(self.database, outbound_scope=policy.scope)
        job = self.jobs.claim("worker", lease_ms=30_000)
        backend = JobTurns(self.database, job, "research", model_backend)
        source = AsyncMock(spec=PublicResearch)
        source.search.return_value = [{"url": "https://example.org/private-doc"}]
        lookup = MeteredSearch(TaskSearch(source, policy, task.task_id), job)
        previews, requests = [], []

        async def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            self.assertTrue(body["stream"])
            self.assertEqual(body["tool_choice"], "auto")
            name, args = (("search_public", {"query": "private keywords"}) if len(requests) == 1
                          else ("submit_plan", {"candidates": []}))
            delta = {"reasoning_content": "preview", "tool_calls": [{
                "index": 0, "id": "lookup", "function": {"name": name, "arguments": json.dumps(args)},
            }]}
            chunk = {"choices": [{"delta": delta, "finish_reason": "tool_calls"}],
                     "usage": {"total_tokens": len(requests) * 10}}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

        async def research(context, goal):
            context = replace(context, on_delta=lambda *args: previews.append(args))
            server = create_research_server(lookup, self.artifacts, readable_artifacts=frozenset(),
                                            gateway=ToolGateway(context, PolicyGuard("research")))
            async with Client(server) as client:
                result = await AgentLoop(backend, ContextBuilder(self.artifacts)).run(
                    context, client, [{"role": "user", "content": "probe"}], terminals=[submit_plan(set())],
                )
            self.assertEqual(result.terminal, "submit_plan")
            return ResearchResult(evidence=(), candidates=(), no_solution=True)

        self.workflow.research = AsyncMock()
        self.workflow.research.research.side_effect = research
        with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=respond):
            await self.make_worker()._dispatch(job, task)
            with self.assertRaises(OutboundDenied):
                await backend.complete([{"role": "user", "content": "over quota"}])
        self.assertEqual(len(requests), 2)
        with self.assertRaises(OutboundDenied):
            backend.check_continuation()
        self.assertIn("private-doc", requests[1]["messages"][-1]["content"])
        self.assertEqual(previews, [("reasoning", "preview")] * 2)
        with closing(connect(self.database)) as db:
            self.assertEqual(grant_record(db, task.task_id)["used"], 4)
        bill = SQLiteBudgetLedger(self.database).read(task.task_id)
        self.assertEqual((bill.used.tokens, bill.used.search_rounds, bill.reserved.tokens), (30, 1, 0))
        self.assertCountEqual([c.amounts.tokens for c in bill.charges if c.category == "model"], [10, 20, 0])
        with TestClient(create_app(self.database)) as client:
            frames = stream_events(task.task_id, client.app.state.services()).body_iterator
            async with asyncio.timeout(3):
                await anext(frames)  # connected
                events = [json.loads((await anext(frames)).split("data: ")[1]) for _ in range(3)]
            await frames.aclose()
        self.assertEqual([e["payload"]["kind"] for e in events], ["round", "tool", "round"])
        self.assertEqual(events[1]["payload"]["outcome"], "completed")
        self.assertEqual(len(self.events.list_after(task.task_id)), 3)
        self.assertNotIn("private", str(events))
        self.assertNotIn("preview", str(events))

    async def test_agent_loop_fences_the_second_call_in_a_batch_after_pause_cancel_or_lease_loss(self):
        from reproagent.application.agents.context import ContextBuilder
        from reproagent.application.agents.loop import AgentLoop
        from reproagent.application.agents.terminals import submit_plan
        from reproagent.infrastructure.agent.adapters import ModelAdapter, ToolCall

        task = self.enqueue_research()
        job = self.jobs.claim("worker", lease_ms=30_000)
        source = AsyncMock(spec=PublicResearch)
        source.search.return_value = []
        model = AsyncMock(spec=ModelAdapter)
        model.complete.return_value = AgentTurn(None, (
            ToolCall("a", "search_public", '{"query":"first"}'),
            ToolCall("b", "search_public", '{"query":"second"}'),
        ))
        loop = AgentLoop(model, ContextBuilder(self.artifacts))

        async def research(context, goal):
            async def interrupt(event):
                await context.emit_event(event)
                if event.type == "tool_audit":
                    with closing(connect(self.database)) as db:
                        db.execute(statement)

            bound = replace(context, emit_event=interrupt)
            server = create_research_server(source, self.artifacts, readable_artifacts=frozenset(),
                                            gateway=ToolGateway(bound, PolicyGuard("research")))
            async with Client(server) as client:
                await loop.run(bound, client, [{"role": "user", "content": "probe"}], terminals=[submit_plan(set())])

        self.workflow.research = AsyncMock()
        self.workflow.research.research.side_effect = research
        for statement in ("UPDATE tasks SET status='PAUSED'", "UPDATE tasks SET status='CANCELLED'",
                          "UPDATE jobs SET lease_expires_at=0"):
            with self.subTest(statement=statement):
                with closing(connect(self.database)) as db:
                    db.execute("UPDATE tasks SET status='RESEARCHING'")
                source.search.reset_mock()
                with self.assertRaisesRegex(LeaseAbort, "lease"):
                    await self.make_worker()._dispatch(job, task)
                source.search.assert_awaited_once_with("first", limit=8)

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
        source.search.assert_awaited_once_with("initial lookup", limit=8)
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
        model = AsyncMock()
        model.run.return_value = AgentTurn('{"query":"lease check"}')
        self.workflow.research = ResearchAgent(model, source, self.artifacts)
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

    def grant_requests(self, task, limit):
        self.enterContext(patch.dict(os.environ, {
            "REPROAGENT_API_MODE": "real", "REPROAGENT_REQUEST_LIMIT": str(limit),
            "REPROAGENT_MODEL_BACKEND": "openai-compatible",
            "REPROAGENT_MODEL_BASE_URL": "http://127.0.0.1/v1", "REPROAGENT_MODEL": "fixture",
        }, clear=True))
        policy = OutboundPolicy.lookup(self.database)
        with closing(connect(self.database)) as db:
            policy.grant(db, task.task_id)
        self.jobs = JobRepository(self.database, outbound_scope=lambda db, tid: OutboundPolicy.lookup(
            self.database, tid, db=db,
        ).scope)
        return policy

    async def test_live_time_extension_keeps_the_same_worker_run_and_attempt(self):
        from reproagent.application.approvals import SQLiteApprovalBridge, DecisionInput
        from reproagent.application.commands import put
        from reproagent.infrastructure.storage.budget_ledger import effective_limits
        task = self.enqueue_research()
        worker = self.make_worker(interactive_budgets=True)
        await worker.run_once()
        task = self.tasks.get_task(task.task_id)
        plan = self.tasks.get_plan_draft(task.task_id)
        self.orchestrator.confirm_plan(task.task_id, review(task, plan), ("stub-candidate",))
        with closing(connect(self.database)) as db:
            limits = effective_limits(db, task.task_id).model_dump()
            limits["max_execution_ms"] = 150
            put(db, "budget_extension:" + task.task_id, {"limits": limits}, 1)
        original = self.agent.run_attempt
        calls = []

        async def slow(context, package, attempt):
            calls.append(context.run_id)
            await asyncio.sleep(0.18)
            return await original(context, package, attempt)

        self.agent.run_attempt = slow
        bridge = SQLiteApprovalBridge(self.database)
        execution = asyncio.create_task(worker.run_once())
        seen = []
        async with asyncio.timeout(8):
            while not execution.done():
                await asyncio.sleep(0.02)
                for item in bridge.list(task.task_id):
                    if item.status == "pending":
                        self.assertEqual(item.offer.dimension, "execution_ms")
                        self.assertIsNone(item.expires_at)
                        self.assertEqual(item.run_id, calls[0])
                        seen.append(item.request_id)
                        bridge.decide(task.task_id, item.request_id, DecisionInput(
                            action="extend", expected_revision=item.revision, command_id=item.request_id))
            await execution
        self.assertTrue(seen)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.query("SELECT run_id FROM jobs WHERE kind='execute'"), [(calls[0],)])
        self.assertEqual(self.tasks.get_task(task.task_id).status, "COMPLETED")
        self.assertEqual(self.query("SELECT count(*) FROM budget_ledger WHERE settled_at IS NULL"), [(0,)])

    async def test_request_limit_stops_execution_and_approval_restarts_only_once(self):
        task = self.enqueue_research()
        policy = self.grant_requests(task, 1)
        worker = self.make_worker()
        await worker.run_once()
        task = self.tasks.get_task(task.task_id)
        plan = self.tasks.get_plan_draft(task.task_id)
        self.orchestrator.confirm_plan(task.task_id, review(task, plan), ("stub-candidate",))
        original = self.agent.run_attempt

        async def run(context, package, attempt):
            policy.reserve(task.task_id)
            policy.reserve(task.task_id)
            self.fail("The second request must not run.")

        self.agent.run_attempt = run
        self.assertTrue(await worker.run_once())
        self.assertFalse(await worker.run_once())
        self.assertEqual(self.sandbox._workspaces, {})
        self.assertEqual(self.tasks.get_task(task.task_id).waiting_reason, WaitingReason.BUDGET_EXHAUSTED)
        self.assertEqual(self.query("SELECT count(*) FROM budget_ledger WHERE settled_at IS NULL"), [(0,)])
        base = "/api/tasks/" + task.task_id
        with TestClient(create_app(self.database, clarify=None)) as api:
            self.assertIn("requests", api.get(base + "/budget").json()["exhausted"])
            item, = api.get(base + "/approvals").json()
            self.assertTrue(item["request_budget"]["restart"])
            self.assertEqual(item["run_id"], api.get(base).json()["latest_run_id"])
            url = base + "/approvals/" + item["request_id"] + "/decision"
            body = dict(action="extend", command_id="more", request_limit=301,
                        expected_revision=item["revision"], reason="继续执行")
            self.assertEqual(api.post(url, json={**body, "request_limit": 1}).status_code, 409)
            self.assertEqual(api.post(url, json={**body, "limits": item["current_budget"]}).status_code, 422)
            self.assertEqual(api.post(url, json={**body, "expected_revision": 0}).status_code, 409)
            result = api.post(url, json=body)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(api.post(url, json=body).json(), result.json())
            self.assertTrue(result.json()["resumed_run_id"])
            self.assertEqual(result.json()["request_budget"]["approved_limit"], 301)
            grant = api.get(base + "/consent").json()
            self.assertEqual((grant["limit"], grant["used"], grant["state"]), (301, 1, "active"))
            self.assertIn("301 次", grant["notice"])
            self.assertNotEqual(grant["scope"], policy.scope)
            self.assertEqual(api.get(base).json()["package_version"], item["package_version"])
        self.agent.run_attempt = original
        OutboundPolicy.lookup(self.database, task.task_id).reserve(task.task_id)
        self.assertTrue(await worker.run_once())
        self.assertEqual(self.tasks.get_task(task.task_id).status, TaskStatus.COMPLETED)
        self.assertFalse(await worker.run_once())

    async def test_request_batch_waits_before_search_and_refusal_does_not_retry(self):
        task = self.enqueue_research()
        policy = self.grant_requests(task, 2)
        search = AsyncMock()

        @asynccontextmanager
        async def limited(job):
            async def research(context, goal):
                client = MeteredSearch(TaskSearch(search, policy, task.task_id), job)
                await client.search("version", limit=1, sources=("github", "stackoverflow"))
                self.fail("Need a spare model call after both providers.")
            self.agent.research = research
            yield self.workflow

        worker = Worker(self.jobs, self.tasks, self.events, limited)
        await worker.run_once()
        search.search.assert_not_awaited()
        self.assertEqual(SQLiteBudgetLedger(self.database).read(task.task_id).used.search_rounds, 0)
        base = "/api/tasks/" + task.task_id
        with TestClient(create_app(self.database, clarify=None)) as api:
            item, = api.get(base + "/approvals").json()
            self.assertEqual(item["request_budget"]["minimum"], 3)
            self.assertEqual(item["request_budget"]["used"], 0)
            url = base + "/approvals/" + item["request_id"] + "/decision"
            result = api.post(url, json=dict(action="deny", command_id="stop", reason="停止",
                                             expected_revision=item["revision"]))
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(api.get(base).json()["status"], "FAILED")
            self.assertEqual(api.get(base + "/consent").json()["limit"], 2)
        self.assertFalse(await worker.run_once())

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

    async def queue_blocked_execution(self):
        task = self.enqueue_research()
        worker = self.make_worker()
        await worker.run_once()
        task = self.tasks.get_task(task.task_id)
        draft = self.tasks.get_plan_draft(task.task_id)
        approved = self.orchestrator.confirm_plan(task.task_id, review(task, draft), ("stub-candidate",)).task
        package = self.tasks.get_package_version(task.task_id, approved.package_version)

        async def chunks():
            yield b"fixture execution log"

        artifact = await self.artifacts.publish(chunks(), media_type="text/plain")
        blockers = []

        class BlockedRunner:
            async def run_attempt(self, context, package, attempt):
                blocker = ExecutionBlocker(attempt_id=attempt.attempt_id, description="Private fixture diagnostic",
                                           artifacts=(artifact,))
                blockers.append(blocker)
                failed = attempt.model_copy(update={"status": RunStatus.FAILED, "artifacts": (artifact,)})
                return ExecutionOutcome(attempt=failed, blocker=blocker)

        self.workflow.execution = BlockedRunner()
        return worker, task, package, draft, blockers

    async def test_failure_research_replaces_complete_plan_but_requires_fresh_review(self):
        worker, task, package, original, _ = await self.queue_blocked_execution()
        model = Model(
            ("assess_failure", {"action": "research", "reason": "Try a compatible runtime."}),
            ("submit_plan", revised_plan()),
        )
        self.workflow.research = ResearchAgent(model, AsyncMock(), self.artifacts)
        self.assertTrue(await worker.run_once())
        previous, = self.query("SELECT run_id,result_json FROM runs")
        self.assertTrue(await self.make_worker().run_once())
        self.assertFalse(await worker.run_once())
        self.assertEqual(self.query("SELECT run_id,result_json FROM runs"), [previous])
        self.assertIn("solution_execution", str(model.history[0]))
        self.assertNotIn("fixture execution log", str(model.history))
        updated = self.tasks.get_task(task.task_id)
        draft = self.tasks.get_plan_draft(task.task_id)
        self.assertEqual(updated.waiting_reason, WaitingReason.CONFIRM_PACKAGE)
        self.assertEqual(updated.package_version, package.reference())
        self.assertEqual(draft.reproduction_steps, ("python parse.py",))
        self.assertEqual(draft.execution_scope.writable_paths, ("parse.py",))
        self.assertEqual(draft.environment_spec.base_image, "python:3.11")
        self.assertEqual(draft.verification_oracle.acceptance_assertions, ("ids",))
        self.assertEqual(draft.goal_version, original.goal_version)
        with self.assertRaises(StaleConfirmation):
            self.orchestrator.confirm_plan(task.task_id, review(updated, original), ("stub-candidate",))
        with TestClient(create_app(self.database)) as client:
            latest = client.get(f"/api/tasks/{task.task_id}/research/versions").json()["drafts"][0]
            self.assertEqual(latest["base_version"], package.version)
            self.assertEqual(latest["source_run_id"], previous[0])

    async def test_failure_analysis_can_keep_report_or_ask_for_data(self):
        worker, task, package, _, _ = await self.queue_blocked_execution()
        model = Model(("assess_failure", dict(action="needs_input", reason="Insufficient data",
                                               questions=["Please supply a sample."])))
        self.workflow.research = ResearchAgent(model, AsyncMock(), self.artifacts)
        await worker.run_once()
        await worker.run_once()
        updated = self.tasks.get_task(task.task_id)
        self.assertEqual(updated.waiting_reason, WaitingReason.RESEARCH_FOLLOWUP)
        self.assertEqual(updated.package_version, package.reference())
        self.assertIsNone(self.tasks.get_plan_draft(task.task_id))
        self.assertFalse(await worker.run_once())

    async def test_stop_after_analysis_retains_completed_run_and_does_not_requeue(self):
        worker, task, _, _, _ = await self.queue_blocked_execution()
        model = Model(("assess_failure", dict(action="stop", reason="Restart Docker.")))
        self.workflow.research = ResearchAgent(model, AsyncMock(), self.artifacts)
        await worker.run_once()
        await worker.run_once()
        waiting = self.tasks.get_task(task.task_id)
        self.assertEqual((waiting.status, waiting.waiting_reason), (TaskStatus.WAITING_USER, WaitingReason.RESEARCH_FOLLOWUP))
        self.assertEqual(self.query("SELECT status FROM runs"), [("FINISHED",)])
        self.assertIn("Restart Docker.", self.tasks.list_messages(task.task_id)[-1].text)
        self.assertFalse(await self.make_worker().run_once())

    async def test_failed_initialization_without_attempt_keeps_failed_run_after_analysis(self):
        worker, task, _, _, _ = await self.queue_blocked_execution()
        model = Model(("assess_failure", dict(action="stop", reason="Restart Docker.")))
        self.workflow.research = ResearchAgent(model, AsyncMock(), self.artifacts)
        self.workflow.verification.run_baseline = AsyncMock(side_effect=OSError("password=private-marker"))
        with self.assertLogs("reproagent.worker.service", level="ERROR"):
            await worker.run_once()
        self.assertEqual(self.tasks.get_task(task.task_id).status, TaskStatus.RESEARCHING)
        status, raw = self.query("SELECT status,result_json FROM runs")[0]
        self.assertEqual(status, "FAILED")
        self.assertIsNone(json.loads(raw)["blocker_research"]["source"]["attempt_id"])
        self.assertTrue(await self.make_worker().run_once())
        self.assertFalse(await worker.run_once())
        self.assertIn("OSError", str(model.history))
        self.assertNotIn("private-marker", str(model.history))
        waiting = self.tasks.get_task(task.task_id)
        self.assertEqual((waiting.status, waiting.waiting_reason), (TaskStatus.WAITING_USER, WaitingReason.RESEARCH_FOLLOWUP))
        self.assertEqual(self.query("SELECT status,result_json FROM runs"), [(status, raw)])

    async def test_blocked_run_keeps_report_and_frozen_oracle_while_research_reopens_review(self):
        worker, task, package, original, blockers = await self.queue_blocked_execution()
        goal = self.tasks.get_goal_version(task.task_id, task.goal_version)

        async def supplemental(context, original_package, blocker):
            self.assertEqual(original_package.reference(), package.reference())
            self.assertEqual(blocker.attempt_id, blockers[0].attempt_id)
            self.assertEqual(blocker.artifacts, ())
            self.assertNotIn("Private fixture diagnostic", blocker.description)
            result = await self.agent.research(context, goal)
            return replace(result, proposed_scope=ExecutionScope(writable_paths=("unreviewed.py",)),
                           reproduction_steps=("unexpected command",))

        self.agent.research_blocker = AsyncMock(side_effect=supplemental)
        self.assertTrue(await worker.run_once())
        interim = self.tasks.get_task(task.task_id)
        self.assertEqual(interim.status, TaskStatus.RESEARCHING)
        self.assertEqual(interim.package_version, package.reference())
        self.assertIsNone(self.tasks.get_plan_draft(task.task_id))
        ((run_id, status, original_report),) = self.query("SELECT run_id,status,result_json FROM runs")
        self.assertEqual(status, "FINISHED")
        recorded = json.loads(original_report)["blocker_research"]
        self.assertEqual(recorded["source"]["run_id"], run_id)
        self.assertEqual(recorded["blocker"]["artifacts"][0]["sha256"], blockers[0].artifacts[0].sha256)
        self.assertTrue(await worker.run_once())
        self.agent.research_blocker.assert_awaited_once()
        self.assertFalse(await worker.run_once())
        updated = self.tasks.get_task(task.task_id)
        self.assertEqual(updated.waiting_reason, WaitingReason.CONFIRM_PACKAGE)
        self.assertEqual(updated.package_version, package.reference())
        draft = self.tasks.get_plan_draft(task.task_id)
        self.assertGreater(draft.version, original.version)
        self.assertEqual(draft.goal_version, package.goal_version)
        self.assertEqual(draft.execution_scope, package.execution_scope)
        self.assertEqual(draft.environment_spec, package.environment_spec)
        self.assertEqual(draft.reproduction_steps, package.reproduction_steps)
        self.assertEqual(draft.verification_oracle, original.verification_oracle)
        with TestClient(create_app(self.database)) as client:
            outcome = client.get(f"/api/tasks/{task.task_id}/research-outcome")
            self.assertEqual(outcome.status_code, 200, outcome.text)
            self.assertEqual(outcome.json()["source_execution"], recorded["source"])
            self.assertEqual(client.get(f"/api/tasks/{task.task_id}/runs/{run_id}/report").status_code, 200)
        with self.assertRaises(StaleConfirmation):
            self.orchestrator.confirm_plan(task.task_id, review(updated, original), ("stub-candidate",))
        self.assertEqual(self.query("SELECT run_id,result_json FROM runs"), [(run_id, original_report)])

    async def test_automatic_research_prompt_excludes_execution_diagnostics_even_on_shared_model(self):
        worker, _, _, _, blockers = await self.queue_blocked_execution()
        self.assertTrue(await worker.run_once())
        model = AsyncMock()
        model.run.side_effect = [AgentTurn('{"query":"version compatibility"}'), AgentTurn('{"questions":["Which version?"]}')]
        source = AsyncMock(spec=PublicResearch)
        source.search.return_value = [{"url": "https://example.org/guide", "excerpt": "Check the version"}]
        self.workflow.research = ResearchAgent(model, source, self.artifacts)
        self.assertTrue(await worker.run_once())
        self.assertEqual(model.run.await_count, 2)
        prompt = model.run.await_args.args[0]
        self.assertNotIn("fixture execution log", prompt)
        self.assertNotIn(blockers[0].description, prompt)
        self.assertNotIn(blockers[0].artifacts[0].artifact_id, prompt)
        self.assertIn(blockers[0].attempt_id, prompt)
        self.assertIn("candidate_blocked", prompt)

    async def test_budget_extension_retries_new_user_feedback_instead_of_old_blocker(self):
        worker, task, package, _, _ = await self.queue_blocked_execution()
        self.agent.research_blocker = AsyncMock(wraps=self.agent.research_blocker)
        self.agent.research = AsyncMock(wraps=self.agent.research)
        await worker.run_once()
        await worker.run_once()
        ledger = SQLiteBudgetLedger(self.database)
        usage = BudgetUsage(search_rounds=package.budget.max_search_rounds)
        ticket = await ledger.reserve(task_id=task.task_id, run_id=None, operation_id="last-search", estimate=usage)
        await ledger.settle(ticket, usage)
        url = f"/api/tasks/{task.task_id}"
        with TestClient(create_app(self.database)) as client:
            response = client.post(url + "/research/feedback", json={
                "command_id": "user-feedback", "expected_revision": client.get(url).json()["revision"],
                "goal_version": task.goal_version.model_dump(), "feedback": "Keep pandas 2.2",
                "research_job_id": client.get(url + "/research-outcome").json()["job_id"],
            })
            self.assertEqual(response.json()["waiting_reason"], "budget_exhausted", response.text)
            item, = client.get(url + "/approvals").json()
            limits = package.budget.model_dump()
            limits["max_search_rounds"] += 1
            approval = client.post(url + "/approvals/" + item["request_id"] + "/decision", json={
                "action": "extend", "expected_revision": item["revision"], "limits": limits,
                "reason": "继续用户反馈", "command_id": "extend-feedback",
            })
            self.assertEqual(approval.status_code, 200, approval.text)
            self.assertTrue(await worker.run_once())
            self.agent.research_blocker.assert_awaited_once()
            self.agent.research.assert_awaited_once()
            self.assertEqual(self.agent.research.await_args.args[0].research_feedback, "Keep pandas 2.2")
            self.assertIsNone(client.get(url + "/research-outcome").json()["source_execution"])

    async def test_mid_research_budget_stop_replaces_old_outcome_and_publishes_source(self):
        worker, task, package, _, blockers = await self.queue_blocked_execution()
        await worker.run_once()
        ledger = SQLiteBudgetLedger(self.database)
        usage = BudgetUsage(tokens=package.budget.max_tokens - 1)
        ticket = await ledger.reserve(task_id=task.task_id, run_id=None, operation_id="earlier-model", estimate=usage)
        await ledger.settle(ticket, usage)
        job_id, = self.query("SELECT job_id FROM jobs WHERE status='QUEUED'")[0]
        run_id, = self.query("SELECT run_id FROM runs")[0]

        async def over_budget(context, package, blocker):
            await ledger.reserve(task_id=task.task_id, run_id=None, operation_id="blocked-model",
                                 category="model", estimate=BudgetUsage(tokens=2))
            self.fail("model admission should have stopped the task")

        self.agent.research_blocker = over_budget
        self.assertTrue(await worker.run_once())
        url = f"/api/tasks/{task.task_id}"
        with TestClient(create_app(self.database)) as client:
            detail = client.get(url).json()
            self.assertEqual((detail["waiting_reason"], detail["research_status"]),
                             ("budget_exhausted", "budget_exhausted"))
            outcome = client.get(url + "/research-outcome").json()
            self.assertEqual((outcome["job_id"], outcome["retry_reason"]), (job_id, "budget_authorization"))
            self.assertEqual(outcome["source_execution"], {
                "run_id": run_id, "attempt_id": blockers[0].attempt_id, "kind": "candidate_blocked",
            })
            events = client.get(url + "/events", params={"limit": 100}).json()["items"]
            self.assertEqual([e["payload"] for e in events if e["type"] == "research.outcome"],
                             [{"job_id": job_id, "status": "budget_exhausted"}])
            self.assertEqual(client.get(url + "/plan").status_code, 404)
            self.assertEqual(client.get(url + "/runs/" + run_id + "/report").status_code, 200)

    async def test_blocker_followup_waits_for_budget_then_resumes_same_handoff(self):
        worker, task, package, original, blockers = await self.queue_blocked_execution()
        policy = OutboundPolicy(self.database, "blocker-fixture", "固定资料补研验收", 8)
        with closing(connect(self.database)) as db:
            policy.grant(db, task.task_id)
        worker.jobs = JobRepository(self.database, outbound_scope=policy.scope)

        ledger = SQLiteBudgetLedger(self.database)
        used = BudgetUsage(search_rounds=package.budget.max_search_rounds)
        reservation = await ledger.reserve(task_id=task.task_id, run_id=None, operation_id="prior-research", estimate=used)
        await ledger.settle(reservation, used)

        model = AsyncMock(spec=AgentBackendAdapter)
        model.run.return_value = AgentTurn(json.dumps({"candidates": [{
            "candidate_id": "nullable-int", "title": "Use nullable integers",
            "steps": ["Preserve missing integer values"], "evidence_ids": ["source-1"],
        }]}), total_tokens=17)
        model.run.side_effect = [AgentTurn('{"query":"nullable numbers"}', total_tokens=7), model.run.return_value]
        source = AsyncMock(spec=PublicResearch)
        source_url = "https://pandas.pydata.org/docs/user_guide/integer_na.html"
        source.search.return_value = [{"url": source_url, "excerpt": "Nullable integers preserve missing values."}]

        @asynccontextmanager
        async def metered_workflow(job):
            research = ResearchAgent(MeteredModel(TaskModel(model, policy, task.task_id), job),
                                     MeteredSearch(TaskSearch(source, policy, task.task_id), job), self.artifacts)
            self.workflow.research = research
            yield self.workflow

        app = create_app(self.database)
        url = f"/api/tasks/{task.task_id}"
        with TestClient(app) as client:
            services = replace(app.state.services(), outbound=policy)
            app.state.services = lambda: services

            def get(path=""):
                response = client.get(url + path)
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()

            self.assertTrue(await worker.run_once())
            run_id = get()["latest_run_id"]
            report_path = f"/runs/{run_id}/report"
            report = get(report_path)
            before = get("/budget")
            grant = get("/consent")
            self.assertEqual(before["remaining"]["search_rounds"], 0)
            worker.workflow = metered_workflow
            self.assertTrue(await worker.run_once())
            self.assertFalse(await worker.run_once())
            self.assertEqual(get()["waiting_reason"], "budget_exhausted")
            stopped = get("/research-outcome")
            self.assertEqual(stopped["status"], "budget_exhausted")
            handoff = {"run_id": run_id, "attempt_id": blockers[0].attempt_id, "kind": "candidate_blocked"}
            self.assertEqual(stopped["source_execution"], handoff)
            self.assertEqual(get("/budget")["used"], before["used"])
            self.assertEqual(get("/consent"), grant)
            source.search.assert_not_awaited()
            model.run.assert_not_awaited()

            approval, = get("/approvals")
            decision_url = f'{url}/approvals/{approval["request_id"]}/decision'
            decision = {
                "command_id": "retry-blocker", "expected_revision": approval["revision"],
                "action": "extend", "reason": "Approve one additional search round",
                "limits": {**before["limits"], "max_search_rounds": used.search_rounds + 1},
            }
            response = client.post(decision_url, json=decision)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "resolved")
            self.assertEqual(client.post(decision_url, json=decision).json(), response.json())
            self.assertEqual(get("/budget")["remaining"]["search_rounds"], 1)

            with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": "1000"}):
                self.assertTrue(await worker.run_once())
            self.assertFalse(await worker.run_once())
            source.search.assert_awaited_once()
            self.assertEqual(model.run.await_count, 2)
            prompt = model.run.await_args.args[0]
            self.assertIn(handoff["attempt_id"], prompt)
            self.assertNotIn(blockers[0].description, prompt)
            self.assertNotIn(blockers[0].artifacts[0].artifact_id, prompt)
            after = get("/budget")
            self.assertEqual(after["used"]["search_rounds"], used.search_rounds + 1)
            self.assertEqual(after["used"]["tokens"] - before["used"]["tokens"], 24)
            self.assertEqual(after["used"]["cost_usd_micros"] - before["used"]["cost_usd_micros"], 24)
            self.assertEqual(len(after["charges"]) - len(before["charges"]), 3)
            added = after["charges"][len(before["charges"]):]
            self.assertEqual(len({c["operation_id"] for c in added}), 3)
            self.assertEqual(len({c["reservation_id"] for c in added}), 3)
            self.assertTrue(all(c["status"] == "settled" and c["run_id"] is None for c in added))
            self.assertCountEqual([c["category"] for c in added], ["model", "search", "model"])
            self.assertEqual(get("/consent")["used"], grant["used"] + 4)
            self.assertEqual(get("/consent")["scope"], grant["scope"])

            outcome = get("/research-outcome")
            self.assertEqual(outcome["status"], "reviewable")
            self.assertEqual(outcome["source_execution"], handoff)
            self.assertEqual([item["source_url"] for item in outcome["sources"]], [source_url])
            self.assertEqual(get()["waiting_reason"], "confirm_package")
            self.assertEqual(get(report_path), report)
            self.assertEqual(len(get("/runs")), 1)
            new_draft = get("/plan")
            self.assertEqual(new_draft["reference"]["version"], original.version + 1)
            self.assertEqual(new_draft["goal_version"], package.goal_version.model_dump())
            self.assertEqual(new_draft["execution_scope"], package.execution_scope.model_dump(mode="json"))
            self.assertEqual(new_draft["verification_oracle"], original.verification_oracle.model_dump(mode="json"))
            review_command = {"expected_revision": get()["revision"], "selected_candidate_ids": ["nullable-int"]}
            stale = client.post(url + "/plan/confirm", json={**review_command, "reviewed": original.reference().model_dump()})
            self.assertEqual(stale.status_code, 409, stale.text)
            confirmed = client.post(url + "/plan/confirm", json={**review_command, "reviewed": new_draft["reference"]})
            self.assertEqual(confirmed.status_code, 200, confirmed.text)
            self.assertEqual(len(get("/runs")), 2)
            self.assertEqual(get(report_path), report)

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
