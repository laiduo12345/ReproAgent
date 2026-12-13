"""SQLite hand-off tests and opt-in Linux tests with independent processes and Docker."""

import asyncio
from contextlib import asynccontextmanager, closing
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import AsyncMock

from reproagent.api.events import TaskEvent
from reproagent.application.orchestrator import TaskOrchestrator
from reproagent.domain.models import EnvironmentSpec, ExecutionScope
from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.sandbox.docker_client import DockerClient, ProcessResult
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, SandboxOwner
from reproagent.infrastructure.storage import EventRepository, connect, migrate
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.sandbox_control import now_ms
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.supervisor.service import ResourceSupervisor
from reproagent.worker.service import Worker

from test_domain_contracts import NOW, make_goal
from test_task_orchestration import make_plan, review


IMAGE = EnvironmentSpec(
    base_image="docker.io/library/python:3.12-slim-bookworm",
    python_version="3.12", cpu_millicores=500, memory_bytes=256 * 1024**2,
)
CONTAINER = "a" * 64


class ControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "runtime.sqlite3"
        migrate(self.path)
        self.db = self.enterContext(closing(connect(self.path)))
        self.db.execute("INSERT INTO tasks (task_id, created_at, updated_at) VALUES ('task', 0, 0)")
        self.db.execute("""
            INSERT INTO runs (run_id, task_id, kind, status, result_json, created_at, updated_at)
            VALUES ('run', 'task', 'execute', 'FINISHED', '{"report":"preserve"}', 0, 0)
        """)
        self.db.execute("""
            INSERT INTO jobs (task_id, run_id, job_id, operation_id, kind, created_at, updated_at)
            VALUES ('task', 'run', 'job', 'operation', 'execute', 0, 0)
        """)
        self.docker = AsyncMock(spec=DockerClient)
        self.service = ResourceSupervisor(self.path, self.docker)

    def active(self):
        JobRepository(self.path).claim("owner", lease_ms=60_000)
        self.db.execute("""
            INSERT INTO sandboxes (
                sandbox_id, job_id, task_id, run_id, provider_ref, quota, ttl_expires_at,
                status, retention_policy, lease_owner, created_at, updated_at
            ) VALUES ('box', 'job', 'task', 'run', ?, '{"pids":32}', ?, 'ACTIVE', 'retain_until_ttl', 'owner', 0, 0)
        """, (CONTAINER, now_ms() + 60_000))

    def records(self):
        return self.db.execute("SELECT reason, outcome FROM sandbox_cleanups ORDER BY seq").fetchall()

    async def test_queued_withdrawal_is_idempotent_and_does_not_finish_the_task(self):
        self.db.execute("UPDATE tasks SET status = 'CANCELLING'")
        await self.service.scan()
        await self.service.scan()
        self.docker.run.assert_not_awaited()
        self.assertEqual(self.records(), [("queue_withdrawal", "no_container")])
        self.assertEqual(self.db.execute("SELECT status FROM tasks").fetchone(), ("CANCELLING",))
        self.assertEqual(self.db.execute("SELECT result_json FROM runs").fetchone(), ('{"report":"preserve"}',))
        events = EventRepository(self.path).list_after("task")
        self.assertEqual([TaskEvent.from_stored(item).root.type for item in events], ["log"])

    async def test_healthy_lease_is_ignored_and_reassignment_only_reclaims_old_sandbox(self):
        self.active()
        await self.service.scan()
        self.docker.run.assert_not_awaited()
        self.db.execute("UPDATE jobs SET worker_id = 'replacement'")
        self.docker.run.return_value = ProcessResult(1, b"", b"No such container", False)
        await self.service.scan()
        self.assertEqual(self.records(), [("lease_lost", "absent")])
        self.assertEqual(self.db.execute("SELECT worker_id FROM jobs").fetchone(), ("replacement",))

    async def test_cancelled_owner_cannot_create_a_new_container_after_cleanup(self):
        JobRepository(self.path).claim("owner", lease_ms=60_000)
        self.db.execute("UPDATE tasks SET status = 'CANCELLING'")
        owner = SandboxOwner(self.path, "task", "run", "job", "owner")
        async with DockerSandboxProvider(owner=owner) as provider:
            provider.preflight.check = AsyncMock()
            provider._image = AsyncMock(return_value="sha256:" + "b" * 64)
            provider._docker = self.docker
            with self.assertRaisesRegex(SandboxError, "active job lease"):
                await provider.create(IMAGE, ExecutionScope(), ttl_ms=60_000)
        self.docker.run.assert_not_awaited()
        self.assertEqual(self.db.execute("SELECT count(*) FROM sandboxes").fetchone(), (0,))

    async def test_unconfirmed_cleanup_retries_after_restart_and_preserves_request(self):
        self.active()
        self.db.execute("UPDATE sandboxes SET requested_action = 'release', action_requested_at = 12")
        foreign = ProcessResult(0, f"{CONTAINER} other running".encode(), b"", False)
        self.docker.run.side_effect = [foreign, TimeoutError(), ProcessResult(1, b"", b"No such container", False)]
        with self.assertLogs("reproagent.supervisor", level="WARNING"):
            self.assertFalse(await self.service.scan())
            self.assertFalse(await self.service.scan())
        self.assertEqual(self.records(), [("release", "retry")])
        self.assertEqual(self.db.execute("SELECT status, requested_action FROM sandboxes").fetchone(),
                         ("ACTIVE", "release"))
        self.assertTrue(await ResourceSupervisor(self.path, self.docker).scan())
        self.assertTrue(all(call.args[0] == "container" for call in self.docker.run.await_args_list))
        self.assertEqual(self.records()[-1], ("release", "absent"))

    async def test_recover_lost_create_acknowledgement_by_label_and_immutable_id(self):
        self.active()
        self.db.execute("UPDATE sandboxes SET status = 'CREATING', provider_ref = NULL, ttl_expires_at = 1")
        self.docker.run.side_effect = [
            ProcessResult(0, f"{CONTAINER} box created".encode(), b"", False),
            ProcessResult(0, b"", b"", False), ProcessResult(1, b"", b"No such container", False),
        ]
        await self.service.scan()
        calls = self.docker.run.await_args_list
        self.assertEqual(calls[0].args[-1], "reproagent-sandbox-box")
        self.assertEqual(calls[1].args, ("rm", "--force", "--volumes", CONTAINER))
        self.assertEqual(self.records(), [("ttl_expired", "destroyed")])

    async def test_cancel_retains_only_after_confirmed_stop_then_lost_lease_forces_removal(self):
        self.active()
        self.db.execute("UPDATE jobs SET cancel_requested_at = 10")
        running = ProcessResult(0, f"{CONTAINER} box running".encode(), b"", False)
        stopped = ProcessResult(0, f"{CONTAINER} box exited".encode(), b"", False)
        success = ProcessResult(0, b"", b"", False)
        self.docker.run.side_effect = [
            running, success, running, running, success, stopped,
            stopped, success, ProcessResult(1, b"", b"No such container", False),
        ]
        with self.assertLogs("reproagent.supervisor", level="WARNING"):
            self.assertFalse(await self.service.scan())
        self.assertEqual(self.db.execute("SELECT status FROM sandboxes").fetchone(), ("ACTIVE",))
        await self.service.scan()
        self.assertEqual(self.db.execute("SELECT status FROM sandboxes").fetchone(), ("STOPPED",))
        self.db.execute("UPDATE jobs SET lease_expires_at = 1")
        await self.service.scan()
        self.assertEqual(self.records(), [("cancel", "retry"), ("cancel", "retained"), ("lease_expired", "destroyed")])
        self.assertEqual(self.db.execute("SELECT result_json FROM runs").fetchone(), ('{"report":"preserve"}',))

    async def test_step_expiring_during_manual_stop_cannot_be_retained(self):
        self.active()
        self.db.execute("UPDATE tasks SET status = 'CANCELLING'")
        work = self.service.control.claim("box")
        self.assertTrue(work.retain)
        self.db.execute("UPDATE sandboxes SET step_expires_at = 1")
        self.service.control.complete(work, "retained")
        self.docker.run.return_value = ProcessResult(1, b"", b"No such container", False)
        await self.service.scan()
        self.assertEqual(self.records(), [("step_timeout", "absent")])
        self.assertEqual(self.db.execute("SELECT status FROM sandboxes").fetchone(), ("DESTROYED",))

    async def test_release_during_stop_survives_acknowledgement(self):
        self.active()
        self.db.execute("UPDATE sandboxes SET requested_action = 'stop', action_requested_at = 1")

        async def inspect(*args, **kwargs):
            self.db.execute("UPDATE sandboxes SET requested_action = 'release', action_requested_at = 2")
            return ProcessResult(0, f"{CONTAINER} box exited".encode(), b"", False)

        self.docker.run.side_effect = inspect
        await self.service.scan()
        self.assertEqual(self.db.execute("SELECT status, requested_action FROM sandboxes").fetchone(),
                         ("STOPPED", "release"))
        self.docker.run.side_effect = None
        self.docker.run.return_value = ProcessResult(1, b"", b"No such container", False)
        await self.service.scan()
        self.assertEqual(self.records(), [("stop", "retained"), ("release", "absent")])


async def worker_process(database: Path, hang: bool):
    """Use the normal Worker claim and heartbeat with a deterministic long-running command."""
    @asynccontextmanager
    async def workflow(job):
        owner = SandboxOwner(database, job.task_id, job.run_id, job.job_id, job.worker_id)
        async with DockerSandboxProvider(owner=owner, state_dir=database.parent) as provider:
            class LongStep:
                async def execute(self, context, package):
                    sandbox = await provider.create(IMAGE, ExecutionScope(), ttl_ms=90_000)

                    async def ready(event):
                        if b"running" in event.data:
                            (database.parent / "running").touch()
                            if hang:
                                # Stall the event loop while the independent heartbeat thread keeps renewing.
                                time.sleep(60)

                    await provider.exec_cmd(
                        sandbox, ("python", "-u", "-c", "import time; print('running'); time.sleep(60)"),
                        timeout_ms=4_000 if hang else 70_000, on_output=ready,
                    )

            yield LongStep()

    worker = Worker(JobRepository(database), TaskRepository(database), EventRepository(database), workflow)
    await worker.run_once()


@unittest.skipUnless(sys.platform == "linux" and os.getenv("REPROAGENT_DOCKER_TESTS") == "1",
                     "Requires the local Linux Docker acceptance environment.")
class SupervisorDockerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "runtime.sqlite3"
        migrate(self.path)
        self.db = self.enterContext(closing(connect(self.path)))
        self.tasks = TaskRepository(self.path)
        self.tasks.create_task("task-1", at=NOW)
        self.command = [sys.executable, "-m", "reproagent.supervisor", "--db-path", str(self.path)]
        self.log = self.enterContext((self.root / "supervisor.log").open("wb"))
        self.service = subprocess.Popen(self.command, stdout=self.log, stderr=self.log)
        self.addCleanup(self.stop_process, self.service)
        self.client = DockerClient(self.root)

    @staticmethod
    def stop_process(process):
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)

    async def wait_for(self, probe, timeout=12):
        async with asyncio.timeout(timeout):
            while not probe():
                self.assertIsNone(self.service.poll(), (self.root / "supervisor.log").read_text())
                await asyncio.sleep(0.05)

    def state(self, sandbox):
        return self.db.execute("SELECT status FROM sandboxes WHERE sandbox_id = ?", (sandbox,)).fetchone()[0]

    async def assert_removed(self, container):
        result = await self.client.run("container", "inspect", container, check=False)
        self.assertNotEqual(result.code, 0)
        self.assertIn(b"No such container", result.stderr)

    async def test_manual_stop_retain_release_and_ttl(self):
        owner = SandboxOwner(self.path, "task-1")
        for action in ("release", "ttl"):
            async with DockerSandboxProvider(owner=owner) as provider:
                sandbox = await provider.create(IMAGE, ExecutionScope(), ttl_ms=60_000 if action == "release" else 5_000)
                await provider.exec_cmd(sandbox, ("python", "-V"), timeout_ms=5000)
                container, deadline = self.db.execute(
                    "SELECT provider_ref, step_expires_at FROM sandboxes WHERE sandbox_id = ?", (sandbox,),
                ).fetchone()
                self.assertIsNone(deadline)
                self.db.execute("""
                    UPDATE sandboxes SET requested_action = 'stop', action_requested_at = ?,
                        retention_policy = 'retain_until_ttl' WHERE sandbox_id = ?
                """, (now_ms(), sandbox))
                await self.wait_for(lambda: self.state(sandbox) == "STOPPED")
                stopped = await self.client.run("container", "inspect", "--format", "{{.State.Running}}", container)
                self.assertEqual(stopped.stdout.strip(), b"false")
            self.assertEqual(self.state(sandbox), "STOPPED")
            if action == "release":
                self.db.execute("""
                    UPDATE sandboxes SET requested_action = 'release', action_requested_at = ? WHERE sandbox_id = ?
                """, (now_ms(), sandbox))
            await self.wait_for(lambda: self.state(sandbox) == "DESTROYED")
            await self.assert_removed(container)
            audit = self.db.execute("""
                SELECT reason, outcome, task_id, ttl_expires_at, json_extract(quota,'$.cpu_millicores')
                FROM sandbox_cleanups WHERE sandbox_id = ? ORDER BY seq
            """, (sandbox,)).fetchall()
            self.assertEqual(audit[0][:3], ("stop", "retained", "task-1"))
            self.assertGreater(audit[0][3], 0)
            self.assertEqual(audit[0][4], 500)
            self.assertEqual(audit[1][:2], ("release" if action == "release" else "ttl_expired", "destroyed"))
            print("Docker stop and cleanup:", audit, flush=True)
        self.stop_process(self.service)
        self.assertEqual(self.service.returncode, 0)
        await asyncio.to_thread(subprocess.run, [*self.command, "--once"], timeout=10, check=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM sandbox_cleanups").fetchone(), (4,))

    async def test_default_cancellation_confirms_absence(self):
        async with DockerSandboxProvider(owner=SandboxOwner(self.path, "task-1")) as provider:
            sandbox = await provider.create(IMAGE, ExecutionScope(), ttl_ms=60_000)
            await provider.exec_cmd(sandbox, ("python", "-V"), timeout_ms=5000)
            container, = self.db.execute("SELECT provider_ref FROM sandboxes").fetchone()
            self.db.execute("UPDATE tasks SET status = 'CANCELLING'")
            await self.wait_for(lambda: self.state(sandbox) == "DESTROYED")
            await self.assert_removed(container)
            self.assertEqual(self.db.execute("SELECT reason, outcome FROM sandbox_cleanups").fetchone(),
                             ("cancel", "destroyed"))

    async def run_failure(self, mode):
        goal = make_goal()
        task = self.tasks.commit_transition("task-1", 0, goal, at=NOW).task
        orchestrator = TaskOrchestrator(self.tasks)
        task = orchestrator.confirm_goal(task.task_id, review(task, goal)).task
        jobs = JobRepository(self.path)
        job = jobs.claim("research", lease_ms=30_000)
        jobs.finish(job, "SUCCEEDED")
        plan = make_plan(goal)
        task = self.tasks.commit_transition(task.task_id, task.revision, plan, at=NOW).task
        orchestrator.confirm_plan(task.task_id, review(task, plan), ("a",))
        worker = subprocess.Popen([sys.executable, __file__, mode, str(self.path)], stdout=self.log, stderr=self.log)
        self.addCleanup(self.stop_process, worker)

        def running():
            self.assertIsNone(worker.poll(), (self.root / "supervisor.log").read_text())
            return (self.root / "running").exists()

        await self.wait_for(running, timeout=30)
        sandbox, container, deadline = self.db.execute(
            "SELECT sandbox_id, provider_ref, step_expires_at FROM sandboxes",
        ).fetchone()
        self.assertGreater(deadline, now_ms())
        self.db.execute("UPDATE sandboxes SET retention_policy = 'retain_until_ttl'")
        start = time.monotonic()
        if mode == "crash":
            worker.kill()
            self.assertEqual(worker.wait(timeout=5), -signal.SIGKILL)
        await self.wait_for(lambda: self.state(sandbox) == "DESTROYED", timeout=15)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 15)
        await self.assert_removed(container)
        reason = "lease_expired" if mode == "crash" else "step_timeout"
        self.assertEqual(self.db.execute("SELECT reason, outcome FROM sandbox_cleanups").fetchall(),
                         [(reason, "destroyed")])
        if mode == "hang":
            self.assertIsNone(worker.poll())
            lease, = self.db.execute("SELECT lease_expires_at FROM jobs WHERE kind='execute'").fetchone()
            self.assertGreater(lease, now_ms())
        print(f"Docker {mode}: {reason}, removed in {elapsed:.3f}s, no container remains.", flush=True)

    async def test_worker_sigkill_reclaimed_within_fifteen_seconds(self):
        await self.run_failure("crash")

    async def test_step_deadline_despite_live_heartbeat(self):
        await self.run_failure("hang")


if __name__ == "__main__":
    asyncio.run(worker_process(Path(sys.argv[2]), sys.argv[1] == "hang"))
