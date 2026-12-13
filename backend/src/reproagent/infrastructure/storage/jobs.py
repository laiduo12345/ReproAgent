
"""Atomically claim jobs and fence writes with the worker's SQLite lease."""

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


class JobRepository:
    def __init__(self, database: str | Path | None = None, *, outbound_scope: str | None = None) -> None:
        self._scope = outbound_scope
        self._database = resolve_database_path(database)

    def claim(self, worker_id: str, *, lease_ms: int) -> ClaimedJob | None:
        """Claim the oldest queued job. Expired running jobs remain for recovery."""

        with closing(connect(self._database)) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time_ns() // 1_000_000
            row = db.execute(
                """
                UPDATE jobs
                   SET status = 'RUNNING', worker_id = ?, lease_expires_at = ?, updated_at = ?
                 WHERE job_id = (
                    SELECT j.job_id FROM jobs j
                      LEFT JOIN settings s ON s.key = 'outbound:' || j.task_id
                     WHERE j.status = 'QUEUED' AND j.cancel_requested_at IS NULL
                       AND json_extract(s.value_json, '$.scope') IS ?
                     ORDER BY j.created_at, j.job_id LIMIT 1
                 )
                RETURNING job_id, task_id, run_id, kind, payload_json, worker_id
                """,
                (worker_id, now + lease_ms, now, self._scope),
            ).fetchone()
            if row is None:
                return None
            job = ClaimedJob(*row)
            if job.kind == "execute":
                db.execute(
                    """UPDATE runs SET status = 'RUNNING', updated_at = ?
                       WHERE run_id = ? AND status = 'QUEUED'""",
                    (now, job.run_id),
                )
            db.execute("COMMIT")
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
        run_result: dict | None = None,
        verdict: VerificationVerdict | None = None,
    ) -> None:
        with self.active_lease(job) as (db, now):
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
