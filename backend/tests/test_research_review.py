import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.approvals import SQLiteApprovalBridge
from reproagent.domain.models import BudgetUsage, ExecutionScope, GoalCardVersion
from reproagent.domain.ports import ApprovalRequest, BudgetExceeded, ResearchResult, RunContext
from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.jobs import JobRepository, LeaseLost
from reproagent.worker.__main__ import stub_worker


class ResearchReviewTests(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "db"
        self.client = self.enterContext(TestClient(create_app(self.db)))
        task = self.client.post("/api/tasks", json={"prompt": "目标：整数转换\n实际：浮点\n预期：整数"}).json()
        self.task = task["id"]
        self.url = "/api/tasks/" + self.task
        self.feedback = self.url + "/research/feedback"
        self.goal = self.confirm_goal()

    def get(self, path=""):
        response = self.client.get(self.url + path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def confirm_goal(self):
        goal = GoalCardVersion.model_validate(self.get("/goal"))
        result = self.client.post(self.url + "/goal/confirm", json={
            "expected_revision": self.get()["revision"], "reviewed": goal.reference().model_dump(),
        })
        self.assertEqual(result.status_code, 200, result.text)
        return goal.reference().model_dump()

    def work(self):
        self.assertTrue(asyncio.run(stub_worker(self.db).run_once()))

    def plan_command(self):
        self.work()
        draft = self.get("/plan")
        return dict(expected_revision=self.get()["revision"], command_id="attempt-a", goal_version=self.goal,
                    draft_version=draft["reference"], feedback="保留第一项，再找兼容的方案",
                    keep_candidate_ids=[draft["candidates"][0]["candidate_id"]])

    def confirm(self, intent):
        return self.client.post(self.url + "/plan/confirm", json={
            "expected_revision": intent["expected_revision"], "reviewed": intent["draft_version"],
            "selected_candidate_ids": intent["keep_candidate_ids"],
        })

    def test_archive_retry_and_frozen_run(self):
        body = self.plan_command()
        self.assertEqual(self.client.post(self.url + "/messages", json={"text": "仅留言"}).status_code, 201)
        self.assertFalse(asyncio.run(stub_worker(self.db).run_once()))
        previous_messages = self.get("/messages")
        previous_events = self.get("/events")["items"]
        first = self.client.post(self.feedback, json=body)
        self.assertEqual(first.status_code, 200, first.text)
        messages = self.get("/messages")
        self.assertEqual(len(messages), len(previous_messages) + 1)
        feedback = messages[-1]
        self.assertEqual((feedback["role"], feedback["text"]), ("user", body["feedback"]))
        events = self.get("/events")["items"][len(previous_events):]
        self.assertEqual([event["type"] for event in events], ["message.added", "task.status_changed"])
        self.assertEqual(events[0]["payload"]["message_id"], feedback["message_id"])
        self.assertEqual(self.client.get(self.url + "/plan").status_code, 404)
        self.assertFalse(self.get("/research/versions")["drafts"][0]["confirmable"])
        self.assertEqual(self.confirm(body).status_code, 409)
        self.assertEqual(self.get("/runs"), [])
        with TestClient(create_app(self.db)) as restarted:
            self.assertEqual(restarted.get(self.url + "/messages").json(), messages)
            self.assertEqual(restarted.post(self.feedback, json=body).json(), first.json())
        self.assertEqual(self.client.post(self.feedback, json={**body, "feedback": "不同意图"}).status_code, 409)
        self.assertEqual(self.get("/messages"), messages)
        self.assertEqual(self.get("/events")["items"][len(previous_events):], events)
        worker = stub_worker(self.db)
        agent = worker.workflow.research
        agent.research = AsyncMock(wraps=agent.research)
        self.assertTrue(asyncio.run(worker.run_once()))
        context = agent.research.await_args.args[0]
        self.assertEqual(context.research_feedback, body["feedback"])
        self.assertEqual(context.previous_plan.reference().model_dump(), body["draft_version"])
        self.assertFalse(asyncio.run(worker.run_once()))
        newer = self.get("/plan")
        self.assertEqual(newer["goal_version"], self.goal)
        self.assertEqual(newer["reference"]["version"], body["draft_version"]["version"] + 1)
        current = {**body, "draft_version": newer["reference"], "expected_revision": self.get()["revision"]}
        confirmed = self.confirm(current)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        history = self.get("/research/versions")
        self.assertEqual([d["confirmable"] for d in history["drafts"]], [False, False])
        frozen, = history["packages"]
        self.assertEqual(frozen["package"]["selected_candidate_ids"], body["keep_candidate_ids"])
        self.assertEqual(frozen["package"]["execution_scope"], newer["execution_scope"])
        self.assertEqual(frozen["run_ids"], [confirmed.json()["task"]["latest_run_id"]])
        self.assertEqual(self.client.post(self.feedback, json={**current, "command_id":"late"}).status_code, 409)

    def test_execution_scope_revision_requires_explicit_review_of_the_published_plan(self):
        first = self.plan_command()
        original = self.confirm(first).json()["task"]
        frozen, = self.get("/research/versions")["packages"]
        jobs = JobRepository(self.db)
        job = jobs.claim("worker", lease_ms=60000)
        self.assertEqual(job.run_id, original["latest_run_id"])
        approval = SQLiteApprovalBridge(self.db).register(
            RunContext(task_id=self.task, run_id=job.run_id, emit_event=None),
            ApprovalRequest(request_id="scope", description="需要新增写入权限",
                            requested_scope=ExecutionScope(writable_paths=("changed.py",))),
        )
        url = self.url + "/approvals/scope/decision"
        command = dict(expected_revision=approval.revision, command_id="change",
                       action="request_revision", reason="重新核对权限")
        self.assertEqual(self.client.post(url, json={**command, "action": "allow"}).status_code, 409)
        before = self.get("/events")["items"]
        result = self.client.post(url, json=command)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.client.post(url, json=command).json(), result.json())

        task, draft = self.get(), self.get("/plan")
        self.assertEqual((task["status"], task["waiting_reason"]), ("WAITING_USER", "confirm_package"))
        self.assertEqual(task["package_version"], original["package_version"])
        self.assertEqual(draft["reference"]["version"], first["draft_version"]["version"] + 1)
        self.assertEqual(draft["execution_scope"]["writable_paths"], ["changed.py"])
        events = self.get("/events")["items"][len(before):]
        self.assertEqual([e["type"] for e in events], ["plan.updated", "task.status_changed"])
        self.assertEqual(events[0]["payload"]["version"], draft["reference"])
        self.assertEqual(events[1]["payload"]["revision"], task["revision"])
        current, old = self.get("/research/versions")["drafts"]
        self.assertTrue(current["confirmable"])
        self.assertFalse(old["confirmable"])
        self.assertEqual(current["draft"]["reference"], draft["reference"])
        with self.assertRaises(LeaseLost):
            jobs.finish(job, "SUCCEEDED", run_result={})
        stale = {**first, "expected_revision": task["revision"]}
        self.assertEqual(self.confirm(stale).status_code, 409)
        self.assertIsNone(jobs.claim("other", lease_ms=60000))

        review = {**stale, "draft_version": draft["reference"]}
        confirmed = self.confirm(review)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(self.confirm(review).status_code, 409)
        self.work()
        self.assertFalse(asyncio.run(stub_worker(self.db).run_once()))
        new_package, old_package = self.get("/research/versions")["packages"]
        self.assertEqual(old_package, frozen)
        self.assertEqual(new_package["package"]["execution_scope"], draft["execution_scope"])
        self.assertEqual(new_package["run_ids"], [confirmed.json()["task"]["latest_run_id"]])
        self.assertNotIn(job.run_id, new_package["run_ids"])

    def test_followup_without_previous_draft_and_bad_target(self):
        worker = stub_worker(self.db)
        worker.workflow.research.research = AsyncMock(return_value=ResearchResult(
            evidence=(), candidates=(), questions=("版本？",)))
        asyncio.run(worker.run_once())
        body = dict(command_id="answer", goal_version=self.goal, expected_revision=self.get()["revision"],
                    research_job_id=self.get("/research-outcome")["job_id"], feedback="使用 pandas 1.5")
        previous_messages = self.get("/messages")
        for change in ({"research_job_id":"other"}, {"keep_candidate_ids":["missing"]}):
            self.assertEqual(self.client.post(self.feedback, json={**body, **change}).status_code, 409)
        self.assertEqual(self.get("/messages"), previous_messages)
        self.assertEqual(self.client.post(self.feedback, json=body).json()["status"], "RESEARCHING")
        self.assertEqual(self.get("/messages")[-1]["text"], body["feedback"])
        self.work()
        self.assertEqual(self.get()["waiting_reason"], "confirm_package")

    def test_confirmation_and_feedback_are_mutually_exclusive(self):
        body = self.plan_command()
        with ThreadPoolExecutor(max_workers=2) as pool:
            submitted = pool.submit(self.client.post, self.feedback, json=body)
            result = self.confirm(body)
        self.assertEqual(sorted([submitted.result().status_code, result.status_code]), [200,409])
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs WHERE status='QUEUED'").fetchone(), (1,))
        self.assertEqual(len(self.get("/runs")), int(result.status_code == 200))

    def test_budget_pause_and_approval_keep_intent_and_usage(self):
        body = self.plan_command()
        ledger = SQLiteBudgetLedger(self.db)
        limits = self.get("/budget")["limits"]
        usage = BudgetUsage(search_rounds=limits["max_search_rounds"])
        ticket = asyncio.run(ledger.reserve(task_id=self.task, run_id=None, operation_id="prior", estimate=usage))
        asyncio.run(ledger.settle(ticket, usage))
        response = self.client.post(self.feedback, json=body).json()
        self.assertEqual(response["waiting_reason"], "budget_exhausted")
        self.assertFalse(asyncio.run(stub_worker(self.db).run_once()))
        with TestClient(create_app(self.db)) as restarted:
            messages = restarted.get(self.url + "/messages").json()
            self.assertEqual(messages[-1]["text"], body["feedback"])
            self.assertEqual(restarted.post(self.feedback, json=body).json(), response)
        self.assertEqual(self.get("/messages"), messages)
        item, = self.get("/approvals")
        limits["max_search_rounds"] += 1
        decision = self.client.post(self.url + "/approvals/" + item["request_id"] + "/decision", json={
            "action":"extend", "expected_revision":item["revision"], "limits":limits,
            "reason":"同意追加一轮", "command_id":"increase",
        })
        self.assertEqual(decision.status_code, 200, decision.text)
        worker = stub_worker(self.db)
        runner = worker.workflow.research
        runner.research = AsyncMock(wraps=runner.research)
        asyncio.run(worker.run_once())
        self.assertEqual(runner.research.await_args.args[0].remaining_searches, 1)
        self.assertEqual(runner.research.await_args.args[0].research_feedback, body["feedback"])
        self.assertEqual(self.get("/budget")["used"]["search_rounds"], usage.search_rounds)
        self.assertEqual(self.get("/messages"), messages)

    def test_feedback_spending_last_search_requires_another_round_to_resume(self):
        body = self.plan_command()
        submitted = self.client.post(self.feedback, json=body)
        self.assertEqual(submitted.status_code, 200, submitted.text)
        ledger = SQLiteBudgetLedger(self.db)
        worker = stub_worker(self.db)

        async def exhaust_searches(context, goal):
            usage = BudgetUsage(search_rounds=context.remaining_searches)
            ticket = await ledger.reserve(task_id=self.task, run_id=None, operation_id="feedback-search",
                                          estimate=usage, category="search")
            await ledger.settle(ticket, usage)
            return ResearchResult(evidence=(), candidates=(), budget_exhausted=True)

        worker.workflow.research.research = exhaust_searches
        self.assertTrue(asyncio.run(worker.run_once()))
        item, = self.get("/approvals")
        self.assertIn("search_rounds", item["reason"])
        bill = self.get("/budget")
        decision = f"{self.url}/approvals/{item['request_id']}/decision"
        limits = item["current_budget"].copy()
        limits["max_tokens"] += 100
        command = dict(command_id="extend", expected_revision=item["revision"],
                       action="extend", reason="继续补研", limits=limits)
        rejected = self.client.post(decision, json=command)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(rejected.json()["detail"]["code"], "invalid_transition")
        self.assertEqual(self.get("/approvals"), [item])
        self.assertEqual(self.get("/budget"), bill)
        self.assertFalse(asyncio.run(worker.run_once()))

        limits["max_search_rounds"] += 1
        accepted = self.client.post(decision, json=command)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        resumed = stub_worker(self.db)
        agent = resumed.workflow.research
        agent.research = AsyncMock(wraps=agent.research)
        self.assertTrue(asyncio.run(resumed.run_once()))
        context = agent.research.await_args.args[0]
        self.assertEqual((context.remaining_searches, context.research_feedback), (1, body["feedback"]))
        self.assertEqual(self.get()["waiting_reason"], "confirm_package")

    def test_execution_extension_needs_time_but_not_unused_searches(self):
        body = self.plan_command()
        ledger = SQLiteBudgetLedger(self.db)
        limits = self.get("/budget")["limits"]
        usage = BudgetUsage(search_rounds=limits["max_search_rounds"], execution_ms=limits["max_execution_ms"])
        ticket = asyncio.run(ledger.reserve(task_id=self.task, run_id=None, operation_id="prior", estimate=usage))
        asyncio.run(ledger.settle(ticket, usage))
        original = self.confirm(body).json()["task"]["latest_run_id"]
        with self.assertRaises(BudgetExceeded):
            asyncio.run(ledger.reserve(task_id=self.task, run_id=original, operation_id="model",
                                       estimate=BudgetUsage(tokens=limits["max_tokens"] + 1)))
        item, = self.get("/approvals")
        decision = f"{self.url}/approvals/{item['request_id']}/decision"
        limits["max_tokens"] += 100
        command = dict(command_id="extend", expected_revision=item["revision"],
                       action="extend", reason="继续执行", limits=limits)
        rejected = self.client.post(decision, json=command)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(len(self.get("/runs")), 1)
        limits["max_execution_ms"] += 10000
        accepted = self.client.post(decision, json=command)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertNotEqual(accepted.json()["resumed_run_id"], original)
        self.work()
        self.assertEqual(self.get()["status"], "COMPLETED")

    def test_explicit_change_requires_reconfirmation_and_preserves_old_goal(self):
        body = self.plan_command()
        response = self.client.post(self.feedback, json={**body, "action":"revise_goal"})
        self.assertEqual(response.json()["waiting_reason"], "confirm_goal")
        self.assertFalse(asyncio.run(stub_worker(self.db).run_once()))
        edit = self.client.patch(self.url + "/goal", json={
            "expected_revision":response.json()["revision"], "expected_behavior":"始终为整数",
        })
        self.assertEqual(edit.status_code, 200, edit.text)
        new_goal = self.confirm_goal()
        self.work()
        self.assertEqual(self.get("/plan")["goal_version"], new_goal)
        new, old = self.get("/research/versions")["goals"]
        self.assertEqual(old["content_hash"], self.goal["content_hash"])
        self.assertEqual(new["expected_behavior"]["value"], "始终为整数")
