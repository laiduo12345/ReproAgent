"""SQLite hand-off tests and opt-in Linux tests with independent processes and Docker."""

import asyncio
from contextlib import asynccontextmanager, closing, suppress
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from httpx import AsyncClient, ConnectError

from reproagent.api.events import TaskEvent
from reproagent.api.main import create_app
from reproagent.application.orchestrator import TaskOrchestrator
from reproagent.domain.models import EnvironmentSpec, ExecutionScope
from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.sandbox.docker_client import DockerClient, ProcessResult
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, SandboxOwner
from reproagent.infrastructure.sandbox.reclaim import reconcile
from reproagent.infrastructure.storage import EventRepository, connect, migrate
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.sandbox_control import now_ms
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.supervisor.service import ResourceSupervisor, _batch
from reproagent.worker.service import Worker

from test_domain_contracts import NOW, make_goal
from test_task_orchestration import make_plan, review


IMAGE = EnvironmentSpec(
    base_image="docker.io/library/python:3.12-slim-bookworm",
    python_version="3.12", cpu_millicores=500, memory_bytes=256 * 1024**2,
)
CONTAINER = "a" * 64


class SchedulingTests(unittest.TestCase):
    def test_mixed_load_reserves_capacity_in_both_directions(self):
        urgent = [(f"deadline-{i}", True) for i in range(5)]
        regular = [(f"stop-{i}", False) for i in range(5)]
        self.assertEqual(_batch(regular, free=4, running_regular=0), regular[:3])
        self.assertEqual(_batch(urgent, free=4, running_regular=0), urgent[:4])
        self.assertEqual(_batch(urgent + regular, free=1, running_regular=0), regular[:1])
        self.assertEqual(_batch(regular + urgent, free=1, running_regular=3), urgent[:1])
        self.assertEqual(_batch(regular + urgent, free=0, running_regular=0), [])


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

    async def test_sandbox_api_keeps_acknowledgement_separate_from_cleanup_and_task_state(self):
        self.active()
        with TestClient(create_app(self.path)) as api:
            listing = api.get("/api/sandboxes")
            self.assertEqual(listing.status_code, 200)
            box = listing.json()[0]
            self.assertEqual((box["task_id"], box["run_id"], box["quota"]["pids"]), ("task", "run", 32))
            self.assertIsNone(box["started_at"])
            self.assertIsNone(box["usage"])
            self.assertNotIn(CONTAINER, listing.text)
            self.assertNotIn("lease_owner", box)
            self.assertEqual(api.post("/api/sandboxes/nope/stop", json={}).status_code, 404)
            for action, body in (("stop", {"retention_policy": "unlimited"}), ("release", {"task_id": "task"})):
                self.assertEqual(api.post("/api/sandboxes/box/" + action, json=body).status_code, 422)
            response = api.post("/api/sandboxes/box/stop", json={"retention_policy": "retain_until_ttl"})
            self.assertEqual(response.status_code, 202, response.text)
            self.assertEqual(response.json()["requested_action"], "stop")
            self.assertEqual(response.json()["status"], "ACTIVE")
            self.assertIsNone(response.json()["stopped_at"])
            self.assertEqual(self.records(), [])
            self.docker.run.assert_not_awaited()
            self.docker.run.side_effect = TimeoutError()
            with self.assertLogs("reproagent.supervisor", level="WARNING"):
                self.assertFalse(await self.service.scan())
            retry = api.get("/api/sandboxes").json()[0]
            self.assertEqual((retry["cleanup"], retry["requested_action"]), ("retry", "stop"))
        with TestClient(create_app(self.path)) as api:
            self.assertEqual(api.get("/api/sandboxes").json(), [retry])
            self.docker.run.side_effect = None
            self.docker.run.return_value = ProcessResult(0, f"{CONTAINER} box exited".encode(), b"", False)
            await self.service.scan()
            stopped = api.get("/api/sandboxes").json()[0]
            self.assertEqual((stopped["status"], stopped["cleanup_outcome"]), ("STOPPED", "retained"))
            self.assertEqual(api.post("/api/sandboxes/box/stop", json={}).status_code, 409)
            self.assertEqual(api.post("/api/sandboxes/box/release", json={}).status_code, 202)
            self.docker.run.return_value = ProcessResult(1, b"", b"No such container", False)
            await self.service.scan()
            done = api.get("/api/sandboxes").json()[0]
            self.assertEqual((done["status"], done["cleanup"]), ("DESTROYED", "released"))
            self.assertEqual(done["stopped_at"], stopped["stopped_at"])
            self.assertEqual(api.post("/api/sandboxes/box/release", json={}).status_code, 409)
            self.assertEqual(api.get("/api/tasks/task").json()["status"], "CREATED")
            self.assertEqual(self.db.execute("SELECT result_json FROM runs").fetchone(), ('{"report":"preserve"}',))

    async def test_sandbox_api_serializes_competing_commands_and_rejects_expired_resources(self):
        self.active()
        with TestClient(create_app(self.path)) as api:
            responses = await asyncio.gather(*(
                asyncio.to_thread(api.post, "/api/sandboxes/box/" + action, json={})
                for action in ("stop", "release")
            ))
            accepted, conflict = sorted(responses, key=lambda r: r.status_code)
            self.assertEqual((accepted.status_code, conflict.status_code), (202, 409))
            self.assertEqual(conflict.json()["detail"]["code"], "sandbox_conflict")
            self.assertEqual(api.get("/api/sandboxes").json(), [accepted.json()])
            self.db.execute("UPDATE sandboxes SET requested_action=NULL, action_requested_at=NULL, ttl_expires_at=1")
            self.assertEqual(api.post("/api/sandboxes/box/release", json={}).status_code, 409)
            self.assertEqual(api.post("/api/sandboxes/box/stop", json={}).status_code, 409)

    async def test_sandbox_api_expires_samples_without_changing_runtime(self):
        self.active()
        self.db.execute("UPDATE sandboxes SET status='READY'")
        self.db.execute("UPDATE sandboxes SET status='ACTIVE', updated_at=1000")
        self.db.execute("UPDATE sandboxes SET sampled_at=?, cpu_millicores=30, memory_bytes=1024", (now_ms(),))
        with TestClient(create_app(self.path)) as api:
            live = api.get("/api/sandboxes").json()[0]
            self.assertEqual(live["started_at"], "1970-01-01T00:00:01Z")
            self.assertEqual(live["usage"], {"cpu_millicores": 30, "memory_bytes": 1024, "pids": None})
            self.db.execute("UPDATE sandboxes SET sampled_at=1, updated_at=3000")
            stale = api.get("/api/sandboxes").json()[0]
            self.assertIsNone(stale["usage"])
            self.assertEqual(stale["started_at"], live["started_at"])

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
            provider._image.assert_not_awaited()
        self.docker.run.assert_not_awaited()
        self.assertEqual(self.db.execute("SELECT count(*) FROM sandboxes").fetchone(), (0,))

    async def test_named_input_volume_cleanup_requires_matching_ownership(self):
        self.active()
        self.db.execute("""UPDATE sandboxes SET requested_action='release', action_requested_at=12,
                           quota=json_object('input_volume',1)""")
        absent = ProcessResult(1, b"", b"No such container", False)
        foreign = ProcessResult(0, b"reproagent-input-box local other", b"", False)
        owned = ProcessResult(0, b"reproagent-input-box local box", b"", False)
        self.docker.run.side_effect = [absent, foreign, absent, owned, ProcessResult(0, b"", b"", False)]
        with self.assertLogs("reproagent.supervisor", level="WARNING"):
            self.assertFalse(await self.service.scan())
        self.assertEqual(self.records(), [("release", "retry")])
        self.assertFalse(any(call.args[:2] == ("volume", "rm") for call in self.docker.run.await_args_list))
        self.assertTrue(await self.service.scan())
        self.assertEqual(self.docker.run.await_args.args, ("volume", "rm", "reproagent-input-box"))
        self.assertEqual(self.records()[-1], ("release", "absent"))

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
        self.assertEqual(calls[2].args[-1], CONTAINER)
        self.assertEqual(self.records(), [("ttl_expired", "destroyed")])
        self.assertEqual(self.db.execute("SELECT provider_ref FROM sandboxes").fetchone(), (CONTAINER,))
        self.docker.run.reset_mock()
        await self.service.scan()
        self.docker.run.assert_not_awaited()

    async def test_late_create_can_be_rediscovered_after_owner_dies_during_release(self):
        self.active()
        self.db.execute("UPDATE sandboxes SET status='DESTROYED', provider_ref=NULL")
        control = self.service.control
        owner = control.claim("box", owner_release=True)
        # Discovery may have read the name before the provider claimed cleanup.
        control.rediscover("box", CONTAINER)
        self.assertTrue(control.renew(owner))
        self.assertEqual(self.db.execute("SELECT provider_ref FROM sandboxes").fetchone(), (None,))

        self.db.execute("UPDATE sandboxes SET cleanup_expires_at=0")
        self.assertFalse(control.renew(owner))
        self.assertFalse(control.pin_container(owner, CONTAINER))
        self.docker.run.side_effect = [
            ProcessResult(0, f"{CONTAINER} reproagent-sandbox-box box".encode(), b"", False),
            ProcessResult(0, f"{CONTAINER} box created".encode(), b"", False),
            ProcessResult(0, b"", b"", False), ProcessResult(1, b"", b"No such container", False),
        ]
        await self.service.scan()
        self.assertFalse(control.renew(owner))
        control.complete(owner, "retry")
        self.assertEqual(self.records(), [("orphaned", "destroyed")])
        self.assertEqual(control.unconfirmed(), set())

    async def test_interrupted_removal_by_name_retries_by_id_even_after_create_window(self):
        self.active()
        self.db.execute("UPDATE sandboxes SET status='DESTROYED', provider_ref=NULL")
        self.docker.run.side_effect = [
            ProcessResult(0, f"{CONTAINER} box created".encode(), b"", False), TimeoutError(),
            ProcessResult(1, b"", b"No such container", False),
        ]
        with self.assertRaises(TimeoutError):
            await reconcile(self.docker, self.service.control, "box", owner_release=True)
        self.assertEqual(self.service.control.due(), ["box"])
        await self.service.scan()
        self.assertEqual(self.docker.run.await_args_list[-1].args[-1], CONTAINER)
        self.assertEqual(self.records(), [("owner_release", "retry"), ("owner_release", "absent")])

    async def test_failing_expired_sandboxes_do_not_starve_cancellation(self):
        self.active()
        self.db.execute("UPDATE tasks SET status='CANCELLING'")
        self.db.executemany("""
            INSERT INTO sandboxes (sandbox_id,task_id,status,quota,ttl_expires_at,created_at,updated_at)
            VALUES (?, 'task', 'ACTIVE', '{}', 1, 0, 0)
        """, [(f"expired-{i}",) for i in range(5)])
        stopped = asyncio.Event()

        async def inspect(*args, **kwargs):
            if args[-1] == CONTAINER:
                stopped.set()
                return ProcessResult(1, b"", b"No such container", False)
            raise SandboxError("unrelated inspect failed")

        self.docker.run.side_effect = inspect
        with self.assertLogs("reproagent.supervisor", level="WARNING"):
            await asyncio.wait_for(self.service.serve(stopped), timeout=3)
        self.assertIn(("cancel", "absent"), self.records())
        self.assertEqual(self.records().count(("ttl_expired", "retry")), 3)

    async def test_expired_cleanup_can_be_taken_over_without_stale_completion(self):
        self.active()
        first = self.service.control.claim("box", owner_release=True)
        self.assertEqual(self.service.control.due(), [])
        self.assertIsNone(self.service.control.claim("box"))
        self.db.execute("UPDATE sandboxes SET cleanup_expires_at = 0")
        second = self.service.control.claim("box")
        self.assertFalse(self.service.control.renew(first))
        self.service.control.complete(first, "destroyed")
        self.assertEqual(self.records(), [])
        self.service.control.complete(second, "absent")
        self.assertEqual(self.records(), [("owner_release", "absent")])

    async def test_removal_in_progress_is_rechecked_without_a_second_rm(self):
        self.active()
        self.db.execute("UPDATE sandboxes SET requested_action='release',action_requested_at=1")
        self.docker.run.side_effect = [
            ProcessResult(0, f"{CONTAINER} box running".encode(), b"", False),
            ProcessResult(1, b"", b"removal is already in progress", False),
            ProcessResult(0, f"{CONTAINER} box removing".encode(), b"", False),
            ProcessResult(1, b"", b"No such container", False),
        ]
        self.assertTrue(await self.service.scan())
        self.assertEqual(self.records(), [("release", "destroyed")])

    async def test_late_create_after_cli_timeout_reopened_only_for_matching_label_and_name(self):
        self.active()
        self.db.execute("UPDATE sandboxes SET status='CREATING', provider_ref=NULL, ttl_expires_at=1")
        absent = ProcessResult(1, b"", b"No such container", False)
        self.docker.run.side_effect = [
            absent, ProcessResult(0, f"{CONTAINER} other box".encode(), b"", False),
            ProcessResult(0, f"{CONTAINER} reproagent-sandbox-box box".encode(), b"", False),
            ProcessResult(0, f"{CONTAINER} box created".encode(), b"", False),
            ProcessResult(0, b"", b"", False), absent,
        ]
        await self.service.scan()
        await self.service.scan()
        self.assertEqual(self.records(), [("ttl_expired", "absent")])
        await self.service.scan()
        self.assertEqual(self.records()[-1], ("ttl_expired", "destroyed"))
        self.assertEqual(self.service.control.unconfirmed(), set())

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


async def worker_process(database: Path, mode: str):
    """Use the normal Worker claim and heartbeat with a deterministic long-running command."""
    @asynccontextmanager
    async def workflow(job):
        owner = SandboxOwner(database, job.task_id, job.run_id, job.job_id, job.worker_id)
        async with DockerSandboxProvider(owner=owner, state_dir=database.parent) as provider:
            hang = mode == "hang"
            if mode == "create":
                run = provider._docker.run

                async def delay_create(*args, **kwargs):
                    if args[0] != "create":
                        return await run(*args, **kwargs)
                    (database.parent / "creating").touch()
                    while not (database.parent / "allow").exists():
                        await asyncio.sleep(0.05)
                    result = await run(*args, **kwargs)
                    (database.parent / "created").write_bytes(result.stdout)
                    await asyncio.sleep(60)
                    return result

                provider._docker.run = delay_create

            class LongStep:
                async def execute(self, context, package):
                    ttl_ms = 20_000 if mode == "retain" else 90_000
                    sandbox = await provider.create(IMAGE, ExecutionScope(), ttl_ms=ttl_ms)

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

    async def test_api_default_stop_removes_container_after_reporting_usage(self):
        api = self.enterContext(TestClient(create_app(self.path)))
        async with DockerSandboxProvider(owner=SandboxOwner(self.path, "task-1")) as provider:
            sandbox = await provider.create(IMAGE, ExecutionScope(), ttl_ms=60_000)
            await provider.exec_cmd(sandbox, ("python", "-V"), timeout_ms=5000)
            container = self.db.execute("SELECT provider_ref FROM sandboxes WHERE sandbox_id = ?", (sandbox,)).fetchone()[0]
            await self.wait_for(lambda: self.db.execute(
                "SELECT sampled_at FROM sandboxes WHERE sandbox_id = ?", (sandbox,)
            ).fetchone()[0] is not None)
            active = api.get("/api/sandboxes").json()[0]
            self.assertEqual(active["status"], "ACTIVE")
            self.assertIsNotNone(active["started_at"])
            self.assertGreater(active["usage"]["memory_bytes"], 0)
            request = api.post(f"/api/sandboxes/{sandbox}/stop", json={})
            self.assertEqual(request.status_code, 202, request.text)
            self.assertEqual(request.json()["requested_action"], "stop")
            self.assertEqual(request.json()["retention_policy"], "destroy_on_stop")
            await self.wait_for(lambda: self.state(sandbox) == "DESTROYED")
            await self.assert_removed(container)
            finished = api.get("/api/sandboxes").json()[0]
            self.assertIsNotNone(finished["stopped_at"])
            self.assertIsNone(finished["usage"])
            self.assertEqual(finished["cleanup_outcome"], "destroyed")

    async def test_manual_stop_retain_release_and_ttl(self):
        api = self.enterContext(TestClient(create_app(self.path)))
        owner = SandboxOwner(self.path, "task-1")
        for action in ("release", "ttl"):
            async with DockerSandboxProvider(owner=owner) as provider:
                sandbox = await provider.create(IMAGE, ExecutionScope(), ttl_ms=60_000 if action == "release" else 5_000)
                await provider.exec_cmd(sandbox, ("python", "-V"), timeout_ms=5000)
                container, deadline = self.db.execute(
                    "SELECT provider_ref, step_expires_at FROM sandboxes WHERE sandbox_id = ?", (sandbox,),
                ).fetchone()
                self.assertIsNone(deadline)
                request = api.post(f"/api/sandboxes/{sandbox}/stop", json={"retention_policy": "retain_until_ttl"})
                self.assertEqual(request.status_code, 202, request.text)
                await self.wait_for(lambda: self.state(sandbox) == "STOPPED")
                retained = api.get("/api/sandboxes").json()[0]
                self.assertEqual(retained["cleanup_outcome"], "retained")
                self.assertIsNotNone(retained["stopped_at"])
                stopped = await self.client.run("container", "inspect", "--format", "{{.State.Running}}", container)
                self.assertEqual(stopped.stdout.strip(), b"false")
            self.assertEqual(self.state(sandbox), "STOPPED")
            if action == "release":
                self.assertEqual(api.post(f"/api/sandboxes/{sandbox}/release", json={}).status_code, 202)
            await self.wait_for(lambda: self.state(sandbox) == "DESTROYED")
            self.assertEqual(api.get("/api/sandboxes").json()[0]["stopped_at"], retained["stopped_at"])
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

    async def test_owner_release_overlaps_supervisor_without_duplicate_removal(self):
        owner = SandboxOwner(self.path, "task-1")
        async with DockerSandboxProvider(owner=owner) as provider:
            sid = await provider.create(IMAGE, ExecutionScope(), ttl_ms=60_000)
            container, = self.db.execute("SELECT provider_ref FROM sandboxes").fetchone()
            started, resume = asyncio.Event(), asyncio.Event()
            run = provider._docker.run

            async def hold_removal(*args, **kwargs):
                if args[0] == "rm":
                    started.set()
                    await resume.wait()
                return await run(*args, **kwargs)

            provider._docker.run = hold_removal
            release = asyncio.create_task(provider.destroy(sid))
            try:
                await asyncio.wait_for(started.wait(), 5)
                self.assertTrue(await ResourceSupervisor(self.path, self.client).scan())
                self.assertEqual(self.state(sid), "READY")
            finally:
                resume.set()
                await release
            await self.assert_removed(container)
            self.assertEqual(self.db.execute("SELECT reason, outcome FROM sandbox_cleanups").fetchall(),
                             [("owner_release", "destroyed")])

    async def test_slow_manual_stop_does_not_delay_another_tasks_lease_expiry(self):
        self.stop_process(self.service)
        self.db.execute("INSERT INTO settings VALUES ('sandbox_capacity','2',0)")
        self.tasks.create_task("slow", at=NOW)
        self.db.execute("""
            INSERT INTO jobs (task_id, job_id, operation_id, kind, created_at, updated_at)
            VALUES ('task-1','job','op','execute',0,0)
        """)
        jobs = JobRepository(self.path)
        job = jobs.claim("worker", lease_ms=60_000)
        owner = SandboxOwner(self.path, job.task_id, None, job.job_id, job.worker_id)
        async with (DockerSandboxProvider(owner=owner) as target,
                    DockerSandboxProvider(owner=SandboxOwner(self.path, "slow")) as other):
            sid = await target.create(IMAGE, ExecutionScope(), ttl_ms=60_000)
            slow = await other.create(IMAGE, ExecutionScope(), ttl_ms=60_000)
            await target.exec_cmd(sid, ("python", "-V"), timeout_ms=5000)
            await other.exec_cmd(slow, ("python", "-V"), timeout_ms=5000)
            ids = dict(self.db.execute("SELECT sandbox_id,provider_ref FROM sandboxes"))
            real_run = self.client.run

            async def delayed(*args, **kwargs):
                if args[-1] == ids[slow]:
                    await asyncio.sleep(1.45)
                return await real_run(*args, **kwargs)

            self.client.run = delayed
            stop = asyncio.Event()
            supervisor = ResourceSupervisor(self.path, self.client)
            self.db.execute("UPDATE jobs SET lease_expires_at=?", (now_ms() + 9_000,))
            start = time.monotonic()
            serving = asyncio.create_task(supervisor.serve(stop))
            try:
                await asyncio.sleep(8)
                self.db.execute("UPDATE sandboxes SET requested_action='stop',action_requested_at=? WHERE sandbox_id=?",
                                (now_ms(), slow))
                async with asyncio.timeout(7):
                    while self.state(sid) != "DESTROYED":
                        await asyncio.sleep(0.05)
                elapsed = time.monotonic() - start
                self.assertLess(elapsed, 15)
                self.assertNotEqual(self.state(slow), "DESTROYED")
                await self.assert_removed(ids[sid])
                print(f"Interleaved Docker cleanup: expired job removed in {elapsed:.3f}s.", flush=True)
            finally:
                stop.set()
                await serving
            self.assertEqual(self.state(slow), "DESTROYED")

    async def start_api(self):
        log = self.enterContext((self.root / "api.log").open("wb"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            fd = listener.fileno()
            service = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "reproagent.api.main:app", "--fd", str(fd), "--no-access-log"],
                env={**os.environ, "REPROAGENT_DB_PATH": str(self.path), "REPROAGENT_API_MODE": "stub"},
                pass_fds=(fd,), stdout=log, stderr=log,
            )
            self.addCleanup(self.stop_process, service)
        api = await self.enterAsyncContext(AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False))
        async with asyncio.timeout(15):
            while True:
                self.assertIsNone(service.poll(), (self.root / "api.log").read_text())
                with suppress(ConnectError):
                    response = await api.get("/api/health")
                    self.assertEqual(response.status_code, 200, response.text)
                    return api
                await asyncio.sleep(0.05)

    @asynccontextmanager
    async def concurrent_api_traffic(self, api):
        ready = asyncio.Event()
        done = asyncio.Event()
        batches = 0

        async def traffic():
            nonlocal batches
            while not done.is_set():
                created = await asyncio.gather(*(api.post("/api/tasks", json={}) for _ in range(3)))
                for response in created:
                    self.assertEqual(response.status_code, 201, response.text)
                response = await api.get("/api/tasks/task-1/events")
                self.assertEqual(response.status_code, 200, response.text)
                batches += 1
                ready.set()
                await asyncio.sleep(0.05)

        async with asyncio.TaskGroup() as group:
            group.create_task(traffic())
            await ready.wait()
            try:
                yield
            finally:
                done.set()
        self.assertGreater(batches, 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM tasks").fetchone(), (1 + batches * 3,))
        self.assertEqual(self.db.execute("PRAGMA journal_mode").fetchone(), ("wal",))
        self.assertEqual(self.db.execute("PRAGMA quick_check").fetchall(), [("ok",)])
        for name in ("api.log", "supervisor.log"):
            self.assertNotRegex((self.root / name).read_text().lower(), r"database(?: table)? is locked")
        print(f"SQLite WAL: {batches * 3} HTTP writes and {batches} event reads succeeded.", flush=True)

    async def test_default_cancellation_confirms_absence(self):
        await self.cancel_running_worker(retain=False)

    async def test_retained_cancellation_stops_container_until_ttl(self):
        await self.cancel_running_worker(retain=True)

    async def cancel_running_worker(self, *, retain):
        api = await self.start_api()
        url = "/api/tasks/task-1"
        async with self.concurrent_api_traffic(api):
            worker = self.start_worker("retain" if retain else "crash")
            await self.wait_for(lambda: (self.root / "running").exists(), timeout=30)
            sandbox, container = self.db.execute("SELECT sandbox_id,provider_ref FROM sandboxes").fetchone()
            job, run = self.db.execute("SELECT job_id,run_id FROM jobs WHERE kind='execute'").fetchone()
            reservations = self.db.execute("SELECT reservation_id FROM budget_ledger ORDER BY rowid").fetchall()
            self.assertTrue(reservations)
            task = await api.get(url)
            self.assertEqual(task.status_code, 200, task.text)
            command = {"command_id": "cancel-test-run", "expected_revision": task.json()["revision"]}
            if retain:
                command["retention_policy"] = "retain_until_ttl"
            cancellation = await api.post(f"{url}/cancel", json=command)
            self.assertEqual(cancellation.status_code, 202, cancellation.text)
            self.assertEqual(cancellation.json()["status"], "CANCELLING")
            state = "STOPPED" if retain else "DESTROYED"
            await self.wait_for(lambda: self.state(sandbox) == state, timeout=15)
            self.assertEqual(await asyncio.to_thread(worker.wait, timeout=15), 0)
            task = await api.get(url)
            self.assertEqual(task.status_code, 200, task.text)
            self.assertEqual((task.json()["status"], task.json()["latest_run_id"]), ("CANCELLED", run))
            if retain:
                stopped = await self.client.run("container", "inspect", "--format", "{{.State.Running}}", container)
                self.assertEqual(stopped.stdout.strip(), b"false")
                ttl, = self.db.execute(
                    "SELECT ttl_expires_at FROM sandbox_cleanups WHERE reason='cancel' AND outcome='retained'"
                ).fetchone()
                self.assertGreater(ttl, now_ms())
                await self.wait_for(lambda: self.state(sandbox) == "DESTROYED", timeout=25)
            await self.assert_removed(container)
            charges = self.db.execute("SELECT reservation_id,usage_json FROM budget_ledger ORDER BY rowid").fetchall()
            self.assertEqual([(reservation,) for reservation, _ in charges], reservations)
            replay = await api.post(f"{url}/cancel", json=command)
            self.assertEqual(replay.status_code, 202, replay.text)
            self.assertEqual(replay.json(), cancellation.json())
            outcomes = [("cancel", "retained"), ("ttl_expired", "destroyed")] if retain else [("cancel", "destroyed")]
            self.assertEqual(self.db.execute("SELECT reason,outcome FROM sandbox_cleanups ORDER BY seq").fetchall(),
                             outcomes)
            self.assertEqual(self.db.execute("SELECT job_id,status FROM jobs WHERE kind='execute'").fetchall(),
                             [(job, "CANCELLED")])
            self.assertEqual(self.db.execute("SELECT run_id,status,result_json FROM runs").fetchall(),
                             [(run, "CANCELLED", None)])
            self.assertEqual(self.db.execute("SELECT reservation_id,usage_json FROM budget_ledger ORDER BY rowid").fetchall(),
                             charges)

    def start_worker(self, mode):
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
        return worker

    async def test_cancel_before_create_then_kill_worker_before_container_id_is_recorded(self):
        worker = self.start_worker("create")
        await self.wait_for(lambda: (self.root / "creating").exists(), timeout=30)
        self.db.execute("UPDATE tasks SET status='CANCELLING'")
        await self.wait_for(lambda: self.db.execute(
            "SELECT 1 FROM sandbox_cleanups WHERE outcome='awaiting_create'"
        ).fetchone())
        self.assertEqual(self.db.execute("SELECT status, provider_ref FROM sandboxes").fetchone(), ("CREATING", None))
        (self.root / "allow").touch()
        await self.wait_for(lambda: (self.root / "created").exists())
        worker.kill()
        self.assertEqual(worker.wait(timeout=5), -signal.SIGKILL)
        await self.wait_for(lambda: self.db.execute("SELECT status FROM sandboxes").fetchone()[0] == "DESTROYED")
        container = (self.root / "created").read_text().strip()
        await self.assert_removed(container)
        self.assertEqual(self.db.execute("SELECT provider_ref FROM sandboxes").fetchone(), (container,))

    async def run_failure(self, mode):
        worker = self.start_worker(mode)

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
        # Include physical absence in the deadline, not just the SQLite transition.
        await self.assert_removed(container)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 15)
        reason = "lease_expired" if mode == "crash" else "step_timeout"
        self.assertEqual(self.db.execute("SELECT reason, outcome FROM sandbox_cleanups").fetchall(),
                         [(reason, "destroyed")])
        if mode == "hang":
            self.assertIsNone(worker.poll())
            lease, = self.db.execute("SELECT lease_expires_at FROM jobs WHERE kind='execute'").fetchone()
            self.assertGreater(lease, now_ms())
        print(f"Docker {mode}: {reason}, removed in {elapsed:.3f}s, no container remains.", flush=True)

    async def test_worker_sigkill_reclaimed_within_fifteen_seconds(self):
        api = await self.start_api()
        async with self.concurrent_api_traffic(api):
            await self.run_failure("crash")
            job, operation, run = self.db.execute(
                "SELECT job_id,operation_id,run_id FROM jobs WHERE kind='execute'"
            ).fetchone()
            charges = self.db.execute("SELECT reservation_id,usage_json FROM budget_ledger ORDER BY rowid").fetchall()
            self.assertTrue(charges)
            recovery = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "reproagent.worker", "--mode", "stub", "--db-path", str(self.path), "--once",
                stdout=self.log, stderr=self.log,
            )
            try:
                self.assertEqual(await asyncio.wait_for(recovery.wait(), 15), 0)
            finally:
                if recovery.returncode is None:
                    recovery.kill()
                    await recovery.wait()
            response = await api.get("/api/tasks/task-1")
            self.assertEqual(response.status_code, 200, response.text)
            task = response.json()
            self.assertEqual(task["status"], "WAITING_USER")
            self.assertEqual((task["waiting_reason"], task["latest_run_id"]), ("recovery_uncertain", run))
            approvals = await api.get("/api/tasks/task-1/approvals")
            self.assertEqual(approvals.status_code, 200, approvals.text)
            approval, = approvals.json()
            self.assertIn(operation, approval["reason"])
            self.assertIn(job, approval["reason"])
            report = await api.get(f"/api/tasks/task-1/runs/{run}/report")
            self.assertEqual(report.status_code, 404, report.text)
            self.assertEqual(self.db.execute(
                "SELECT job_id,operation_id,run_id,status FROM jobs WHERE kind='execute'"
            ).fetchall(), [(job, operation, run, "FAILED")])
            self.assertEqual(self.db.execute("SELECT job_id,status FROM sandboxes").fetchall(), [(job, "DESTROYED")])
            self.assertEqual(self.db.execute("SELECT reservation_id,usage_json FROM budget_ledger ORDER BY rowid").fetchall(),
                             charges)
            print(f"Restart: run={run}, job={job}, operation={operation}, WAITING_USER/recovery_uncertain, "
                  "no second execution, report or charge", flush=True)

    async def test_step_deadline_despite_live_heartbeat(self):
        await self.run_failure("hang")


if __name__ == "__main__":
    asyncio.run(worker_process(Path(sys.argv[2]), sys.argv[1]))
