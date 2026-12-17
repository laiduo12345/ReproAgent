
"""Atomically claim jobs and fence writes with the worker's SQLite lease."""

import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time_ns
from typing import Literal

from reproagent.domain.enums import RunStatus, VerificationVerdict
from reproagent.domain.models import canonical_json_bytes

from .database import connect, resolve_database_path
from .quota import USAGE, HostResources, fits_host


LOG = logging.getLogger(__name__)


class LeaseLost(RuntimeError):
    """The job is no longer running under this worker's unexpired lease."""


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    job_id: str
    task_id: str
    run_id: str | None
    kind: str
    payload_json: str
    worker_id: str
    scheduling_ms: int = 0


class JobRepository:
    def __init__(
        self, database: str | Path | None = None, *,
        outbound_scope: str | Callable[[sqlite3.Connection, str], str] | None = None,
        host_resources: Callable[[], HostResources] | None = None,
    ) -> None:
        self._scope = outbound_scope
        self._host_resources = host_resources
        self._database = resolve_database_path(database)

    def claim(self, worker_id: str, *, lease_ms: int) -> ClaimedJob | None:
        """Atomically reserve an execution slot or claim eligible non-sandbox work."""

        with closing(connect(self._database)) as db:
            def scope_for(task_id):
                return self._scope(db, task_id) if callable(self._scope) else self._scope

            db.create_function("task_scope", 1, scope_for)
            limits = None
            if self._host_resources is not None and db.execute("""
                SELECT 1 FROM jobs j LEFT JOIN settings s ON s.key = 'outbound:' || j.task_id
                 WHERE j.status = 'QUEUED' AND j.kind = 'execute' AND j.cancel_requested_at IS NULL
                   AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.task_id=j.task_id AND t.status='PAUSED')
                   AND json_extract(s.value_json, '$.scope') IS task_scope(j.task_id) LIMIT 1
            """).fetchone():
                # Skip slow daemon probes while the pool is full. This read is
                # advisory only. The claim below rechecks under the write lock.
                used, capacity = db.execute(USAGE, {"now": time_ns() // 1_000_000}).fetchone()
                if used < capacity:
                    limits = self._host_resources()
            db.execute("BEGIN IMMEDIATE")
            now = time_ns() // 1_000_000
            used, capacity = db.execute(USAGE, {"now": now}).fetchone()
            admit = used < capacity
            if admit and self._host_resources is not None:
                # A job enqueued during the probe waits for the next measured poll.
                admit = limits is not None and fits_host(db, limits, now, idle=not used)
            row = db.execute(
                """
                SELECT j.job_id, j.task_id, j.run_id, j.kind, j.payload_json, j.updated_at
                  FROM jobs j
                  LEFT JOIN settings s ON s.key = 'outbound:' || j.task_id
                 WHERE j.status = 'QUEUED' AND j.cancel_requested_at IS NULL
                   AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.task_id=j.task_id AND t.status='PAUSED')
                   AND json_extract(s.value_json, '$.scope') IS task_scope(j.task_id)
                   AND (j.kind != 'execute' OR ?)
                 ORDER BY j.created_at, j.job_id LIMIT 1
                """, (admit,),
            ).fetchone()
            if row is None:
                return None
            job = ClaimedJob(*row[:-1], worker_id=worker_id, scheduling_ms=max(0, now - row[-1]))
            db.execute(
                """UPDATE jobs SET status='RUNNING',worker_id=?,lease_expires_at=?,updated_at=?
                   WHERE job_id=?""", (worker_id, now + lease_ms, now, job.job_id),
            )
            if job.kind == "execute":
                db.execute(
                    """UPDATE runs SET status = 'RUNNING', updated_at = ?
                       WHERE run_id = ? AND status = 'QUEUED'""",
                    (now, job.run_id),
                )
            db.execute("COMMIT")
            LOG.info("Job=%s queue_wait_ms=%d", job.job_id, job.scheduling_ms)
            return job

    def renew(self, job: ClaimedJob, *, lease_ms: int) -> None:
        with self.active_lease(job) as (db, now):
            db.execute(
                """UPDATE jobs SET lease_expires_at = max(lease_expires_at, ?), updated_at = ?
                   WHERE job_id = ?""",
                (now + lease_ms, now, job.job_id),
            )

    @contextmanager
    def active_lease(self, job: ClaimedJob) -> Iterator[tuple[sqlite3.Connection, int]]:
        """Run writes under the same lock used to check ownership and expiration."""

        with closing(connect(self._database)) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time_ns() // 1_000_000
            owned = db.execute(
                """SELECT 1 FROM jobs WHERE job_id = ? AND worker_id = ?
                   AND status = 'RUNNING' AND lease_expires_at > ?""",
                (job.job_id, job.worker_id, now),
            ).fetchone()
            if owned is None:
                raise LeaseLost(f"Lost the lease for job {job.job_id}.")
            yield db, now
            db.execute("COMMIT")

    def finish(
        self,
        job: ClaimedJob,
        status: Literal["SUCCEEDED", "FAILED"],
        *,
        effects: Callable[[sqlite3.Connection, int], None] | None = None,
        checkpoint: Callable[[sqlite3.Connection, int], bool] | None = None,
        run_result: dict | None = None,
        verdict: VerificationVerdict | None = None,
    ) -> None:
        with self.active_lease(job) as (db, now):
            if checkpoint and checkpoint(db, now):
                return
            (job_status,) = db.execute(
                """UPDATE jobs
                   SET status = CASE WHEN cancel_requested_at IS NULL THEN ? ELSE 'CANCELLED' END,
                       worker_id = NULL, lease_expires_at = NULL, updated_at = ?
                   WHERE job_id = ? RETURNING status""",
                (status, now, job.job_id),
            ).fetchone()
            run_status = {
                "SUCCEEDED": RunStatus.FINISHED,
                "FAILED": RunStatus.FAILED,
                "CANCELLED": RunStatus.CANCELLED,
            }[job_status]
            if job.kind == "execute" and job.run_id is not None:
                db.execute(
                    """UPDATE runs SET status = ?, verification_verdict = ?,
                                       result_json = ?, updated_at = ?
                       WHERE run_id = ? AND status = 'RUNNING'""",
                    (
                        run_status,
                        verdict if job_status == "SUCCEEDED" else None,
                        canonical_json_bytes(run_result).decode()
                        if run_result is not None and job_status != "CANCELLED" else None,
                        now, job.run_id,
                    ),
                )
            if effects is not None and job_status != "CANCELLED":
                effects(db, now)
