import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from unittest import TestCase
from unittest.mock import Mock

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.domain.models import BudgetUsage, GoalCardVersion
from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger, job_operation
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.jobs import JobRepository, LeaseLost
from reproagent.infrastructure.storage.sandbox_control import SandboxControl
from reproagent.worker.__main__ import stub_worker


class ControlTests(TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.client = self.enterContext(TestClient(create_app(self.database)))
        task = self.client.post("/api/tasks", json={"prompt": "目标：保留整数\n实际：浮点\n预期：整数"}).json()
        self.task = task["id"]
        self.url = "/api/tasks/" + self.task
        goal = GoalCardVersion.model_validate(self.client.get(self.url + "/goal").json())
        confirmed = self.client.post(self.url + "/goal/confirm", json={
            "expected_revision": task["revision"], "reviewed": goal.reference().model_dump(),
        })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.jobs = JobRepository(self.database)

    def detail(self):
        return self.client.get(self.url).json()

    def command(self, name, **kwargs):
        return {"command_id": name, "expected_revision": self.detail()["revision"], **kwargs}

    def execution(self):
        draft = self.client.get(self.url + "/plan").json()
        confirmed = self.client.post(self.url + "/plan/confirm", json={
            "reviewed": draft["reference"], "expected_revision": self.detail()["revision"],
            "selected_candidate_ids": [draft["candidates"][0]["candidate_id"]],
        })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        return confirmed.json()["task"]["latest_run_id"]

    def test_queued_pause_resume_is_idempotent_and_survives_restart(self):
        command = self.command("pause")
        paused = self.client.post(self.url + "/pause", json=command)
        self.assertEqual(paused.status_code, 200)
        self.assertEqual(self.detail()["controls"]["checkpoint"]["boundary"], "dispatch")
        self.assertIsNone(self.jobs.claim("another", lease_ms=5000))
        self.assertEqual(self.client.post(self.url + "/pause", json=command).json(), paused.json())
        self.assertEqual(self.client.post(self.url + "/pause", json=self.command("pause")).json()["detail"]["code"],
                         "idempotency_conflict")
        self.assertEqual(self.client.post(self.url + "/resume", json=command).json()["detail"]["code"], "stale_revision")
        body = self.command("resume")
        with TestClient(create_app(self.database)) as restarted:
            first = restarted.post(self.url + "/resume", json=body)
            self.assertEqual(first.json()["status"], "RESEARCHING")
            self.assertEqual(restarted.post(self.url + "/resume", json=body).json(), first.json())
        self.assertTrue(asyncio.run(stub_worker(self.database).run_once()))
        self.assertFalse(asyncio.run(stub_worker(self.database).run_once()))
        self.assertEqual(self.detail()["waiting_reason"], "confirm_package")

    def pause_running(self, stage):
        worker = stub_worker(self.database)
        dispatch = worker._dispatch

        async def pause(job, task):
            result = await dispatch(job, task)
            response = self.client.post(self.url + "/pause", json=self.command("pause-" + stage))
            self.assertEqual(response.status_code, 202)
            self.assertEqual(self.detail()["controls"]["pending_action"], "pause")
            return result

        worker._dispatch = pause
        self.assertTrue(asyncio.run(worker.run_once()))
        detail = self.detail()
        self.assertEqual(detail["status"], "PAUSED")
        self.assertEqual(detail["controls"]["resume_stage"], stage)
        self.assertEqual(detail["controls"]["checkpoint"]["boundary"], "publication")
        self.assertIsNone(self.jobs.claim("late", lease_ms=5000))

    def publish(self, stage):
        result = self.client.post(self.url + "/resume", json=self.command("resume-" + stage))
        self.assertEqual(result.json()["status"], stage, result.text)
        worker = stub_worker(self.database)
        worker.workflow = Mock(side_effect=AssertionError("must not redo work"))
        self.assertTrue(asyncio.run(worker.run_once()))
        worker.workflow.assert_not_called()

    def test_both_running_stages_resume_publication_without_repeating_work(self):
        self.pause_running("RESEARCHING")
        self.publish("RESEARCHING")
        run = self.execution()
        self.pause_running("EXECUTING")
        report = self.url + "/runs/" + run + "/report"
        self.assertEqual(self.client.get(report).status_code, 404)
        self.publish("EXECUTING")
        self.assertEqual(self.detail()["status"], "COMPLETED")
        self.assertEqual(self.client.get(report).status_code, 200)
        self.assertEqual(self.client.post(self.url + "/cancel", json=self.command("late")).status_code, 409)

    def test_missing_artifact_and_expired_checkpoint_do_not_restart_work(self):
        self.assertTrue(asyncio.run(stub_worker(self.database).run_once()))
        self.execution()
        self.pause_running("EXECUTING")
        with closing(connect(self.database)) as db:
            key, = db.execute("SELECT json_extract(value_json,'$.report.artifact_id') FROM settings "
                              "WHERE key LIKE 'checkpoint:%'").fetchone()
        (self.database.parent / "artifacts" / key).unlink()
        response = self.client.post(self.url + "/resume", json=self.command("resume"))
        self.assertEqual(response.json()["waiting_reason"], "recovery_uncertain")
        self.assertFalse(asyncio.run(stub_worker(self.database).run_once()))

    def test_expired_dispatch_checkpoint_requires_a_decision(self):
        self.client.post(self.url + "/pause", json=self.command("pause"))
        with closing(connect(self.database)) as db:
            db.execute("UPDATE settings SET value_json=json_set(value_json,'$.checkpoint.expires_at',0) "
                       "WHERE key=?", ("control:" + self.task,))
        result = self.client.post(self.url + "/resume", json=self.command("resume"))
        self.assertEqual(result.json()["waiting_reason"], "recovery_uncertain")

    def test_pause_losing_its_owner_waits_for_recovery_instead_of_replaying(self):
        job = self.jobs.claim("lost", lease_ms=60000)
        response = self.client.post(self.url + "/pause", json=self.command("pause"))
        self.assertEqual(response.status_code, 202)
        with closing(connect(self.database)) as db:
            db.execute("UPDATE jobs SET lease_expires_at=1 WHERE job_id=?", (job.job_id,))
        SandboxControl(self.database).pending()
        self.assertEqual(self.detail()["waiting_reason"], "recovery_uncertain")
        self.assertIsNone(self.jobs.claim("another", lease_ms=60000))
        with self.assertRaises(LeaseLost):
            self.jobs.finish(job, "SUCCEEDED")

    def test_two_cancel_intents_have_one_winner_and_no_queued_work(self):
        bodies = [self.command("intent-a"), self.command("intent-b")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda b: self.client.post(self.url + "/cancel", json=b), bodies))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409])
        self.assertEqual(self.detail()["status"], "CANCELLED")
        self.assertIsNone(self.jobs.claim("late", lease_ms=5000))

    def test_running_cancel_waits_for_worker_acknowledgement_without_container(self):
        worker = stub_worker(self.database)
        dispatch = worker._dispatch

        async def cancel(job, task):
            result = await dispatch(job, task)
            response = self.client.post(self.url + "/cancel", json=self.command("cancel"))
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["status"], "CANCELLING")
            return result

        worker._dispatch = cancel
        asyncio.run(worker.run_once())
        self.assertEqual(self.detail()["status"], "CANCELLED")
        self.assertEqual(self.client.get(self.url + "/plan").status_code, 404)

    def active_sandbox(self):
        asyncio.run(stub_worker(self.database).run_once())
        run = self.execution()
        job = self.jobs.claim("owner", lease_ms=60000)
        now = time_ns() // 1_000_000
        with closing(connect(self.database)) as db:
            db.execute("""
                INSERT INTO sandboxes(sandbox_id,task_id,run_id,job_id,provider_ref,status,quota,ttl_expires_at,
                                       lease_owner,created_at,updated_at)
                VALUES ('box',?,?,?,'container','ACTIVE','{}',?,'owner',?,?)
            """, (self.task, run, job.job_id, now + 60000, now, now))
            db.execute("INSERT INTO settings VALUES (?, ?, ?)", ("outbound:" + self.task, '{"scope":"old"}', now))
        return job

    def test_expired_metered_job_preserves_lease_until_retained_sandbox_is_destroyed(self):
        job = self.active_sandbox()
        ledger = SQLiteBudgetLedger(self.database)
        ticket = asyncio.run(ledger.reserve(
            task_id=self.task, run_id=job.run_id, job=job, operation_id=job_operation(job, "execution"),
            estimate=BudgetUsage(execution_ms=100),
        ))
        control = SandboxControl(self.database)
        control.request("box", "stop", "retain_until_ttl")
        control.complete(control.claim("box"), "retained")
        with closing(connect(self.database)) as db:
            db.execute("UPDATE jobs SET lease_expires_at=1 WHERE job_id=?", (job.job_id,))
        worker = stub_worker(self.database)
        self.assertFalse(asyncio.run(worker.run_once()))
        self.assertEqual(self.detail()["status"], "EXECUTING")
        cleanup = control.claim("box")
        self.assertEqual((cleanup.reason, cleanup.retain), ("lease_expired", False))
        control.complete(cleanup, "destroyed")
        self.assertFalse(asyncio.run(worker.run_once()))
        self.assertEqual(self.detail()["waiting_reason"], "recovery_uncertain")
        charge, = ledger.read(self.task).charges
        self.assertEqual((charge.reservation_id, charge.status), (ticket, "reserved"))

    def test_cancellation_wins_over_an_earlier_manual_retention_in_flight(self):
        self.active_sandbox()
        control = SandboxControl(self.database)
        control.request("box", "stop", "retain_until_ttl")
        stopping = control.claim("box")
        self.assertTrue(stopping.retain)
        result = self.client.post(self.url + "/cancel", json=self.command("cancel"))
        self.assertEqual(result.status_code, 202)
        control.complete(stopping, "retained")
        self.assertEqual(self.detail()["status"], "CANCELLING")
        release = control.claim("box")
        self.assertFalse(release.retain)
        control.complete(release, "destroyed")
        self.assertEqual(self.detail()["status"], "CANCELLED")

    def test_supervisor_acknowledges_retention_and_late_owner_is_fenced(self):
        job = self.active_sandbox()
        body = self.command("cancel", retention_policy="retain_until_ttl")
        response = self.client.post(self.url + "/cancel", json=body)
        self.assertEqual(response.status_code, 202, response.text)
        with self.assertRaises(LeaseLost):
            self.jobs.finish(job, "SUCCEEDED", run_result={"fake": True})
        control = SandboxControl(self.database)
        work = control.claim("box")
        self.assertTrue(work.retain)
        control.complete(work, "retry")
        self.assertEqual(self.detail()["status"], "CANCELLING")
        control.complete(control.claim("box"), "retained")
        self.assertEqual(self.detail()["status"], "CANCELLED")
        self.assertEqual(self.client.get(self.url + "/progress").json()["status"], "CANCELLED")
        self.assertEqual(self.client.post(self.url + "/cancel", json=body).json(), response.json())
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT status FROM sandboxes").fetchone()[0], "STOPPED")
