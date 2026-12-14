"""Recover the publication boundary of worker jobs by operation and content digest."""

from contextlib import closing
from pathlib import Path
from sqlite3 import Connection
from time import time_ns

from reproagent.domain.models import Task
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.jobs import ClaimedJob
from reproagent.infrastructure.storage.task_repository import TaskRepository

from .commands import put, setting
from .task_control import _job, park_if_requested, park_uncertain, publication_marker


_EXPIRED = """
    SELECT j.task_id,j.job_id FROM jobs j JOIN tasks t ON t.task_id=j.task_id
     WHERE j.status='RUNNING' AND j.lease_expires_at<=? AND j.cancel_requested_at IS NULL
       AND t.status IN ('RESEARCHING','EXECUTING')
       AND NOT EXISTS (SELECT 1 FROM sandboxes s WHERE s.job_id=j.job_id AND s.status<>'DESTROYED')
     ORDER BY j.lease_expires_at,j.job_id
"""


class RecoveryCoordinator:
    def __init__(self, database: Path):
        self.database = database
        self.tasks = TaskRepository(database)

    def remember(self, db: Connection, task: Task, job: ClaimedJob, output: dict, now: int) -> None:
        """Record a finished result while the original worker still owns publication."""
        current = self.tasks.get_task(task.task_id, connection=db)
        row = _job(db, task.task_id)
        if current.revision != task.revision or row is None or row[0] != job.job_id:
            return
        put(db, "checkpoint:" + job.job_id, output, now)
        put(db, "publication:" + job.job_id, publication_marker(task.task_id, task.status, task.revision, row, output), now)

    def matches(self, db: Connection, task: Task, job: ClaimedJob, output: dict | None) -> bool:
        marker = setting(db, "publication:" + job.job_id)
        if marker is None:
            # A user-resumed pause already checked the checkpoint envelope.
            return True
        row = _job(db, task.task_id)
        return (output is not None and row is not None and row[0] == job.job_id
                and marker == publication_marker(task.task_id, task.status, task.revision, row, output))

    def require_review(self, db: Connection, task_id: str, job_id: str, now: int, cause: str) -> None:
        row = _job(db, task_id)
        if row is None or row[0] != job_id:
            return
        marker = setting(db, "publication:" + job_id)
        park_uncertain(self.database, db, task_id, now, evidence={
            "job_id": job_id, "operation_id": row[1], "run_id": row[2], "cause": cause,
            "checkpoint_sha256": marker.get("sha256") if isinstance(marker, dict) else None,
        })

    def scan(self) -> None:
        """Requeue only a complete publication checkpoint once the old sandbox is gone."""
        with closing(connect(self.database)) as db:
            if not db.execute(_EXPIRED, (time_ns() // 1_000_000,)).fetchone():
                return
            db.execute("BEGIN IMMEDIATE")
            now = time_ns() // 1_000_000
            for task_id, job_id in db.execute(_EXPIRED, (now,)).fetchall():
                task = self.tasks.get_task(task_id, connection=db)
                row = _job(db, task_id)
                if row is None or row[0] != job_id:
                    continue
                output = setting(db, "checkpoint:" + job_id)
                marker = setting(db, "publication:" + job_id)
                if output is None or marker != publication_marker(task_id, task.status, task.revision, row, output):
                    cause = "missing_publication" if output is None else "checkpoint_mismatch"
                    self.require_review(db, task_id, job_id, now, cause)
                    continue
                job = ClaimedJob(job_id, task_id, row[2], "execute" if row[2] else "research", row[4], row[6])
                if park_if_requested(self.database, db, task, job, now, lambda: output):
                    continue
                db.execute("""
                    UPDATE jobs SET status='QUEUED',worker_id=NULL,lease_expires_at=NULL,updated_at=? WHERE job_id=?
                """, (now, job_id))
                if row[2] is not None:
                    db.execute("UPDATE runs SET status='QUEUED',updated_at=? WHERE run_id=?", (now, row[2]))
            db.execute("COMMIT")
