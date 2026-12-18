import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from wait_clarification import settled

from reproagent.api.main import create_app
from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.approvals import SQLiteApprovalBridge
from reproagent.application.recovery import RecoveryCoordinator
from reproagent.domain.enums import RunStatus
from reproagent.domain.models import ExecutionScope, GoalCardVersion
from reproagent.domain.ports import (
    ApprovalRequest, ApprovalRevisionRequired, ApprovalUnavailable, ExecutionBlocker, ExecutionOutcome, RunContext,
)
from reproagent.infrastructure.agent.adapters import AgentTurn, ModelAdapter, ToolCall
from reproagent.infrastructure.agent.metering import MeteredModel, MeteredSearch
from reproagent.infrastructure.agent.outbound import TaskModel, TaskSearch
from reproagent.infrastructure.storage import LocalArtifactStore
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.jobs import JobRepository, LeaseLost
from reproagent.worker.__main__ import stub_worker


class ApprovalTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.client = self.enterContext(TestClient(create_app(self.path)))
        task = self.client.post("/api/tasks", json={"prompt": "目标：保留整数\n实际：浮点\n预期：整数"}).json()
        self.task = task["id"]
        self.url = "/api/tasks/" + self.task
        task = settled(self.client, self.url)
        self.api = self.url + "/approvals"
        goal = self.client.get(self.url + "/goal").json()
        self.budget = goal["budget"]
        response = self.client.patch(self.url + "/goal", json={
            "expected_revision": task["revision"], "budget": {**self.budget, "max_tokens": 0},
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.goal = GoalCardVersion.model_validate(response.json())
        confirmed = self.client.post(self.url + "/goal/confirm", json={
            "expected_revision": self.client.get(self.url).json()["revision"],
            "reviewed": self.goal.reference().model_dump(),
        })
        self.assertEqual(confirmed.status_code, 200)

    def exhausted(self):
        worker = stub_worker(self.path)
        worker.workflow = Mock(side_effect=AssertionError('Exhausted research must stop before creating adapters'))
        self.assertTrue(asyncio.run(worker.run_once()))
        worker.workflow.assert_not_called()
        item, = self.client.get(self.api).json()
        self.assertEqual(item["source"], "budget_exhausted")
        self.assertIn("tokens", item["reason"])
        return self.api + "/" + item["request_id"] + "/decision", {
            "command_id": "one", "action": "extend", "reason": "继续分析",
            "expected_revision": item["revision"], "limits": self.budget,
        }

    def test_extend_once_survives_restart_and_preserves_confirmed_version(self):
        url, cmd = self.exhausted()
        self.assertEqual(self.client.post(url, json={**cmd, "expected_revision": 0}).status_code, 409)
        self.assertEqual(self.client.post(url, json={**cmd, "limits": {**self.budget, "max_tokens": 0}}).status_code, 409)
        self.assertEqual(self.client.post(url, json={**cmd, "limits": {**self.budget, "sandbox_ttl_ms": 1}}).status_code, 409)
        result = self.client.post(url, json=cmd)
        self.assertEqual(result.status_code, 200, result.text)
        with TestClient(create_app(self.path)) as restarted:
            self.assertEqual(restarted.post(url, json=cmd).json(), result.json())
        self.assertEqual(self.client.post(url, json={**cmd, "reason": "changed"}).json()["detail"]["code"],
                         "idempotency_conflict")
        worker = stub_worker(self.path)
        self.assertTrue(asyncio.run(worker.run_once()))
        self.assertFalse(asyncio.run(worker.run_once()))
        task = self.client.get(self.url).json()
        self.assertEqual(task["goal_version"], self.goal.reference().model_dump())
        self.assertEqual(task["waiting_reason"], "confirm_package")
        self.assertEqual(self.client.get(self.url + "/plan").json()["budget"], self.budget)
        self.assertIsNone(task["latest_run_id"])
        self.assertEqual(self.client.get(self.api).json()[0]["decision"], "extend")

    def test_competing_decisions_have_one_winner_and_no_cross_task_access(self):
        url, cmd = self.exhausted()
        other = self.client.post("/api/tasks", json={}).json()["id"]
        self.assertEqual(self.client.post(url.replace(self.task, other), json=cmd).status_code, 404)
        deny = {**cmd, "action": "deny", "command_id": "two", "limits": None}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda body: self.client.post(url, json=body), (deny, cmd)))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409])
        self.assertEqual(next(r for r in results if r.status_code == 409).json()["detail"]["code"], "approval_resolved")
        with closing(connect(self.path)) as db:
            queued, = db.execute("SELECT count(*) FROM jobs WHERE status='QUEUED'").fetchone()
        self.assertEqual(queued, int(results[1].status_code == 200))

    def test_refusal_is_terminal_no_new_job(self):
        url, cmd = self.exhausted()
        denied = self.client.post(url, json={**cmd, "action": "deny", "limits": None})
        self.assertEqual(denied.status_code, 200)
        self.assertEqual(self.client.get(self.url).json()["status"], "FAILED")
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))

    def test_scope_change_reopens_a_new_draft_without_granting_the_change(self):
        job = JobRepository(self.path).claim("owner", lease_ms=30000)
        item = SQLiteApprovalBridge(self.path).register(
            RunContext(task_id=self.task, run_id=job.job_id, emit_event=None),
            ApprovalRequest(request_id="revision", description="需要换版",
                            requested_scope=ExecutionScope(writable_paths=("new.py",))),
        )
        response = self.client.post(self.api + "/revision/decision", json={
            "expected_revision": item.revision, "action": "request_revision",
            "reason": "重新检查范围", "command_id": "change",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(self.url).json()["waiting_reason"], "confirm_goal")
        goal = GoalCardVersion.model_validate(self.client.get(self.url + "/goal").json())
        self.assertEqual(goal.version, self.goal.version + 1)
        updated, changed = self.client.get(self.url + "/events").json()["items"][-2:]
        self.assertEqual([updated["type"], changed["type"]], ["goal.updated", "task.status_changed"])
        self.assertEqual(updated["payload"]["version"], goal.reference().model_dump())
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))

    def execution_job(self):
        url, extension = self.exhausted()
        self.assertEqual(self.client.post(url, json=extension).status_code, 200)
        worker = stub_worker(self.path)
        self.assertTrue(asyncio.run(worker.run_once()))
        plan = self.client.get(self.url + "/plan").json()
        response = self.client.post(self.url + "/plan/confirm", json={
            "expected_revision": self.client.get(self.url).json()["revision"], "reviewed": plan["reference"],
            "selected_candidate_ids": [plan["candidates"][0]["candidate_id"]],
        })
        self.assertEqual(response.status_code, 200, response.text)
        return worker, response.json()["task"]

    def begin_approval(self):
        self.execution_job()
        job = JobRepository(self.path).claim("owner", lease_ms=60_000)
        context = RunContext(task_id=self.task, run_id=job.run_id, emit_event=AsyncMock())
        request = ApprovalRequest(request_id="sandbox-operation", description="候选沙箱检查")
        item = SQLiteApprovalBridge(self.path, job=job).register(context, request)
        cmd = {"expected_revision": item.revision, "action": "allow", "command_id": "accept", "reason": "ok"}
        return job, context, request, self.api + "/" + request.request_id + "/decision", cmd

    def legacy_approval(self, request):
        with closing(connect(self.path)) as db:
            db.execute("""
                UPDATE settings SET value_json=json_set(value_json,'$.source','codex')
                WHERE key GLOB 'approval:*' AND json_extract(value_json,'$.request_id')=?
            """, (request.request_id,))
            db.commit()
        item, = [a for a in self.client.get(self.api).json() if a["request_id"] == request.request_id]
        return item

    def test_retired_pending_action_is_visible_but_cannot_be_approved(self):
        _, _, request, url, decision = self.begin_approval()
        item = self.legacy_approval(request)
        self.assertEqual(item["source"], "sandbox_operation")
        self.assertEqual(item["status"], "superseded")
        self.assertEqual(item["allowed_actions"], [])
        self.assertEqual(self.client.post(url, json=decision).status_code, 409)

    def test_legacy_allow_is_audit_only(self):
        job, context, request, url, decision = self.begin_approval()
        self.assertEqual(self.client.post(url, json=decision).status_code, 200)
        item = self.legacy_approval(request)
        self.assertEqual(item["decision"], "allow")
        with self.assertRaises(ApprovalUnavailable):
            asyncio.run(SQLiteApprovalBridge(self.path, job=job).claim_operation(context, request))

    def test_restarted_api_and_bridge_cannot_consume_the_same_allow_twice(self):
        job, context, request, url, cmd = self.begin_approval()
        with TestClient(create_app(self.path)) as restarted:
            response = restarted.post(url, json=cmd)
            self.assertEqual(response.status_code, 200, response.text)
        bridge = SQLiteApprovalBridge(self.path, job=job)
        self.assertTrue(asyncio.run(bridge.request_approval(context, request)).approved)
        self.assertEqual(self.client.post(url, json=cmd).json(), response.json())

        def consume(_):
            try:
                asyncio.run(SQLiteApprovalBridge(self.path, job=job).claim_operation(context, request))
                return True
            except ApprovalUnavailable:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(consume, range(2)), [True, False])
        asyncio.run(bridge.record_result(context, request.request_id, "f" * 64))
        self.assertFalse(consume(0))
        with closing(connect(self.path)) as db:
            record, = db.execute("SELECT value_json FROM settings WHERE key GLOB 'dispatch:approval:*'").fetchone()
        self.assertEqual(json.loads(record)["result_sha256"], "f" * 64)

    def test_denial_survives_worker_death_before_next_poll(self):
        job, context, request, url, cmd = self.begin_approval()
        denied = self.client.post(url, json={**cmd, "action": "deny"})
        self.assertEqual(denied.status_code, 200)
        RecoveryCoordinator(self.path).scan()
        with TestClient(create_app(self.path)) as restarted:
            self.assertEqual(restarted.get(self.url).json()["status"], "FAILED")
            self.assertFalse(any(i["status"] == "pending" for i in restarted.get(self.api).json()))
            self.assertEqual(restarted.post(url, json={**cmd, "command_id": "late"}).status_code, 409)
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))

    def test_lost_lease_cannot_replay_an_approved_unfinished_action(self):
        job, context, request, url, cmd = self.begin_approval()
        self.assertEqual(self.client.post(url, json=cmd).status_code, 200)
        bridge = SQLiteApprovalBridge(self.path, job=job)
        asyncio.run(bridge.claim_operation(context, request))
        with closing(connect(self.path)) as db:
            db.execute("UPDATE jobs SET lease_expires_at=1 WHERE job_id=?", (job.job_id,))
        RecoveryCoordinator(self.path).scan()
        self.assertEqual(self.client.get(self.url).json()["waiting_reason"], "recovery_uncertain")
        with self.assertRaises(LeaseLost):
            asyncio.run(bridge.claim_operation(context, request))
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))

    def test_pause_invalidates_pending_sandbox_decision_before_dispatch(self):
        job, context, request, url, cmd = self.begin_approval()
        pause = {"expected_revision": cmd["expected_revision"], "command_id": "pause"}
        self.assertEqual(self.client.post(self.url + "/pause", json=pause).status_code, 202)
        self.assertEqual(self.client.post(url, json=cmd).status_code, 409)
        with self.assertRaises(ApprovalRevisionRequired):
            asyncio.run(SQLiteApprovalBridge(self.path, job=job).request_approval(context, request))
        self.assertEqual(self.client.get(self.url).json()["waiting_reason"], "recovery_uncertain")

    def test_cancel_after_allow_fences_dispatch(self):
        job, context, request, url, cmd = self.begin_approval()
        self.assertEqual(self.client.post(url, json=cmd).status_code, 200)
        cancel = {"expected_revision": cmd["expected_revision"], "command_id": "cancel"}
        self.assertEqual(self.client.post(self.url + "/cancel", json=cancel).status_code, 202)
        with self.assertRaises(LeaseLost):
            asyncio.run(SQLiteApprovalBridge(self.path, job=job).claim_operation(context, request))

    def test_execution_file_tool_requests_a_durable_scope_change_before_dispatch(self):
        worker, original = self.execution_job()
        model = AsyncMock(spec=ModelAdapter)
        args = {"path": "new.py", "content": "pass"}
        model.complete.return_value = AgentTurn(None, (ToolCall("edit", "write_file", json.dumps(args)),))
        sandbox = worker.workflow.sandbox
        sandbox.write_file = AsyncMock()
        worker.workflow.execution = ExecutionAgent(
            model, sandbox, LocalArtifactStore(self.path), approvals=SQLiteApprovalBridge(self.path),
        )
        self.assertTrue(asyncio.run(worker.run_once()))
        sandbox.write_file.assert_not_awaited()
        self.assertFalse(sandbox._workspaces)
        self.assertEqual(self.client.get(self.url).json()["waiting_reason"], "plan_change")
        with TestClient(create_app(self.path)) as restarted:
            item, = [i for i in restarted.get(self.api).json() if i["status"] == "pending"]
            self.assertEqual(item["run_id"], original["latest_run_id"])
            self.assertEqual(item["requested_scope"]["writable_paths"], ["new.py"])
            evidence = restarted.get(self.url + "/artifacts/" + item["artifacts"][0]["artifact_id"])
            self.assertEqual(evidence.json(), {"tool": "write_file", "arguments": args})
            self.assertNotIn("allow", item["allowed_actions"])

    def test_execution_patch_requires_a_new_package_and_never_starts_followup(self):
        worker, original = self.execution_job()
        proposed = "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+pass\n"
        backend = AsyncMock()
        backend.run.return_value = AgentTurn(json.dumps({"patch": proposed}))
        sandbox = worker.workflow.sandbox
        sandbox.apply_patch = AsyncMock()
        worker.workflow.execution = ExecutionAgent(
            backend, sandbox, LocalArtifactStore(self.path), approvals=SQLiteApprovalBridge(self.path),
        )
        self.assertTrue(asyncio.run(worker.run_once()))
        sandbox.apply_patch.assert_not_awaited()
        self.assertFalse(sandbox._workspaces)
        self.assertEqual(self.client.get(self.url).json()["waiting_reason"], "plan_change")
        item, = [i for i in self.client.get(self.api).json() if i["status"] == "pending"]
        self.assertEqual(item["run_id"], original["latest_run_id"])
        self.assertEqual(item["requested_scope"]["writable_paths"], ["new.py"])
        evidence = "/artifacts/" + item["artifacts"][0]["artifact_id"]
        self.assertEqual(self.client.get(self.url + evidence).content, proposed.encode())
        other = self.client.post("/api/tasks", json={}).json()["id"]
        self.assertEqual(self.client.get("/api/tasks/" + other + evidence).status_code, 404)
        url = self.api + "/" + item["request_id"] + "/decision"
        cmd = {"expected_revision": item["revision"], "action": "allow", "command_id": "no", "reason": "review"}
        self.assertEqual(self.client.post(url, json=cmd).status_code, 409)
        revised = self.client.post(url, json={**cmd, "command_id": "yes", "action": "request_revision"})
        self.assertEqual(revised.status_code, 200, revised.text)
        task = self.client.get(self.url).json()
        self.assertEqual(task["waiting_reason"], "confirm_package")
        self.assertEqual(task["package_version"], original["package_version"])
        plan = self.client.get(self.url + "/plan").json()
        self.assertEqual(plan["execution_scope"], item["requested_scope"])
        self.assertFalse(asyncio.run(worker.run_once()))
        self.assertEqual(len(self.client.get(self.url + "/runs").json()), 1)

    def test_scope_change_during_blocker_research_reopens_goal_with_history_intact(self):
        url, command = self.exhausted()
        approved = self.client.post(url, json=command)
        self.assertEqual(approved.status_code, 200, approved.text)
        worker = stub_worker(self.path)
        self.assertTrue(asyncio.run(worker.run_once()))

        def get(path):
            response = self.client.get(self.url + path)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        plan = get("/plan")
        confirmed = self.client.post(self.url + "/plan/confirm", json={
            "expected_revision": get("")["revision"], "reviewed": plan["reference"],
            "selected_candidate_ids": [plan["candidates"][0]["candidate_id"]],
        })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)

        async def blocked(_context, _package, attempt):
            return ExecutionOutcome(
                attempt=attempt.model_copy(update={"status": RunStatus.FAILED}),
                blocker=ExecutionBlocker(attempt_id=attempt.attempt_id, description="Fixture candidate blocked"),
            )

        worker.workflow.execution.run_attempt = blocked
        self.assertTrue(asyncio.run(worker.run_once()))
        run_id = confirmed.json()["task"]["latest_run_id"]
        report_path = f"/runs/{run_id}/report"
        report = get(report_path)
        active = get("")
        self.assertEqual(active["status"], "RESEARCHING")
        self.assertEqual(active["package_version"], confirmed.json()["task"]["package_version"])
        self.assertEqual(self.client.get(self.url + "/plan").status_code, 404)
        followup = JobRepository(self.path).claim("followup", lease_ms=30_000)
        item = SQLiteApprovalBridge(self.path).register(
            RunContext(task_id=self.task, run_id=followup.job_id, emit_event=None),
            ApprovalRequest(request_id="blocker-scope", description="需要改变执行范围",
                            requested_scope=ExecutionScope(writable_paths=("alternative.py",))),
        )
        command = {"expected_revision": item.revision, "action": "request_revision",
                   "reason": "先重新审阅目标", "command_id": "revise-blocker"}
        decision_url = self.api + "/blocker-scope/decision"
        decision = self.client.post(decision_url, json=command)
        self.assertEqual(decision.status_code, 200, decision.text)
        self.assertEqual(self.client.post(decision_url, json=command).json(), decision.json())

        review = get("")
        self.assertEqual((review["status"], review["waiting_reason"]), ("WAITING_USER", "confirm_goal"))
        self.assertEqual(review["goal_version"], active["goal_version"])
        self.assertEqual(review["package_version"], active["package_version"])
        draft = GoalCardVersion.model_validate(get("/goal"))
        self.assertEqual(draft.version, self.goal.version + 1)
        self.assertEqual(get(report_path), report)
        self.assertEqual(self.client.get(self.url + "/plan").status_code, 404)
        self.assertFalse(asyncio.run(worker.run_once()))

        confirm_url = self.url + "/goal/confirm"
        review_command = {"expected_revision": review["revision"], "reviewed": self.goal.reference().model_dump()}
        self.assertEqual(self.client.post(confirm_url, json=review_command).status_code, 409)
        response = self.client.post(confirm_url, json={**review_command, "reviewed": draft.reference().model_dump()})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(get("")["goal_version"], draft.reference().model_dump())
        self.assertEqual(len(get("/runs")), 1)
        self.assertEqual(get(report_path), report)

    def test_live_worker_stops_for_plan_change_and_restart_can_deny_the_request(self):
        url, extension = self.exhausted()
        extended = self.client.post(url, json=extension)
        self.assertEqual(extended.status_code, 200, extended.text)
        worker = stub_worker(self.path)
        bridge = SQLiteApprovalBridge(self.path, lifetime_ms=0)

        async def ask(context, _goal):
            await bridge.request_approval(context, ApprovalRequest(
                request_id="parked-scope", description="需要重新审阅执行范围",
                requested_scope=ExecutionScope(writable_paths=("alternative.py",)),
            ))
            self.fail("The previous research job continued after handing off its proposal")

        worker.workflow.research.research = ask
        self.assertTrue(asyncio.run(worker.run_once()))
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))
        task = self.client.get(self.url).json()
        self.assertEqual((task["status"], task["waiting_reason"]), ("WAITING_USER", "plan_change"))
        self.assertEqual(task["goal_version"], self.goal.reference().model_dump())
        self.assertIsNone(task["latest_run_id"])
        self.assertEqual(self.client.get(self.url + "/plan").status_code, 404)
        events = self.client.get(self.url + "/events").json()["items"]
        self.assertEqual(events[-1]["type"], "task.status_changed")
        self.assertEqual(events[-1]["payload"]["waiting_reason"], "plan_change")

        with TestClient(create_app(self.path)) as restarted:
            approvals = restarted.get(self.api).json()
            pending, = [item for item in approvals if item["status"] == "pending"]
            self.assertEqual(pending["request_id"], "parked-scope")
            self.assertEqual(pending["revision"], task["revision"])
            self.assertIsNone(pending["expires_at"])
            self.assertEqual(pending["allowed_actions"], ["request_revision", "deny"])
            command = {"expected_revision": task["revision"], "command_id": "deny-parked-scope",
                       "action": "deny", "reason": "不扩大授权"}
            endpoint = self.api + "/parked-scope/decision"
            deny = restarted.post(endpoint, json=command)
            self.assertEqual(deny.status_code, 200, deny.text)
            self.assertEqual(restarted.post(endpoint, json=command).json(), deny.json())
            self.assertEqual(restarted.get(self.url).json()["status"], "FAILED")
            self.assertEqual(restarted.get(self.url + "/runs").json(), [])
        self.assertFalse(asyncio.run(stub_worker(self.path).run_once()))

    def test_bridge_expiry_scope_and_decision_recovery(self):
        job = JobRepository(self.path).claim("owner", lease_ms=30000)
        context = RunContext(task_id=self.task, run_id=job.job_id, emit_event=None)
        bridge = SQLiteApprovalBridge(self.path)
        request = ApprovalRequest(request_id="plain", description="在现有范围内继续")
        item = bridge.register(context, request)
        cmd = dict(expected_revision=item.revision, action="allow", reason="已核对", command_id="allow")
        expired = SQLiteApprovalBridge(self.path, lifetime_ms=0)
        expired.register(context, ApprovalRequest(request_id="expired", description="expired"))
        self.assertEqual(self.client.post(self.api + "/expired/decision", json=cmd).json()["detail"]["code"],
                         "approval_expired")
        self.assertEqual(self.client.get(self.url).json()["status"], "RESEARCHING")
        self.assertEqual(self.client.post(self.api + "/plain/decision", json=cmd).status_code, 200)
        self.assertTrue(asyncio.run(SQLiteApprovalBridge(self.path).request_approval(context, request)).approved)
        formal = bridge.register(context, ApprovalRequest(request_id="formal", description="新增可写路径",
                                                          requested_scope=ExecutionScope(writable_paths=("a.py",))))
        direct = {**cmd, "expected_revision": formal.revision, "command_id": "formal-allow"}
        self.assertEqual(self.client.post(self.api + "/formal/decision", json=direct).status_code, 409)


    def test_budget_approval_records_effective_limits_alongside_the_proposal(self):
        from reproagent.domain.models import BudgetLimits

        url, extension = self.exhausted()
        resumed = self.client.post(url, json=extension)
        self.assertEqual(resumed.status_code, 200, resumed.text)
        job = JobRepository(self.path).claim("budget-review", lease_ms=30_000)
        context = RunContext(task_id=self.task, run_id=job.job_id, emit_event=None)
        effective = self.client.get(self.url + "/budget").json()["limits"]
        self.assertEqual(effective, extension["limits"])
        self.assertNotEqual(effective, self.goal.budget.model_dump())
        proposed = {**effective, "max_search_rounds": effective["max_search_rounds"] + 1}
        request = ApprovalRequest(request_id="research-budget", description="申请多一轮检索",
                                  requested_budget=BudgetLimits.model_validate(proposed))
        bridge = SQLiteApprovalBridge(self.path)
        item = bridge.register(context, request)
        self.assertEqual(bridge.register(context, request), item)

        endpoint = self.api + "/research-budget/decision"
        decision = {"expected_revision": item.revision, "action": "deny",
                    "reason": "沿用已批准预算", "command_id": "deny-research-budget"}
        with TestClient(create_app(self.path)) as restarted:
            approvals = restarted.get(self.api)
            self.assertEqual(approvals.status_code, 200, approvals.text)
            pending = next(entry for entry in approvals.json() if entry["request_id"] == request.request_id)
            self.assertEqual(pending["source"], "plan_change")
            self.assertEqual(pending["goal_version"], self.goal.reference().model_dump())
            self.assertEqual(pending["current_budget"], effective)
            self.assertEqual(pending["requested_budget"], proposed)
            denied = restarted.post(endpoint, json=decision)
            self.assertEqual(denied.status_code, 200, denied.text)
            self.assertEqual(denied.json()["current_budget"], effective)
            self.assertEqual(denied.json()["requested_budget"], proposed)
            self.assertEqual(restarted.post(endpoint, json=decision).json(), denied.json())
            self.assertEqual(restarted.get(self.url + "/budget").json()["limits"], effective)


class BudgetApprovalDrill(TestCase):
    def test_each_limit_supports_extension_and_refusal_after_restart(self):
        cases = {"search_rounds": 1, "iterations": 1, "execution_ms": 80,
                 "tokens": 10, "cost_usd_micros": 10}
        for dimension, limit in cases.items():
            for action in ("extend", "deny"):
                with self.subTest(dimension=dimension, action=action), TemporaryDirectory() as directory:
                    self.exercise(Path(directory) / "tasks.db", dimension, limit, action)

    def read_json(self, response, expected=200):
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def confirm_task(self, api, path, dimension, limit):
        created = self.read_json(api.post("/api/tasks", json={
            "prompt": "目标：保留整数\n实际：浮点\n预期：整数",
        }), 201)
        url = "/api/tasks/" + created["id"]
        created = settled(api, url)
        initial = self.read_json(api.get(url + "/goal"))
        edited = self.read_json(api.patch(url + "/goal", json={
            "expected_revision": created["revision"], "budget": {**initial["budget"], "max_" + dimension: limit},
        }))
        goal = GoalCardVersion.model_validate(edited).reference().model_dump()
        self.read_json(api.post(url + "/goal/confirm", json={
            "expected_revision": self.read_json(api.get(url))["revision"], "reviewed": goal,
        }))
        if dimension in ("iterations", "execution_ms"):
            self.assertTrue(asyncio.run(stub_worker(path).run_once()))
            plan = self.read_json(api.get(url + "/plan"))
            self.read_json(api.post(url + "/plan/confirm", json={
                "expected_revision": self.read_json(api.get(url))["revision"], "reviewed": plan["reference"],
                "selected_candidate_ids": [plan["candidates"][0]["candidate_id"]],
            }))
        return url

    def run_research(self, path, dimension, *, resumed):
        worker = stub_worker(path)
        flow = worker.workflow
        draft = flow.research.research
        policy = Mock(database=path)
        if dimension == "search_rounds":
            contact = AsyncMock(return_value=[])
            source = Mock(search=contact)

            async def consume(job):
                search = MeteredSearch(TaskSearch(source, policy, job.task_id), job)
                await search.search("first fixture query", limit=1)
                await search.search("second fixture query", limit=1)
        else:
            contact = AsyncMock(return_value=AgentTurn("fixture answer", total_tokens=6))
            backend = Mock(run=contact)

            async def consume(job):
                model = MeteredModel(TaskModel(backend, policy, job.task_id), job)
                await model.run("ok")
                # Reserve 6 units against 4 remaining initially, 8 after restarting with a cap of 20.
                await model.run("second fixture query")

        @asynccontextmanager
        async def metered_flow(job):
            async def research(context, goal):
                await consume(job)
                return await draft(context, goal)

            flow.research.research = research
            yield flow

        worker.workflow = metered_flow
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": "1000"}):
            self.assertTrue(asyncio.run(worker.run_once()))
        self.assertEqual(contact.await_count, 2 if resumed else 1)

    def run_execution(self, path, dimension, *, resumed):
        worker = stub_worker(path)
        if dimension == "iterations":
            attempt = worker.workflow.execution.run_attempt

            async def second_round(context, package, current):
                await context.charge_iteration(current.candidate_id, 2)
                return await attempt(context, package, current)

            worker.workflow.execution.run_attempt = second_round
        else:
            execute = worker.workflow.execute
            cancelled = False

            async def slow_execution(context, package):
                nonlocal cancelled
                try:
                    await asyncio.sleep(2)
                except asyncio.CancelledError:
                    cancelled = True
                    raise
                return await execute(context, package)

            worker.workflow.execute = slow_execution
        self.assertTrue(asyncio.run(worker.run_once()))
        if dimension == "execution_ms":
            # Worker handles exceptions from execute, so assert cancellation outside the workflow.
            self.assertEqual(cancelled, not resumed, "Expected only the initial execution to be cancelled.")

    def exercise(self, path, dimension, limit, action):
        run_stage = self.run_execution if dimension in ("iterations", "execution_ms") else self.run_research
        with TestClient(create_app(path)) as api:
            url = self.confirm_task(api, path, dimension, limit)
            run_stage(path, dimension, resumed=False)
            paused = self.read_json(api.get(url))
            self.assertEqual((paused["status"], paused["waiting_reason"]), ("WAITING_USER", "budget_exhausted"))
            approval, = self.read_json(api.get(url + "/approvals"))
            self.assertEqual((approval["status"], approval["source"]), ("pending", "budget_exhausted"))
            self.assertIn(dimension, approval["reason"])
            bill = self.read_json(api.get(url + "/budget"))
            self.assertEqual(bill["limits"]["max_" + dimension], limit)
            if dimension == "execution_ms":
                self.assertGreater(bill["used"][dimension], 0)
            else:
                self.assertEqual(bill["used"][dimension], 6 if dimension in ("tokens", "cost_usd_micros") else 1)
            self.assertEqual({item["status"] for item in bill["charges"]}, {"settled"})
            events = self.read_json(api.get(url + "/events"))["items"]
            self.assertEqual(len([event for event in events
                                  if event["type"] == "task.status_changed"
                                  and event["payload"].get("waiting_reason") == "budget_exhausted"]), 1)

        with TestClient(create_app(path)) as restarted:
            self.assertEqual(self.read_json(restarted.get(url)), paused)
            self.assertEqual(self.read_json(restarted.get(url + "/approvals")), [approval])
            self.assertEqual(self.read_json(restarted.get(url + "/budget")), bill)
            self.assertEqual(self.read_json(restarted.get(url + "/events"))["items"], events)
            decision = {"command_id": "budget-decision", "action": action,
                        "expected_revision": approval["revision"], "reason": "离线验收决议"}
            if action == "extend":
                new_limit = 120_000 if dimension == "execution_ms" else 20
                decision["limits"] = {**bill["limits"], "max_" + dimension: new_limit}
            endpoint = url + "/approvals/" + approval["request_id"] + "/decision"
            receipt = self.read_json(restarted.post(endpoint, json=decision))
            self.assertEqual((receipt["status"], receipt["decision"]), ("resolved", action))
            decided_events = self.read_json(restarted.get(url + "/events"))["items"]
            self.assertEqual(self.read_json(restarted.post(endpoint, json=decision)), receipt)
            self.assertEqual(self.read_json(restarted.get(url + "/events"))["items"], decided_events)

            if action == "extend":
                run_stage(path, dimension, resumed=True)
            self.assertFalse(asyncio.run(stub_worker(path).run_once()))
            final = self.read_json(restarted.get(url))
            self.assertEqual(final["goal_version"], paused["goal_version"])
            self.assertEqual(final["package_version"], paused["package_version"])
            old_run = paused["latest_run_id"]
            if action == "deny":
                self.assertEqual(final["status"], "FAILED")
                self.assertEqual(final["latest_run_id"], old_run)
            elif old_run:
                self.assertEqual(final["status"], "COMPLETED")
                self.assertNotEqual(final["latest_run_id"], old_run)
                runs = self.read_json(restarted.get(url + "/runs"))
                self.assertEqual({run["run_id"]: run["status"] for run in runs},
                                 {old_run: "FAILED", final["latest_run_id"]: "FINISHED"})
            else:
                self.assertEqual((final["status"], final["waiting_reason"]), ("WAITING_USER", "confirm_package"))
            closed_bill = self.read_json(restarted.get(url + "/budget"))
            charges = {item["reservation_id"]: item for item in closed_bill["charges"]}
            self.assertEqual([charges[item["reservation_id"]] for item in bill["charges"]], bill["charges"])
            if action == "deny":
                self.assertEqual(closed_bill, bill)
            else:
                self.assertEqual(closed_bill["limits"], decision["limits"])
                self.assertEqual({item["status"] for item in closed_bill["charges"]}, {"settled"})
                self.assertNotIn(dimension, closed_bill["exhausted"])
                if dimension == "execution_ms":
                    self.assertGreater(closed_bill["used"][dimension], bill["used"][dimension])
                else:
                    # One call before the stop and two on the restarted stage.
                    self.assertEqual(closed_bill["used"][dimension], 3 * bill["used"][dimension])
            print(f"{dimension} limit={limit} settled={bill['used'][dimension]} "
                  f"decision={action} total={closed_bill['used'][dimension]} "
                  f"final={final['waiting_reason'] or final['status']}", flush=True)
