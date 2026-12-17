import asyncio
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from time import monotonic, sleep, time_ns
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from wait_clarification import settled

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
        task = settled(self.client, "/api/tasks/" + task["id"])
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

    def test_execution_bill_excludes_time_spent_paused_from_scheduling(self):
        worker = stub_worker(self.database)
        self.assertTrue(asyncio.run(worker.run_once()))
        run_id = self.execution()
        with closing(connect(self.database)) as db:
            enqueued_at, = db.execute("SELECT created_at FROM jobs WHERE run_id=?", (run_id,)).fetchone()

        paused_at = enqueued_at + 20
        resumed_at = paused_at + 20_000
        claimed_at = resumed_at + 75
        with patch("reproagent.application.commands.time_ns", return_value=paused_at * 1_000_000):
            paused = self.client.post(self.url + "/pause", json=self.command("pause-billed-run"))
        self.assertEqual(paused.status_code, 200, paused.text)
        with patch("reproagent.application.commands.time_ns", return_value=resumed_at * 1_000_000):
            resumed = self.client.post(self.url + "/resume", json=self.command("resume-billed-run"))
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual(resumed.json()["status"], "EXECUTING")

        worker.workflow.sandbox.download_ms = 17
        with patch("reproagent.infrastructure.storage.jobs.time_ns", return_value=claimed_at * 1_000_000):
            self.assertTrue(asyncio.run(worker.run_once()))
        self.assertEqual(self.detail()["status"], "COMPLETED")
        response = self.client.get(self.url + "/budget", params={"run_id": run_id})
        self.assertEqual(response.status_code, 200, response.text)
        execution, = [charge for charge in response.json()["charges"] if charge["elapsed_ms"] is not None]
        self.assertEqual(execution["scheduling_ms"], claimed_at - resumed_at)
        self.assertEqual(execution["download_ms"], 17)
        self.assertEqual(execution["amounts"]["execution_ms"], execution["elapsed_ms"])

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

    def expire(self, job_id):
        with closing(connect(self.database)) as db:
            db.execute("UPDATE jobs SET lease_expires_at=0 WHERE job_id=?", (job_id,))

    def test_killed_worker_publishes_same_run_without_repeating_experiment(self):
        self.assertTrue(asyncio.run(stub_worker(self.database).run_once()))
        run = self.execution()
        report = self.url + "/runs/" + run + "/report"
        boundary = self.database.with_name("before-publication")
        code = dedent("""
            import asyncio, sys, time
            from pathlib import Path
            from reproagent.worker.__main__ import stub_worker

            worker = stub_worker(Path(sys.argv[1]))

            def stop_at_publication(job, *_args, **_kwargs):
                Path(sys.argv[2]).write_text(job.job_id, encoding='utf-8')
                time.sleep(30)

            worker.jobs.finish = stop_at_publication
            asyncio.run(worker.run_once())
        """)
        child = subprocess.Popen([sys.executable, "-c", code, str(self.database), str(boundary)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = monotonic() + 15
            while not boundary.exists() and child.poll() is None and monotonic() < deadline:
                sleep(0.025)
            self.assertTrue(boundary.exists(), "Worker did not reach the durable publication boundary.")
            job_id = boundary.read_text(encoding="utf-8")
            self.assertEqual(self.client.get(report).status_code, 404)
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=5)

        with closing(connect(self.database)) as db:
            charges = db.execute("SELECT reservation_id,usage_json FROM budget_ledger ORDER BY rowid").fetchall()
        self.assertTrue(charges)
        self.expire(job_id)
        worker = stub_worker(self.database)
        worker.workflow = Mock(side_effect=AssertionError("must not redo a completed experiment"))
        self.assertTrue(asyncio.run(worker.run_once()))
        self.assertFalse(asyncio.run(worker.run_once()))
        worker.workflow.assert_not_called()
        self.assertEqual(self.detail()["status"], "COMPLETED")
        published = self.client.get(report)
        self.assertEqual(published.status_code, 200, published.text)
        self.assertEqual(self.client.get(self.url + "/runs/" + run + "/reproduction-package").status_code, 200)
        events = self.client.get(self.url + "/events", params={"limit": 100}).json()["items"]
        self.assertEqual([event["run_id"] for event in events if event["type"] == "report.ready"], [run])
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT reservation_id,usage_json FROM budget_ledger ORDER BY rowid").fetchall(),
                             charges)

    def test_missing_publication_enters_review_with_operation_id(self):
        job = self.jobs.claim("interrupted", lease_ms=60000)
        self.expire(job.job_id)
        with closing(connect(self.database)) as db:
            db.execute("""
                INSERT INTO sandboxes(sandbox_id,task_id,job_id,quota,ttl_expires_at,created_at,updated_at)
                VALUES ('awaiting-supervisor',?,?,'{}',1,0,0)
            """, (self.task, job.job_id))
        self.assertFalse(asyncio.run(stub_worker(self.database).run_once()))
        self.assertEqual(self.detail()["status"], "RESEARCHING")
        with closing(connect(self.database)) as db:
            db.execute("UPDATE sandboxes SET status='DESTROYED' WHERE sandbox_id='awaiting-supervisor'")
        self.assertFalse(asyncio.run(stub_worker(self.database).run_once()))
        self.assertEqual(self.detail()["waiting_reason"], "recovery_uncertain")
        with closing(connect(self.database)) as db:
            operation, = db.execute("SELECT operation_id FROM jobs WHERE job_id=?", (job.job_id,)).fetchone()
        approval, = self.client.get(self.url + "/approvals").json()
        self.assertIn(operation, approval["reason"])
        self.assertIn(job.job_id, approval["reason"])

    def interrupted_publication(self):
        self.assertTrue(asyncio.run(stub_worker(self.database).run_once()))
        run = self.execution()
        interrupted = stub_worker(self.database)
        job = self.jobs.claim("interrupted", lease_ms=60000)
        task = interrupted.tasks.get_task(self.task)
        result = asyncio.run(interrupted._dispatch(job, task))
        with self.jobs.active_lease(job) as (db, now):
            interrupted.recovery.remember(db, task, job, TypeAdapter(type(result)).dump_python(result, mode="json"), now)
        self.expire(job.job_id)
        return run, job, result

    def test_pause_after_expiry_keeps_completed_run_until_resume(self):
        run, job, _ = self.interrupted_publication()
        paused = self.client.post(self.url + "/pause", json=self.command("pause"))
        self.assertEqual(paused.status_code, 202, paused.text)
        SandboxControl(self.database).pending()
        self.assertFalse(asyncio.run(stub_worker(self.database).run_once()))
        point = self.detail()["controls"]["checkpoint"]
        self.assertEqual((point["boundary"], point["job_id"]), ("publication", job.job_id))
        self.publish("EXECUTING")
        self.assertEqual(self.client.get(self.url + "/runs/" + run + "/report").status_code, 200)

    def remove_requeued_marker(self):
        run, job, _ = self.interrupted_publication()
        stub_worker(self.database).recovery.scan()
        with closing(connect(self.database)) as db:
            db.execute("DELETE FROM settings WHERE key=?", ("publication:" + job.job_id,))
        return run, job

    def test_requeued_output_requires_publication_marker(self):
        run, job = self.remove_requeued_marker()
        self.assertTrue(asyncio.run(stub_worker(self.database).run_once()))
        self.assertEqual(self.detail()["waiting_reason"], "recovery_uncertain")
        self.assertEqual(self.client.get(self.url + "/runs/" + run + "/report").status_code, 404)
        self.assertIn(job.job_id, self.client.get(self.url + "/approvals").json()[0]["reason"])

    def test_pause_cannot_certify_output_without_marker(self):
        self.remove_requeued_marker()
        paused = self.client.post(self.url + "/pause", json=self.command("pause"))
        self.assertEqual(paused.json()["waiting_reason"], "recovery_uncertain")

    def test_changed_artifact_never_reposts_a_saved_result(self):
        run, _, result = self.interrupted_publication()
        artifact = self.database.parent / "artifacts" / result.report.artifact_id
        original = artifact.read_bytes()
        artifact.write_bytes(bytes((original[0] ^ 1,)) + original[1:])
        restarted = stub_worker(self.database)
        restarted.workflow = Mock(side_effect=AssertionError("must not redo uncertain work"))
        self.assertTrue(asyncio.run(restarted.run_once()))
        restarted.workflow.assert_not_called()
        self.assertEqual(self.detail()["waiting_reason"], "recovery_uncertain")
        self.assertEqual(self.client.get(self.url + "/runs/" + run + "/report").status_code, 404)
        approval, = self.client.get(self.url + "/approvals").json()
        self.assertIn("工件缺失或摘要不一致", approval["reason"])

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
