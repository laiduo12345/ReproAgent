import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.approvals import SQLiteApprovalBridge
from reproagent.domain.models import ExecutionScope, GoalCardVersion
from reproagent.domain.ports import ApprovalRequest, RunContext
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.worker.__main__ import stub_worker


class ApprovalTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.client = self.enterContext(TestClient(create_app(self.path)))
        task = self.client.post("/api/tasks", json={"prompt": "目标：保留整数\n实际：浮点\n预期：整数"}).json()
        self.task = task["id"]
        self.url = "/api/tasks/" + self.task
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
        self.assertTrue(asyncio.run(stub_worker(self.path).run_once()))
        item, = self.client.get(self.api).json()
        self.assertEqual(item["source"], "budget_exhausted")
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
        bridge.register(context, ApprovalRequest(request_id="formal", description="新增可写路径",
                                                 requested_scope=ExecutionScope(writable_paths=("a.py",))))
        self.assertEqual(self.client.post(self.api + "/formal/decision", json=cmd).status_code, 409)
        self.assertEqual(self.client.post(self.api + "/plain/decision", json=cmd).status_code, 200)
        self.assertTrue(asyncio.run(SQLiteApprovalBridge(self.path).request_approval(context, request)).approved)
