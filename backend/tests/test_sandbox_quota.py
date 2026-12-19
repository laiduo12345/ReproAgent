"""Competing Worker connections must reserve slots before starting Docker."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.orchestrator import TaskOrchestrator
from reproagent.infrastructure.sandbox.preflight import host_resources, supports_layer_quota
from reproagent.infrastructure.storage import connect, migrate
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.quota import HostResources, can_create, configure_capacity
from reproagent.infrastructure.storage.task_queries import TaskQueries
from reproagent.infrastructure.storage.task_repository import TaskRepository

from test_domain_contracts import NOW, make_goal
from test_task_orchestration import make_plan, review


class SandboxQuotaTests(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        migrate(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        self.jobs = JobRepository(self.database)
        self.queries = TaskQueries(self.database)
        for index in range(4):
            self.db.execute("INSERT INTO tasks (task_id, created_at, updated_at) VALUES (?, 0, 0)", (str(index),))
            self.db.execute(
                """INSERT INTO jobs (job_id, task_id, operation_id, kind, created_at, updated_at)
                   VALUES (?, ?, 'confirm', ?, ?, 0)""",
                (str(index), str(index), "research" if index == 3 else "execute", index),
            )

    def test_default_one_slot_does_not_block_research(self):
        barrier = Barrier(4)

        def compete(index):
            barrier.wait(timeout=5)
            return JobRepository(self.database).claim(str(index), lease_ms=30_000)

        with ThreadPoolExecutor(max_workers=4) as pool:
            claimed = [item for item in pool.map(compete, range(4)) if item]
        self.assertEqual(sorted(job.job_id for job in claimed), ["0", "3"])
        self.assertEqual(self.queries.dashboard()[2:], (2, 1, 1))
        self.assertIsNone(self.jobs.claim("waiting", lease_ms=30_000))
        self.jobs.finish(next(item for item in claimed if item.kind == "execute"), "FAILED")
        self.assertEqual(self.jobs.claim("next", lease_ms=30_000).job_id, "1")

    def test_api_capacity_and_reservation_are_shared_across_workers(self):
        with TestClient(create_app(self.database, sandbox_capacity=2)) as client:
            first = self.jobs.claim("first", lease_ms=30_000)
            self.assertTrue(can_create(self.db, first.job_id, 1))
            self.db.execute(
                """INSERT INTO sandboxes (sandbox_id, task_id, job_id, quota, ttl_expires_at, created_at, updated_at)
                   VALUES ('a', '0', '0', '{}', 1, 0, 0)"""
            )
            self.assertFalse(can_create(self.db, first.job_id, 1))
            self.assertEqual(self.jobs.claim("second", lease_ms=30_000).job_id, "1")
            self.assertEqual(client.get("/api/dashboard/summary").json()["sandbox_usage"], {"used": 2, "capacity": 2})
            self.assertEqual(self.jobs.claim("third", lease_ms=30_000).kind, "research")
            self.jobs.finish(first, "FAILED")
            self.assertIsNone(self.jobs.claim("fourth", lease_ms=30_000))
            self.db.execute("UPDATE sandboxes SET status = 'DESTROYED'")
            self.assertEqual(self.jobs.claim("fourth", lease_ms=30_000).job_id, "2")

    def wait_for_lease_expiry(self, path, job_id):
        # The lease uses wall time, which can move during WSL clock sync.
        # Bound the wait with a monotonic clock, without rewriting the job.
        with closing(connect(path)) as db:
            expires, = db.execute("SELECT lease_expires_at FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        deadline = time.monotonic() + 5
        while time.time_ns() // 1_000_000 < expires:
            if time.monotonic() >= deadline:
                self.fail(f"Lease for job {job_id} did not expire within 5 seconds")
            time.sleep(0.01)

    def test_worker_exits_before_create_and_slot_expires_without_recovery(self):
        subprocess.run([
            sys.executable, "-c",
            "import sys; from reproagent.infrastructure.storage.jobs import JobRepository; "
            "assert JobRepository(sys.argv[1]).claim('old', lease_ms=150).job_id == '0'",
            str(self.database),
        ], check=True, timeout=20)
        with TestClient(create_app(self.database)) as client:
            self.wait_for_lease_expiry(self.database, "0")
            self.assertEqual(self.db.execute("SELECT count(*) FROM sandboxes").fetchone(), (0,))
            self.assertEqual(client.get("/api/dashboard/summary").json()["sandbox_usage"], {"used": 0, "capacity": 1})
            self.assertEqual(JobRepository(self.database).claim("next", lease_ms=30_000).job_id, "1")
        self.assertEqual(self.db.execute("SELECT status FROM jobs WHERE job_id='0'").fetchone(), ("RUNNING",))

    def test_live_orphan_keeps_slot_after_lease_expiry(self):
        with self.assertRaises(ValueError):
            configure_capacity(self.database, 0)
        self.jobs.claim("old", lease_ms=30_000)
        self.db.execute("""
            INSERT INTO sandboxes (sandbox_id, task_id, job_id, quota, ttl_expires_at, created_at, updated_at)
            VALUES ('a', '0', '0', '{}', 1, 0, 0)
        """)
        self.db.execute("UPDATE jobs SET lease_expires_at = 0 WHERE job_id = '0'")
        self.assertFalse(can_create(self.db, "0", 1))
        self.assertEqual(self.queries.dashboard()[3:], (1, 1))
        self.assertEqual(self.jobs.claim("other", lease_ms=30_000).kind, "research")
        self.assertIsNone(self.jobs.claim("other", lease_ms=30_000))
        self.db.execute("UPDATE sandboxes SET status='DESTROYED'")
        self.assertEqual(self.jobs.claim("other", lease_ms=30_000).job_id, "1")

    def approved_pair(self, capacity=1, disk=None):
        path = self.database.parent / "host.sqlite3"
        migrate(path)
        configure_capacity(path, capacity)
        tasks = TaskRepository(path)
        orchestrator = TaskOrchestrator(tasks)
        plans = []
        for task_id in ("first", "second"):
            task = tasks.create_task(task_id, at=NOW)
            goal = make_goal(task_id=task_id)
            task = tasks.commit_transition(task_id, task.revision, goal, at=NOW).task
            task = orchestrator.confirm_goal(task_id, review(task, goal)).task
            jobs = JobRepository(path)
            jobs.finish(jobs.claim("research", lease_ms=30_000), "SUCCEEDED")
            plan = make_plan(goal, task_id=task_id)
            if disk:
                spec = plan.environment_spec.model_copy(update={"disk_bytes": disk})
                plan = make_plan(goal, task_id=task_id, environment_spec=spec)
            task = tasks.commit_transition(task_id, task.revision, plan, at=NOW).task
            plans.append((task, plan))
        for task, plan in plans:
            orchestrator.confirm_plan(task.task_id, review(task, plan), (plan.candidates[0].candidate_id,))
        return path, plan.environment_spec

    def test_disk_reservation_released_between_jobs(self):
        path, spec = self.approved_pair(capacity=2, disk=64 << 20)
        limits = HostResources(4000, 2 * spec.memory_bytes, 2 * spec.memory_bytes, 100 << 20)
        jobs = JobRepository(path, host_resources=lambda: limits)
        first = jobs.claim("one", lease_ms=30_000)
        self.assertIsNotNone(first)
        self.assertIsNone(jobs.claim("two", lease_ms=30_000))
        jobs.finish(first, "SUCCEEDED")
        self.assertIsNotNone(jobs.claim("two", lease_ms=30_000))

    def test_first_job_waits_for_memory_then_expired_reservation_stops_consuming_memory(self):
        path, spec = self.approved_pair()
        memory = spec.memory_bytes
        available = memory // 4
        jobs = JobRepository(path, host_resources=lambda: HostResources(4000, memory * 2, available))
        self.assertIsNone(jobs.claim("one", lease_ms=30_000))
        self.assertEqual(TaskQueries(path).dashboard()[1:], (0, 2, 0, 1))
        available = memory
        first = jobs.claim("one", lease_ms=100)
        self.assertIsNotNone(first)
        self.wait_for_lease_expiry(path, first.job_id)
        self.assertIsNotNone(jobs.claim("two", lease_ms=30_000))

    def test_oversized_single_package_reaches_terminal_preflight(self):
        path, spec = self.approved_pair()
        limit = spec.memory_bytes - 1
        jobs = JobRepository(path, host_resources=lambda: HostResources(4000, limit, limit))
        self.assertIsNotNone(jobs.claim("one", lease_ms=30_000))

    def test_two_approved_packages_must_fit_cpu_and_memory_together(self):
        path, spec = self.approved_pair(capacity=2)
        jobs = JobRepository(path, host_resources=host_resources)
        with (patch("subprocess.run") as info, patch("os.sched_getaffinity", create=True, return_value=set(range(8))),
              patch.object(Path, "read_text", return_value="MemTotal: 4194304 kB\nMemAvailable: 2097152 kB")):
            info.return_value.stdout = f"4|{spec.memory_bytes}|/var/lib/docker|Linux|overlayfs".encode()
            first = jobs.claim("one", lease_ms=30_000)
            self.assertIsNotNone(first)
            self.assertIsNone(jobs.claim("two", lease_ms=30_000))
            info.return_value.stdout = f"1|{4 * spec.memory_bytes}|/var/lib/docker|Linux|overlayfs".encode()
            self.assertIsNone(jobs.claim("two", lease_ms=30_000))
            jobs.finish(first, "SUCCEEDED")
            self.assertIsNotNone(jobs.claim("two", lease_ms=30_000))

    def test_layer_quota_needs_project_quotas_on_local_xfs(self):
        with patch("subprocess.run") as probe:
            probe.return_value.stdout = "xfs rw,relatime,prjquota"
            self.assertFalse(supports_layer_quota("overlayfs", "Docker Desktop", Path("/var/lib/docker")))
            probe.assert_not_called()
            self.assertTrue(supports_layer_quota("overlay2", "Linux", Path("/var/lib/docker")))
            probe.return_value.stdout = "xfs rw,relatime"
            self.assertFalse(supports_layer_quota("overlay2", "Linux", Path("/var/lib/docker")))

    def test_live_orphan_resources_count_until_cleanup_even_with_a_free_slot(self):
        path, spec = self.approved_pair(capacity=2)
        memory = spec.memory_bytes
        limits = HostResources(4000, 2 * memory, 2 * memory)
        jobs = JobRepository(path, host_resources=lambda: limits)
        first = jobs.claim("one", lease_ms=100)
        with closing(connect(path)) as db:
            db.execute("""
                INSERT INTO sandboxes (sandbox_id,task_id,job_id,quota,ttl_expires_at,created_at,updated_at)
                VALUES ('orphan',?,?,json_object('memory_bytes',?),1,0,0)
            """, (first.task_id, first.job_id, memory))
            self.wait_for_lease_expiry(path, first.job_id)
            limits = HostResources(4000, 2 * memory, 2 * memory - 1)
            self.assertIsNone(jobs.claim("two", lease_ms=30_000))
            limits = HostResources(4000, 2 * memory, 2 * memory)
            self.assertIsNotNone(jobs.claim("two", lease_ms=30_000))
