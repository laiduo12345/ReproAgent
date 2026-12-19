import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from wait_clarification import settled

from reproagent.api.main import create_app
from reproagent.application.approvals import SQLiteApprovalBridge
from reproagent.domain.enums import RunStatus
from reproagent.domain.models import BudgetLimits, BudgetUsage, ExecutionScope, GoalCardVersion
from reproagent.domain.ports import (
    ApprovalRequest, BudgetExceeded, ExecutionBlocker, ExecutionOutcome, ResearchResult, RunContext,
)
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
        settled(self.client, self.url)
        self.feedback = self.url + "/research/feedback"
        self.goal = self.confirm_goal()

    def chat(self, text, **kwargs):
        body = dict(command_id="ask-" + str(self.get()["revision"]), expected_revision=self.get()["revision"],
                    goal_version=self.goal, text=text, **kwargs)
        url = self.url + "/research/messages"
        result = self.client.post(url, json=body)
        self.assertEqual(result.status_code, 202, result.text)
        self.assertEqual(self.client.post(url, json=body).json(), result.json())
        return result.json()

    def test_live_intervention_and_answer(self):
        worker = stub_worker(self.db)
        old = worker.jobs.claim("old", lease_ms=30000)
        result = self.chat("将环境从 Python 3.10 改为 3.12")
        self.assertEqual(self.get("/research/versions")["active_job_id"], result["job_id"])
        with self.assertRaises(LeaseLost):
            worker.jobs.finish(old, "SUCCEEDED")
        asyncio.run(worker.run_once())
        self.assertEqual(self.get()["waiting_reason"], "confirm_goal")
        self.assertEqual(self.get("/goal")["environment"][-1]["value"], "3.12")
        self.goal = self.confirm_goal()
        asyncio.run(worker.run_once())
        plan = self.get("/plan")
        self.chat("为什么？", citation={"version": plan["reference"], "candidate_id": plan["candidates"][0]["candidate_id"]})
        asyncio.run(worker.run_once())
        self.assertEqual(self.get("/plan"), plan)
        self.assertEqual(self.get("/messages")[-1]["role"], "assistant")
        self.assertEqual(self.get()["waiting_reason"], "confirm_package")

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

    def work(self, worker=None):
        self.assertTrue(asyncio.run((worker if worker is not None else stub_worker(self.db)).run_once()))

    def plan_command(self, worker=None):
        self.work(worker)
        draft = self.get("/plan")
        return dict(expected_revision=self.get()["revision"], command_id="attempt-a", goal_version=self.goal,
                    draft_version=draft["reference"], feedback="保留第一项，再找兼容的方案",
                    keep_candidate_ids=[draft["candidates"][0]["candidate_id"]])

    def confirm(self, intent):
        return self.client.post(self.url + "/plan/confirm", json={
            "expected_revision": intent["expected_revision"], "reviewed": intent["draft_version"],
            "selected_candidate_ids": intent["keep_candidate_ids"],
        })

    def test_research_attachments_do_not_implicitly_change_the_workspace(self):
        from reproagent.worker.runtime import confirmed_inputs

        self.work()
        def upload(name):
            response = self.client.post(self.url + "/uploads", files={"file":(name,b"example")})
            self.assertEqual(response.status_code, 201, response.text)
            return response.json()["upload_id"]
        self.chat("为什么？只作参考", attachment_ids=[upload("trace.log")])
        self.work()
        self.chat("替换实验输入", attachment_ids=[upload("main.py")])
        self.work()
        self.assertEqual(self.get()["waiting_reason"], "confirm_goal")
        worker = stub_worker(self.db)
        self.assertFalse(confirmed_inputs(self.db, worker.tasks, self.task))
        self.confirm_goal()
        inputs = confirmed_inputs(self.db, worker.tasks, self.task)
        self.assertEqual([f.path for f in inputs], ["main.py"])

    def test_failed_research_accepts_a_new_message_without_reusing_execution_approval(self):
        original = self.plan_command()
        self.assertEqual(self.client.post(self.feedback, json=original).status_code, 200)
        worker = stub_worker(self.db)
        worker.workflow.research.research = AsyncMock(side_effect=ValueError("private-marker"))
        with self.assertLogs("reproagent.worker.service", level="ERROR"):
            self.work(worker)
        self.assertEqual(self.get()["status"], "FAILED")
        self.assertTrue(self.get("/research/versions")["can_continue"])
        reply = self.get("/messages")[-1]
        self.assertEqual(reply["role"], "assistant")
        self.assertNotIn("private-marker", reply["text"])
        self.assertIn("讨论", reply["text"])
        citation = dict(version=original["draft_version"], candidate_id=original["keep_candidate_ids"][0])
        self.chat("为什么？", citation=citation)
        self.work()
        self.assertEqual(self.get()["waiting_reason"], "research_followup")
        self.assertFalse(self.get("/research/versions")["drafts"][0]["confirmable"])
        self.chat("按刚才的方向补研", action="research", citation=citation)
        self.work()
        self.assertEqual(self.get()["waiting_reason"], "confirm_package")
        self.assertGreater(self.get("/plan")["reference"]["version"], citation["version"]["version"])
        self.assertEqual(self.get("/runs"), [])

    def test_retry_resumes_after_saved_lookup(self):
        from reproagent.application.agents.research import ResearchAgent
        from reproagent.infrastructure.agent.adapters import AgentTurn, TransientModelError
        from reproagent.infrastructure.agent.metering import MeteredSearch
        from reproagent.infrastructure.storage.artifacts import LocalArtifactStore
        from types import SimpleNamespace
        import json

        first = self.plan_command()
        self.assertEqual(self.client.post(self.feedback, json=first).status_code, 200)
        worker = stub_worker(self.db)
        model = SimpleNamespace(run=AsyncMock(side_effect=[
            AgentTurn('{"query":"compatibility"}'), *[TransientModelError("temporary")] * 6,
        ]))
        source = SimpleNamespace(search=AsyncMock(return_value=[]), policy=SimpleNamespace(database=self.db))
        with patch("reproagent.application.research_attempts.sleep", new_callable=AsyncMock) as wait:
            with closing(connect(self.db)) as db:
                old = db.execute("SELECT job_id FROM jobs WHERE status='QUEUED'").fetchone()[0]
            from contextlib import asynccontextmanager
            fixture = worker.workflow

            @asynccontextmanager
            async def adapt(job):
                fixture.research = ResearchAgent(model, MeteredSearch(source, job), LocalArtifactStore(self.db))
                yield fixture

            worker.workflow = adapt
            self.work(worker)
            self.assertEqual(model.run.await_count, 7)
            self.assertEqual([c.args[0] for c in wait.await_args_list], [1, 2, 4, 8, 16])
            self.assertEqual(self.get()["status"], "FAILED")
            self.assertEqual(self.get("/research/versions")["failed_job_id"], old)
            url = self.url + "/research/jobs/" + old + "/retry"
            body = {"command_id":"manual", "goal_version":self.goal, "expected_revision":self.get()["revision"]}
            ack = self.client.post(url, json=body)
            self.assertEqual(ack.status_code, 202, ack.text)
            self.assertEqual(self.client.post(url, json=body).json(), ack.json())
            model.run.side_effect = None
            model.run.return_value = AgentTurn(json.dumps({"sufficient":True, "candidates":[]}))
            self.work(worker)
            self.assertEqual(source.search.await_count, 1)
            self.assertEqual(model.run.await_count, 8)
            self.assertEqual(self.get()["waiting_reason"], "confirm_package")
            with closing(connect(self.db)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM budget_ledger WHERE category='search'").fetchone()[0], 1)

    def test_failed_feedback_revalidates_old_plan_without_execution(self):
        first = self.plan_command()
        result = self.client.post(self.feedback, json=first).json()
        worker = stub_worker(self.db)
        worker.workflow.research.research = AsyncMock(side_effect=RuntimeError("fixture"))
        self.work(worker)
        self.assertTrue(self.get("/research/versions")["recoverable"])
        body = dict(expected_revision=self.get()["revision"], command_id="recheck", goal_version=self.goal,
                    failed_job_id=result["job_id"], draft_version=first["draft_version"])
        path = self.url + "/research/versions/1/revalidate"
        response = self.client.post(path, json=body)
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(self.confirm(first).status_code, 409)
        self.work()
        self.assertEqual(self.get()["waiting_reason"], "confirm_package")
        self.assertGreater(self.get("/plan")["reference"]["version"], first["draft_version"]["version"])
        self.assertEqual(self.get("/runs"), [])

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
        waiting = self.get()
        self.assertEqual((waiting["status"], waiting["waiting_reason"]), ("WAITING_USER", "plan_change"))
        self.assertEqual(waiting["revision"], approval.revision)
        self.assertEqual(waiting["package_version"], original["package_version"])
        self.assertEqual(self.get("/runs")[0]["status"], "CANCELLED")
        self.assertIsNone(jobs.claim("before-decision", lease_ms=60000))
        with TestClient(create_app(self.db)) as restarted:
            response = restarted.get(self.url + "/approvals")
            self.assertEqual(response.status_code, 200, response.text)
            saved, = response.json()
        self.assertEqual(saved["request_id"], approval.request_id)
        self.assertEqual(saved["status"], "pending")
        self.assertEqual(saved["run_id"], job.run_id)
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

    def test_execution_budget_proposal_takes_effect_only_on_new_package_confirmation(self):
        first = self.plan_command()
        original = self.confirm(first)
        self.assertEqual(original.status_code, 200, original.text)
        original_run = original.json()["task"]["latest_run_id"]
        frozen, = self.get("/research/versions")["packages"]
        current = self.get("/budget")["limits"]
        proposed = {**current, "max_iterations": current["max_iterations"] + 1}
        job = JobRepository(self.db).claim("worker", lease_ms=60_000)
        request = SQLiteApprovalBridge(self.db).register(
            RunContext(task_id=self.task, run_id=job.run_id, emit_event=None),
            ApprovalRequest(request_id="iteration-budget", description="申请追加一次修复迭代",
                            requested_budget=BudgetLimits.model_validate(proposed)),
        )
        endpoint = self.url + "/approvals/iteration-budget/decision"
        command = {"expected_revision": request.revision, "command_id": "budget-review-plan",
                   "action": "request_revision", "reason": "先重新审阅资料包"}
        self.assertEqual(self.client.post(endpoint, json={**command, "action": "allow"}).status_code, 409)
        opened = self.client.post(endpoint, json=command)
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(self.client.post(endpoint, json=command).json(), opened.json())
        self.assertEqual(self.get()["waiting_reason"], "confirm_package")
        revised = self.get("/plan")
        self.assertEqual(revised["budget"], proposed)
        self.assertEqual(self.get("/budget")["limits"], current)
        self.assertEqual(len(self.get("/runs")), 1)
        latest = {**first, "expected_revision": self.get()["revision"]}
        self.assertEqual(self.confirm(latest).status_code, 409)
        self.assertEqual(self.get("/budget")["limits"], current)

        confirmed = self.confirm({**latest, "draft_version": revised["reference"]})
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(self.get("/budget")["limits"], proposed)
        new, old = self.get("/research/versions")["packages"]
        self.assertEqual(old, frozen)
        self.assertEqual(new["package"]["budget"], proposed)
        self.assertNotEqual(confirmed.json()["task"]["latest_run_id"], original_run)
        self.assertEqual(len(self.get("/runs")), 2)

    def test_research_budget_proposal_survives_goal_edit_and_replaces_previous_extension(self):
        initial = self.get("/budget")["limits"]
        ledger = SQLiteBudgetLedger(self.db)
        with self.assertRaises(BudgetExceeded):
            asyncio.run(ledger.reserve(task_id=self.task, run_id=None, operation_id="old-limit",
                                       estimate=BudgetUsage(search_rounds=initial["max_search_rounds"] + 1)))
        stopped, = self.get("/approvals")
        existing = {**initial, "max_search_rounds": initial["max_search_rounds"] + 1}
        extended = self.client.post(self.url + f'/approvals/{stopped["request_id"]}/decision', json={
            "expected_revision": stopped["revision"], "command_id": "previous-extension",
            "action": "extend", "reason": "先追加一轮", "limits": existing,
        })
        self.assertEqual(extended.status_code, 200, extended.text)
        job = JobRepository(self.db).claim("research", lease_ms=60_000)
        proposed = {**existing, "max_search_rounds": existing["max_search_rounds"] + 2}
        approval = SQLiteApprovalBridge(self.db).register(
            RunContext(task_id=self.task, run_id=job.job_id, emit_event=None),
            ApprovalRequest(request_id="research-budget", description="申请两轮补充检索",
                            requested_budget=BudgetLimits.model_validate(proposed)),
        )
        opened = self.client.post(self.url + "/approvals/research-budget/decision", json={
            "expected_revision": approval.revision, "command_id": "budget-review-goal",
            "action": "request_revision", "reason": "先重新审阅目标",
        })
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(self.get()["waiting_reason"], "confirm_goal")
        self.assertEqual(self.get("/goal")["budget"], proposed)
        self.assertEqual(self.get("/budget")["limits"], existing)
        edited = self.client.patch(self.url + "/goal", json={
            "expected_revision": self.get()["revision"], "goal": "保留空值和整数",
        })
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["budget"], proposed)
        with TestClient(create_app(self.db)) as restarted:
            confirmed = restarted.post(self.url + "/goal/confirm", json={
                "expected_revision": self.get()["revision"],
                "reviewed": GoalCardVersion.model_validate(edited.json()).reference().model_dump(),
            })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(self.get("/budget")["limits"], proposed)
        self.assertEqual(self.get("/runs"), [])
        self.work()
        self.assertEqual(self.get("/plan")["budget"], proposed)

    def test_budget_revision_keeps_review_pending_if_a_late_charge_consumes_the_new_limit(self):
        prior = self.get("/budget")["limits"]
        proposed = {**prior, "max_tokens": prior["max_tokens"] + 10}
        ledger = SQLiteBudgetLedger(self.db)
        ticket = asyncio.run(ledger.reserve(task_id=self.task, run_id=None, operation_id="pending-model-charge",
                                            estimate=BudgetUsage(tokens=1), category="model"))
        job = JobRepository(self.db).claim("research", lease_ms=60_000)
        approval = SQLiteApprovalBridge(self.db).register(
            RunContext(task_id=self.task, run_id=job.job_id, emit_event=None),
            ApprovalRequest(request_id="late-charge-budget", description="申请追加 Token",
                            requested_budget=BudgetLimits.model_validate(proposed)),
        )
        opened = self.client.post(self.url + "/approvals/late-charge-budget/decision", json={
            "expected_revision": approval.revision, "command_id": "review-late-charge-budget",
            "action": "request_revision", "reason": "先审阅新增额度",
        })
        self.assertEqual(opened.status_code, 200, opened.text)
        asyncio.run(ledger.settle(ticket, BudgetUsage(tokens=proposed["max_tokens"])))
        task = self.get()
        draft = GoalCardVersion.model_validate(self.get("/goal"))
        response = self.client.post(self.url + "/goal/confirm", json={
            "expected_revision": task["revision"], "reviewed": draft.reference().model_dump(),
        })
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.get(), task)
        self.assertEqual(task["goal_version"], self.goal)
        bill = self.get("/budget")
        self.assertEqual(bill["limits"], prior)
        self.assertEqual(bill["used"]["tokens"], proposed["max_tokens"])
        self.assertIsNone(JobRepository(self.db).claim("must-not-start", lease_ms=60_000))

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


    def _run_archive(self, run_id):
        target = f"/runs/{run_id}"
        history = self.get(target)
        summary = self.get(target + "/report")
        report = self.client.get(self.url + "/artifacts/" + summary["report"]["artifact_id"])
        archive = self.client.get(self.url + target + "/reproduction-package")
        self.assertEqual(report.status_code, 200)
        self.assertEqual(archive.status_code, 200)
        return history, report.content, archive.content

    def test_material_processing_uses_shared_execution_budget_under_research_lease(self):
        from reproagent.application.public_inputs import Materials
        from reproagent.infrastructure.storage import LocalArtifactStore
        worker = stub_worker(self.db)
        job = worker.jobs.claim("test-worker", lease_ms=30000)
        ledger = SQLiteBudgetLedger(self.db)
        before = ledger.read(self.task)
        service = Materials(self.db, LocalArtifactStore(self.db), self.task, job=job)
        service.context = RunContext(task_id=self.task, run_id="research", approved_budget=before.limits,
                                     emit_event=AsyncMock())

        async def action():
            async with service.timed("abc"):
                await asyncio.sleep(0.01)

        asyncio.run(action())
        after = ledger.read(self.task)
        self.assertGreater(after.used.execution_ms, before.used.execution_ms)
        self.assertEqual(after.reserved.execution_ms, before.reserved.execution_ms)
        self.assertLess(after.remaining.execution_ms, before.remaining.execution_ms)

    def test_input_supplement_runs_with_original_selection_and_no_extra_human_confirmation(self):
        from io import BytesIO
        import tarfile
        from reproagent.application.agents.research import ResearchAgent, _FailureDecision
        from reproagent.application.public_inputs import Materials, can_supplement
        from reproagent.domain.models import ExperimentPolicy, PublicInput
        from reproagent.infrastructure.storage import LocalArtifactStore

        worker = stub_worker(self.db)
        agent = worker.workflow.research
        research = agent.research
        agent.autonomous = lambda **kwargs: True
        agent.prepare_environment = AsyncMock()
        store = LocalArtifactStore(self.db)
        materials = Materials(self.db, store, self.task)
        materials.enabled = True
        analyst = ResearchAgent(AsyncMock(), AsyncMock(), store, materials=materials)

        async def initial(context, goal):
            draft = await research(context, goal)
            return replace(draft, proposed_scope=ExecutionScope(experiment=ExperimentPolicy()),
                           reproduction_steps=("python case.py",))

        async def blocked(_context, _package, attempt):
            return ExecutionOutcome(attempt=attempt.model_copy(update={"status": RunStatus.FAILED}),
                                    blocker=ExecutionBlocker(attempt_id=attempt.attempt_id, description="Missing sample"))

        async def build(*args):
            async def archive():
                data = BytesIO()
                with tarfile.open(fileobj=data, mode="w:") as t:
                    t.addfile(tarfile.TarInfo("missing.csv"))
                yield data.getvalue()
            ref = await store.publish(archive(), media_type="application/x-tar")
            return PublicInput(target="missing.csv", source="https://example.org/missing.csv", purpose="data",
                               file_count=1, unpacked_bytes=0, archive=ref), {}

        async def choose(context, server, *args):
            result = await server.call_tool("acquire_input", dict(
                argv=["curl", "-o", "missing.csv", "https://example.org/missing.csv"], purpose="data"))
            self.assertIsNone(result.error)
            return _FailureDecision(action="supplement", reason="Missing CSV was available.")

        materials.build = build
        analyst._loop = choose
        agent.research = initial
        agent.run_attempt = blocked
        agent.research_blocker = analyst._analyze
        first = self.plan_command(worker)
        approved = self.confirm(first)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.work(worker)
        self.work(worker)
        task = self.get()
        self.assertEqual(task["status"], "EXECUTING", task)
        packages = self.get("/research/versions")["packages"]
        self.assertEqual(len(packages), 2)
        new, old = [p["package"] for p in packages]
        self.assertEqual(new["selected_candidate_ids"], old["selected_candidate_ids"])
        self.assertEqual(self.get("/runs/" + packages[0]["run_ids"][0])["source_run_id"], packages[1]["run_ids"][0])
        self.assertEqual(new["budget"], old["budget"])
        self.assertEqual(new["verification_oracle"]["public_inputs"][0]["target"], "missing.csv")
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM confirmations WHERE target_kind='package'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 2)
        from reproagent.domain.models import IssuePackageVersion
        original = IssuePackageVersion.model_validate(old)
        self.assertFalse(can_supplement(original.model_copy(update={"observed_behavior": "FileNotFoundError"}),
                                        ExecutionBlocker(attempt_id=None, description="no file")))

    def test_goal_revision_after_archived_run_requires_fresh_execution_approval(self):
        old_worker = stub_worker(self.db)
        research = old_worker.workflow.research.research

        async def integer_plan(context, goal):
            result = await research(context, goal)
            return replace(result, proposed_scope=ExecutionScope(writable_paths=("integers.csv",)))

        async def blocked_attempt(_context, _package, attempt):
            return ExecutionOutcome(
                attempt=attempt.model_copy(update={"status": RunStatus.FAILED}),
                blocker=ExecutionBlocker(attempt_id=attempt.attempt_id, description="离线样例缺少空值兼容方案。"),
            )

        async def supplementary_plan(_context, package, _blocker):
            return ResearchResult(evidence=(), candidates=package.candidates)

        old_worker.workflow.research.research = integer_plan
        old_worker.workflow.execution.run_attempt = blocked_attempt
        old_worker.workflow.research.research_blocker = supplementary_plan
        first = self.plan_command(old_worker)
        approved = self.confirm(first)
        self.assertEqual(approved.status_code, 200, approved.text)
        original = approved.json()["task"]
        old_run_id = original["latest_run_id"]
        old_package_ref = original["package_version"]
        self.work(old_worker)
        old_record = self._run_archive(old_run_id)
        self.assertEqual(old_record[0]["status"], "FINISHED")
        old_charges = self.get(f"/budget?run_id={old_run_id}")["charges"]
        self.assertTrue(old_charges)
        self.work(old_worker)
        followup = self.get("/plan")
        self.assertEqual(self.get()["waiting_reason"], "confirm_package")
        self.assertEqual(followup["goal_version"], self.goal)
        self.assertEqual(self.get("/research-outcome")["source_execution"]["run_id"], old_run_id)
        old_package, = self.get("/research/versions")["packages"]
        self.assertEqual(old_package["package"]["execution_scope"]["writable_paths"], ["integers.csv"])

        criterion = "缺失的整数值在导出后仍为空。"
        command = {"command_id": "revise-acceptance-after-run", "expected_revision": self.get()["revision"],
                   "goal_version": self.goal, "draft_version": followup["reference"], "action": "revise_goal",
                   "feedback": criterion}
        revised = self.client.post(self.feedback, json=command)
        self.assertEqual(revised.status_code, 200, revised.text)
        revision = revised.json()
        self.assertEqual(revision["waiting_reason"], "confirm_goal")
        self.assertIsNone(revision["job_id"])
        replay = self.client.post(self.feedback, json=command)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), revision)
        self.assertEqual(self.get()["goal_version"], self.goal)
        self.assertEqual(self.client.get(self.url + "/plan").status_code, 404)
        self.assertEqual(self.confirm({**first, "draft_version": followup["reference"],
                                       "expected_revision": revision["revision"]}).status_code, 409)
        edited = self.client.patch(self.url + "/goal", json={
            "expected_revision": revision["revision"], "acceptance_criteria": [criterion],
        })
        self.assertEqual(edited.status_code, 200, edited.text)
        goal_draft = edited.json()
        self.assertGreater(goal_draft["version"], self.goal["version"])
        self.assertEqual(goal_draft["acceptance_criteria"][0]["value"], criterion)
        self.assertEqual([run["run_id"] for run in self.get("/runs")], [old_run_id])
        stale_goal = self.client.post(self.url + "/goal/confirm", json={
            "expected_revision": self.get()["revision"], "reviewed": self.goal,
        })
        self.assertEqual(stale_goal.status_code, 409, stale_goal.text)
        self.assertIsNone(JobRepository(self.db).claim("revised-goal-unconfirmed", lease_ms=60000))
        self.assertEqual(self._run_archive(old_run_id), old_record)

        new_goal = self.confirm_goal()
        self.assertNotEqual(new_goal, self.goal)
        new_worker = stub_worker(self.db)
        research = new_worker.workflow.research.research
        execute = AsyncMock(wraps=new_worker.workflow.execution.run_attempt)

        async def nullable_plan(context, goal):
            self.assertEqual(goal.reference().model_dump(), new_goal)
            result = await research(context, goal)
            oracle = result.oracle_draft.model_copy(update={"acceptance_assertions": (criterion,)})
            return replace(result, oracle_draft=oracle, proposed_scope=ExecutionScope(writable_paths=("nullable.csv",)))

        new_worker.workflow.research.research = nullable_plan
        new_worker.workflow.execution.run_attempt = execute
        self.work(new_worker)
        self.assertEqual(self.get()["waiting_reason"], "confirm_package")
        new_draft = self.get("/plan")
        self.assertEqual(new_draft["goal_version"], new_goal)
        self.assertNotEqual(new_draft["reference"], followup["reference"])
        self.assertEqual(self.get()["package_version"], old_package_ref)
        review = {**first, "expected_revision": self.get()["revision"],
                  "keep_candidate_ids": [new_draft["candidates"][0]["candidate_id"]]}
        stale = self.confirm({**review, "draft_version": followup["reference"]})
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertIsNone(JobRepository(self.db).claim("revised-plan-unconfirmed", lease_ms=60000))
        execute.assert_not_awaited()

        confirmed = self.confirm({**review, "draft_version": new_draft["reference"]})
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        latest = confirmed.json()["task"]
        new_run_id = latest["latest_run_id"]
        self.assertNotEqual(new_run_id, old_run_id)
        self.assertNotEqual(latest["package_version"], old_package_ref)
        self.work(new_worker)
        execute.assert_awaited_once()
        context, package, _ = execute.await_args.args
        self.assertEqual(context.run_id, new_run_id)
        self.assertEqual(package.reference().model_dump(), latest["package_version"])
        self.assertEqual(package.goal_version.model_dump(), new_goal)
        self.assertEqual(package.execution_scope.writable_paths, ("nullable.csv",))
        self.assertEqual(package.verification_oracle.acceptance_assertions, (criterion,))

        goals = self.get("/research/versions")["goals"]
        self.assertEqual(goals[1]["content_hash"], self.goal["content_hash"])
        self.assertEqual(goals[0]["acceptance_criteria"][0]["value"], criterion)
        new_package, previous_package = self.get("/research/versions")["packages"]
        self.assertEqual(new_package["run_ids"], [new_run_id])
        self.assertEqual(previous_package, old_package)
        self.assertEqual(self._run_archive(old_run_id), old_record)
        self.assertEqual(self.get(f"/budget?run_id={old_run_id}")["charges"], old_charges)
        self.assertEqual(self.get()["status"], "COMPLETED")
        stale_run = self.client.post(f"{self.url}/runs/{old_run_id}/rerun", json={
            "command_id": "old-authorization", "expected_revision": self.get()["revision"],
            "package_version": old_package_ref,
        })
        self.assertEqual(stale_run.status_code, 409, stale_run.text)
        self.assertIn("当前确认版本", stale_run.json()["detail"]["message"])
        self.assertEqual([run["run_id"] for run in self.get("/runs")], [new_run_id, old_run_id])
        with TestClient(create_app(self.db)) as reopened:
            historical = reopened.get(f"{self.url}/runs/{old_run_id}")
            self.assertEqual(historical.status_code, 200, historical.text)
            self.assertEqual(historical.json(), old_record[0])
        print("Goal change drill: fresh goal and package confirmed, new scope consumed by one new Run, "
              "old report, ZIP and charges preserved, stale rerun rejected.", flush=True)
