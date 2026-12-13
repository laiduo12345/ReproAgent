"""Competing Worker connections must reserve slots before starting Docker."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.orchestrator import TaskOrchestrator
from reproagent.infrastructure.storage import connect, migrate
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.quota import can_create, configure_capacity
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

    def test_expired_lease_keeps_slot_until_recovery_and_cannot_create(self):
        with self.assertRaises(ValueError):
            configure_capacity(self.database, 0)
        self.jobs.claim("old", lease_ms=30_000)
        self.db.execute("UPDATE jobs SET lease_expires_at = 0 WHERE job_id = '0'")
        self.assertFalse(can_create(self.db, "0", 1))
        self.assertEqual(self.jobs.claim("other", lease_ms=30_000).kind, "research")
        self.assertIsNone(self.jobs.claim("other", lease_ms=30_000))
        self.db.execute("UPDATE jobs SET status='FAILED', lease_expires_at=NULL, worker_id=NULL WHERE job_id='0'")
        self.assertEqual(self.jobs.claim("other", lease_ms=30_000).job_id, "1")

    def test_two_approved_packages_must_fit_cpu_and_memory_together(self):
        path = self.database.parent / "host.sqlite3"
        migrate(path)
        configure_capacity(path, 2)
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
            task = tasks.commit_transition(task_id, task.revision, plan, at=NOW).task
            plans.append((task, plan))
        for task, plan in plans:
            orchestrator.confirm_plan(task.task_id, review(task, plan), (plan.candidates[0].candidate_id,))
        self.assertIsNotNone(jobs.claim("one", lease_ms=30_000))
        cpu = plan.environment_spec.cpu_millicores * 2
        memory = plan.environment_spec.memory_bytes * 2
        for resources in ((cpu - 1, memory), (cpu, memory - 1)):
            limited = JobRepository(path, host_resources=lambda: resources)
            self.assertIsNone(limited.claim("two", lease_ms=30_000))
        enough = JobRepository(path, host_resources=lambda: (cpu, memory))
        self.assertIsNotNone(enough.claim("two", lease_ms=30_000))
