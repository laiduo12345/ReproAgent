import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch
import os

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.domain.models import BudgetUsage
from reproagent.domain.ports import BudgetExceeded
from reproagent.infrastructure.agent.adapters import AgentTurn, ModelAdapter, ToolCall, TransientModelError
from reproagent.infrastructure.agent.metering import MeteredModel
from reproagent.infrastructure.agent.outbound import OutboundDenied, OutboundPolicy, TaskModel
from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger, job_operation
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.jobs import JobRepository, LeaseLost
from reproagent.worker.__main__ import stub_worker


class LedgerTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.client = self.enterContext(TestClient(create_app(self.path)))
        self.task = self.client.post("/api/tasks", json={}).json()["id"]
        self.url = f"/api/tasks/{self.task}/budget"
        self.ledger = SQLiteBudgetLedger(self.path)

    def reserve(self, op, run=None, **kwargs):
        return asyncio.run(self.ledger.reserve(
            task_id=self.task, run_id=run, operation_id=op, estimate=BudgetUsage(**kwargs),
        ))

    def test_concurrent_admission_replay_immutable_settlement_and_restart(self):
        limit = self.ledger.read(self.task).limits.max_tokens
        # Each reservation fits on its own, but both together exceed the task budget.
        estimate = limit // 2 + 1

        def submit(op):
            try:
                return self.reserve(op, tokens=estimate)
            except BudgetExceeded:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(submit, ["a", "b"])
        self.assertEqual(bool(first) + bool(second), 1)
        op, ticket = ("a", first) if first else ("b", second)
        self.assertEqual(self.reserve(op, tokens=estimate), ticket)
        self.assertEqual(self.client.get(self.url).json()["reserved"]["tokens"], estimate)
        self.ledger = SQLiteBudgetLedger(self.path)
        for _ in range(2):
            asyncio.run(self.ledger.settle(ticket, BudgetUsage(tokens=112), estimate_basis="fixture"))
        with self.assertRaises(ValueError):
            asyncio.run(self.ledger.settle(ticket, BudgetUsage(tokens=113)))
        row = self.client.get(self.url).json()
        self.assertEqual(row["used"]["tokens"], 112)
        self.assertEqual(row["remaining"]["tokens"], limit - 112)
        self.assertEqual(row["charges"][0]["measurement"], "estimated")
        self.assertEqual(len(row["charges"]), 1)

    def test_task_total_does_not_reset_when_selecting_a_run(self):
        self.reserve("search", search_rounds=1)
        with closing(connect(self.path)) as db:
            db.execute("INSERT INTO runs(run_id,task_id,kind,created_at,updated_at) VALUES ('r',?,'execute',1,1)",
                       (self.task,))
        ticket = self.reserve("compute", "r", execution_ms=2000)
        asyncio.run(self.ledger.settle(ticket, BudgetUsage(execution_ms=901), download_ms=510, scheduling_ms=100))
        record = self.client.get(self.url + "?run_id=r").json()
        self.assertEqual(record["reserved"]["search_rounds"], 1)
        charge, = record["charges"]
        self.assertEqual((charge["download_ms"], charge["scheduling_ms"]), (510, 100))
        other = self.client.post("/api/tasks", json={}).json()["id"]
        self.assertEqual(self.client.get(f"/api/tasks/{other}/budget?run_id=r").status_code, 404)
        self.assertEqual(self.client.get("/api/tasks/no/budget").status_code, 404)

    def test_each_dimension_parks_active_task_and_blocks_the_next_call(self):
        for field in BudgetUsage.model_fields:
            with self.subTest(field=field), closing(connect(self.path)) as db:
                task = self.client.post("/api/tasks", json={}).json()["id"]
                db.execute("UPDATE tasks SET status='RESEARCHING' WHERE task_id=?", (task,))
                key = "budget:" + task
                data = json.loads(db.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()[0])
                data["budget"]["max_" + field] = 2
                db.execute("UPDATE settings SET value_json=? WHERE key=?", (json.dumps(data), key))
                self.task = task
                with self.assertRaises(BudgetExceeded) as caught:
                    self.reserve("over", **{field: 3})
                self.assertEqual(caught.exception.dimension, field)
                with self.assertRaises(BudgetExceeded):
                    self.reserve("another", tokens=1)
                detail = self.client.get("/api/tasks/" + task).json()
                self.assertEqual((detail["status"], detail["waiting_reason"]), ("WAITING_USER", "budget_exhausted"))
                self.assertIn(field, self.ledger.read(task).exhausted)

    def claim_research_job(self, **limits):
        task_url = f"/api/tasks/{self.task}"
        sent = self.client.post(task_url + "/messages", json={"text": "目标：修复类型\n实际：浮点\n预期：整数"})
        self.assertEqual(sent.status_code, 201, sent.text)
        task = self.client.get(task_url).json()
        goal = self.client.get(task_url + "/goal").json()
        if limits:
            updated = self.client.patch(task_url + "/goal", json={
                "expected_revision": task["revision"], "budget": {**goal["budget"], **limits},
            })
            self.assertEqual(updated.status_code, 200, updated.text)
            goal = updated.json()
            task = self.client.get(task_url).json()
        confirmed = self.client.post(task_url + "/goal/confirm", json={
            "expected_revision": task["revision"],
            "reviewed": {"object_id": goal["goal_id"], "version": goal["version"], "content_hash": goal["content_hash"]},
        })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        job = JobRepository(self.path).claim("research-worker", lease_ms=60_000)
        return job, task_url

    def test_live_admissions_resume_each_dimension_and_preserve_log(self):
        from io import BytesIO
        from reproagent.application.approvals import live_approver
        from reproagent.infrastructure.storage.live_budget import live_session
        from reproagent.infrastructure.storage.runtime_records import Record, recording

        job, base = self.claim_research_job(max_tokens=3, max_iterations=1, max_cost_usd_micros=5,
                                            max_execution_ms=10, max_record_bytes=6, max_search_rounds=2)

        async def work():
            with live_session(live_approver(self.path, self.task, job)), recording(self.path, self.task, job):
                ticket = await self.ledger.reserve(
                    task_id=self.task, run_id=None, job=job, operation_id="once",
                    estimate=BudgetUsage(iterations=2, search_rounds=3, execution_ms=11, tokens=3),
                )
                await self.ledger.settle(ticket, BudgetUsage(iterations=2, search_rounds=3,
                                                            execution_ms=11, tokens=7, cost_usd_micros=6))
                stream, record = BytesIO(), Record()
                await record.write(stream, b"1234")
                await record.write(stream, b"56789")
                await record.finish(True)
                self.assertEqual(stream.getvalue(), b"123456789")

        async def run():
            worker = asyncio.create_task(work())
            seen = []
            while not worker.done():
                await asyncio.sleep(0.03)
                pending = [a for a in self.client.get(base + "/approvals").json() if a["status"] == "pending"]
                if not pending:
                    continue
                item, = pending
                seen.append(item["offer"]["dimension"])
                url = base + "/approvals/" + item["request_id"] + "/decision"
                command = dict(action="extend", command_id="approve-" + seen[-1], expected_revision=item["revision"])
                self.assertEqual(self.client.post(url, json={**command, "request_limit": 900}).status_code, 409)
                result = self.client.post(url, json=command)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json(), self.client.post(url, json=command).json())
            await worker
            self.assertCountEqual(seen, list(BudgetUsage.model_fields))
        asyncio.run(asyncio.wait_for(run(), 12))
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT job_id,status FROM jobs").fetchall(), [(job.job_id, "RUNNING")])
        budget = self.ledger.read(self.task)
        self.assertEqual(len(budget.charges), 2)
        self.assertEqual((budget.used.tokens, budget.used.record_bytes, budget.used.search_rounds), (7, 9, 3))

    def reserve_worker_turn(self):
        job, task_url = self.claim_research_job()
        ticket = asyncio.run(self.ledger.reserve(
            task_id=self.task, run_id=None, job=job, operation_id=job_operation(job, "model:1"),
            estimate=BudgetUsage(tokens=90), category="model", cost_known=False,
        ))
        return job, ticket, task_url

    def interrupt(self, job):
        with closing(connect(self.path)) as db:
            db.execute("UPDATE jobs SET lease_expires_at=0 WHERE job_id=?", (job.job_id,))
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))

    def test_reconcile_estimate_unblocks_separate_recovery_and_keeps_late_measurement_on_same_charge(self):
        job, ticket, task_url = self.reserve_worker_turn()
        url = f"{self.url}/reservations/{ticket}/reconciliation"
        command = {"command_id": "estimate-1", "expected_revision": self.client.get(task_url).json()["revision"],
                   "reason": "供应商账单暂不可用"}
        self.assertEqual(self.client.post(url, json=command).status_code, 409)
        self.interrupt(job)
        approval, = self.client.get(task_url + "/approvals").json()
        self.assertEqual(approval["source"], "recovery_uncertain")
        decision_url = f"{task_url}/approvals/{approval['request_id']}/decision"
        decision = {"command_id": "retry-1", "expected_revision": approval["revision"],
                    "action": "retry", "reason": "继续原研究"}
        self.assertEqual(self.client.post(decision_url, json=decision).status_code, 409)
        stale = self.client.post(url, json=command)
        self.assertEqual(stale.json()["detail"]["code"], "stale_revision")
        command["expected_revision"] = approval["revision"]
        with closing(connect(self.path)) as db:
            db.execute("""
                INSERT INTO sandboxes(sandbox_id,task_id,job_id,quota,ttl_expires_at,created_at,updated_at)
                VALUES ('billing-fixture',?,?,'{}',1,0,0)
            """, (self.task, job.job_id))
        self.assertEqual(self.client.post(url, json=command).status_code, 409)
        self.assertEqual(self.ledger.read(self.task).reserved.tokens, 90)
        with closing(connect(self.path)) as db:
            db.execute("UPDATE sandboxes SET status='DESTROYED' WHERE sandbox_id='billing-fixture'")
        actual = self.client.post(url, json=command)
        self.assertEqual(actual.status_code, 200, actual.text)
        estimated = actual.json()
        self.assertEqual((estimated["status"], estimated["measurement"]), ("settled", "estimated"))
        self.assertEqual(estimated["amounts"]["tokens"], 90)
        self.assertIsNone(estimated["amounts"]["cost_usd_micros"])
        self.assertEqual(estimated["reconciliation"]["reason"], command["reason"])
        self.assertEqual(self.client.get(task_url).json()["waiting_reason"], "recovery_uncertain")
        with TestClient(create_app(self.path)) as restarted:
            self.assertEqual(restarted.post(url, json=command).json(), estimated)
        self.assertEqual(self.client.post(url, json={**command, "reason": "changed"}).json()["detail"]["code"],
                         "idempotency_conflict")
        self.assertEqual(self.client.post(decision_url, json=decision).status_code, 200)
        for _ in range(2):
            asyncio.run(self.ledger.settle(ticket, BudgetUsage(tokens=106)))
        with self.assertRaises(ValueError):
            asyncio.run(self.ledger.settle(ticket, BudgetUsage(tokens=107)))
        bill = self.client.get(self.url).json()
        charge, = bill["charges"]
        self.assertEqual((charge["reservation_id"], charge["measurement"]), (ticket, "actual"))
        self.assertEqual(bill["used"]["tokens"], 106)
        self.assertEqual(bill["reserved"]["tokens"], 0)
        self.assertEqual(charge["reconciliation"]["reason"], command["reason"])
        self.assertIsNotNone(charge["reconciliation"]["worker_settled_at"])

    def test_reconcile_rejects_cross_task_and_competing_decisions(self):
        job, ticket, task_url = self.reserve_worker_turn()
        self.interrupt(job)
        url = f"{self.url}/reservations/{ticket}/reconciliation"
        revision = self.client.get(task_url).json()["revision"]
        command = {"expected_revision": revision, "reason": "核对后按预留结算"}
        other = self.client.post("/api/tasks", json={}).json()["id"]
        self.assertEqual(self.client.post(url.replace(self.task, other), json={**command, "command_id": "other"}).status_code, 404)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda key: self.client.post(url, json={**command, "command_id": key}), ("a", "b")))
        self.assertEqual(sorted(reply.status_code for reply in replies), [200, 409])
        bill = self.client.get(self.url).json()
        self.assertEqual(len(bill["charges"]), 1)
        self.assertEqual(bill["used"]["tokens"], 90)

    def test_lookup_stops_when_previous_model_turn_used_the_exact_remaining_budget(self):
        from reproagent.infrastructure.agent.metering import MeteredSearch
        from reproagent.infrastructure.agent.outbound import TaskSearch

        other = self.client.post("/api/tasks", json={}).json()["id"]
        cases = ((self.task, "tokens"), (other, "cost_usd_micros"))
        for task_id, dimension in cases:
            with self.subTest(dimension=dimension):
                self.task = task_id
                job, task_url = self.claim_research_job(**{"max_" + dimension: 6})
                provider = AsyncMock()
                provider.run.return_value = AgentTurn("draft", total_tokens=6)
                policy = Mock(database=self.path)
                model = MeteredModel(TaskModel(provider, policy, self.task), job)
                with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": "1000"}):
                    asyncio.run(model.run("ping"))
                self.assertEqual(self.client.get(task_url).json()["status"], "RESEARCHING")
                before = self.client.get(task_url + "/budget").json()
                self.assertEqual(before["remaining"][dimension], 0)

                lookup = AsyncMock()
                metered = MeteredSearch(TaskSearch(lookup, policy, self.task), job)
                with self.assertRaises(BudgetExceeded) as stopped:
                    if dimension == "tokens":
                        asyncio.run(metered.search("pandas nullable integers", limit=5))
                    else:
                        asyncio.run(metered.fetch("https://pandas.pydata.org/docs/user_guide/integer_na.html"))
                self.assertEqual(stopped.exception.dimension, dimension)
                lookup.search.assert_not_awaited()
                lookup.fetch.assert_not_awaited()
                policy.reserve.assert_called_once_with(self.task)
                self.assertEqual(self.client.get(task_url + "/budget").json()["charges"], before["charges"])
                self.assertEqual(self.client.get(task_url).json()["waiting_reason"], "budget_exhausted")
                outcome = self.client.get(task_url + "/research-outcome").json()
                self.assertEqual(outcome["status"], "budget_exhausted")
                approval, = self.client.get(task_url + "/approvals").json()
                self.assertIn(dimension, approval["reason"])

    def test_model_can_use_results_after_the_last_search_round(self):
        from reproagent.infrastructure.agent.metering import MeteredSearch
        from reproagent.infrastructure.agent.outbound import TaskSearch

        job, task_url = self.claim_research_job(max_search_rounds=1)
        policy = Mock(database=self.path)
        source = AsyncMock()
        source.search.return_value = [{"excerpt": "Use nullable integers"}]
        retrieval = MeteredSearch(TaskSearch(source, policy, self.task), job)
        results = asyncio.run(retrieval.search("nullable integers", limit=1))
        self.assertEqual(self.ledger.read(self.task).remaining.search_rounds, 0)

        provider = AsyncMock()
        provider.run.return_value = AgentTurn("candidate", total_tokens=6)
        model = MeteredModel(TaskModel(provider, policy, self.task), job)
        prompt = results[0]["excerpt"]
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": "1000"}):
            self.assertEqual(asyncio.run(model.run(prompt)).text, "candidate")
        provider.run.assert_awaited_once_with(prompt)
        bill = self.client.get(task_url + "/budget").json()
        self.assertEqual((bill["used"]["search_rounds"], bill["used"]["tokens"]), (1, 6))
        charge = next(c for c in bill["charges"] if c["category"] == "model")
        self.assertEqual(charge["estimate_basis"], "宿主费率 1 美元/百万 Token")
        self.assertEqual(charge["amounts"]["cost_usd_micros"], 6)
        self.assertEqual(self.client.get(task_url).json()["status"], "RESEARCHING")

    def test_tool_continuation_requires_room_after_exact_model_budget_consumption(self):
        job, url = self.claim_research_job(max_tokens=100)
        policy = Mock(database=self.path)
        backend = AsyncMock(spec=ModelAdapter)
        backend.complete.return_value = AgentTurn(None, (ToolCall("a", "list_files", "{}"),), total_tokens=100)
        model = MeteredModel(TaskModel(backend, policy, self.task), job)
        asyncio.run(model.complete([]))
        with self.assertRaises(BudgetExceeded) as stopped:
            self.ledger.require_model_budget(job)
        self.assertEqual(stopped.exception.dimension, "tokens")
        self.assertEqual(self.client.get(url).json()["waiting_reason"], "budget_exhausted")
        self.assertEqual(self.ledger.read(self.task).used.tokens, 100)

    def test_complete_accounts_for_tool_payload_and_rejects_next_round_before_outbound(self):
        job, _ = self.claim_research_job(max_tokens=500)
        policy = Mock(database=self.path)
        backend = AsyncMock(spec=ModelAdapter)
        call = ToolCall("call", "read_file", json.dumps({"path": "private-path"}))
        backend.complete.return_value = AgentTurn(None, (call,), reasoning="analysis")
        model = MeteredModel(TaskModel(backend, policy, self.task), job)
        messages = [{"role": "user", "content": "inspect"}]
        tools = [{"type": "function", "function": {"name": "read_file", "description": "x" * 300}}]
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": "1000"}):
            asyncio.run(model.complete(messages, tools=tools, tool_choice="required"))
            bill = self.ledger.read(self.task)
            self.assertGreater(bill.used.tokens, 110)
            self.assertEqual(bill.charges[0].measurement, "estimated")
            self.assertNotIn("private-path", bill.model_dump_json())
            with self.assertRaises(BudgetExceeded):
                asyncio.run(model.complete(messages + [{"role": "tool", "content": "x" * 2000}], tools=tools))
        backend.complete.assert_awaited_once_with(messages, tools=tools, tool_choice="required")
        policy.reserve.assert_called_once_with(self.task)
        self.assertEqual(self.ledger.read(self.task).reserved.tokens, 0)

    def test_logical_retry_and_token_subtotals_are_not_counted_twice(self):
        job, _ = self.claim_research_job(max_tokens=500)
        policy = Mock(database=self.path, notice="按逻辑请求计数")
        backend = AsyncMock(spec=ModelAdapter)
        backend.complete.side_effect = [
            TransientModelError("interrupted", total_tokens=13),
            AgentTurn("ok", prompt_tokens=60, cached_prompt_tokens=30, completion_tokens=20, reasoning_tokens=10),
        ]
        model = MeteredModel(TaskModel(backend, policy, self.task), job, info=dict(
            role="research", provider="local", model="test", model_id="m", selection_revision=1,
            rate=1000, host_rate=False,
        ))
        with patch("reproagent.infrastructure.agent.retry.sleep", new_callable=AsyncMock):
            asyncio.run(model.complete([]))
        bill = self.ledger.read(self.task)
        self.assertEqual((bill.used.tokens, bill.used.cost_usd_micros, len(bill.charges)), (93, 93, 2))
        self.assertEqual([c.args for c in policy.reserve.call_args_list], [(self.task,), (self.task, 0)])
        info = next(c.model_info for c in bill.charges if c.model_info.prompt_tokens)
        self.assertEqual((info.prompt_tokens, info.cached_prompt_tokens, info.completion_tokens,
                          info.reasoning_tokens), (60, 30, 20, 10))

    def test_interrupted_complete_settles_partial_usage_once_per_request(self):
        job, _ = self.claim_research_job(max_tokens=500)
        policy = Mock(database=self.path)
        backend = AsyncMock(spec=ModelAdapter)
        cancelled = asyncio.CancelledError()
        cancelled.model_total_tokens = 8
        backend.complete.side_effect = [TransientModelError("interrupted", total_tokens=13), cancelled]
        model = MeteredModel(TaskModel(backend, policy, self.task), job)
        policy.notice = "失败和重试也计数"
        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(model.complete([], tools=[{"type": "function"}]))
        bill = self.ledger.read(self.task)
        self.assertEqual((bill.used.tokens, bill.reserved.tokens, policy.reserve.call_count), (21, 0, 2))
        self.assertEqual(len(bill.charges), 2)
        self.assertTrue(all("回合中断" in charge.estimate_basis for charge in bill.charges))

    def test_extension_requires_available_tokens_after_provider_overrun(self):
        job, task_url = self.claim_research_job(max_tokens=100)
        policy = Mock(database=self.path)
        backend = AsyncMock()
        backend.run.return_value = AgentTurn("answer", total_tokens=120)
        model = MeteredModel(TaskModel(backend, policy, self.task), job)
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": ""}):
            asyncio.run(model.run("short prompt"))
            with self.assertRaises(LeaseLost):
                asyncio.run(model.run("second attempt"))
        backend.run.assert_awaited_once_with("short prompt")
        policy.reserve.assert_called_once_with(self.task)

        exhausted = self.client.get(task_url).json()
        self.assertEqual((exhausted["status"], exhausted["waiting_reason"]), ("WAITING_USER", "budget_exhausted"))
        bill = self.client.get(self.url).json()
        self.assertEqual(bill["used"]["tokens"], 120)
        self.assertEqual(bill["remaining"]["tokens"], 0)
        charge, = bill["charges"]
        self.assertEqual((charge["status"], charge["measurement"]), ("settled", "actual"))

        approval, = self.client.get(task_url + "/approvals").json()
        self.assertIn("tokens", approval["reason"])
        decision_url = f"{task_url}/approvals/{approval['request_id']}/decision"
        for new_limit in (110, 120):
            with self.subTest(new_limit=new_limit):
                response = self.client.post(decision_url, json={
                    "command_id": f"extend-{new_limit}", "expected_revision": approval["revision"],
                    "action": "extend", "reason": "继续研究",
                    "limits": {**approval["current_budget"], "max_tokens": new_limit},
                })
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["detail"]["code"], "invalid_transition")
                self.assertEqual(self.client.get(task_url).json(), exhausted)
                self.assertEqual(self.client.get(self.url).json(), bill)
                self.assertIsNone(JobRepository(self.path).claim("must-not-restart", lease_ms=60_000))

        extended = self.client.post(decision_url, json={
            "command_id": "extend-140", "expected_revision": approval["revision"],
            "action": "extend", "reason": "批准余量",
            "limits": {**approval["current_budget"], "max_tokens": 140},
        })
        self.assertEqual(extended.status_code, 200, extended.text)
        bill_after_extension = self.client.get(self.url).json()
        self.assertEqual(bill_after_extension["charges"], bill["charges"])
        self.assertEqual(bill_after_extension["remaining"]["tokens"], 20)
        next_job = JobRepository(self.path).claim("resume-research", lease_ms=60_000)
        self.assertIsNotNone(next_job)
        self.assertNotEqual(next_job.job_id, job.job_id)

    def test_extension_requires_room_for_both_tokens_and_cost_after_one_model_turn(self):
        job, url = self.claim_research_job(max_tokens=100, max_cost_usd_micros=100)
        backend = AsyncMock()
        backend.run.return_value = AgentTurn("answer", total_tokens=120)
        model = MeteredModel(TaskModel(backend, Mock(database=self.path), self.task), job)
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": "1000"}):
            asyncio.run(model.run("short prompt"))
        bill = self.client.get(self.url).json()
        self.assertCountEqual(bill["exhausted"], ["tokens", "cost_usd_micros"])
        approval, = self.client.get(url + "/approvals").json()
        decision = f"{url}/approvals/{approval['request_id']}/decision"
        limits = {**approval["current_budget"], "max_tokens": 140, "max_cost_usd_micros": 120}
        command = dict(command_id="extend", expected_revision=approval["revision"],
                       action="extend", reason="继续研究", limits=limits)
        rejected = self.client.post(decision, json=command)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(rejected.json()["detail"]["code"], "invalid_transition")
        self.assertEqual(self.client.get(url + "/approvals").json(), [approval])
        self.assertEqual(self.client.get(self.url).json(), bill)
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))

        limits["max_cost_usd_micros"] = 140
        accepted = self.client.post(decision, json=command)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        remaining = self.client.get(self.url).json()["remaining"]
        self.assertEqual((remaining["tokens"], remaining["cost_usd_micros"]), (20, 20))
        self.assertTrue(asyncio.run(stub_worker(self.path).run_once()))

    def test_finite_cost_extension_cannot_resolve_an_unpriced_clarification(self):
        # The user can set a cost ceiling after clarification was settled without a rate.
        ticket = asyncio.run(self.ledger.reserve(
            task_id=self.task, run_id=None, operation_id="clarification", category="model",
            estimate=BudgetUsage(tokens=10), cost_known=False,
        ))
        asyncio.run(self.ledger.settle(ticket, BudgetUsage(tokens=10)))
        job, url = self.claim_research_job(max_cost_usd_micros=100)
        with self.assertRaises(BudgetExceeded):
            asyncio.run(self.ledger.reserve(
                task_id=self.task, run_id=None, job=job, operation_id=job_operation(job, "search"),
                estimate=BudgetUsage(search_rounds=1), category="search",
            ))
        bill = self.client.get(self.url).json()
        self.assertIsNone(bill["used"]["cost_usd_micros"])
        approval, = self.client.get(url + "/approvals").json()
        rejected = self.client.post(f"{url}/approvals/{approval['request_id']}/decision", json={
            "command_id": "extend", "expected_revision": approval["revision"],
            "action": "extend", "reason": "提高费用上限",
            "limits": {**approval["current_budget"], "max_cost_usd_micros": 10000},
        })
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(rejected.json()["detail"]["code"], "invalid_transition")
        self.assertIn("费用未知", rejected.json()["detail"]["message"])
        self.assertEqual(self.client.get(url + "/approvals").json(), [approval])
        self.assertEqual(self.client.get(self.url).json(), bill)
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))

    def test_outbound_denial_leaves_known_zero_cost_and_allows_a_later_cost_ceiling(self):
        backend = AsyncMock()
        policy = OutboundPolicy(self.path, "denied-fixture", "Fixture authorization", 1)
        model = MeteredModel(TaskModel(backend, policy, self.task))
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": ""}):
            with self.assertRaises(OutboundDenied):
                asyncio.run(model.run("blocked"))
        backend.run.assert_not_awaited()
        bill = self.client.get(self.url).json()
        charge, = bill["charges"]
        self.assertEqual((charge["status"], charge["measurement"]), ("settled", "actual"))
        self.assertIsNone(charge["estimate_basis"])
        self.assertEqual(charge["amounts"]["cost_usd_micros"], 0)
        self.assertEqual(bill["used"]["cost_usd_micros"], 0)
        self.assertEqual(bill["used"]["tokens"], 0)

        replay = asyncio.run(self.ledger.reserve(
            task_id=self.task, run_id=None, operation_id=charge["operation_id"],
            estimate=BudgetUsage(tokens=3), category="model", cost_known=False,
        ))
        self.assertEqual(replay, charge["reservation_id"])
        self.assertEqual(self.client.get(self.url).json(), bill)

        job, _ = self.claim_research_job(max_cost_usd_micros=100)
        ticket = asyncio.run(self.ledger.reserve(
            task_id=self.task, run_id=None, job=job, operation_id=job_operation(job, "priced-model"),
            estimate=BudgetUsage(tokens=5, cost_usd_micros=10), category="model",
        ))
        self.assertEqual(self.ledger.read(self.task).remaining.cost_usd_micros, 90)
        asyncio.run(self.ledger.settle(ticket, BudgetUsage(tokens=5, cost_usd_micros=10)))
        self.assertEqual(self.ledger.read(self.task).used.cost_usd_micros, 10)

    def test_real_turn_reports_exact_tokens_and_unknown_price_without_prompt(self):
        policy = AsyncMock()
        policy.database = self.path
        policy.reserve = lambda task_id: None
        backend = AsyncMock()
        backend.run.return_value = AgentTurn("answer", total_tokens=27)
        model = MeteredModel(TaskModel(backend, policy, self.task))
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": ""}):
            asyncio.run(model.run("private fixture prompt"))
        response = self.client.get(self.url)
        self.assertNotIn("private fixture", response.text)
        data = response.json()
        self.assertEqual(data["used"]["tokens"], 27)
        self.assertIsNone(data["used"]["cost_usd_micros"])
        self.assertEqual(data["charges"][0]["measurement"], "actual")
